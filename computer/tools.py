"""MCP tools for the fast browser, answered inside the browser daemon."""

import base64
import json
import traceback

from browser import ActionError
from cdp import CdpError
import flows
import jev
import control

ACT_HELP = ("Run actions in order, then return the new view. A target T is an element number from the latest "
            'view or a description. Name the element by its label when you know it ("the Send button", '
            '"the Message box"): an exact name is matched instantly; other descriptions ("Zain in the '
            'conversation list") are matched on the live page by a fast model and stop the plan if unsure. '
            'Actions: {"goto": url} {"click": T, "double": true, "button": "right"} '
            '{"type": text, "into": T, "clear": true, "enter": true} {"key": "Enter" | "Control+a"} '
            '{"scroll": "down" | "up", "at": T, "pages": 1} {"hover": T} {"select": T, "option": text} '
            '{"upload": T, "paths": [absolute paths]} {"check": yes/no question, "expect": true} {"back": true} '
            '{"wait": seconds} {"wait_for": text} {"dialog": "accept" | "dismiss", "text": prompt} {"tab": N | "new"} '
            '{"flow": saved name, "with": {param: value}}. '
            "Send a whole plan in one call when you can; numbers change whenever the page changes. "
            "The returned page is already settled: answer from it, and scroll or look again only for what it lacks. "
            'To reuse a plan, add "save_as": name (and "note"): it is saved once every action succeeds. '
            'Write the parts that change as {{param}} and pass their values in "with".')


def schema(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


SHOT = {"screenshot": {"type": "boolean", "description": "Also return a screenshot with the element numbers drawn on it."}}
TOOLS = [
    {"name": "look", "description": "Show the page as visible text plus numbered interactive elements ([N] kind \"name\").",
     "inputSchema": schema(SHOT)},
    {"name": "act", "description": ACT_HELP,
     "inputSchema": schema({"actions": {"type": "array", "items": {"type": "object"}, "minItems": 1},
                            "with": {"type": "object"}, "save_as": {"type": "string"}, "note": {"type": "string"},
                            **SHOT}, ("actions",))},
    {"name": "flows", "description": "List saved flows and their {{params}}; run one with act {\"flow\": name}.",
     "inputSchema": schema({})},
    {"name": "screenshot", "description": "Screenshot the page, optionally with element numbers drawn on it.",
     "inputSchema": schema({"marks": {"type": "boolean"}})},
    {"name": "eval", "description": "Evaluate a JavaScript expression in the page and return its JSON value.",
     "inputSchema": schema({"js": {"type": "string"}}, ("js",))},
    {"name": "tabs", "description": "List open tabs; switch with act {\"tab\": N}.", "inputSchema": schema({})},
]


def listed_tools():
    """TOOLS, with act naming the saved flows so an agent can run one without listing them first."""
    saved = flows.load()
    if not saved:
        return TOOLS
    names = sorted(saved, key=lambda name: -saved[name].get("used", 0))[:12]
    summary = "; ".join(name + "(" + ", ".join(saved[name].get("params", [])) + ")"
                        + (f": {saved[name]['note']}" if saved[name].get("note") else "") for name in names)
    return [dict(tool, description=tool["description"] + f" Saved flows: {summary}.") if tool["name"] == "act" else tool
            for tool in TOOLS]


def view_content(view):
    content = [{"type": "text", "text": view["text"]}]
    if view.get("screenshot"):
        with open(view["screenshot"], "rb") as image:
            content.append({"type": "image", "mimeType": "image/jpeg", "data": base64.b64encode(image.read()).decode()})
    return content


def call(browser, name, arguments):
    """Run one tool and return MCP content parts."""
    if name == "look":
        return view_content(browser.look(screenshot=bool(arguments.get("screenshot"))))
    if name == "act":
        actions = arguments.get("actions")
        if not isinstance(actions, list):
            raise ActionError("actions must be a list")
        actions, used = flows.expand(actions)
        save_as = str(arguments.get("save_as") or "")
        if save_as:
            flows.check_savable(actions)
        view = browser.act(flows.fill(actions, arguments.get("with") or {}), screenshot=bool(arguments.get("screenshot")))
        results = view["results"]
        succeeded = len(results) == len(actions) and not any(": FAILED " in result for result in results)
        if succeeded and save_as:
            flows.remember(save_as, actions, view["picked"], str(arguments.get("note") or ""))
            results = results + [f"saved flow {save_as!r}"]
        if succeeded and used:
            flows.mark_used(used)
        view = dict(view, text="Results: " + "; ".join(results) + "\n\n" + view["text"])
        return view_content(view)
    if name == "flows":
        return [{"type": "text", "text": flows.listing()}]
    if name == "screenshot":
        return view_content({"text": "Screenshot:", "screenshot": browser.screenshot(marks=bool(arguments.get("marks")))})
    if name == "eval":
        return [{"type": "text", "text": json.dumps(browser.evaluate(str(arguments.get("js", ""))), ensure_ascii=False)[:20000]}]
    if name == "tabs":
        return [{"type": "text", "text": json.dumps(browser.tabs(), ensure_ascii=False)}]
    raise ActionError(f"Unknown tool {name}")


def answerer(browser):
    """Return the daemon's JSON-RPC answer function for BROWSER."""
    def answer(message):
        method, params = message.get("method"), message.get("params") or {}
        reply = {"jsonrpc": "2.0", "id": message.get("id")}
        if method == "initialize":
            reply["result"] = {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                               "capabilities": {"tools": {}}, "serverInfo": {"name": "bowser-browser", "version": "1.0.0"}}
        elif method == "ping":
            reply["result"] = {}
        elif method == "tools/list":
            reply["result"] = {"tools": listed_tools()}
        elif method == "tools/call":
            try:
                reply["result"] = {"content": call(browser, params.get("name"), params.get("arguments") or {})}
            except (ActionError, CdpError, control.ControlError, flows.FlowError, jev.JevError, OSError, ValueError, TypeError) as exc:
                reply["result"] = {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True}
            except Exception as exc:  # A bug must fail the call, not drop the agent's connection.
                traceback.print_exc()
                reply["result"] = {"content": [{"type": "text", "text": f"Internal error: {exc!r}"}], "isError": True}
        else:
            reply["error"] = {"code": -32601, "message": f"Method not found: {method}"}
        return reply
    return answer
