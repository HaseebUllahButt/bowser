from pathlib import Path
import sys
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "computer"))

import mcp_server
import sidecar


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
        with mock.patch.object(sidecar, "selected_window", return_value=window), \
             mock.patch.object(sidecar, "focus") as focus:
            self.assertEqual(sidecar.point({}, 9, 5, 7), (15, 27))
            focus.assert_called_once()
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


if __name__ == "__main__":
    unittest.main()
