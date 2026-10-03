# Bowser Computer

Give an agent its own GUI desktop while you keep using Niri. Bowser starts a
headless Sway session, launches apps there, and exposes screenshots and input
through a small CLI or an MCP server. Bowser itself uses local IPC; launched
apps and your chosen agent may still use the network.

On Arch/Omarchy, install with one command:

```bash
./install.sh
```

On another laptop with an existing checkout, run `git pull --ff-only` and
`./install.sh` once to install the new `bowser` command. After that, from any
directory:

```bash
bowser update         # pull the tracked branch, install dependencies, check setup
bowser update --local # rerun setup after a manual pull, without fetching again
```

Updates preserve API keys, browser profiles, and open apps. Local changes or
diverged branches stop the pull without overwriting your work. If a desktop is
running, finish using it and run `bowser stop`; the next launch uses the new
code. `bowser` also accepts all `bowser-computer` commands.

The installer checks the required packages, installs missing ones with
`sudo pacman` in an interactive terminal, and links the CLI and portable agent skill
into your home directory. It does not change Niri or Omarchy configuration.
Headless Sway runs through `setpriv --no-new-privs` (from util-linux), so its
real-time scheduling capability cannot kill it in agent sessions with a zero
real-time CPU limit.

```bash
bowser-computer start
bowser-computer launch -- chromium --user-data-dir="${XDG_RUNTIME_DIR}/bowser-computer/chromium-profile" --new-window https://example.com
bowser-computer windows
bowser-computer screenshot
bowser-computer show  # live viewer; opens by itself when an agent starts an app or the browser
bowser-computer close-all  # free every app launched in the sidecar
bowser-computer stop       # also ends any apps still running
```

The viewer is fully interactive: you and the agent can click and type in the
same desktop without switching modes. F9 optionally pauses automation while
keeping your mouse and keyboard enabled; press it again to allow new agent
actions. The CLI equivalents are `bowser-computer pause` and `resume`.
Cancelled plans are not automatically replayed. An input already sent may finish.
Browsers stay open until explicitly closed by default; `web --idle MINUTES`
opts into cleanup when no viewer is open. Native file pickers remain available
for manual use.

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
