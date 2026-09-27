# Bowser Computer

Give an agent its own GUI desktop while you keep using Niri. Bowser starts a
headless Sway session, launches apps there, and exposes screenshots and input
through a small CLI or an MCP server. Bowser itself uses local IPC; launched
apps and your chosen agent may still use the network.

On Arch/Omarchy, install with one command:

```bash
./install.sh
```

The installer checks the required packages, installs missing ones with
`sudo pacman` in an interactive terminal, and links the CLI and portable agent skill
into your home directory. It does not change Niri or Omarchy configuration.

```bash
bowser-computer start
bowser-computer launch -- chromium --user-data-dir="${XDG_RUNTIME_DIR}/bowser-computer/chromium-profile" --new-window https://example.com
bowser-computer windows
bowser-computer screenshot
bowser-computer show  # optional live viewer; close it to hide again
bowser-computer stop
```

Give any agent [the skill](skills/bowser-computer-use/SKILL.md), or connect its
MCP client using [the short guide](docs/computer-use.md). Agents can reuse apps
already open **in the sidecar**. An app already open in Niri cannot be moved
into this separate compositor.

Run `bash tests/test.sh` before contributing. The project is MIT licensed.
