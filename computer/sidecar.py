#!/usr/bin/env python3
"""Control a separate headless Sway session without touching the host seat."""

import argparse
import json
import os
from pathlib import Path
import signal
import shlex
import shutil
import subprocess
import sys
import time

from rfb import Pointer, RfbError


ROOT = Path(__file__).resolve().parent.parent
RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "bowser-computer"
STATE = RUNTIME / "session.json"


class SidecarError(Exception):
    pass


def result(value):
    print(json.dumps(value, ensure_ascii=False))


def fail(message):
    result({"ok": False, "error": message})
    return 1


def need(*programs):
    missing = [name for name in programs if not shutil.which(name)]
    if missing:
        raise SidecarError("Missing programs: " + ", ".join(missing))


def read_state():
    try:
        return json.loads(STATE.read_text())
    except FileNotFoundError:
        raise SidecarError("No sidecar is running. Run 'bowser-computer start'.") from None


def write_state(state):
    RUNTIME.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(RUNTIME, 0o700)
    temporary = STATE.with_suffix(".tmp")
    temporary.write_text(json.dumps(state))
    os.chmod(temporary, 0o600)
    temporary.replace(STATE)


def running(state):
    pid = state.get("pid")
    if not isinstance(pid, int):
        return False
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ")
    except FileNotFoundError:
        return False
    return b"sway" in cmdline.lower() and Path(state.get("socket", "")).is_socket()


def wayvnc_running(state):
    pid = state.get("wayvnc_pid")
    if not isinstance(pid, int):
        return False
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
    except FileNotFoundError:
        return False
    return b"wayvnc\0" in cmdline or cmdline.startswith(b"wayvnc\0")


def pointer_keeper_running(state):
    pid = state.get("pointer_pid")
    if not isinstance(pid, int):
        return False
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
    except FileNotFoundError:
        return False
    return b"rfb.py\0hold\0" in cmdline


def session():
    state = read_state()
    if not running(state):
        raise SidecarError("The recorded Sway session is no longer running. Run 'stop', then 'start'.")
    return state


def sway(state, command=None, message_type=None):
    args = ["swaymsg", "-s", state["socket"], "-r"]
    if message_type:
        args += ["-t", message_type]
    if command:
        args.append(command)
    completed = subprocess.run(args, text=True, capture_output=True, timeout=10)
    if completed.returncode:
        raise SidecarError((completed.stderr or completed.stdout).strip() or "swaymsg failed")
    try:
        value = json.loads(completed.stdout)
    except json.JSONDecodeError:
        raise SidecarError("Invalid response from Sway IPC") from None
    if isinstance(value, list) and any(item.get("success") is False for item in value):
        raise SidecarError(str(value))
    return value


def sidecar_env(state):
    env = os.environ.copy()
    env.update({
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


def selected_window(state, window_id):
    match = next((item for item in windows(state) if item["id"] == window_id), None)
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
    focus(state, window_id)
    return rect["x"] + x, rect["y"] + y


def pointer(state):
    if not wayvnc_running(state) or not pointer_keeper_running(state) or not Path(state["vnc_socket"]).is_socket():
        raise SidecarError("Sidecar pointer service is not running; stop and restart the sidecar")
    return Pointer(state["vnc_socket"])


def emit_env(destination):
    target = Path(destination)
    target.write_text(json.dumps({"wayland_display": os.environ["WAYLAND_DISPLAY"]}))
    os.chmod(target, 0o600)


def start(args):
    need("sway", "swaymsg", "grim", "wtype", "wayvnc")
    if STATE.exists():
        old = read_state()
        if running(old):
            raise SidecarError("The sidecar is already running")
        STATE.unlink()
    RUNTIME.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(RUNTIME, 0o700)
    env = os.environ.copy()
    env.update({"WLR_BACKENDS": "headless", "WLR_LIBINPUT_NO_DEVICES": "1", "XDG_CURRENT_DESKTOP": "sway"})
    env.pop("SWAYSOCK", None)
    env.pop("NIRI_SOCKET", None)
    env.pop("WAYLAND_DISPLAY", None)
    env.pop("DISPLAY", None)
    log = open(RUNTIME / "sway.log", "a", encoding="utf-8")
    process = subprocess.Popen(
        ["sway", "-c", str(ROOT / "computer" / "sway.conf")],
        env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    log.close()
    state = {"pid": process.pid, "socket": str(Path(os.environ["XDG_RUNTIME_DIR"]) / f"sway-ipc.{os.getuid()}.{process.pid}.sock")}
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and not Path(state["socket"]).is_socket():
        if process.poll() is not None:
            raise SidecarError(f"Sway exited during startup. See {RUNTIME / 'sway.log'}")
        time.sleep(0.1)
    if not Path(state["socket"]).is_socket():
        raise SidecarError(f"Sway IPC did not appear. See {RUNTIME / 'sway.log'}")
    outputs = sway(state, message_type="get_outputs")
    headless = next((output for output in outputs if output["name"].startswith("HEADLESS-") and output["active"]), None)
    if headless is None:
        sway(state, "create_output")
        outputs = sway(state, message_type="get_outputs")
        headless = next((output for output in outputs if output["name"].startswith("HEADLESS-") and output["active"]), None)
    if headless is None:
        raise SidecarError("Sway did not create a headless output")
    state["output"] = headless["name"]
    sway(state, f"output {state['output']} mode {args.width}x{args.height} position 0 0")
    env_file = RUNTIME / "sway-env.json"
    env_file.unlink(missing_ok=True)
    helper = shlex.join([sys.executable, str(Path(__file__).resolve()), "_emit-env", str(env_file)])
    sway(state, "exec " + helper)
    while time.monotonic() < deadline and not env_file.exists():
        time.sleep(0.1)
    if not env_file.exists():
        raise SidecarError("Could not read Sway's Wayland socket")
    state.update(json.loads(env_file.read_text()))
    state["vnc_socket"] = str(RUNTIME / "vnc.sock")
    Path(state["vnc_socket"]).unlink(missing_ok=True)
    vnc_log = open(RUNTIME / "wayvnc.log", "a", encoding="utf-8")
    vnc = subprocess.Popen(
        ["wayvnc", "-o", state["output"], "-u", state["vnc_socket"]],
        env=sidecar_env(state), stdin=subprocess.DEVNULL,
        stdout=vnc_log, stderr=subprocess.STDOUT, start_new_session=True,
    )
    vnc_log.close()
    state["wayvnc_pid"] = vnc.pid
    while time.monotonic() < deadline and not Path(state["vnc_socket"]).is_socket():
        if vnc.poll() is not None:
            raise SidecarError(f"WayVNC exited during startup. See {RUNTIME / 'wayvnc.log'}")
        time.sleep(0.1)
    if not Path(state["vnc_socket"]).is_socket():
        raise SidecarError(f"WayVNC socket did not appear. See {RUNTIME / 'wayvnc.log'}")
    ready = RUNTIME / "pointer-ready"
    ready.unlink(missing_ok=True)
    pointer_log = open(RUNTIME / "pointer.log", "a", encoding="utf-8")
    keeper = subprocess.Popen(
        [sys.executable, str(ROOT / "computer" / "rfb.py"), "hold", state["vnc_socket"], str(ready)],
        stdin=subprocess.DEVNULL, stdout=pointer_log, stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    pointer_log.close()
    state["pointer_pid"] = keeper.pid
    while time.monotonic() < deadline and not ready.exists():
        if keeper.poll() is not None:
            raise SidecarError(f"Pointer keeper exited during startup. See {RUNTIME / 'pointer.log'}")
        time.sleep(0.1)
    if not ready.exists():
        raise SidecarError(f"Pointer keeper did not become ready. See {RUNTIME / 'pointer.log'}")
    time.sleep(0.25)  # Give clients time to bind the newly advertised wl_pointer.
    write_state(state)
    result({"ok": True, "pid": process.pid, "output": state["output"], "wayland_display": state["wayland_display"], "vnc_socket": state["vnc_socket"]})


def stop(_args):
    state = read_state()
    if pointer_keeper_running(state):
        os.kill(state["pointer_pid"], signal.SIGTERM)
    if wayvnc_running(state):
        os.kill(state["wayvnc_pid"], signal.SIGTERM)
    if running(state):
        try:
            sway(state, "exit")
        except SidecarError:
            # Sway can close its IPC socket before replying to an exit request.
            time.sleep(0.2)
            if running(state):
                raise
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and running(state):
            time.sleep(0.1)
        if running(state):
            raise SidecarError("Sway did not stop cleanly; session state was retained")
    STATE.unlink(missing_ok=True)
    result({"ok": True, "stopped": True})


def launch(args):
    state = session()
    command = args.argv
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        raise SidecarError("Provide a command after --")
    before = {item["id"] for item in windows(state)}
    log = open(RUNTIME / "apps.log", "a", encoding="utf-8")
    process = subprocess.Popen(command, env=sidecar_env(state), stdin=subprocess.DEVNULL,
                               stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    log.close()
    deadline = time.monotonic() + args.wait
    added = []
    while time.monotonic() < deadline:
        added = [item for item in windows(state) if item["id"] not in before]
        if added:
            break
        time.sleep(0.1)
    result({"ok": True, "pid": process.pid, "windows": added, "note": None if added else "No new Sway window appeared; the app may have reused another session"})


def capture(args):
    state = session()
    if args.window is not None:
        window = selected_window(state, args.window)
        rect = window["rect"]
        geometry = f"{rect['x']},{rect['y']} {rect['width']}x{rect['height']}"
    else:
        geometry = None
    path = Path(args.path) if args.path else RUNTIME / "capture.png"
    if not path.is_absolute():
        raise SidecarError("Screenshot path must be absolute")
    command = ["grim"]
    if geometry:
        command += ["-g", geometry]
    else:
        command += ["-o", state["output"]]
    command.append(str(path))
    completed = subprocess.run(command, env=sidecar_env(state), text=True, capture_output=True, timeout=15)
    if completed.returncode:
        raise SidecarError(completed.stderr.strip() or "Screenshot failed")
    result({"ok": True, "path": str(path), "bytes": path.stat().st_size})


def click(args):
    state = session()
    x, y = point(state, args.window, args.x, args.y)
    client = pointer(state)
    try:
        client.click(x, y, args.button)
    finally:
        client.close()
    result({"ok": True, "window": args.window, "x": args.x, "y": args.y})


def type_text(args):
    state = session()
    focus(state, args.window)
    completed = subprocess.run(["wtype", "--", args.text], env=sidecar_env(state),
                               text=True, capture_output=True, timeout=30)
    if completed.returncode:
        raise SidecarError(completed.stderr.strip() or "Typing failed")
    result({"ok": True, "window": args.window, "characters": len(args.text)})


def key_argv(spec):
    parts = spec.split("+")
    aliases = {"control": "ctrl", "super": "logo", "win": "logo"}
    allowed = {"shift", "capslock", "ctrl", "logo", "alt", "altgr"}
    modifiers = [aliases.get(part.lower(), part.lower()) for part in parts[:-1]]
    if not parts[-1] or any(mod not in allowed for mod in modifiers):
        raise SidecarError("Use KEY or modifier+KEY (for example Ctrl+t)")
    return ["wtype", *[item for mod in modifiers for item in ("-M", mod)],
            "-k", parts[-1], *[item for mod in reversed(modifiers) for item in ("-m", mod)]]


def key(args):
    state = session()
    focus(state, args.window)
    completed = subprocess.run(key_argv(args.key), env=sidecar_env(state),
                               text=True, capture_output=True, timeout=10)
    if completed.returncode:
        raise SidecarError(completed.stderr.strip() or "Key press failed")
    result({"ok": True, "window": args.window, "key": args.key})


def scroll(args):
    state = session()
    x, y = point(state, args.window, args.x, args.y)
    client = pointer(state)
    try:
        client.scroll(x, y, args.direction, args.steps)
    finally:
        client.close()
    result({"ok": True, "window": args.window, "direction": args.direction, "steps": args.steps})


def show(_args):
    need("vncviewer")
    state = session()
    if not wayvnc_running(state):
        raise SidecarError("Sidecar viewer service is not running")
    viewer_log = open(RUNTIME / "viewer.log", "a", encoding="utf-8")
    process = subprocess.Popen(
        ["vncviewer", "-RemoteResize=0", "-Shared", state["vnc_socket"]],
        stdin=subprocess.DEVNULL, stdout=viewer_log, stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    viewer_log.close()
    result({"ok": True, "viewer_pid": process.pid, "note": "Close the viewer window to hide the sidecar again"})


def main():
    parser = argparse.ArgumentParser(description="Computer use inside an isolated headless Sway session")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor")
    starter = sub.add_parser("start")
    starter.add_argument("--width", type=int, default=1280)
    starter.add_argument("--height", type=int, default=800)
    sub.add_parser("status")
    sub.add_parser("stop")
    sub.add_parser("windows")
    sub.add_parser("show")
    launcher = sub.add_parser("launch")
    launcher.add_argument("--wait", type=float, default=5)
    launcher.add_argument("argv", nargs=argparse.REMAINDER)
    screenshot = sub.add_parser("screenshot")
    screenshot.add_argument("--window", type=int)
    screenshot.add_argument("--path")
    mouse = sub.add_parser("click")
    mouse.add_argument("window", type=int)
    mouse.add_argument("x", type=int)
    mouse.add_argument("y", type=int)
    mouse.add_argument("--button", choices=("left", "middle", "right"), default="left")
    typer = sub.add_parser("type")
    typer.add_argument("window", type=int)
    typer.add_argument("text")
    presser = sub.add_parser("key")
    presser.add_argument("window", type=int)
    presser.add_argument("key")
    wheel = sub.add_parser("scroll")
    wheel.add_argument("window", type=int)
    wheel.add_argument("x", type=int)
    wheel.add_argument("y", type=int)
    wheel.add_argument("direction", choices=("up", "down"))
    wheel.add_argument("--steps", type=int, default=1)
    internal = sub.add_parser("_emit-env", help=argparse.SUPPRESS)
    internal.add_argument("path")
    args = parser.parse_args()
    if args.command == "_emit-env":
        emit_env(args.path)
        return 0
    try:
        if args.command == "doctor":
            required = ("sway", "swaymsg", "grim", "wtype", "wayvnc")
            result({"ok": all(shutil.which(name) for name in required),
                    "programs": {name: shutil.which(name) for name in required}})
        elif args.command == "start":
            if not 320 <= args.width <= 3840 or not 240 <= args.height <= 2160:
                raise SidecarError("Output size must be between 320x240 and 3840x2160")
            start(args)
        elif args.command == "stop":
            stop(args)
        elif args.command == "status":
            state = read_state()
            result({"ok": True, "running": running(state), "pointer_running": wayvnc_running(state) and pointer_keeper_running(state),
                    "pid": state.get("pid"), "output": state.get("output"),
                    "wayland_display": state.get("wayland_display")})
        elif args.command == "windows":
            result({"ok": True, "windows": windows(session())})
        elif args.command == "show":
            show(args)
        elif args.command == "launch":
            launch(args)
        elif args.command == "screenshot":
            capture(args)
        elif args.command == "click":
            click(args)
        elif args.command == "type":
            type_text(args)
        elif args.command == "key":
            key(args)
        elif args.command == "scroll":
            if not 1 <= args.steps <= 20:
                raise SidecarError("steps must be between 1 and 20")
            scroll(args)
    except (SidecarError, RfbError, OSError, subprocess.TimeoutExpired) as exc:
        return fail(str(exc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
