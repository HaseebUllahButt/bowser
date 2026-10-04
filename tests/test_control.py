import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "computer"))
import browser
import cdp
import control
import sidecar


class HumanControlTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        patch = mock.patch.object(control, "RUNTIME", directory.name)
        patch.start()
        self.addCleanup(patch.stop)

    def test_resume_does_not_revive_an_old_batch(self):
        generation = control.check()
        control.change(True)
        with self.assertRaisesRegex(control.ControlError, "paused"):
            control.check(generation)
        control.change(False)
        with self.assertRaisesRegex(control.ControlError, "cancelled"):
            control.check(generation)
        control.check()
        self.assertEqual(os.stat(Path(control.RUNTIME, "control.json")).st_mode & 0o777, 0o600)

    def test_corrupt_state_blocks_automation_and_can_be_reset(self):
        Path(control.RUNTIME, "control.json").write_text('[]')
        with self.assertRaises(control.ControlError):
            control.check()
        control.change(False)
        control.check()

    def test_pause_interrupts_wait_and_cancels_later_steps(self):
        engine = browser.Browser([], {}, "", "", "")
        engine.ensure = lambda: None
        engine._where = lambda: None
        waiting = threading.Event()
        original = engine._do
        def perform(action):
            waiting.set()
            return original(action)
        engine._do = mock.Mock(side_effect=perform)
        result = []
        def run():
            result.append(engine.act([{"wait": 10}, {"type": "must not happen"}]))
        thread = threading.Thread(target=run)
        thread.start()
        try:
            self.assertTrue(waiting.wait(2))
            control.change(True)
            thread.join(1)
            self.assertFalse(thread.is_alive())
            self.assertEqual(engine._do.call_count, 1)
            self.assertIn("FAILED", result[0]["results"][0])
            self.assertIsNone(engine.generation)
        finally:
            control.change(True)
            thread.join(2)

    def test_pause_blocks_desktop_input_and_browser_eval(self):
        control.change(True)
        with mock.patch.object(sidecar, "session") as session:
            code, result = sidecar.execute(["click", "1", "2", "3"])
        self.assertEqual(code, 1)
        self.assertIn("paused", result["error"])
        session.assert_not_called()
        engine = browser.Browser([], {}, "", "", "")
        with self.assertRaises(control.ControlError):
            engine.evaluate("document.body.remove()")

    def test_takeover_releases_pressed_mouse_and_key(self):
        engine = browser.Browser([], {}, "", "", "")
        engine.generation = control.check()
        engine._point = lambda _: (10, 10)
        engine._js = lambda *args, **kwargs: None
        events = []
        def request(method, params, **kwargs):
            events.append(params["type"])
            if params["type"] in ("mousePressed", "keyDown"):
                control.change(True)
            reply = mock.Mock(return_value={})
            return reply
        engine.chrome = mock.Mock(request=request)
        with self.assertRaises(control.ControlError):
            engine._click(0)
        self.assertEqual(events[-2:], ["mousePressed", "mouseReleased"])
        control.change(False)
        engine.generation = control.check()
        with self.assertRaises(control.ControlError):
            engine._key("Enter")
        self.assertEqual(events[-2:], ["keyDown", "keyUp"])

    def test_tab_attachment_preserves_manual_picker_and_focus(self):
        engine = browser.Browser([], {}, "", "", "")
        engine.chrome = mock.Mock()
        engine.chrome.send.return_value = {"sessionId": "new"}
        engine.session = "old"
        engine._attach("tab", activate=False)
        methods = [call.args[0] for call in engine.chrome.send.call_args_list]
        self.assertNotIn("Target.activateTarget", methods)
        self.assertNotIn("Page.setInterceptFileChooserDialog", methods)
        self.assertIn("Target.detachFromTarget", methods)

    def test_failed_upload_restores_manual_file_picker(self):
        engine = browser.Browser([], {}, "", "", "")
        engine.chrome = mock.Mock()
        engine._js = mock.Mock(side_effect=[{}, False])
        engine._send = mock.Mock()
        engine._click = mock.Mock(side_effect=control.ControlError("paused"))
        with tempfile.NamedTemporaryFile() as upload:
            with self.assertRaises(control.ControlError):
                engine._upload(0, [upload.name])
        engine.chrome.send.assert_called_once_with("Page.setInterceptFileChooserDialog", {"enabled": False},
                                                  session=None, timeout=2)
        engine.chrome.expect.return_value.cancel.assert_called_once()

    def test_event_wait_can_poll_and_cancel_without_leaking(self):
        chrome = object.__new__(cdp.Chrome)
        chrome.listeners = []
        event = chrome.expect(lambda message: message["method"] == "ready")
        self.assertIsNone(event(0, keep=True))
        self.assertEqual(len(chrome.listeners), 1)
        chrome._dispatch({"method": "ready"})
        self.assertEqual(event(0)["method"], "ready")
        event.cancel()
        self.assertEqual(chrome.listeners, [])

    def test_viewer_explicitly_enables_manual_input(self):
        with mock.patch.object(sidecar, "wayvnc_running", return_value=True), \
             mock.patch.object(sidecar, "viewers", return_value=[]), \
             mock.patch.object(sidecar, "spawn") as spawn:
            sidecar.open_viewer({"vnc_socket": "/tmp/test.sock"})
        argv = spawn.call_args.args[0]
        self.assertIn("-ViewOnly=0", argv)
        self.assertIn("-Shared=1", argv)
        self.assertFalse(any(arg.startswith("-MenuKey") for arg in argv))  # Removed in TigerVNC 1.16.

    def test_show_replaces_legacy_readonly_viewer_without_restarting_apps(self):
        state = {"vnc_socket": "/tmp/test.sock"}
        processes = {111: b"vncviewer\0-ViewOnly=1\0/tmp/test.sock\0"}
        def spawn(argv, *_args):
            processes[222] = b"\0".join(arg.encode() for arg in argv)
            return mock.Mock(pid=222)
        with mock.patch.object(sidecar, "wayvnc_running", return_value=True), \
             mock.patch.object(sidecar, "viewers", side_effect=lambda _: list(processes)), \
             mock.patch.object(sidecar, "cmdline", side_effect=lambda pid: processes.get(pid, b"")), \
             mock.patch.object(sidecar.os, "kill", side_effect=lambda pid, _: processes.pop(pid)) as kill, \
             mock.patch.object(sidecar, "spawn", side_effect=spawn) as launched:
            self.assertEqual(sidecar.open_viewer(state), (222, True))
            self.assertEqual(sidecar.open_viewer(state), (222, False))
            self.assertEqual(kill.call_args.args[0], 111)
            self.assertEqual(launched.call_count, 1)
            self.assertTrue(sidecar.viewer_interactive(222))

    def test_legacy_viewer_flag_spellings(self):
        for flag in (b"-ViewOnly", b"-ViewOnly=1", b"ViewOnly=true", b"-ViewOnly\0yes"):
            with self.subTest(flag=flag), mock.patch.object(sidecar, "cmdline", return_value=b"vncviewer\0" + flag + b"\0"):
                self.assertFalse(sidecar.viewer_interactive(123))
        for flag in (b"-ViewOnly=0", b"-ViewOnly\0false", b"-Shared"):
            with self.subTest(flag=flag), mock.patch.object(sidecar, "cmdline", return_value=b"vncviewer\0" + flag + b"\0"):
                self.assertTrue(sidecar.viewer_interactive(123))

    def test_pause_and_resume_leave_interactive_viewer_open(self):
        with mock.patch.object(sidecar, "which", return_value=None), \
             mock.patch.object(sidecar, "open_viewer") as viewer, \
             mock.patch.object(sidecar.os, "kill") as kill:
            self.assertEqual(sidecar.execute(["pause"])[0], 0)
            self.assertTrue(control.read()["paused"])
            self.assertEqual(sidecar.execute(["resume"])[0], 0)
            self.assertFalse(control.read()["paused"])
            viewer.assert_not_called()
            kill.assert_not_called()
