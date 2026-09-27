#!/usr/bin/env python3
"""Expose Bowser's isolated computer sidecar as MCP tools over stdio."""

import base64
import json
import sys

import sidecar


PROTOCOL_VERSION = "2025-03-26"


def schema(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


# Actions can return a screenshot of their window, so an agent needs one call per step instead of two.
SHOT = {
    "screenshot": {"type": "boolean", "description": "Also return a screenshot of the window after the action settles."},
    "settle": {"type": "number", "minimum": 0, "maximum": 10, "description": "Seconds to wait before that screenshot (default 0.3)."},
}


TOOLS = [
    {"name": "computer_doctor", "description": "Check whether the isolated computer-use dependencies are installed.", "inputSchema": schema({})},
    {"name": "computer_start", "description": "Start an isolated headless Sway desktop for agent-launched applications.", "inputSchema": schema({"width": {"type": "integer", "minimum": 320, "maximum": 3840}, "height": {"type": "integer", "minimum": 240, "maximum": 2160}})},
    {"name": "computer_status", "description": "Read the isolated desktop session status.", "inputSchema": schema({})},
    {"name": "computer_stop", "description": "Stop the isolated headless desktop session.", "inputSchema": schema({})},
    {"name": "computer_windows", "description": "List windows in the isolated desktop session.", "inputSchema": schema({})},
    {"name": "computer_launch", "description": "Launch an application command inside the isolated desktop session.", "inputSchema": schema({"command": {"type": "array", "items": {"type": "string"}, "minItems": 1}, "wait": {"type": "number", "minimum": 0, "maximum": 30}, **SHOT}, ("command",))},
    {"name": "computer_screenshot", "description": "Capture the isolated desktop or one selected window; returns image content and metadata.", "inputSchema": schema({"window": {"type": "integer"}, "path": {"type": "string"}})},
    {"name": "computer_click", "description": "Click a point relative to a window in the isolated desktop.", "inputSchema": schema({"window": {"type": "integer"}, "x": {"type": "integer", "minimum": 0}, "y": {"type": "integer", "minimum": 0}, "button": {"type": "string", "enum": ["left", "middle", "right"]}, **SHOT}, ("window", "x", "y"))},
    {"name": "computer_type", "description": "Type literal text into a window in the isolated desktop.", "inputSchema": schema({"window": {"type": "integer"}, "text": {"type": "string"}, **SHOT}, ("window", "text"))},
    {"name": "computer_key", "description": "Press a key or modifier combination (for example Ctrl+t) in an isolated window.", "inputSchema": schema({"window": {"type": "integer"}, "key": {"type": "string"}, **SHOT}, ("window", "key"))},
    {"name": "computer_scroll", "description": "Scroll at a point relative to a window in the isolated desktop.", "inputSchema": schema({"window": {"type": "integer"}, "x": {"type": "integer", "minimum": 0}, "y": {"type": "integer", "minimum": 0}, "direction": {"type": "string", "enum": ["up", "down"]}, "steps": {"type": "integer", "minimum": 1, "maximum": 20}, **SHOT}, ("window", "x", "y", "direction"))},
    {"name": "computer_close", "description": "Close one window in the isolated desktop when you are done with it; force also terminates its app if it refuses.", "inputSchema": schema({"window": {"type": "integer"}, "wait": {"type": "number", "minimum": 0, "maximum": 30}, "force": {"type": "boolean"}}, ("window",))},
    {"name": "computer_close_all", "description": "Close every window and terminate every app launched in the isolated desktop, freeing their memory. The desktop stays running.", "inputSchema": schema({"wait": {"type": "number", "minimum": 0, "maximum": 30}})},
]
TOOLS_BY_NAME = {tool["name"]: tool for tool in TOOLS}

# The desktop tools served next to the browser tools by `bowser-computer browser-mcp`: the ones an
# agent acts with (the session starts itself), in fewer words, to keep the combined list small.
SHORT = {
    "computer_windows": "List windows in the sidecar desktop, where agent-launched apps run.",
    "computer_launch": "Launch a GUI app in the sidecar desktop (the user watches in the viewer). "
                       "For plain file work a shell command is faster when you have one.",
    "computer_screenshot": "Screenshot the sidecar desktop, or one window.",
    "computer_click": "Click at x,y relative to a window.",
    "computer_type": "Type text into a window.",
    "computer_key": "Press a key or combination such as Ctrl+t in a window.",
    "computer_scroll": "Scroll at x,y relative to a window.",
    "computer_close": "Close a window you are done with (force ends its app).",
    "computer_close_all": "Close every app launched in the sidecar, freeing memory.",
}
# Just the arguments agents use; the full schemas above still validate every call.
KEEP = {"computer_windows": (), "computer_launch": ("command", "screenshot"), "computer_screenshot": ("window",),
        "computer_click": ("window", "x", "y", "button", "screenshot"), "computer_type": ("window", "text", "screenshot"),
        "computer_key": ("window", "key", "screenshot"), "computer_scroll": ("window", "x", "y", "direction", "steps"),
        "computer_close": ("window", "force"), "computer_close_all": ()}
PLAIN = {"screenshot": {"type": "boolean", "description": "Return the window's screenshot too."}}


def plain(spec):
    return {key: value for key, value in spec.items() if key in ("type", "items", "enum")}


DESKTOP_TOOLS = [
    {"name": name, "description": text, "inputSchema": {
        "type": "object", "required": TOOLS_BY_NAME[name]["inputSchema"]["required"],
        "properties": {key: PLAIN.get(key) or plain(TOOLS_BY_NAME[name]["inputSchema"]["properties"][key]) for key in KEEP[name]}}}
    for name, text in SHORT.items()
]
VALIDATORS = {
    "integer": lambda item: isinstance(item, int) and not isinstance(item, bool),
    "number": lambda item: isinstance(item, (int, float)) and not isinstance(item, bool),
    "string": lambda item: isinstance(item, str),
    "boolean": lambda item: isinstance(item, bool),
    "array": lambda item: isinstance(item, list) and all(isinstance(part, str) for part in item),
}


def validate_arguments(name, arguments):
    shape = TOOLS_BY_NAME[name]["inputSchema"]
    properties = shape["properties"]
    unknown = set(arguments) - set(properties)
    missing = set(shape.get("required", ())) - set(arguments)
    if unknown or missing:
        details = []
        if unknown:
            details.append("unknown argument(s): " + ", ".join(sorted(unknown)))
        if missing:
            details.append("missing argument(s): " + ", ".join(sorted(missing)))
        raise ValueError("; ".join(details))
    for key, value in arguments.items():
        spec = properties[key]
        expected = spec["type"]
        if not VALIDATORS[expected](value):
            raise ValueError(f"{key} must be {expected}")
        if "minItems" in spec and len(value) < spec["minItems"]:
            raise ValueError(f"{key} needs at least {spec['minItems']} item(s)")
        if "minimum" in spec and value < spec["minimum"] or "maximum" in spec and value > spec["maximum"]:
            raise ValueError(f"{key} is outside its allowed range")
        if "enum" in spec and value not in spec["enum"]:
            raise ValueError(f"{key} must be one of: {', '.join(spec['enum'])}")


def _args_for(name, arguments):
    """Build sidecar argv; sidecar remains the authority for parsing and execution."""
    args = [name.removeprefix("computer_").replace("_", "-")]
    # Options go first: type, key, and launch end with a `--` separator.
    if arguments.get("screenshot"):
        args.append("--screenshot")
    if "settle" in arguments:
        args += ["--settle", str(arguments["settle"])]
    if name == "computer_start":
        if "width" in arguments:
            args += ["--width", str(arguments["width"])]
        if "height" in arguments:
            args += ["--height", str(arguments["height"])]
    elif name == "computer_launch":
        if "wait" in arguments:
            args += ["--wait", str(arguments["wait"])]
        args += ["--", *arguments["command"]]
    elif name == "computer_screenshot":
        if "window" in arguments:
            args += ["--window", str(arguments["window"])]
        if "path" in arguments:
            args += ["--path", arguments["path"]]
    elif name == "computer_click":
        args += [str(arguments["window"]), str(arguments["x"]), str(arguments["y"])]
        if "button" in arguments:
            args += ["--button", arguments["button"]]
    elif name == "computer_type":
        args += [str(arguments["window"]), "--", arguments["text"]]
    elif name == "computer_key":
        args += [str(arguments["window"]), "--", arguments["key"]]
    elif name == "computer_scroll":
        args += [str(arguments["window"]), str(arguments["x"]), str(arguments["y"]), arguments["direction"]]
        if "steps" in arguments:
            args += ["--steps", str(arguments["steps"])]
    elif name == "computer_close":
        args.append(str(arguments["window"]))
        if "wait" in arguments:
            args += ["--wait", str(arguments["wait"])]
        if arguments.get("force"):
            args.append("--force")
    elif name == "computer_close_all":
        if "wait" in arguments:
            args += ["--wait", str(arguments["wait"])]
    return args


def call_tool(name, arguments):
    if name not in TOOLS_BY_NAME:
        raise ValueError(f"Unknown tool: {name}")
    if not isinstance(arguments, dict):
        raise ValueError("Tool arguments must be an object")
    validate_arguments(name, arguments)
    # Run in-process: a fresh interpreter per tool call would add its startup time to every action.
    code, data = sidecar.execute(_args_for(name, arguments))
    if not isinstance(data, dict):
        data = {"ok": False, "error": "Sidecar returned no result"}
    content = [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]
    shot = data.get("path") if name == "computer_screenshot" else (data.get("screenshot") or {}).get("path")
    if data.get("ok") and shot:
        try:
            with open(shot, "rb") as image:
                content.append({"type": "image", "data": base64.b64encode(image.read()).decode("ascii"), "mimeType": "image/png"})
        except OSError:
            pass
    return {"content": content, "isError": code != 0 or data.get("ok") is False}


def response(request_id, result=None, error=None):
    body = {"jsonrpc": "2.0", "id": request_id}
    body["error" if error is not None else "result"] = error if error is not None else result
    return body


def handle(message):
    method = message.get("method")
    request_id = message.get("id")
    params = message.get("params") or {}
    if method == "notifications/initialized":
        return None
    if method == "initialize":
        version = params.get("protocolVersion", PROTOCOL_VERSION)
        return response(request_id, {"protocolVersion": version, "capabilities": {"tools": {}}, "serverInfo": {"name": "bowser-computer", "version": "1.0.0"}})
    if method == "ping":
        return response(request_id, {})
    if method == "tools/list":
        return response(request_id, {"tools": TOOLS})
    if method == "tools/call":
        try:
            result = call_tool(params.get("name"), params.get("arguments", {}))
            return response(request_id, result)
        except (ValueError, OSError) as exc:
            return response(request_id, error={"code": -32602, "message": str(exc)})
    if request_id is None:
        return None
    return response(request_id, error={"code": -32601, "message": f"Method not found: {method}"})


def main():
    for line in sys.stdin:
        try:
            message = json.loads(line)
            if not isinstance(message, dict):
                raise ValueError("JSON-RPC message must be an object")
            result = handle(message)
        except (json.JSONDecodeError, ValueError) as exc:
            result = response(None, error={"code": -32700, "message": str(exc)})
        if result is not None:
            sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
