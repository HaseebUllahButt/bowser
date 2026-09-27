---
name: bowser-computer-use
description: Control GUI apps in Bowser's isolated headless Sway desktop without changing the user's Niri focus. Use for visual computer-use tasks on windows launched inside the sidecar; not for existing Niri windows.
---

# Bowser computer use

Use `bowser-computer` for a separate GUI session. It returns JSON; inspect the
returned window IDs and screenshots rather than guessing where to interact.
The same operations are available as `computer_*` tools from the repository's
`computer/mcp_server.py` for MCP-capable agents.

1. Run `bowser-computer status` and `bowser-computer windows`. Start with
   `bowser-computer start` only if no session is running. If dependencies are
   missing, ask the user to run `./install.sh` from this repository.
2. Reuse a sidecar window when appropriate, or launch an app with
   `bowser-computer launch -- PROGRAM ARG...`. For Chromium, pass a dedicated
   `--user-data-dir` so it does not join the user's Niri browser session.
3. Capture with `bowser-computer screenshot --window ID`, inspect the image,
   then use `click ID X Y`, `type ID TEXT`, `key ID KEY`, or
   `scroll ID X Y up|down --steps N`. `key` accepts combinations like `Ctrl+t`.
   Click/scroll coordinates are relative to the window, not the whole display.
   Re-capture after meaningful UI changes.
4. Leave an existing sidecar running unless the user asks to stop it. Use
   `bowser-computer show` only when the user wants a live viewer. If the human
   is using that viewer, coordinate before sending input to the same window.

Bowser cannot capture or move an already-open Niri window into Sway. Do not
switch Niri workspaces or inject input into the host seat to imitate isolation.
App launches and UI actions have the same authority as the local user; stay
within the user's requested task. Do not print screenshot contents or other
private data into logs when a concise result will do.
