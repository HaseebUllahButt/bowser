#!/usr/bin/env python3
"""Control a separate headless Sway session without touching the host seat."""

# Every agent action starts a fresh interpreter, so this module sticks to cheap
# imports: argparse, pathlib, and shutil together cost more startup time than
# the rest of a typical command.
import json
import os
import shlex
import signal
import socket
import stat
import struct
import subprocess
import sys
import time
from types import SimpleNamespace

import profiles
from rfb import Pointer, RfbError
import web
import control


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
RUNTIME = os.path.join(RUNTIME_DIR, "bowser-computer")
STATE = os.path.join(RUNTIME, "session.json")
REQUIRED = ("sway", "grim", "wtype", "wayvnc", "setpriv")
OPTIONAL = ("vncviewer", "npx")  # show; browser-mcp
POLL = 0.02
IPC_TYPES = {"command": 0, "get_outputs": 3, "get_tree": 4, "get_seats": 101}
TOOL_MARKER = b"BOWSER_TOOL=1\0"  # In the environment of agent tools that close-all must spare.


class SidecarError(Exception):
    pass


class Usage(Exception):
    pass


def which(program):
    for directory in os.get_exec_path():
        path = os.path.join(directory, program)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def need(*programs):
    missing = [name for name in programs if not which(name)]
    if missing:
        raise SidecarError("Missing programs: " + ", ".join(missing))


def runtime_path(name):
    return os.path.join(RUNTIME, name)


def ensure_runtime():
    os.makedirs(RUNTIME, mode=0o700, exist_ok=True)
    os.chmod(RUNTIME, 0o700)


def remove(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def is_socket(path):
    try:
        return stat.S_ISSOCK(os.stat(path).st_mode)
    except (OSError, ValueError):
        return False


def read_state():
    try:
        with open(STATE, encoding="utf-8") as file:
            return json.load(file)
    except FileNotFoundError:
        raise SidecarError("No sidecar is running. Run 'bowser-computer start'.") from None


def write_state(state):
    ensure_runtime()
    temporary = STATE + ".tmp"
    with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
        json.dump(state, file)
    os.replace(temporary, STATE)


def cmdline(pid):
    if not isinstance(pid, int):
        return b""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as file:
            return file.read()
    except OSError:
        return b""


def running(state):
    return b"sway" in cmdline(state.get("pid")).lower() and is_socket(state.get("socket", ""))


def wayvnc_running(state):
    return b"wayvnc\0" in cmdline(state.get("wayvnc_pid"))


def pointer_keeper_running(state):
    # The keeper execs into `cat` once its RFB connection is up; see rfb.hold.
    # Sessions started by older versions keep the Python process instead.
    pid = state.get("pointer_pid")
    command = cmdline(pid)
    if b"rfb.py\0hold\0" in command:
        return True
    if command != b"cat\0":
        return False
    try:
        return os.readlink(f"/proc/{pid}/fd/0").startswith("socket:")
    except OSError:
        return False


def session():
    state = read_state()
    if not running(state):
        raise SidecarError("The recorded Sway session is no longer running. Run 'stop', then 'start'.")
    return state


def receive(sock, length):
    chunks = []
    while length:
        chunk = sock.recv(length)
        if not chunk:
            raise SidecarError("Sway closed its IPC connection")
        chunks.append(chunk)
        length -= len(chunk)
    return b"".join(chunks)


def sway(state, command=None, message_type=None):
    """Send one Sway IPC message directly instead of spawning swaymsg."""
    payload = (command or "").encode()
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(10)
        sock.connect(state["socket"])
        sock.sendall(b"i3-ipc" + struct.pack("=II", len(payload), IPC_TYPES[message_type or "command"]) + payload)
        length, _ = struct.unpack("=II", receive(sock, 14)[6:])
        reply = receive(sock, length)
    try:
        value = json.loads(reply)
    except json.JSONDecodeError:
        raise SidecarError("Invalid response from Sway IPC") from None
    if isinstance(value, list):
        failed = [item for item in value if isinstance(item, dict) and item.get("success") is False]
        if failed:
            raise SidecarError("; ".join(item.get("error") or "Sway command failed" for item in failed))
    return value


def sidecar_env(state):
    env = os.environ.copy()
    env.update({
        # Some agent-launched CLI processes have no XDG_RUNTIME_DIR even though
        # the sidecar itself lives under /run/user/<uid>. Wayland clients need
        # this to resolve WAYLAND_DISPLAY.
        "XDG_RUNTIME_DIR": RUNTIME_DIR,
        "WAYLAND_DISPLAY": state["wayland_display"],
        "SWAYSOCK": state["socket"],
        "XDG_CURRENT_DESKTOP": "sway",
        "XDG_SESSION_DESKTOP": "sway",
        "XDG_SESSION_TYPE": "wayland",
    })
    env.pop("NIRI_SOCKET", None)
    env.pop("DISPLAY", None)
    return env


def tree_windows(node):
    windows = []
    if node.get("type") in ("con", "floating_con") and (node.get("app_id") or node.get("window")):
        rect = node.get("rect") or {}
        windows.append({
            "id": node["id"],
            "pid": node.get("pid"),
            "app_id": node.get("app_id"),
            "title": node.get("name"),
            "rect": {key: rect.get(key) for key in ("x", "y", "width", "height")},
            "focused": bool(node.get("focused")),
        })
    for child in node.get("nodes", []) + node.get("floating_nodes", []):
        windows.extend(tree_windows(child))
    return windows


def windows(state):
    return tree_windows(sway(state, message_type="get_tree"))


def find_window(state, window_id):
    return next((item for item in windows(state) if item["id"] == window_id), None)


def selected_window(state, window_id):
    match = find_window(state, window_id)
    if match is None:
        raise SidecarError(f"Window {window_id} is not in the agent's Sway session")
    return match


def focus(state, window_id):
    selected_window(state, window_id)
    sway(state, f"[con_id={window_id}] focus")


def point(state, window_id, x, y):
    window = selected_window(state, window_id)
    rect = window["rect"]
    if not 0 <= x < rect["width"] or not 0 <= y < rect["height"]:
        raise SidecarError("Point is outside the selected window")
    sway(state, f"[con_id={window_id}] focus")
    return rect["x"] + x, rect["y"] + y


def pointer(state):
    if not wayvnc_running(state) or not pointer_keeper_running(state) or not is_socket(state["vnc_socket"]):
        raise SidecarError("Sidecar pointer service is not running; stop and restart the sidecar")
    return Pointer(state["vnc_socket"])


def pointer_advertised(state):
    return any(seat.get("capabilities", 0) & 1 for seat in sway(state, message_type="get_seats"))


def process_status(pid):
    """Return a live process's (parent PID, session ID), or None if it is gone or a zombie."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as file:
            fields = file.read().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return None
    return None if fields[0] in ("Z", "X") else (int(fields[1]), int(fields[3]))


def process_session(pid):
    status = process_status(pid)
    return status and status[1]


def scan_processes(state):
    """Return {pid: ((parent, session), environ)} for live processes other than the sidecar's own."""
    ours = {os.getpid(), state.get("pid"), state.get("wayvnc_pid"), state.get("pointer_pid")}
    processes = {}
    for name in os.listdir("/proc"):
        if not name.isdigit() or int(name) in ours:
            continue
        status = process_status(int(name))
        if status is None:
            continue
        try:
            with open(f"/proc/{name}/environ", "rb") as file:
                environ = file.read()
        except OSError:
            environ = b""
        processes[int(name)] = status, environ
    return processes


def sidecar_marker(state):
    return f"SWAYSOCK={state.get('socket')}\0".encode()


def tool_processes(state):
    """PIDs of agent tools (browser services) attached to this sidecar."""
    marker = sidecar_marker(state)
    return [pid for pid, (_, environ) in scan_processes(state).items() if TOOL_MARKER in environ and marker in environ]


def app_processes(state):
    """Map PIDs of apps running in the sidecar to their session IDs.

    `launch` gives every app its own session. Helpers that leave that session
    (Chromium's crash handler, for example) still carry the sidecar's SWAYSOCK.
    Agent tools such as Playwright MCP are spared, but browsers they start are
    apps: Chromium rewrites its environment, so those are found by ancestry.
    """
    sessions = set(state.get("apps", []))
    marker = sidecar_marker(state)
    processes = scan_processes(state)
    tools = {pid for pid, (_, environ) in processes.items() if TOOL_MARKER in environ}

    def started_by_tool(pid):
        for _ in range(64):  # Bounded walk up the process tree.
            pid = processes[pid][0][0] if pid in processes else 0
            if pid in tools:
                return True
            if pid not in processes:
                return False
        return False

    return {pid: session_id for pid, ((_, session_id), environ) in processes.items()
            if pid not in tools and (session_id in sessions or marker in environ or started_by_tool(pid))}


def end_apps(state, grace):
    """Terminate everything launched into the sidecar and return how many processes were signalled."""
    signalled = set()
    for sig in (signal.SIGTERM, signal.SIGKILL):
        remaining = app_processes(state)
        if not remaining:
            break
        for pid in remaining:
            try:
                os.kill(pid, sig)
                signalled.add(pid)
            except ProcessLookupError:
                pass
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline and app_processes(state):
            time.sleep(POLL)
    return len(signalled)


def stop_helpers(state):
    if pointer_keeper_running(state):
        os.kill(state["pointer_pid"], signal.SIGTERM)
    if wayvnc_running(state):
        os.kill(state["wayvnc_pid"], signal.SIGTERM)


def wait_until(ready, deadline, process, exited, timed_out):
    while not ready():
        if process.poll() is not None:
            raise SidecarError(exited)
        if time.monotonic() >= deadline:
            raise SidecarError(timed_out)
        time.sleep(POLL)


def read_text(path):
    try:
        with open(path, encoding="utf-8") as file:
            return file.read()
    except FileNotFoundError:
        return ""


def spawn(command, log_name, env=None):
    with open(runtime_path(log_name), "a", encoding="utf-8") as log:
        return subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                stderr=subprocess.STDOUT, start_new_session=True)


def start(args):
    if not 320 <= args.width <= 3840 or not 240 <= args.height <= 2160:
        raise SidecarError("Output size must be between 320x240 and 3840x2160")
    need(*REQUIRED)
    if os.path.exists(STATE):
        old = read_state()
        if running(old):
            raise SidecarError("The sidecar is already running")
        # A crashed session can leave helpers and apps behind; free them first.
        stop_helpers(old)
        end_apps(old, 0.5)
        remove(STATE)
    ensure_runtime()
    env = os.environ.copy()
    env.update({"WLR_BACKENDS": "headless", "WLR_LIBINPUT_NO_DEVICES": "1", "XDG_CURRENT_DESKTOP": "sway"})
    env["BOWSER_COMPUTER_BIN"] = os.path.join(ROOT, "bin", "bowser-computer")
    for name in ("SWAYSOCK", "NIRI_SOCKET", "WAYLAND_DISPLAY", "DISPLAY"):
        env.pop(name, None)
    spawned = []
    try:
        # Headless Sway needs no elevated capabilities. In particular, Arch's
        # CAP_SYS_NICE would enable realtime scheduling and trigger SIGKILL
        # when an agent inherits RLIMIT_RTTIME=0.
        process = spawn(["setpriv", "--no-new-privs", "sway", "-c",
                         os.path.join(ROOT, "computer", "sway.conf")], "sway.log", env)
        spawned.append(process)
        state = {"pid": process.pid, "socket": os.path.join(RUNTIME_DIR, f"sway-ipc.{os.getuid()}.{process.pid}.sock")}
        deadline = time.monotonic() + 15
        sway_log = runtime_path("sway.log")
        wait_until(lambda: is_socket(state["socket"]), deadline, process,
                   f"Sway exited during startup. See {sway_log}", f"Sway IPC did not appear. See {sway_log}")

        def headless_output():
            outputs = sway(state, message_type="get_outputs")
            return next((output for output in outputs if output["name"].startswith("HEADLESS-") and output["active"]), None)

        headless = headless_output()
        if headless is None:
            sway(state, "create_output")
            headless = headless_output()
        if headless is None:
            raise SidecarError("Sway did not create a headless output")
        state["output"] = headless["name"]
        sway(state, f"output {state['output']} mode {args.width}x{args.height} position 0 0")

        # Sway picks its Wayland socket name at runtime; ask a child it spawns.
        env_file = runtime_path("sway-display")
        remove(env_file)
        sway(state, f'exec printf %s "$WAYLAND_DISPLAY" > {shlex.quote(env_file)}')
        wait_until(lambda: read_text(env_file), deadline, process,
                   f"Sway exited during startup. See {sway_log}", "Could not read Sway's Wayland socket")
        state["wayland_display"] = read_text(env_file)
        remove(env_file)

        state["vnc_socket"] = runtime_path("vnc.sock")
        remove(state["vnc_socket"])
        vnc = spawn(["wayvnc", "-o", state["output"], "-u", state["vnc_socket"]], "wayvnc.log", sidecar_env(state))
        spawned.append(vnc)
        state["wayvnc_pid"] = vnc.pid
        vnc_log = runtime_path("wayvnc.log")
        wait_until(lambda: is_socket(state["vnc_socket"]), deadline, vnc,
                   f"WayVNC exited during startup. See {vnc_log}", f"WayVNC socket did not appear. See {vnc_log}")

        keeper = spawn([sys.executable, "-S", os.path.join(ROOT, "computer", "rfb.py"), "hold", state["vnc_socket"]], "pointer.log")
        spawned.append(keeper)
        state["pointer_pid"] = keeper.pid
        pointer_log = runtime_path("pointer.log")
        # Ready once the keeper holds its connection and Sway advertises the pointer.
        wait_until(lambda: pointer_keeper_running(state) and pointer_advertised(state), deadline, keeper,
                   f"Pointer keeper exited during startup. See {pointer_log}",
                   f"Pointer keeper did not become ready. See {pointer_log}")
        state["apps"] = []
        write_state(state)
    except BaseException:
        # Never leave an orphaned compositor or helper holding memory.
        for child in reversed(spawned):
            child.terminate()
            try:
                child.wait(2)
            except subprocess.TimeoutExpired:
                child.kill()
        raise
    return {"ok": True, "pid": process.pid, "output": state["output"], "wayland_display": state["wayland_display"], "vnc_socket": state["vnc_socket"]}


def stop(_args):
    state = read_state()
    stop_helpers(state)
    if running(state):
        try:
            sway(state, "exit")
        except (SidecarError, OSError):
            # Sway can close its IPC socket before replying to an exit request.
            time.sleep(0.2)
            if running(state):
                raise
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and running(state):
            time.sleep(POLL)
        if running(state):
            raise SidecarError("Sway did not stop cleanly; session state was retained")
    # Browser services would keep the old display's settings; they restart on demand.
    for pid in tool_processes(state) + viewers(state):
        os.kill(pid, signal.SIGTERM)
    # Most apps exit with their compositor; terminate any that linger.
    terminated = end_apps(state, 1)
    remove(STATE)
    return {"ok": True, "stopped": True, "terminated_processes": terminated}


def launch(args):
    state = session()
    command = args.argv
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        raise SidecarError("Provide a command after --")
    before = {item["id"] for item in windows(state)}
    restore_keyboard(state)  # Sessions from older versions can still lack a keymap.
    process = spawn(command, "apps.log", sidecar_env(state))
    if desktop_env(state):
        try:
            open_viewer(state, desktop_env(state))  # Let the user watch what the agent opened.
        except (SidecarError, OSError):
            pass
    # Remember the app's session so close-all and stop can free all of its processes.
    live = set(app_processes(state).values())
    state["apps"] = [sid for sid in state.get("apps", []) if sid in live] + [process.pid]
    write_state(state)
    deadline = time.monotonic() + args.wait
    added = []
    while time.monotonic() < deadline:
        added = [item for item in windows(state) if item["id"] not in before]
        if added or process.poll() not in (None, 0):
            break
        time.sleep(POLL)
    note = None if added else "No new Sway window appeared; the app may have reused another session"
    if not added and process.poll() not in (None, 0):
        note = f"The app exited with status {process.returncode}. See {runtime_path('apps.log')}"
    return {"ok": True, "pid": process.pid, "windows": added, "note": note}


def close(args):
    state = session()
    window = selected_window(state, args.window)
    sway(state, f"[con_id={args.window}] kill")
    deadline = time.monotonic() + args.wait
    while time.monotonic() < deadline and find_window(state, args.window):
        time.sleep(POLL)
    closed = find_window(state, args.window) is None
    if not closed and args.force and window["pid"]:
        # The app ignored the close request (for example an unsaved-changes prompt).
        os.kill(window["pid"], signal.SIGTERM)
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline and process_session(window["pid"]) is not None:
            time.sleep(POLL)
        if process_session(window["pid"]) is not None:
            os.kill(window["pid"], signal.SIGKILL)
        closed = True
    result = {"ok": True, "window": args.window, "closed": closed}
    if not closed:
        result["note"] = "The app kept the window open (it may be asking a question); screenshot it or retry with --force"
    return result


def close_all(args):
    state = session()
    open_windows = windows(state)
    if open_windows:
        sway(state, "[all] kill")
    # Give apps a chance to exit cleanly before terminating what is left.
    deadline = time.monotonic() + args.wait
    while time.monotonic() < deadline and app_processes(state):
        time.sleep(POLL)
    terminated = end_apps(state, 1)
    state["apps"] = []
    write_state(state)
    return {"ok": True, "closed_windows": len(open_windows), "terminated_processes": terminated,
            "windows": windows(state)}


def grab(state, window, path):
    """Capture WINDOW (a tree entry), or the whole output when it is None."""
    if not os.path.isabs(path):
        raise SidecarError("Screenshot path must be absolute")
    command = ["grim"]
    if window:
        rect = window["rect"]
        command += ["-g", f"{rect['x']},{rect['y']} {rect['width']}x{rect['height']}"]
    else:
        command += ["-o", state["output"]]
    command.append(path)
    completed = subprocess.run(command, env=sidecar_env(state), text=True, capture_output=True, timeout=15)
    if completed.returncode:
        raise SidecarError(completed.stderr.strip() or "Screenshot failed")
    return {"path": path, "bytes": os.stat(path).st_size, "window": window["id"] if window else None}


def capture(args):
    state = session()
    window = selected_window(state, args.window) if args.window is not None else None
    shot = grab(state, window, args.path or runtime_path("capture.png"))
    return {"ok": True, "path": shot["path"], "bytes": shot["bytes"]}


def and_screenshot(action):
    """Let an action return a screenshot of its window, saving the agent a separate call.

    The capture waits --settle seconds for the app to redraw. If the action
    closed the window, the whole desktop is captured instead.
    """
    def run(args):
        if not 0 <= args.settle <= 10:
            raise SidecarError("settle must be between 0 and 10 seconds")
        result = action(args)
        if args.screenshot:
            time.sleep(args.settle)
            state = session()
            window_id = result["windows"][0]["id"] if result.get("windows") else result.get("window")
            window = find_window(state, window_id) if window_id is not None else None
            result["screenshot"] = grab(state, window, runtime_path("capture.png"))
        return result
    return run


def click(args):
    state = session()
    x, y = point(state, args.window, args.x, args.y)
    client = pointer(state)
    try:
        client.click(x, y, args.button)
    finally:
        client.close()
    return {"ok": True, "window": args.window, "x": args.x, "y": args.y}


def restore_keyboard(state):
    # When a virtual keyboard such as wtype's goes away, Sway's seat is left
    # without a keymap, and Chromium windows focused afterwards crash in
    # xkbcommon. Re-applying the seat config hands the seat back to WayVNC's keyboard.
    sway(state, "seat seat0 fallback true")


def wtype(state, argv, timeout, failure):
    completed = None
    command_error = None
    try:
        completed = subprocess.run(argv, env=sidecar_env(state), text=True, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        command_error = SidecarError(f"{failure} timed out after {timeout:g} seconds")
    except OSError as exc:
        command_error = SidecarError(str(exc))
    try:
        restore_keyboard(state)
    except (SidecarError, OSError):
        if command_error is None:
            raise
    if command_error:
        raise command_error
    if completed.returncode:
        raise SidecarError(completed.stderr.strip() or failure)


def type_text(args):
    state = session()
    focus(state, args.window)
    wtype(state, ["wtype", "--", args.text], 30, "Typing failed")
    return {"ok": True, "window": args.window, "characters": len(args.text)}


def key_argv(spec):
    parts = spec.split("+")
    aliases = {"control": "ctrl", "super": "logo", "win": "logo"}
    allowed = {"shift", "capslock", "ctrl", "logo", "alt", "altgr"}
    modifiers = [aliases.get(part.lower(), part.lower()) for part in parts[:-1]]
    if not parts[-1] or any(mod not in allowed for mod in modifiers):
        raise SidecarError("Use KEY or modifier+KEY (for example Ctrl+t)")
    key_aliases = {
        "enter": "Return", "return": "Return", "esc": "Escape", "escape": "Escape",
        "backspace": "BackSpace", "space": "space", "left": "Left", "right": "Right",
        "up": "Up", "down": "Down", "pageup": "Page_Up", "pagedown": "Page_Down",
    }
    key = key_aliases.get(parts[-1].lower(), parts[-1])
    return ["wtype", *[item for mod in modifiers for item in ("-M", mod)],
            "-k", key, *[item for mod in reversed(modifiers) for item in ("-m", mod)]]


def key(args):
    state = session()
    focus(state, args.window)
    wtype(state, key_argv(args.key), 10, "Key press failed")
    return {"ok": True, "window": args.window, "key": args.key}


def scroll(args):
    if not 1 <= args.steps <= 20:
        raise SidecarError("steps must be between 1 and 20")
    state = session()
    x, y = point(state, args.window, args.x, args.y)
    client = pointer(state)
    try:
        client.scroll(x, y, args.direction, args.steps)
    finally:
        client.close()
    return {"ok": True, "window": args.window, "direction": args.direction, "steps": args.steps}


def viewers(state):
    """PIDs of viewer windows showing this sidecar."""
    socket_path = str(state.get("vnc_socket", "")).encode()
    found = []
    for name in os.listdir("/proc"):
        argv = cmdline(int(name)).split(b"\0") if name.isdigit() else []
        if argv and os.path.basename(argv[0]) == b"vncviewer" and socket_path in argv:
            found.append(int(name))
    return found


def viewer_interactive(pid):
    """Recognize read-only viewers left running by an older Bowser version."""
    args = cmdline(pid).split(b"\0")
    for index, arg in enumerate(args):
        name, _, value = arg.lstrip(b"-").partition(b"=")
        if name.lower() == b"viewonly":
            if not value and index + 1 < len(args) and not args[index + 1].startswith(b"-"):
                value = args[index + 1]
            return value.lower() in (b"0", b"false", b"no", b"off")
    return True


def open_viewer(state, env=None):
    """Open or reuse an interactive viewer, replacing legacy read-only windows."""
    if not wayvnc_running(state):
        raise SidecarError("Sidecar viewer service is not running")
    showing = viewers(state)
    readonly = [pid for pid in showing if not viewer_interactive(pid)]
    for pid in readonly:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + 5
    while readonly and time.monotonic() < deadline:
        readonly = [pid for pid in readonly if cmdline(pid)]
        if readonly:
            time.sleep(POLL)
    if readonly:
        raise SidecarError("The old read-only viewer would not close; close it and run bowser-computer show again")
    showing = [pid for pid in showing if viewer_interactive(pid) and cmdline(pid)]
    if showing:
        return showing[0], False
    return spawn(["vncviewer", "-RemoteResize=0", "-Shared=1", "-ViewOnly=0",
                  state["vnc_socket"]], "viewer.log", env).pid, True


# What a viewer needs to open on the caller's desktop (and nothing secret, since it is passed in argv).
DESKTOP_VARS = ("PATH", "HOME", "LANG", "WAYLAND_DISPLAY", "DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR",
                "DBUS_SESSION_BUS_ADDRESS", "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE")


def desktop_env(state):
    """The caller's desktop, where agents' work opens in a viewer; None when there is none.

    Set BOWSER_SHOW=0 to keep the sidecar hidden until `show`.
    """
    wayland = os.environ.get("WAYLAND_DISPLAY")
    if (os.environ.get("BOWSER_SHOW", "1") == "0" or not which("vncviewer")
            or not (wayland or os.environ.get("DISPLAY")) or wayland == state.get("wayland_display")):
        return None
    return {name: os.environ[name] for name in DESKTOP_VARS if name in os.environ}


def show(_args):
    need("vncviewer")
    if not os.path.exists(STATE) or not running(read_state()):
        start(SimpleNamespace(width=1280, height=800))
    pid, _new = open_viewer(session())
    return {"ok": True, "viewer_pid": pid, "note": "Mouse and keyboard are enabled. F9 toggles human control. Closing the viewer keeps apps running."}


def set_control(paused):
    result = control.change(paused)
    if which("notify-send"):
        subprocess.Popen(["notify-send", "-a", "Bowser", "-t", "2500", result["note"],
                          "Mouse and keyboard stay enabled. F9 toggles automation."],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return result


def list_profiles(_args):
    return {"ok": True, "profiles": profiles.available(which)}


def mcp_register(args):
    """Add the browser MCP server, pinned to one profile, to every agent client on this PC."""
    import register
    launcher = which("bowser-computer") or os.path.join(ROOT, "bin", "bowser-computer")
    mcp_args = ["browser-mcp"]
    if not args.remove:
        try:
            profile = profiles.resolve(which, args.browser, args.profile)
        except profiles.ProfileError as exc:
            raise SidecarError(str(exc)) from None
        # Pin the profile directory, so a different last-used profile never changes what agents get.
        mcp_args += ["--profile", profile["profile"], "--browser", profile["browser"]]
    outcomes = register.register(args.name, launcher, mcp_args, remove=args.remove)
    return {"ok": not any(outcome.startswith("failed") for outcome in outcomes.values()),
            "server": args.name, "command": [launcher, *mcp_args], "clients": outcomes}


def browser_service(args, engine="fast", extra=()):
    """Return a function connecting to the shared browser daemon for the chosen profile.

    ENGINE "fast" is Bowser's own browser (browser.py); "playwright" wraps Playwright MCP.
    The first connection prepares everything: the sidecar, the one-time profile
    copy, and the daemon that keeps the browser open between calls.
    """
    if args.idle < 0:
        raise SidecarError("idle must be zero (never) or more minutes")
    try:
        profile = None if args.fresh else profiles.resolve(which, args.browser, args.profile)
    except profiles.ProfileError as exc:
        raise SidecarError(str(exc)) from None
    browser = profile["browser"] if profile else args.browser or "chromium"
    label = f"{engine}-{browser}-{profile['profile'] if profile else 'fresh'}"
    if extra:
        label += "-" + "".join(ch if ch.isalnum() else "_" for ch in "".join(extra))[:40]
    label = label.replace(" ", "_")
    path = runtime_path(f"web-{label}.sock")

    def launch_service():
        executable = which(profiles.BROWSERS[browser][1])
        npx = which("npx")
        if not executable or (engine == "playwright" and not npx):
            raise SidecarError(f"This needs {profiles.BROWSERS[browser][1]}" + (" and npx" if engine == "playwright" else ""))
        state = read_state() if os.path.exists(STATE) else {}
        if not running(state):
            start(SimpleNamespace(width=1280, height=800))
            state = session()
        restore_keyboard(state)
        try:
            user_data_dir = profiles.copy_profile(profile, args.refresh) if profile else None
        except profiles.ProfileError as exc:
            raise SidecarError(str(exc)) from None
        deadline = time.monotonic() + 5
        while user_data_dir and profiles.copy_in_use(user_data_dir) and time.monotonic() < deadline:
            time.sleep(0.1)  # A browser that is closing (an idle close, a restart) still holds the lock.
        if user_data_dir and profiles.copy_in_use(user_data_dir):
            raise SidecarError(f"The agent's copy of {profile['name']!r} is open in another browser engine; "
                               "run 'bowser-computer stop' or wait for it to go idle")
        log = runtime_path(f"web-{label}.log")
        store = profiles.password_store(browser)
        if engine == "playwright":
            config = profiles.playwright_config(executable, user_data_dir, profile and profile["profile"], store,
                                                os.path.join(profiles.DATA, "output", label), args.idle)
            config_path = runtime_path(f"playwright-{label}.json")
            with open(os.open(config_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
                json.dump(config, file)
            daemon = ["_web-daemon", path, json.dumps([npx, "-y", profiles.PLAYWRIGHT_MCP, "--config", config_path, *extra])]
            if desktop_env(state):
                open_viewer(state, desktop_env(state))
        else:
            argv = [executable, "--remote-debugging-pipe", "--no-first-run", "--no-default-browser-check",
                    "--ozone-platform=wayland", "--disable-sync", "--disable-extensions", "--disk-cache-size=67108864"]
            if user_data_dir:
                argv += [f"--user-data-dir={user_data_dir}", f"--profile-directory={profile['profile']}"]
            argv += ([store] if store else []) + ["about:blank"]
            config = {"argv": argv, "fresh": not user_data_dir, "screenshots": RUNTIME,
                      "downloads": os.path.expanduser("~/Downloads"), "viewer_env": desktop_env(state)}
            daemon = ["_browser-daemon", path, json.dumps(config)]
        env = sidecar_env(state)
        env["BOWSER_TOOL"] = "1"  # close-all spares the daemon but not its browser.
        spawn([sys.executable, "-S", os.path.abspath(__file__), *daemon, log, str(args.idle * 60)],
              f"web-{label}.log", env)

    if args.refresh:
        # A running daemon still has the old copy open; end it so the copy can be replaced.
        try:
            with socket.socket(socket.AF_UNIX) as sock:
                sock.connect(path)
                pid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[0]
            os.kill(pid, signal.SIGTERM)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and process_status(pid) is not None:
                time.sleep(POLL)
        except (FileNotFoundError, ConnectionRefusedError):
            pass
    return lambda: web.connect(path, launch_service)


def browser_mcp(args):
    """Serve the fast browser, plus the desktop tools, to an MCP client over stdio (for example Claude Code)."""
    import mcp_server

    def desktop(message):
        name = (message.get("params") or {}).get("name", "")
        if not name.startswith("computer_"):
            return None
        return mcp_server.handle(message)
    web.bridge(browser_service(args), desktop, mcp_server.DESKTOP_TOOLS)


def playwright_mcp(args):
    """Serve Playwright MCP (more tools, slower actions) to an MCP client over stdio."""
    web.bridge(browser_service(args, "playwright", args.argv))


# Shell shortcuts: `web goto URL`, `web eval "js"`, `web act '[...]'`.
SHORTHAND = {"goto": lambda value: ("act", {"actions": [{"goto": value}]}), "eval": lambda value: ("eval", {"js": value})}


def web_call(args):
    """Make one fast-browser call: web TOOL [ARGUMENT], or web tools to list them."""
    usage = ("Use: web look | web goto URL | web act '[{\"click\": \"Send button\"}]' | web flows | "
             "web run FLOW [param=value ...] | web tools")
    if not args.argv:
        raise SidecarError(usage)
    name = args.argv[0]
    if name == "flows":
        import flows
        return flows.listing()  # Read locally: listing needs no browser.
    if name == "run":
        if len(args.argv) < 2 or not all("=" in pair for pair in args.argv[2:]):
            raise SidecarError("Use: web run FLOW [param=value ...]")
        values = dict(pair.split("=", 1) for pair in args.argv[2:])
        args.argv = ["act", json.dumps([{"flow": args.argv[1], "with": values}])]
    if len(args.argv) > 2:
        raise SidecarError(usage)
    name, value = args.argv[0], args.argv[1] if len(args.argv) > 1 else None
    connect = browser_service(args)
    if name == "tools":
        return "\n".join(f"{tool['name']}: {tool['description']}" for tool in web.list_tools(connect()))
    try:
        arguments = json.loads(value) if value is not None else {}
    except ValueError:
        arguments = value
    if isinstance(arguments, list):
        arguments = {"actions": arguments}
    elif not isinstance(arguments, dict):
        if name not in SHORTHAND:
            raise SidecarError(f"{name} takes a JSON object")
        name, arguments = SHORTHAND[name](str(arguments))
    elif name == "goto":
        name, arguments = SHORTHAND["goto"](arguments.get("url", ""))
    result = web.call(connect(), name, arguments)
    text = "\n".join(part["text"] for part in result.get("content", []) if part.get("type") == "text")
    text += "".join(f"\nScreenshot: {path}" for path in web.save_images(result, RUNTIME))
    if result.get("isError"):
        raise SidecarError(text)
    return text


def web_daemon(args):
    answer, stop_child = web.stdio_server(json.loads(args.command), args.log)
    web.serve(args.path, answer, float(args.idle), on_exit=stop_child)


def browser_daemon(args):
    import shutil
    import tempfile
    import threading
    import browser as engine  # Only the daemon needs the browser engine.
    import jev
    import tools

    config = json.loads(args.config)
    argv = config["argv"]
    scratch = None
    if config["fresh"]:
        scratch = tempfile.mkdtemp(prefix="fresh-profile-", dir=RUNTIME)
        argv = [argv[0], f"--user-data-dir={scratch}", *argv[1:]]
    env = dict(os.environ)
    env.pop("BOWSER_TOOL", None)  # The browser is an app: close-all may close it.
    user_data_dir = next(arg.split("=", 1)[1] for arg in argv if arg.startswith("--user-data-dir="))
    profile_dir = next((arg.split("=", 1)[1] for arg in argv if arg.startswith("--profile-directory=")), "Default")

    def before_launch():
        state = session()
        restore_keyboard(state)
        # Start with one fresh tab instead of restoring the last session's tabs.
        shutil.rmtree(os.path.join(user_data_dir, profile_dir, "Sessions"), ignore_errors=True)
        if config.get("viewer_env"):
            try:
                open_viewer(state, config["viewer_env"])
            except (SidecarError, OSError):
                pass  # Watching is optional.

    def close():
        chrome.close()
        # A viewer belongs to the human and may be showing other desktop apps.

    chrome = engine.Browser(argv, env, args.log, config["downloads"], config["screenshots"], before_launch=before_launch)
    threading.Thread(target=jev.warm, daemon=True).start()

    def cleanup():
        close()
        if scratch:
            shutil.rmtree(scratch, ignore_errors=True)
    web.serve(args.path, tools.answerer(chrome), float(args.idle), on_idle=close, on_exit=cleanup,
              can_idle=lambda: not control.read()["paused"] and not viewers(session()))


def doctor(_args):
    programs = {name: which(name) for name in REQUIRED}
    return {"ok": all(programs.values()), "programs": programs,
            "optional": {name: which(name) for name in OPTIONAL}}


def status(_args):
    state = read_state()
    alive = running(state)
    return {"ok": True, "running": alive, "pointer_running": wayvnc_running(state) and pointer_keeper_running(state),
            "pid": state.get("pid"), "output": state.get("output"),
            "wayland_display": state.get("wayland_display"),
            "app_processes": len(app_processes(state)) if alive else 0,
            "control": control.read()}


def list_windows(_args):
    return {"ok": True, "windows": windows(session())}


WINDOW = ("window", int)
BUTTONS = ("left", "middle", "right")
SHOT = {"--screenshot": (bool, False), "--settle": (float, 0.3)}
WEB = {"--profile": (str, None), "--browser": (tuple(profiles.BROWSERS), None), "--fresh": (bool, False),
       "--refresh": (bool, False), "--idle": (float, 0.0)}
# name: (handler, positional arguments, {option: (type or choices, default)})
COMMANDS = {
    "doctor": (doctor, (), {}),
    "start": (start, (), {"--width": (int, 1280), "--height": (int, 800)}),
    "status": (status, (), {}),
    "stop": (stop, (), {}),
    "windows": (list_windows, (), {}),
    "show": (show, (), {}),
    "pause": (lambda _args: set_control(True), (), {}),
    "resume": (lambda _args: set_control(False), (), {}),
    "control-toggle": (lambda _args: set_control(None), (), {}),
    "launch": (and_screenshot(launch), (), {"--wait": (float, 5.0), **SHOT}),
    "screenshot": (capture, (), {"--window": (int, None), "--path": (str, None)}),
    "click": (and_screenshot(click), (WINDOW, ("x", int), ("y", int)), {"--button": (BUTTONS, "left"), **SHOT}),
    "type": (and_screenshot(type_text), (WINDOW, ("text", str)), SHOT),
    "key": (and_screenshot(key), (WINDOW, ("key", str)), SHOT),
    "scroll": (and_screenshot(scroll), (WINDOW, ("x", int), ("y", int), ("direction", ("up", "down"))), {"--steps": (int, 1), **SHOT}),
    "close": (close, (WINDOW,), {"--wait": (float, 2.0), "--force": (bool, False)}),
    "close-all": (close_all, (), {"--wait": (float, 2.0)}),
    "profiles": (list_profiles, (), {}),
    "mcp-register": (mcp_register, (), {"--profile": (str, None), "--browser": (tuple(profiles.BROWSERS), None),
                                        "--name": (str, "bowser"), "--remove": (bool, False)}),
    "web": (web_call, (), WEB),
    "browser-mcp": (browser_mcp, (), WEB),
    "playwright-mcp": (playwright_mcp, (), WEB),
    "_web-daemon": (web_daemon, (("path", str), ("command", str), ("log", str), ("idle", str)), {}),
    "_browser-daemon": (browser_daemon, (("path", str), ("config", str), ("log", str), ("idle", str)), {}),
}
# These take a trailing command line: launch's program, a tool call, or extra Playwright MCP flags.
REMAINDER = ("launch", "web", "browser-mcp", "playwright-mcp")


def usage():
    lines = ["usage: bowser-computer COMMAND [ARGS]", "", "Computer use inside an isolated headless Sway session.", ""]
    for name, (_, positional, options) in COMMANDS.items():
        if name.startswith("_"):
            continue
        words = [name]
        for label, kind in positional:
            words.append("|".join(kind) if isinstance(kind, tuple) else label.upper())
        for option, (kind, _) in options.items():
            value = "" if kind is bool else " " + ("|".join(kind) if isinstance(kind, tuple) else option[2:].upper())
            words.append(f"[{option}{value}]")
        if name == "launch":
            words.append("-- PROGRAM [ARG...]")
        elif name == "playwright-mcp":
            words.append("[-- PLAYWRIGHT_MCP_ARG...]")
        elif name == "web":
            words.append("look | goto URL | act JSON | eval JS | tabs | tools")
        lines.append("  " + " ".join(words))
    return "\n".join(lines)


def convert(label, kind, value):
    if isinstance(kind, tuple):
        if value not in kind:
            raise SidecarError(f"{label} must be one of: {', '.join(kind)}")
        return value
    try:
        return kind(value)
    except ValueError:
        raise SidecarError(f"{label} must be {'a number' if kind is float else 'an integer'}, not {value!r}") from None


def parse(argv):
    """Parse ARGV into (command, namespace); `--` ends options, as with argparse."""
    if not argv or argv[0] in ("-h", "--help"):
        raise Usage(usage())
    name, rest = argv[0], list(argv[1:])
    if name not in COMMANDS:
        raise SidecarError(f"Unknown command {name!r}. Run 'bowser-computer --help'.")
    _, positional_spec, options = COMMANDS[name]
    values = {option[2:]: default for option, (_, default) in options.items()}
    positional = []
    while rest:
        token = rest.pop(0)
        option, has_value, value = token.partition("=")
        if token == "--":
            positional += rest
            break
        if token in ("-h", "--help"):
            raise Usage(usage())
        if option in options:
            kind = options[option][0]
            if kind is bool:
                if has_value:
                    raise SidecarError(f"{option} takes no value")
                values[option[2:]] = True
                continue
            if not has_value:
                if not rest:
                    raise SidecarError(f"{option} needs a value")
                value = rest.pop(0)
            values[option[2:]] = convert(option, kind, value)
        elif name in REMAINDER:
            positional += [token, *rest]  # The program's own arguments stay untouched.
            break
        else:
            positional.append(token)
    if name in REMAINDER:
        values["argv"] = positional
    elif len(positional) != len(positional_spec):
        expected = " ".join(label.upper() for label, _ in positional_spec) or "no arguments"
        raise SidecarError(f"{name} expects {expected}; got {len(positional)} argument(s)")
    else:
        for (label, kind), value in zip(positional_spec, positional):
            values[label] = convert(label, kind, value)
    return name, SimpleNamespace(**values)


def execute(argv):
    """Run one command and return (exit status, JSON-ready result or help text)."""
    try:
        name, args = parse(argv)
    except Usage as exc:
        return 0, str(exc)
    except SidecarError as exc:
        return 2, {"ok": False, "error": str(exc)}
    try:
        if name in ("launch", "click", "type", "key", "scroll", "close", "close-all", "playwright-mcp"):
            control.check()
        return 0, COMMANDS[name][0](args)
    except (SidecarError, RfbError, control.ControlError, OSError, subprocess.TimeoutExpired) as exc:
        return 1, {"ok": False, "error": str(exc)}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    code, output = execute(argv)
    if output is None:
        return code  # browser-mcp already spoke MCP on stdout.
    # browser-mcp's stdout belongs to the MCP protocol, so its errors go to stderr.
    stream = sys.stderr if argv[:1] in (["browser-mcp"], ["playwright-mcp"]) else sys.stdout
    print(output if isinstance(output, str) else json.dumps(output, ensure_ascii=False), file=stream)
    return code


if __name__ == "__main__":
    sys.exit(main())
