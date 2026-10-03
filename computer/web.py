"""Share one long-lived Playwright MCP, and so one open browser, per profile.

A daemon owns the Playwright MCP process and serves it on a private Unix
socket. `browser-mcp` bridges an MCP client's stdio to that socket and `web`
makes single tool calls, so every agent, subagent, and script reuses the same
open browser instead of starting one per call. Requests are handled one at a
time. The daemon exits once nothing is connected for its idle timeout.
"""

import base64
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import control


def serve(path, answer, idle_seconds, on_idle=None, on_exit=None, can_idle=None):
    """Serve JSON-RPC requests on the Unix socket PATH, one at a time, through ANSWER(message) -> reply.

    After IDLE_SECONDS without a request, ON_IDLE runs (to close the browser); once nothing is
    connected either, the daemon exits. ON_EXIT runs on the way out.
    """
    # Turn SIGTERM (from stop or --refresh) into a normal exit so the cleanup below runs.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    server = socket.socket(socket.AF_UNIX)
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    server.bind(path)
    os.chmod(path, 0o600)
    server.listen(8)
    lock = threading.Lock()
    activity = {"connections": 0, "last": time.monotonic(), "idle": False}

    def handle(connection):
        activity["connections"] += 1
        try:
            with connection, connection.makefile("rw", encoding="utf-8") as stream:
                for line in stream:
                    message = json.loads(line)
                    if "id" not in message:
                        continue  # Notifications need no answer.
                    params = message.get("params") or {}
                    mutating = message.get("method") == "tools/call" and params.get("name") not in (
                        "look", "tabs", "screenshot", "flows")
                    try:
                        generation = control.check() if mutating else None
                    except control.ControlError as exc:
                        stream.write(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": {
                            "isError": True, "content": [{"type": "text", "text": str(exc)}]}}) + "\n")
                        stream.flush()
                        continue
                    with lock:
                        activity["last"], activity["idle"] = time.monotonic(), False
                        try:
                            if mutating:
                                control.check(generation)
                            reply = answer(message)
                        except control.ControlError as exc:
                            reply = {"jsonrpc": "2.0", "id": message["id"], "result": {
                                "isError": True, "content": [{"type": "text", "text": str(exc)}]}}
                        activity["last"] = time.monotonic()
                    stream.write(json.dumps(reply) + "\n")
                    stream.flush()
        except (OSError, ValueError, EOFError):
            pass
        finally:
            activity["connections"] -= 1

    server.settimeout(5)
    try:
        while True:
            try:
                connection, _ = server.accept()
            except socket.timeout:
                # Never close a browser in the middle of a long action. Recheck
                # the deadline under the same lock as requests to avoid a race.
                if idle_seconds and lock.acquire(blocking=False):
                    try:
                        idle = time.monotonic() - activity["last"]
                        if idle <= idle_seconds or (can_idle and not can_idle()):
                            continue
                        if not activity["connections"]:
                            break
                        if on_idle and not activity["idle"]:
                            on_idle()
                            activity["idle"] = True
                    finally:
                        lock.release()
                continue
            threading.Thread(target=handle, args=(connection,), daemon=True).start()
    finally:
        server.close()
        os.unlink(path)
        if on_exit:
            on_exit()


def stdio_server(command, log):
    """Start a stdio MCP server and return (answer, stop) for serve()."""
    with open(log, "a", encoding="utf-8") as errors:
        child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, text=True)
    counter = [0]

    def forward(message):
        counter[0] += 1
        child.stdin.write(json.dumps(dict(message, id=counter[0])) + "\n")
        child.stdin.flush()
        while True:
            line = child.stdout.readline()
            if not line:
                return {"jsonrpc": "2.0", "id": message.get("id"), "error": {"code": -32000, "message": "The MCP server exited"}}
            reply = json.loads(line)
            if reply.get("id") == counter[0]:
                return dict(reply, id=message.get("id"))

    initialized = forward({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "bowser", "version": "1"}}})
    child.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
    child.stdin.flush()

    def answer(message):
        if message.get("method") == "initialize":
            return dict(initialized, id=message["id"])  # Every client shares the one session.
        return forward(message)

    def stop():
        child.terminate()
        try:
            child.wait(10)
        except subprocess.TimeoutExpired:
            child.kill()
    return answer, stop


def connect(path, start, timeout=90):
    """Connect to the daemon at PATH, calling START() first if none is running."""
    started = False
    deadline = time.monotonic() + timeout
    while True:
        sock = socket.socket(socket.AF_UNIX)
        try:
            sock.connect(path)
            return sock
        except (FileNotFoundError, ConnectionRefusedError):
            sock.close()
            if not started:
                start()
                started = True
            if time.monotonic() > deadline:
                raise TimeoutError("The browser service did not start; see its web-*.log in the runtime directory")
            time.sleep(0.05)


def call(sock, name, arguments):
    """Make one tool call and return the MCP result."""
    with sock, sock.makefile("rw", encoding="utf-8") as stream:
        stream.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                 "params": {"name": name, "arguments": arguments}}) + "\n")
        stream.flush()
        line = stream.readline()
    if not line:
        raise EOFError("The browser service closed the connection")
    reply = json.loads(line)
    if "error" in reply:
        return {"isError": True, "content": [{"type": "text", "text": reply["error"].get("message", str(reply["error"]))}]}
    return reply["result"]


def save_images(result, directory):
    """Write image parts of a tool result to files and return their paths."""
    paths = []
    for part in result.get("content", []):
        if part.get("type") == "image":
            path = os.path.join(directory, f"web-{time.time_ns()}.png")
            with open(path, "wb") as file:
                file.write(base64.b64decode(part["data"]))
            paths.append(path)
    return paths


def list_tools(sock):
    with sock, sock.makefile("rw", encoding="utf-8") as stream:
        stream.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n")
        stream.flush()
        return json.loads(stream.readline())["result"]["tools"]


def bridge(reconnect, local=None, extra_tools=()):
    """Relay stdio JSON-RPC to the daemon, reconnecting if it restarted.

    LOCAL(message) answers a tool call here instead (or returns None to relay it), and
    EXTRA_TOOLS are added to the daemon's tool list.
    """
    sock = reconnect()
    stream = sock.makefile("rw", encoding="utf-8")
    for line in sys.stdin:
        try:
            message = json.loads(line)
            wants_reply = "id" in message
        except (ValueError, TypeError):
            continue
        answer = local(message) if local and message.get("method") == "tools/call" else None
        if answer is not None:
            sys.stdout.write(json.dumps(answer, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue
        for attempt in range(2):
            try:
                stream.write(line)
                stream.flush()
                if wants_reply:
                    reply = stream.readline()
                    if not reply:
                        raise ConnectionError
                    if extra_tools and message.get("method") == "tools/list":
                        listed = json.loads(reply)
                        listed.get("result", {}).setdefault("tools", []).extend(extra_tools)
                        reply = json.dumps(listed, ensure_ascii=False) + "\n"
                    sys.stdout.write(reply)
                    sys.stdout.flush()
                break
            except (OSError, ConnectionError):
                # A lost reply does not mean the action failed. Retrying could
                # send a message or submit a form twice.
                mutating = message.get("method") == "tools/call" and (message.get("params") or {}).get("name") not in (
                    "look", "tabs", "screenshot", "flows")
                if mutating:
                    if wants_reply:
                        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": message["id"], "error": {
                            "code": -32000, "message": "Connection lost; the action outcome is unknown. Inspect the page before retrying."}}) + "\n")
                        sys.stdout.flush()
                    break
                if attempt:
                    raise
                stream.close()
                sock.close()
                sock = reconnect()
                stream = sock.makefile("rw", encoding="utf-8")
    stream.close()
    sock.close()
