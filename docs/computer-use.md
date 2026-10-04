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
bowser-computer close 5          # done with the window
bowser-computer close-all        # done with everything launched here
```

Coordinates are relative to the selected window. Read the current screenshot
before choosing them; IDs and positions change. Add `--screenshot` to `launch`,
`click`, `type`, `key`, or `scroll` to get the window's screenshot in the same
call, after a `--settle` delay (default 0.3 seconds; raise it for page loads).
If the action closed the window, the whole desktop is captured instead.
Window screenshots are cropped to the window, so menus that extend past its
edge are cut off; use a plain `screenshot` while a menu is open. A live TigerVNC viewer opens on your desktop
by itself when an agent launches an app or the browser (set `BOWSER_SHOW=0`
to keep it hidden), and `bowser-computer show` opens it at any time. Closing
the viewer does not stop the agent. Both you and the agent can use the
*sidecar* mouse/keyboard at any time. F9 optionally pauses agent input so you
can finish an edit without competing input; press F9 again to permit new
actions. `bowser-computer pause` and `resume` do the same from a terminal.
Pausing cancels the remaining steps of a native Bowser batch; it does not
replay them after resuming. An input already sent can finish. Playwright's
optional external engine can finish its current call, but new calls are blocked.
Normal use is shared and interactive, with no takeover required.
After an upgrade, `show` also replaces any old read-only viewer without
restarting the browser or other apps.

Close apps when you are done with them: a browser can hold over a gigabyte.
`close ID` asks the window to close (add `--force` to terminate an app that
refuses), and `close-all` closes every window and terminates every process
launched in the sidecar, including helpers without a window. The idle sidecar
itself uses about 125 MB. `bowser-computer stop` ends it and any apps still
running.

## Websites with your profiles

Bowser runs its own browser on the sidecar and drives it directly over
Chrome's DevTools pipe (no network port, no Node). Agents see a page as its
visible text plus numbered interactive elements, act on those numbers with
real clicks and keystrokes, and batch several actions per call. Actions wait
until the page stops changing, never for the network to go idle, so a click
returns in about 0.2 seconds; opening a page waits for its load event and for
single-page apps to finish drawing.

```bash
bowser-computer web goto https://github.com       # prints the numbered page
bowser-computer web act '[{"type": "bowser", "into": "the search box", "enter": true}]'
bowser-computer web act '[{"click": "the first repository result"}, {"check": "Is this a repository page?"}]'
bowser-computer web look '{"screenshot": true}'   # numbers drawn on a screenshot
```

A target can be an element number or a plain description. A description
that is just an element's label, with an article and a kind word ("the Send
button", "the Message box"), is matched by name at once when exactly one
element fits; the kind word picks between elements with the same label, and
typing only matches text fields. Other descriptions are resolved on the live
page by [Jev](https://docs.typesafe.ai/), a fast model
that picks one of the numbered elements (or none) with a confidence score, in
about a second. Jev sees each element with the text it shows, the region and
list it sits in ("item 1 of 12 in list Conversations, in sidebar"), where it
is on screen, where a link goes, and elements further down the page; typing
only considers text fields; and it gets the whole plan with the current step
marked; below 0.5 confidence the batch stops and lists the likely
candidates instead of guessing (raise the bar per action with `"confidence":
0.9`). `check` asks Jev a yes/no question about the page; with `"expect"` it
stops the batch when the answer differs. So an agent can plan a whole task
and send it in one call. Jev needs a key: `TYPESAFE_API_KEY` or
`OPENROUTER_API_KEY`, or the key saved in
`~/.config/bowser-computer/typesafe-api-key` or `openrouter-api-key`.
Element numbers work without one.

### Saved flows

A plan that worked can be saved and replayed by name. Add `"save_as"` to an
`act` call and write the parts that change as `{{param}}`, with their values
in `"with"`; the flow is saved only when every action succeeds:

```bash
bowser-computer web act '{"actions": [{"goto": "https://www.linkedin.com/messaging/"},
  {"click": "the conversation with {{person}}"}, {"type": "{{message}}", "into": "the message box"},
  {"click": "the Send button"}], "with": {"person": "Zain Ikhlaq", "message": "hi"},
  "save_as": "linkedin-message", "note": "message a LinkedIn contact"}'
bowser-computer web flows                     # linkedin-message message=… person=… — message a LinkedIn contact
bowser-computer web run linkedin-message person="Zain Ikhlaq" message="see you at 5"
```

Inside a plan, `{"flow": "linkedin-message", "with": {...}}` runs it as one
action. When a description names its element outright ("the Send button"
matched `button "Send"`), the flow remembers that element, and a replay clicks
it directly while exactly one element on the page still matches. Descriptions
that could mean something else next time, such as "the first result", go to
Jev on every run. All flows live in
one file, `~/.local/share/bowser-computer/flows.json`, holding the 100 most
recently used, each a few hundred bytes.

Register the same tools (`look`, `act`, `flows`, `screenshot`, `eval`, `tabs`),
plus the desktop tools (`computer_windows`, `computer_launch`,
`computer_screenshot`, `computer_click`, `computer_type`, `computer_key`,
`computer_scroll`, `computer_close`, `computer_close_all`), about 1,300
tokens of context in all, as the MCP server `bowser` with every agent client
on the PC in one step:

```bash
bowser-computer profiles                      # names and directories
bowser-computer mcp-register --profile work --browser chromium
bowser-computer mcp-register --remove         # undo
```

It adds the server to each client it finds: Claude Code (every config
directory, user scope) and Codex through their own CLIs, and Cursor, Windsurf,
Claude Desktop, Gemini, Antigravity, opencode, and Zed by editing their MCP
settings file (the previous file is kept as `.bak`; a file with comments is
skipped). The server is pinned to the profile chosen now. Every client shares
the one browser, so agents running at the same moment take turns on it.

A browser profile can be open in only one browser process, and you keep using
yours. So the first time a profile is used, Bowser copies just what logins
need into `~/.local/share/bowser-computer/profiles/`: cookies, saved
passwords, autofill, preferences, and site storage (skipping caches, history,
extensions, and per-site offline data over 5 MB, such as chat or mail caches;
those few sites may ask the agent to sign in). Later runs reuse that copy, so
logins the agent makes persist; `--refresh` copies your profile again.
Everything stays on your disk, saved passwords and cookies stay encrypted with
your keyring, and your own profile is only read. The copy holds live
sessions, so delete it when agents should no longer have them. `--fresh` uses
a throwaway profile instead, which repeatable QA runs want.

Every caller of the same profile shares one browser: a small daemon owns it
on a private socket in the runtime directory, starting with the first call.
It keeps the browser open by default (`--idle 0`). Set `--idle` to a positive
number of minutes for automatic cleanup; the native browser is kept open while
a viewer is open or automation is paused. `close-all` closes the
browser and `stop` ends both. Uploads can use any of your files without a file
dialog, and downloads go to `~/Downloads`. The viewer opens when the browser
does and stays open until you close it or stop the desktop; a red dot marks each click, and you can
take over at any time.

`bowser-computer playwright-mcp` serves Playwright MCP (pinned in
`computer/profiles.py`, needs Node.js) through the same daemon instead: more
tools, such as assertions and tracing with `-- --caps testing,devtools`, but
it waits for network requests after each action. It cannot use a profile copy
while Bowser's own browser has it open.

## Desktop tools over MCP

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

The MCP tools mirror the CLI (`computer_close` and `computer_close_all`
included) and return screenshots as image content. The server runs tool calls
in-process, so each one takes milliseconds rather than a Python startup. The
server can launch arbitrary local commands as your user: connect only trusted
agents. WayVNC listens on a private runtime-directory Unix socket, not a
network port. Existing Niri windows cannot be attached; launch or reuse
windows inside the sidecar instead.
