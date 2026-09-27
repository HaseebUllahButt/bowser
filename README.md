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
bowser-computer show  # live viewer; opens by itself when an agent starts an app or the browser
bowser-computer close-all  # free every app launched in the sidecar
bowser-computer stop       # also ends any apps still running
```

For websites, Bowser drives its own browser on the sidecar, logged in through
a one-time, logins-only copy of one of your Chromium, Chrome, or Brave profiles
(`bowser-computer profiles` lists them), while you keep using your own.
Agents send whole plans in one `bowser-computer web act` call, naming targets
in plain words ("the Send button") that a fast model, Jev, finds on the page,
and can save a plan that worked as a named flow to replay later.

Give any agent [the skill](skills/bowser-computer-use/SKILL.md), or run
`bowser-computer mcp-register` to add the browser MCP server to every agent
client on the PC ([the short guide](docs/computer-use.md) has the details). Agents can reuse apps
already open **in the sidecar**. An app already open in Niri cannot be moved
into this separate compositor.

Run `bash tests/test.sh` before contributing. The project is MIT licensed.
