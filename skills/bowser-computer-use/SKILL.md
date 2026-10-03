---
name: bowser-computer-use
description: Control GUI apps and websites in Bowser's isolated headless Sway desktop without changing the user's Niri focus, including web tasks and QA in a browser logged in through a copy of the user's profile. Use for computer-use tasks on windows launched inside the sidecar; not for existing Niri windows.
---

# Bowser computer use

## Websites (fast path)

If you have the `bowser` MCP tools (`act`, `look`, `flows`, `computer_*`),
use them: they are faster than the CLI and take the same actions. Bowser's
browser is logged in as the user through a copy of their profile and stays
open between calls. `web` starts everything it needs, so skip status checks. Every model turn costs seconds while the browser needs a fraction of
one, so finish in as few calls as possible:

1. `bowser-computer web flows` lists saved flows (with the `bowser` MCP
   server, `act`'s description already names them). If one fits, run it:
   `bowser-computer web run NAME param=value ...`. Done.
2. Otherwise plan the whole task from what you know about the site and send it
   as one call. Don't look first. Prefer direct URLs (search pages, profile
   URLs) over clicking through menus, and put a `check` after steps that must
   have worked:

       bowser-computer web act '[{"goto": "https://www.linkedin.com/messaging/"},
         {"type": "Zain Ikhlaq", "into": "the Search messages box", "enter": true},
         {"click": "the conversation with Zain Ikhlaq in the search results"},
         {"check": "Is the open conversation with Zain Ikhlaq?", "expect": true},
         {"type": "see you at 5", "into": "the message box"},
         {"click": "the Send button"},
         {"check": "Does the conversation show the message see you at 5?", "expect": true}]'

3. The page each call returns is already settled (loaded, drawn, and done
   fetching what the step asked for), so answer from it; scroll or look again
   only for what it lacks. If a step fails, the batch stops there and returns why, the likely
   candidates, and the page. Send only the remaining steps, fixed, in one more
   call (an element number from the returned page always works).
4. When the task is likely to repeat, save it from the call that does it
   (never by repeating the task): write the changing parts as `{{param}}`, and
   send an object with `"actions"`, `"with"` (their values), `"save_as"`, and
   `"note"`. It is saved only when every step succeeds.

A target is a plain description, matched on the live page by a fast model
(Jev) that also sees each element's region, list position, and the rest of
your plan, or an element number from the latest view. When you know an
element's label, name it exactly ("the Send button", "the Message box", "the
Ayn Rand link"): an exact name is matched instantly, without the model. Add
where it is only when the name is repeated or unknown ("Zain in the
conversation list").
`check` asks a yes/no question about the page; with `expect` it stops the
batch when the answer differs. Every call returns results (steps over a
second show their time) and the new page: visible text plus numbered elements
(`[N] kind "name"`). `web goto URL` and `web look` only show a page; `web
tools` lists every action (goto, click, type, key, scroll, hover, select,
upload, check, back, wait_for, dialog, tab). The same tools are `look`, `act`,
and `flows` in the `bowser` MCP server (`bowser-computer mcp-register`).

## Desktop apps

The same operations are available as `computer_*` tools from the repository's
`computer/mcp_server.py` for MCP-capable agents. Commands return JSON; inspect
the returned window IDs and screenshots rather than guessing where to interact.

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
   Use `type ID -- TEXT` when the text starts with `-`. Add `--screenshot` to an
   action to get the window's screenshot back in the same call (after
   `--settle SECONDS`, default 0.3; use more for page loads) instead of a
   separate capture. Window captures crop menus that extend past the window;
   take a full `screenshot` while a menu is open.
4. Clean up task-only apps when done: `close ID` for a window you opened
   (`--force` if the app refuses), or `close-all` to end every app launched in
   the sidecar. If you started it for this task and the user is not collaborating
   in it, `stop` it at the end; otherwise leave it running. The live viewer opens by itself for the user
   when you launch an app or the browser; `bowser-computer show` reopens it.
   The viewer accepts human input alongside the agent. Coordinate edits to the
   same field and refresh your view after the human changes the page. F9
   optionally pauses automation; never resume a human pause without their
   instruction. Cancelled batches stay cancelled: inspect the page and send
   only the remaining actions after the user resumes. Keep apps the human is
   using open. Idle shutdown is disabled by default.

## Rules

Act only within the request, and:

- Ask first before anything irreversible or beyond the request: payments,
  purchases, deleting data or accounts, sending messages, accepting terms, or
  changing passwords, 2FA, or recovery details.
- For CAPTCHAs, 2FA codes, and identity checks, stop and ask the user to finish
  them in `bowser-computer show`, then continue.
- Enter only personal details the user gave you or the site already has. Never
  repeat passwords, cookies, tokens, or codes in your replies.

For QA, report each step with expected and actual results, with screenshots
(`web look '{"screenshot": true}'`) as evidence. For Playwright's assertion
and tracing tools, use `bowser-computer playwright-mcp --fresh -- --caps
testing,devtools` instead.

## Boundaries

Bowser cannot capture or move an already-open Niri window into Sway. Do not
switch Niri workspaces or inject input into the host seat to imitate isolation.
App launches and UI actions have the same authority as the local user; stay
within the user's requested task. Do not print screenshot contents or other
private data into logs when a concise result will do.
