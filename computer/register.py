"""Register Bowser's browser MCP server with every agent client installed on this PC.

Claude Code and Codex are updated through their own CLIs; the other clients keep MCP
servers in a JSON file, which is edited in place (a copy is kept next to it as .bak).
A client whose file does not exist, or holds comments this module cannot keep, is skipped.
"""

import glob
import json
import os
import shutil
import subprocess

HOME = os.path.expanduser("~")
CONFIG = os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config")
# client: (settings file, key holding the servers, entry format)
JSON_CLIENTS = {
    "cursor": (os.path.join(HOME, ".cursor", "mcp.json"), "mcpServers", "standard"),
    "windsurf": (os.path.join(HOME, ".codeium", "windsurf", "mcp_config.json"), "mcpServers", "standard"),
    "claude-desktop": (os.path.join(CONFIG, "Claude", "claude_desktop_config.json"), "mcpServers", "standard"),
    "gemini": (os.path.join(HOME, ".gemini", "settings.json"), "mcpServers", "standard"),
    "antigravity": (os.path.join(HOME, ".gemini", "antigravity", "mcp_config.json"), "mcpServers", "standard"),
    "opencode": (os.path.join(CONFIG, "opencode", "opencode.json"), "mcp", "opencode"),
    "zed": (os.path.join(CONFIG, "zed", "settings.json"), "context_servers", "standard"),
}


def entry(style, command, args):
    if style == "opencode":
        return {"type": "local", "command": [command, *args], "enabled": True}
    return {"command": command, "args": args}


def claude_homes():
    """Each Claude Code configuration: the default one and any CLAUDE_CONFIG_DIR in use."""
    homes = []
    if os.path.exists(os.path.join(HOME, ".claude.json")):
        homes.append(None)
    for path in glob.glob(os.path.join(HOME, ".claude*", ".claude.json")):
        homes.append(os.path.dirname(path))
    return homes


def run(argv, env=None):
    result = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=60)
    return result.returncode == 0, (result.stderr or result.stdout).strip()


def edit_json(path, key, name, value):
    """Set (or with VALUE None, remove) servers[NAME] in the JSON file at PATH."""
    with open(path, encoding="utf-8") as file:
        text = file.read()
    try:
        settings = json.loads(text) if text.strip() else {}
    except ValueError:
        return "skipped: the file has comments or is not plain JSON; add the server by hand"
    servers = settings.setdefault(key, {})
    if value is None:
        if servers.pop(name, None) is None:
            return "not registered"
    elif servers.get(name) == value:
        return "already registered"
    else:
        servers[name] = value
    shutil.copy2(path, path + ".bak")
    partial = path + ".partial"
    with open(partial, "w", encoding="utf-8") as file:
        json.dump(settings, file, indent=2, ensure_ascii=False)
        file.write("\n")
    shutil.copymode(path, partial)
    os.replace(partial, path)
    return "removed" if value is None else "registered"


def register(name, command, args, remove=False):
    """Register NAME → COMMAND ARGS everywhere; return {client: outcome}."""
    outcomes = {}
    claude = shutil.which("claude")
    for home in claude_homes() if claude else ():
        env = dict(os.environ)
        env.pop("CLAUDE_CONFIG_DIR", None)
        if home:
            env["CLAUDE_CONFIG_DIR"] = home
        label = "claude-code" + (f" ({home.replace(HOME, '~')})" if home else "")
        removed, _ = run([claude, "mcp", "remove", "-s", "user", name], env)
        if remove:
            outcomes[label] = "removed" if removed else "not registered"
            continue
        ok, message = run([claude, "mcp", "add", "-s", "user", name, "--", command, *args], env)
        outcomes[label] = "registered" if ok else f"failed: {message[:200]}"
    codex = shutil.which("codex")
    if codex:
        removed, _ = run([codex, "mcp", "remove", name])
        if remove:
            outcomes["codex"] = "removed" if removed else "not registered"
        else:
            ok, message = run([codex, "mcp", "add", name, "--", command, *args])
            outcomes["codex"] = "registered" if ok else f"failed: {message[:200]}"
    for client, (path, key, style) in JSON_CLIENTS.items():
        if os.path.exists(path):
            try:
                outcomes[client] = edit_json(path, key, name, None if remove else entry(style, command, args))
            except OSError as exc:
                outcomes[client] = f"failed: {exc}"
    return outcomes
