# Computer-use guide

Run `./install.sh` from the checkout. The installed
`~/.agents/skills/bowser-computer-use/SKILL.md` tells an agent how to use the
desktop. An agent without skill discovery can read that file directly.

The CLI returns JSON. Start once, launch an app, and use the returned window
ID for input and screenshots:

```bash
bowser-computer start
bowser-computer launch -- chromium \
  --user-data-dir="${XDG_RUNTIME_DIR}/bowser-computer/chromium-profile" \
  --new-window https://example.com
bowser-computer windows
bowser-computer screenshot --window 5
bowser-computer click 5 200 150
bowser-computer type 5 'hello'
bowser-computer key 5 Return
bowser-computer scroll 5 300 300 down --steps 3
```

Coordinates are relative to the selected window. Read the current screenshot
before choosing them; IDs and positions change. `bowser-computer show` opens a
live TigerVNC viewer on your Niri desktop. Closing the viewer does not stop the
agent. The viewer and agent share the *sidecar* mouse/keyboard, so coordinate
with the agent before taking over. `bowser-computer stop` ends the sidecar.

For MCP-capable agents, configure a local stdio server using an absolute path:

```json
{
  "mcpServers": {
    "bowser-computer": {
      "command": "python3",
      "args": ["/absolute/path/to/bowser/computer/mcp_server.py"]
    }
  }
}
```

The MCP tools mirror the CLI and return screenshots as image content. The
server can launch arbitrary local commands as your user: connect only trusted
agents. WayVNC listens on a private runtime-directory Unix socket, not a
network port. Existing Niri windows cannot be attached; launch or reuse
windows inside the sidecar instead.
