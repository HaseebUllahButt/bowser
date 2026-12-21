# Bowser Computer

Give an agent a separate Linux desktop while you keep working in Niri. Bowser starts a Sway session for the agent. You can open a live viewer, type into the same apps and pause automation with **F9**.

## Try it on Arch or Omarchy

Run [the installer](install.sh) in an interactive terminal. It checks packages, uses `sudo pacman` for missing dependencies and links the command and agent skill into your home directory. Your Niri and Omarchy settings stay unchanged.

```sh
./install.sh
bowser start
bowser launch -- chromium --user-data-dir="${XDG_RUNTIME_DIR}/bowser-computer/chromium-profile" --new-window https://example.com
bowser windows
bowser screenshot
bowser show
```

The viewer shows the example page. Try typing in its address bar while your main desktop stays available. Bowser can reuse apps inside the Sway session. Existing Niri windows stay in Niri.

| Command | Effect |
| --- | --- |
| `bowser pause` / `bowser resume` | Block or allow new agent input. You keep control. |
| `bowser close-all` | Close the apps inside the extra desktop. |
| `bowser stop` | End the desktop and close all its apps. |

An input already in progress can finish. Resuming does not replay cancelled actions. Save work before closing apps or stopping the desktop.

## Connect an agent

Give your agent the [Bowser skill](skills/bowser-computer-use/SKILL.md). Alternatively, `bowser mcp-register` registers the browser tool server with all supported agent clients on this computer. See the [computer use guide](docs/computer-use.md).

Bowser uses local communication. Apps and agent services can access the network. Use a separate browser profile for the example above. The optional browser workflow can copy login state from a Chromium, Chrome or Brave profile. Check the available profiles with `bowser profiles`.

<details>
<summary>Browser sessions and saved actions</summary>

Use `bowser web act` for a sequence of actions. Jev locates controls by description. Save a successful sequence as a named flow to run again.

The browser stays open by default. Use `web --idle MINUTES` for cleanup when no viewer is open. You can still use native file pickers manually.

</details>

<details>
<summary>Update and test</summary>

- Run `bowser update` to pull the tracked branch and check dependencies. For older installations, run `git pull --ff-only` and `./install.sh` first.
- Run `bowser update --local` after a manual pull. The updater preserves profiles and keys. Local edits or a diverged branch stop the pull.
- Stop the desktop when you finish using it. The next launch uses the update.
- Run `bash tests/test.sh` before contributing.

The `bowser-computer` command also works. Headless Sway uses `setpriv --no-new-privs` for compatibility with agent sessions that limit real-time CPU use.

</details>

[MIT license](LICENSE)
