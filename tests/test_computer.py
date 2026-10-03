import io
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "computer"))

import browser
import flows
import jev
import mcp_server
import profiles
import register
import sidecar
import tools
import web


class FakeBrowser:
    """Stands in for browser.Browser: records actions and serves canned views."""

    def __init__(self, picked=None, fail=False):
        self.acted, self.picked, self.fail = [], picked or {}, fail

    def look(self, screenshot=False):
        return {"text": "Inbox | [0] textbox \"Message\" [1] button \"Send\"", "screenshot": None}

    def act(self, actions, look=True, screenshot=False):
        self.acted.append(actions)
        results = [f"{i}: ok" for i in range(len(actions))]
        if self.fail:
            results[-1] = f"{len(actions) - 1}: FAILED click: gone"
        return {"results": results, "picked": self.picked, "text": "Sent | [0] button \"New\"", "screenshot": None}

# A stand-in stdio MCP server: answers initialize and echoes tool calls with its PID.
FAKE_MCP = """
import json, os, sys
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    if message["method"] == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake"}}
    elif message["method"] == "tools/list":
        result = {"tools": [{"name": "browser_echo", "description": "Echo", "inputSchema": {"properties": {"text": {}}}}]}
    else:
        text = message["params"]["arguments"]["text"]
        result = {"content": [{"type": "text", "text": f"{os.getpid()}:{text}"}]}
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
"""


class ComputerTests(unittest.TestCase):
    def test_floating_windows_are_listed(self):
        tree = {
            "type": "root", "nodes": [],
            "floating_nodes": [{
                "type": "floating_con", "id": 9, "pid": 123,
                "app_id": "zenity", "name": "Dialog",
                "rect": {"x": 10, "y": 20, "width": 300, "height": 200},
                "nodes": [], "floating_nodes": [],
            }],
        }
        self.assertEqual(sidecar.tree_windows(tree)[0]["id"], 9)

    def test_point_is_window_relative_and_checked(self):
        window = {"id": 9, "rect": {"x": 10, "y": 20, "width": 300, "height": 200}}
        with mock.patch.object(sidecar, "selected_window", return_value=window) as selected, \
             mock.patch.object(sidecar, "sway") as sway:
            self.assertEqual(sidecar.point({}, 9, 5, 7), (15, 27))
            selected.assert_called_once()  # One tree lookup, not a second one to focus.
            sway.assert_called_once_with({}, "[con_id=9] focus")
            with self.assertRaises(sidecar.SidecarError):
                sidecar.point({}, 9, 300, 0)

    def test_mcp_launch_uses_argv_without_shell(self):
        args = mcp_server._args_for("computer_launch", {
            "command": ["chromium", "--new-window", "https://example.com"], "wait": 5,
        })
        self.assertEqual(args[-4:], ["--", "chromium", "--new-window", "https://example.com"])

    def test_mcp_rejects_unknown_or_wrong_type(self):
        for arguments in ({"window": 1, "x": 0, "y": 0, "extra": 1},
                          {"window": True, "x": 0, "y": 0}):
            with self.assertRaises(ValueError):
                mcp_server.validate_arguments("computer_click", arguments)
        with self.assertRaises(ValueError):
            mcp_server.validate_arguments("computer_launch", {"command": []})

    def test_modifier_key_is_one_wtype_invocation(self):
        self.assertEqual(sidecar.key_argv("Ctrl+Shift+t"),
                         ["wtype", "-M", "ctrl", "-M", "shift", "-k", "t", "-m", "shift", "-m", "ctrl"])

    def test_mcp_protocol_lists_tools(self):
        reply = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        names = {tool["name"] for tool in reply["result"]["tools"]}
        self.assertIn("computer_screenshot", names)
        self.assertIn("computer_click", names)

    def test_cli_parses_positionals_options_and_separator(self):
        name, args = sidecar.parse(["click", "5", "10", "20", "--button=right"])
        self.assertEqual((name, args.window, args.x, args.y, args.button), ("click", 5, 10, 20, "right"))
        _, args = sidecar.parse(["type", "5", "--", "--help"])
        self.assertEqual(args.text, "--help")
        _, args = sidecar.parse(["launch", "--wait", "2", "--", "chromium", "--new-window"])
        self.assertEqual((args.wait, args.argv), (2.0, ["chromium", "--new-window"]))
        _, args = sidecar.parse(["close", "7", "--force"])
        self.assertEqual((args.window, args.force, args.wait), (7, True, 2.0))
        for argv in (["click", "5", "10"], ["scroll", "1", "0", "0", "sideways"], ["bogus"], ["start", "--width"]):
            with self.assertRaises(sidecar.SidecarError):
                sidecar.parse(argv)
        with self.assertRaises(sidecar.Usage):
            sidecar.parse(["--help"])

    def test_cli_errors_are_json(self):
        code, output = sidecar.execute(["click", "x", "1", "2"])
        self.assertEqual(code, 2)
        self.assertFalse(output["ok"])

    def test_sway_ipc_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "sway.sock")
            server = socket.socket(socket.AF_UNIX)
            server.bind(path)
            server.listen(1)
            received = {}

            def reply():
                connection, _ = server.accept()
                with connection:
                    header = sidecar.receive(connection, 14)
                    length, kind = struct.unpack("=II", header[6:])
                    received.update(magic=header[:6], kind=kind, payload=sidecar.receive(connection, length))
                    body = json.dumps([{"success": False, "error": "No matching node"}]).encode()
                    connection.sendall(b"i3-ipc" + struct.pack("=II", len(body), kind) + body)

            thread = threading.Thread(target=reply)
            thread.start()
            with self.assertRaisesRegex(sidecar.SidecarError, "No matching node"):
                sidecar.sway({"socket": path}, "[con_id=1] focus")
            thread.join()
            server.close()
        self.assertEqual(received, {"magic": b"i3-ipc", "kind": 0, "payload": b"[con_id=1] focus"})

    def test_wtype_restores_seat_keyboard_even_on_failure(self):
        failed = mock.Mock(returncode=1, stderr="boom")
        with mock.patch.object(sidecar.subprocess, "run", return_value=failed), \
             mock.patch.object(sidecar, "sway") as sway, \
             mock.patch.object(sidecar, "sidecar_env", return_value={}):
            with self.assertRaisesRegex(sidecar.SidecarError, "boom"):
                sidecar.wtype({}, ["wtype", "x"], 1, "Typing failed")
        sway.assert_called_once_with({}, "seat seat0 fallback true")  # via restore_keyboard

    def test_process_session_reads_live_processes(self):
        self.assertEqual(sidecar.process_session(os.getpid()), os.getsid(0))
        self.assertIsNone(sidecar.process_session(2 ** 22 + 1))

    def test_mcp_close_tools_map_to_cli(self):
        self.assertEqual(mcp_server._args_for("computer_close", {"window": 4, "force": True, "wait": 1}),
                         ["close", "4", "--wait", "1", "--force"])
        self.assertEqual(mcp_server._args_for("computer_close_all", {}), ["close-all"])
        self.assertEqual(mcp_server._args_for("computer_type", {"window": 4, "text": "--help"}),
                         ["type", "4", "--", "--help"])
        with self.assertRaises(ValueError):
            mcp_server.validate_arguments("computer_close", {"window": 4, "force": "yes"})

    def test_action_screenshot_captures_window_or_desktop(self):
        window = {"id": 5, "rect": {"x": 0, "y": 0, "width": 10, "height": 10}}
        action = sidecar.and_screenshot(lambda args: {"ok": True, "window": 5})
        args = sidecar.parse(["key", "5", "Return", "--screenshot", "--settle", "0"])[1]
        for found, expected in ((window, window), (None, None)):  # None: the action closed the window.
            with mock.patch.object(sidecar, "session", return_value={}), \
                 mock.patch.object(sidecar, "find_window", return_value=found), \
                 mock.patch.object(sidecar, "grab", return_value={"path": "/x.png"}) as grab:
                self.assertEqual(action(args)["screenshot"], {"path": "/x.png"})
            self.assertIs(grab.call_args.args[1], expected)
        with self.assertRaises(sidecar.SidecarError):
            action(sidecar.parse(["key", "5", "a", "--settle", "11"])[1])

    def test_mcp_action_screenshot_options_precede_separator(self):
        self.assertEqual(mcp_server._args_for("computer_type", {"window": 1, "text": "hi", "screenshot": True, "settle": 0.5}),
                         ["type", "--screenshot", "--settle", "0.5", "1", "--", "hi"])
        data = {"ok": True, "screenshot": {"path": "/unused.png"}}
        with mock.patch.object(sidecar, "execute", return_value=(0, data)), \
             mock.patch("builtins.open", mock.mock_open(read_data=b"png")):
            reply = mcp_server.call_tool("computer_key", {"window": 1, "key": "a", "screenshot": True})
        self.assertEqual([part["type"] for part in reply["content"]], ["text", "image"])

    def test_browser_mcp_passes_extra_playwright_flags(self):
        name, args = sidecar.parse(["browser-mcp", "--profile", "work", "--", "--caps", "devtools"])
        self.assertEqual((name, args.profile, args.fresh, args.idle, args.argv),
                         ("browser-mcp", "work", False, 0.0, ["--caps", "devtools"]))

    def test_profile_lookup_by_name_or_directory(self):
        found = [{"browser": "chromium", "profile": "Default", "name": "Me", "last_used": True},
                 {"browser": "chromium", "profile": "Profile 3", "name": "work", "last_used": False},
                 {"browser": "chrome", "profile": "Profile 3", "name": "work", "last_used": True}]
        with mock.patch.object(profiles, "available", return_value=found):
            self.assertEqual(profiles.resolve(None, "chromium", None)["profile"], "Default")
            self.assertEqual(profiles.resolve(None, "chromium", "WORK")["profile"], "Profile 3")
            self.assertEqual(profiles.resolve(None, None, "default")["name"], "Me")
            with self.assertRaisesRegex(profiles.ProfileError, "ambiguous"):
                profiles.resolve(None, None, "work")
            with self.assertRaisesRegex(profiles.ProfileError, "not found"):
                profiles.resolve(None, None, "nobody")

    def test_profile_is_copied_once_and_minimally(self):
        with tempfile.TemporaryDirectory() as home:
            source = os.path.join(home, "config", "chromium")
            profile = os.path.join(source, "Profile 3")
            files = {"Local State": "{}", "Profile 3/Network/Cookies": "c1", "Profile 3/Preferences": "{}",
                     "Profile 3/Cache/big": "x", "Profile 3/History": "h",
                     "Profile 3/IndexedDB/https_login.example_0/token": "t",
                     "Profile 3/IndexedDB/https_mail.example_0/offline": "m" * 64}
            for name, content in files.items():
                os.makedirs(os.path.dirname(os.path.join(source, name)), exist_ok=True)
                with open(os.path.join(source, name), "w") as file:
                    file.write(content)
            chosen = {"browser": "chromium", "profile": "Profile 3", "name": "work"}
            with mock.patch.object(profiles, "CONFIG_HOME", os.path.join(home, "config")), \
                 mock.patch.object(profiles, "DATA", os.path.join(home, "data")), \
                 mock.patch.object(profiles, "SITE_DATA_LIMIT", 32):
                target = profiles.copy_profile(chosen)
                copied = {os.path.relpath(os.path.join(root, name), target)
                          for root, _, names in os.walk(target) for name in names}
                self.assertEqual(copied, {"Local State", "Profile 3/Network/Cookies", "Profile 3/Preferences",
                                          "Profile 3/IndexedDB/https_login.example_0/token"})
                with open(os.path.join(profile, "Network", "Cookies"), "w") as file:
                    file.write("c2")
                cookies = Path(target, "Profile 3", "Network", "Cookies")
                profiles.copy_profile(chosen)  # Reused: the agent's copy keeps its own state.
                self.assertEqual(cookies.read_text(), "c1")
                profiles.copy_profile(chosen, refresh=True)
                self.assertEqual(cookies.read_text(), "c2")

    def test_playwright_config_keeps_real_keyring_and_file_access(self):
        config = profiles.playwright_config("/usr/bin/chromium", "/copy", "Profile 3",
                                            "--password-store=gnome-libsecret", "/out", 15)
        launch = config["browser"]["launchOptions"]
        self.assertIn("--password-store=basic", launch["ignoreDefaultArgs"])
        self.assertIn("--profile-directory=Profile 3", launch["args"])
        self.assertIn("--password-store=gnome-libsecret", launch["args"])
        self.assertEqual((config["browser"]["userDataDir"], config["timeouts"]["idle"]), ("/copy", 900_000))
        self.assertTrue(config["allowUnrestrictedFileAccess"])
        fresh = profiles.playwright_config("/usr/bin/chromium", None, None, None, "/out", 0)
        self.assertTrue(fresh["browser"]["isolated"])
        self.assertNotIn("userDataDir", fresh["browser"])

    def test_close_all_spares_agent_tools_but_not_their_browsers(self):
        state = {"socket": "/run/sway.sock", "apps": [], "pid": 1}
        # 101: launched app; 102: Playwright MCP; 103: its browser, which rewrote its environment; 104: unrelated.
        environs = {101: b"SWAYSOCK=/run/sway.sock\0", 102: b"SWAYSOCK=/run/sway.sock\0BOWSER_TOOL=1\0",
                    103: b"", 104: b"HOME=/home/me\0"}
        parents = {101: 50, 102: 50, 103: 102, 104: 50}
        real_open = open

        def fake_open(path, *args, **kwargs):
            pid = int(str(path).split("/")[2]) if str(path).startswith("/proc/") else None
            if pid in environs and str(path).endswith("environ"):
                return mock.mock_open(read_data=environs[pid])()
            return real_open(path, *args, **kwargs)

        with mock.patch.object(sidecar.os, "listdir", return_value=["101", "102", "103", "104"]), \
             mock.patch.object(sidecar, "process_status", side_effect=lambda pid: (parents[pid], 7)), \
             mock.patch("builtins.open", fake_open):
            self.assertEqual(sidecar.app_processes(state), {101: 7, 103: 7})

    def test_web_service_shares_one_server_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "web.sock")
            command = json.dumps([sys.executable, "-c", FAKE_MCP])
            daemon = []
            serve = f"import sys, json; sys.path.insert(0, {str(ROOT / 'computer')!r}); import web; " \
                    f"answer, stop = web.stdio_server(json.loads({command!r}), {os.path.join(directory, 'log')!r}); " \
                    f"web.serve({path!r}, answer, 0, on_exit=stop)"
            start = lambda: daemon.append(subprocess.Popen([sys.executable, "-c", serve]))
            try:
                first = web.call(web.connect(path, start, timeout=20), "browser_echo", {"text": "a"})
                second = web.call(web.connect(path, start, timeout=20), "browser_echo", {"text": "b"})
                tools = web.list_tools(web.connect(path, start))
            finally:
                for process in daemon:
                    process.terminate()
                    process.wait(10)
            self.assertEqual(len(daemon), 1)  # The second client reused the running service.
            pids = {part["content"][0]["text"].split(":")[0] for part in (first, second)}
            self.assertEqual(len(pids), 1)
            self.assertEqual([tool["name"] for tool in tools], ["browser_echo"])
            self.assertFalse(os.path.exists(path))  # SIGTERM still ran the cleanup.

    def test_jev_picks_an_element_with_a_none_option(self):
        answer = {"target": {"type": "choice", "choice": "7", "confidence": 0.93,
                             "probabilities": {"7": 0.95, "3": 0.04, "none": 0.01}}}
        with mock.patch.object(jev, "evaluate", return_value=answer) as evaluate:
            number, confidence, top = jev.pick("page", {3: 'button "Jobs"', 7: 'button "Send"'}, "Send button")
        self.assertEqual((number, confidence, top[0]), (7, 0.93, ("7", 0.95)))
        question = evaluate.call_args.args[1]["target"]
        self.assertEqual(set(question["criteria"]), {"3", "7", "none"})
        self.assertEqual(question["instructions"]["target"], "Send button")

    def test_jev_keeps_the_best_word_matches_on_huge_pages(self):
        options = {n: f'link "Page {n}" — in main content' for n in range(600)}
        options[577] = 'link "Ayn Rand" — in main content; further down the page'
        answer = {"target": {"choice": "577", "confidence": 0.9, "probabilities": {"577": 0.9}}}
        with mock.patch.object(jev, "evaluate", return_value=answer) as evaluate:
            jev.pick("page", options, "the Ayn Rand link")
        criteria = evaluate.call_args.args[1]["target"]["criteria"]
        self.assertEqual(len(criteria), jev.MAX_OPTIONS)
        self.assertIn("577", criteria)

    def test_targets_that_are_just_a_name_skip_jev(self):
        elements = {0: 'link "Zain Ikhlaq"', 1: 'div "Zain Ikhlaq 6:11 AM You: hi"', 2: 'button "Send"', 3: 'link "Ayn Rand"'}
        self.assertEqual(browser.exact_name("the Ayn Rand link", elements), 3)
        self.assertEqual(browser.exact_name("the Send button", elements), 2)
        self.assertIsNone(browser.exact_name("Zain Ikhlaq in the conversation list", elements))
        self.assertIsNone(browser.exact_name("the button", elements))
        self.assertIsNone(browser.exact_name("Send", {**elements, 4: 'button "Send"'}))  # Two of them: ask Jev.
        page = {0: 'button "Search"', 1: 'input:search "Search"', 2: 'textarea "Message"', 3: 'button "Menu"'}
        self.assertEqual(browser.exact_name("the Search box", page), 1)  # The kind word picks between them.
        self.assertEqual(browser.exact_name("the Search button", page), 0)
        self.assertEqual(browser.exact_name("the Message box", page), 2)
        self.assertEqual(browser.exact_name("the Menu button", page), 3)  # A name that is itself a kind word.
        self.assertEqual(browser.exact_name("Search", page, fields=True), 1)  # Typing only matches fields.
        self.assertEqual(browser.exact_name("the Write a message box", {5: 'textbox "Write a message…"'}), 5)

    def test_jev_counts_identical_options_as_one_answer(self):
        answer = {"target": {"choice": "15", "confidence": 0.47,
                             "probabilities": {"15": 0.49, "16": 0.14, "3": 0.15, "none": 0.22}}}
        options = {3: 'button "Search"', 15: 'div "Muhammad Ali Mubashir"', 16: 'div "Muhammad Ali Mubashir"'}
        with mock.patch.object(jev, "evaluate", return_value=answer):
            number, confidence, top = jev.pick("page", options, "the conversation with Muhammad")
        self.assertEqual((number, round(confidence, 2), top[0][0]), (15, 0.63, "15"))

    def test_described_targets_resolve_or_stop_when_unsure(self):
        engine = browser.Browser([], {}, "", "", "")
        engine._options = lambda elements, verb: elements
        page = {"title": "Inbox", "url": "https://x", "lines": ["Hello", '[0] textbox "Message"', '[1] button "Send"']}
        with mock.patch.object(engine, "_js", return_value=page), \
             mock.patch.object(jev, "pick", return_value=(1, 0.97, [("1", 0.98)])):
            self.assertEqual(engine._target("the button that sends the message", {}), 1)
            self.assertIn("[1]", engine.notes[-1])
        with mock.patch.object(engine, "_js", return_value=page), mock.patch.object(engine, "_settle"), \
             mock.patch.object(engine, "_wait_for_content") as waited, \
             mock.patch.object(jev, "pick", return_value=(1, 0.31, [("1", 0.4), ("0", 0.35)])) as pick:
            with self.assertRaisesRegex(browser.ActionError, "no confident match"):
                engine._target("the button that sends the message", {})
            waited.assert_called_once()  # It waits once for a page still drawing,
            pick.assert_called_once()  # and doesn't ask again about an unchanged page.
        loading = {"title": "", "url": "https://x", "lines": []}
        with mock.patch.object(engine, "_js", side_effect=[loading, page]), mock.patch.object(engine, "_settle"), \
             mock.patch.object(engine, "_wait_for_content"), \
             mock.patch.object(jev, "pick", return_value=(1, 0.97, [("1", 0.98)])):
            self.assertEqual(engine._target("the button that sends the message", {}), 1)
        self.assertEqual(engine._target("4", {}), 4)  # Numbers never reach Jev.

    def test_jev_options_describe_context_and_fit_the_action(self):
        engine = browser.Browser([], {}, "", "", "")
        facts = [{"context": "item 1 of 9; in list \"Conversations\"; top left of the screen", "text": "Zain Ikhlaq 6:11 AM",
                  "field": False, "select": False, "file": False},
                 {"context": "in form; bottom right of the screen", "text": "", "field": True, "select": False, "file": False}]
        elements = {0: 'div "Zain Ikhlaq 6:11 AM"', 1: 'textbox "Write a message…"'}
        with mock.patch.object(engine, "_js", return_value=facts):
            clicks = engine._options(elements, "click")
            typing = engine._options(elements, "type into")
        self.assertIn('item 1 of 9; in list "Conversations"', clicks[0])
        self.assertEqual(list(typing), [1])  # Typing only considers fields.
        self.assertEqual(browser.purpose({"type": "hi", "into": "the box"}, "the box"), "type into")
        engine.plan, engine.step = [{"click": "Zain"}, {"type": "hi", "into": "the box"}], 1
        self.assertTrue(engine._plan_text().splitlines()[1].startswith("→ "))

    def test_viewer_opens_on_the_callers_desktop_only(self):
        state = {"wayland_display": "wayland-9"}
        with mock.patch.object(sidecar, "which", return_value="/usr/bin/vncviewer"):
            with mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-1", "SECRET_TOKEN": "x"}, clear=True):
                self.assertEqual(sidecar.desktop_env(state), {"WAYLAND_DISPLAY": "wayland-1"})  # No secrets in argv.
            with mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-1", "BOWSER_SHOW": "0"}, clear=True):
                self.assertIsNone(sidecar.desktop_env(state))
            with mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-9"}, clear=True):
                self.assertIsNone(sidecar.desktop_env(state))  # Already inside the sidecar.
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertIsNone(sidecar.desktop_env(state))  # No desktop at all.

    def test_bridge_answers_desktop_tools_itself_and_lists_them(self):
        ours, daemon = socket.socketpair()
        def fake_daemon():
            with daemon, daemon.makefile("rw", encoding="utf-8") as stream:
                for line in stream:
                    message = json.loads(line)
                    result = {"tools": [{"name": "act"}]} if message["method"] == "tools/list" else {"content": [{"text": "browser"}]}
                    stream.write(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}) + "\n")
                    stream.flush()
        threading.Thread(target=fake_daemon, daemon=True).start()
        requests = [{"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "computer_windows", "arguments": {}}},
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "act", "arguments": {}}}]
        local = lambda message: {"jsonrpc": "2.0", "id": message["id"], "result": {"content": [{"text": "desktop"}]}} \
            if message["params"]["name"].startswith("computer_") else None
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO("".join(json.dumps(r) + "\n" for r in requests))), \
             mock.patch.object(sys, "stdout", out):
            web.bridge(lambda: ours, local, [{"name": "computer_windows"}])
        replies = {reply["id"]: reply["result"] for reply in map(json.loads, out.getvalue().splitlines())}
        self.assertEqual([tool["name"] for tool in replies[1]["tools"]], ["act", "computer_windows"])
        self.assertEqual(replies[2]["content"][0]["text"], "desktop")
        self.assertEqual(replies[3]["content"][0]["text"], "browser")

    def test_check_guard_stops_the_batch(self):
        engine = browser.Browser([], {}, "", "", "")
        page = {"title": "Inbox", "url": "https://x", "lines": ["Message sent"]}
        with mock.patch.object(engine, "_js", return_value=page), mock.patch.object(engine, "_settle"), \
             mock.patch.object(jev, "check", return_value=0.12):
            self.assertIn("no (0.12)", engine._do({"check": "Was it sent?"}))
            with self.assertRaisesRegex(browser.ActionError, "answered no"):
                engine._do({"check": "Was it sent?", "expect": True})

    def test_browser_tools_answer_mcp_requests(self):
        answer = tools.answerer(FakeBrowser())
        names = [tool["name"] for tool in answer({"id": 1, "method": "tools/list"})["result"]["tools"]]
        self.assertEqual(names, ["look", "act", "flows", "screenshot", "eval", "tabs"])
        reply = answer({"id": 2, "method": "tools/call", "params": {"name": "act", "arguments": {"actions": [{"click": 1}]}}})
        self.assertIn("0: ok", reply["result"]["content"][0]["text"])
        bad = answer({"id": 3, "method": "tools/call", "params": {"name": "act", "arguments": {"actions": "nope"}}})
        self.assertTrue(bad["result"]["isError"])

    def test_flows_save_with_placeholders_and_replay_by_name(self):
        plan = [{"goto": "https://www.linkedin.com/messaging/"}, {"click": "the conversation with {{person}}"},
                {"type": "{{message}}", "into": "the message box"}, {"click": "the Send button"}]
        with tempfile.TemporaryDirectory() as home, mock.patch.object(flows, "FILE", os.path.join(home, "flows.json")):
            fake = FakeBrowser(picked={1: 'link "Zain Ikhlaq"', 2: 'textbox "Write a message"', 3: 'button "Send"'})
            answer = tools.answerer(fake)
            call = lambda arguments: answer({"id": 1, "method": "tools/call",
                                             "params": {"name": "act", "arguments": arguments}})["result"]
            reply = call({"actions": plan, "with": {"person": "Zain Ikhlaq", "message": "hi"}, "save_as": "linkedin-message"})
            self.assertIn("saved flow 'linkedin-message'", reply["content"][0]["text"])
            self.assertEqual(fake.acted[0][2], {"type": "hi", "into": "the message box"})
            saved = flows.load()["linkedin-message"]
            self.assertEqual(saved["params"], ["message", "person"])
            self.assertNotIn("hint", saved["actions"][1])  # Its target changes with {{person}}.
            self.assertEqual(saved["actions"][3]["hint"], 'button "Send"')
            self.assertNotIn("hint", saved["actions"][2])  # "the message box" doesn't name "Write a message".
            self.assertFalse(flows.names_element("the first repository result", 'link "bowser-js/bowser"'))
            self.assertIn("linkedin-message message=… person=…", flows.listing())
            act = next(tool for tool in tools.listed_tools() if tool["name"] == "act")
            self.assertIn("Saved flows: linkedin-message(message, person)", act["description"])

            call({"actions": [{"flow": "linkedin-message", "with": {"person": "Ali", "message": "yo"}}]})
            self.assertEqual(fake.acted[1][1], {"click": "the conversation with Ali"})
            self.assertEqual(fake.acted[1][3], {"click": "the Send button", "hint": 'button "Send"'})
            self.assertEqual(flows.load()["linkedin-message"]["runs"], 1)

            missing = call({"actions": [{"flow": "linkedin-message", "with": {"person": "Ali"}}]})
            self.assertTrue(missing["isError"])
            self.assertIn("{{message}}", missing["content"][0]["text"])
            numbers = call({"actions": [{"click": 4}], "save_as": "numbered"})
            self.assertTrue(numbers["isError"])
            answer_failing = tools.answerer(FakeBrowser(fail=True))
            answer_failing({"id": 2, "method": "tools/call", "params": {"name": "act", "arguments": {
                "actions": [{"click": "Send"}], "save_as": "broken"}}})
            self.assertNotIn("broken", flows.load())

    def test_saved_hint_skips_jev_when_it_matches_one_element(self):
        engine = browser.Browser([], {}, "", "", "")
        engine._options = lambda elements, verb: elements
        page = {"title": "Inbox", "url": "https://x", "lines": ['[0] textbox "Message"', '[1] button "Send"']}
        with mock.patch.object(engine, "_js", return_value=page), mock.patch.object(jev, "pick") as pick:
            self.assertEqual(engine._target("the button that sends the message", {"hint": 'button "Send"'}), 1)
            pick.assert_not_called()
            pick.return_value = (1, 0.9, [("1", 0.9)])
            engine._target("the button that sends the message", {"hint": 'button "Gone"'})
            pick.assert_called_once()

    def test_mcp_register_edits_client_files_and_keeps_other_servers(self):
        with tempfile.TemporaryDirectory() as home:
            cursor, zed, opencode = (os.path.join(home, name) for name in ("mcp.json", "zed.json", "opencode.json"))
            Path(cursor).write_text(json.dumps({"mcpServers": {"other": {"url": "https://x"}}}))
            Path(zed).write_text('// comments\n{"theme": "One"}')
            Path(opencode).write_text(json.dumps({"mcp": {}}))
            clients = {"cursor": (cursor, "mcpServers", "standard"), "zed": (zed, "context_servers", "standard"),
                       "opencode": (opencode, "mcp", "opencode"), "absent": (os.path.join(home, "no.json"), "x", "standard")}
            with mock.patch.object(register, "JSON_CLIENTS", clients), mock.patch.object(register.shutil, "which", return_value=None):
                outcomes = register.register("bowser", "/bin/bowser-computer", ["browser-mcp", "--profile", "Default"])
                self.assertEqual(register.register("bowser", "/bin/bowser-computer", ["browser-mcp", "--profile", "Default"])["cursor"],
                                 "already registered")
            self.assertEqual((outcomes["cursor"], outcomes["opencode"]), ("registered", "registered"))
            self.assertTrue(outcomes["zed"].startswith("skipped"))  # Comments would be lost.
            self.assertNotIn("absent", outcomes)
            servers = json.loads(Path(cursor).read_text())["mcpServers"]
            self.assertEqual(servers["bowser"], {"command": "/bin/bowser-computer", "args": ["browser-mcp", "--profile", "Default"]})
            self.assertIn("other", servers)
            self.assertEqual(json.loads(Path(opencode).read_text())["mcp"]["bowser"]["command"][0], "/bin/bowser-computer")
            with mock.patch.object(register, "JSON_CLIENTS", clients), mock.patch.object(register.shutil, "which", return_value=None):
                self.assertEqual(register.register("bowser", "", [], remove=True)["cursor"], "removed")
            self.assertNotIn("bowser", json.loads(Path(cursor).read_text())["mcpServers"])

    def test_shortcut_keys_carry_modifiers_and_edit_commands(self):
        sent = []
        engine = browser.Browser([], {}, "", "", "")
        with mock.patch.object(engine, "_input", lambda method, params, **kwargs: sent.append(params)):
            engine._key("Control+a")
            engine._key("Enter")
        self.assertEqual((sent[0]["modifiers"], sent[0]["commands"], sent[0]["text"]), (2, ["selectAll"], ""))
        self.assertEqual((sent[2]["key"], sent[2]["text"], sent[2]["type"]), ("Enter", "\r", "keyDown"))
        with self.assertRaises(browser.ActionError):
            engine._key("Hyper+q")

    def test_web_shorthand_turns_goto_into_an_action(self):
        args = sidecar.parse(["web", "goto", "https://example.com"])[1]
        with mock.patch.object(sidecar, "browser_service", return_value=lambda: None), \
             mock.patch.object(web, "call", return_value={"content": [{"type": "text", "text": "ok"}]}) as call:
            self.assertEqual(sidecar.web_call(args), "ok")
        call.assert_called_once_with(None, "act", {"actions": [{"goto": "https://example.com"}]})

    def test_mcp_calls_sidecar_in_process(self):
        with mock.patch.object(sidecar, "execute", return_value=(0, {"ok": True, "windows": []})) as execute:
            reply = mcp_server.call_tool("computer_windows", {})
        execute.assert_called_once_with(["windows"])
        self.assertFalse(reply["isError"])


if __name__ == "__main__":
    unittest.main()
