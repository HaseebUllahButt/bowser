#!/usr/bin/env python3
"""Expose Bowser's isolated computer sidecar as MCP tools over stdio."""

import base64
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parent.parent
SIDECAR = ROOT / "computer" / "sidecar.py"
PROTOCOL_VERSION = "2025-03-26"


def schema(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


TOOLS = [
    {"name": "computer_doctor", "description": "Check whether the isolated computer-use dependencies are installed.", "inputSchema": schema({})},
    {"name": "computer_start", "description": "Start an isolated headless Sway desktop for agent-launched applications.", "inputSchema": schema({"width": {"type": "integer", "minimum": 320, "maximum": 3840}, "height": {"type": "integer", "minimum": 240, "maximum": 2160}})},
    {"name": "computer_status", "description": "Read the isolated desktop session status.", "inputSchema": schema({})},
    {"name": "computer_stop", "description": "Stop the isolated headless desktop session.", "inputSchema": schema({})},
    {"name": "computer_windows", "description": "List windows in the isolated desktop session.", "inputSchema": schema({})},
    {"name": "computer_launch", "description": "Launch an application command inside the isolated desktop session.", "inputSchema": schema({"command": {"type": "array", "items": {"type": "string"}, "minItems": 1}, "wait": {"type": "number", "minimum": 0, "maximum": 30}}, ("command",))},
    {"name": "computer_screenshot", "description": "Capture the isolated desktop or one selected window; returns image content and metadata.", "inputSchema": schema({"window": {"type": "integer"}, "path": {"type": "string"}})},
    {"name": "computer_click", "description": "Click a point relative to a window in the isolated desktop.", "inputSchema": schema({"window": {"type": "integer"}, "x": {"type": "integer", "minimum": 0}, "y": {"type": "integer", "minimum": 0}, "button": {"type": "string", "enum": ["left", "middle", "right"]}}, ("window", "x", "y"))},
    {"name": "computer_type", "description": "Type literal text into a window in the isolated desktop.", "inputSchema": schema({"window": {"type": "integer"}, "text": {"type": "string"}}, ("window", "text"))},
    {"name": "computer_key", "description": "Press a key or modifier combination (for example Ctrl+t) in an isolated window.", "inputSchema": schema({"window": {"type": "integer"}, "key": {"type": "string"}}, ("window", "key"))},
    {"name": "computer_scroll", "description": "Scroll at a point relative to a window in the isolated desktop.", "inputSchema": schema({"window": {"type": "integer"}, "x": {"type": "integer", "minimum": 0}, "y": {"type": "integer", "minimum": 0}, "direction": {"type": "string", "enum": ["up", "down"]}, "steps": {"type": "integer", "minimum": 1, "maximum": 20}}, ("window", "x", "y", "direction"))},
]


def validate_arguments(name, arguments):
    definition = next(tool for tool in TOOLS if tool["name"] == name)
    shape = definition["inputSchema"]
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
        valid = {
            "integer": lambda item: isinstance(item, int) and not isinstance(item, bool),
            "number": lambda item: isinstance(item, (int, float)) and not isinstance(item, bool),
            "string": lambda item: isinstance(item, str),
            "array": lambda item: isinstance(item, list) and all(isinstance(part, str) for part in item),
        }[expected](value)
        if not valid:
            raise ValueError(f"{key} must be {expected}")
        if "minItems" in spec and len(value) < spec["minItems"]:
            raise ValueError(f"{key} needs at least {spec['minItems']} item(s)")
        if "minimum" in spec and value < spec["minimum"] or "maximum" in spec and value > spec["maximum"]:
            raise ValueError(f"{key} is outside its allowed range")
        if "enum" in spec and value not in spec["enum"]:
            raise ValueError(f"{key} must be one of: {', '.join(spec['enum'])}")


def _args_for(name, arguments):
    """Build argv without a shell; sidecar remains the authority for execution."""
    args = [sys.executable, str(SIDECAR), name.removeprefix("computer_")]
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
        args += [str(arguments["window"]), arguments["text"]]
    elif name == "computer_key":
        args += [str(arguments["window"]), arguments["key"]]
    elif name == "computer_scroll":
        args += [str(arguments["window"]), str(arguments["x"]), str(arguments["y"]), arguments["direction"]]
        if "steps" in arguments:
            args += ["--steps", str(arguments["steps"])]
    return args


def call_tool(name, arguments):
    if name not in {tool["name"] for tool in TOOLS}:
        raise ValueError(f"Unknown tool: {name}")
    if not isinstance(arguments, dict):
        raise ValueError("Tool arguments must be an object")
    validate_arguments(name, arguments)
    completed = subprocess.run(_args_for(name, arguments), text=True, capture_output=True, timeout=45)
    raw = completed.stdout.strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = {"ok": False, "error": completed.stderr.strip() or raw or "Sidecar returned no JSON"}
    content = [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]
    if name == "computer_screenshot" and data.get("ok") and data.get("path"):
        try:
            content.append({"type": "image", "data": base64.b64encode(Path(data["path"]).read_bytes()).decode("ascii"), "mimeType": "image/png"})
        except OSError:
            pass
    return {"content": content, "isError": completed.returncode != 0 or data.get("ok") is False}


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
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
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
