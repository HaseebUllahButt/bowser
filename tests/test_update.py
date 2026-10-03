"""Exercise updates against local Git remotes, without changing the real checkout."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent


class UpdateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.source, self.checkout = self.base / "source", self.base / "installed copy"
        self.source.mkdir()
        self.git(self.source, "init", "-b", "main")
        self.git(self.source, "config", "user.name", "Test")
        self.git(self.source, "config", "user.email", "test@example.invalid")
        (self.source / "bin").mkdir()
        shutil.copy2(ROOT / "update.sh", self.source / "update.sh")
        shutil.copy2(ROOT / "bin/bowser", self.source / "bin/bowser")
        self.write_script("install.sh", '#!/bin/sh\nprintf installed > "$(dirname "$0")/.git/installed"\n')
        self.write_script("bin/bowser-computer", '#!/bin/sh\nprintf \'{"ok": true, "running": false}\\n\'\n')
        self.git(self.source, "add", ".")
        self.git(self.source, "commit", "-m", "initial")
        self.git(self.base, "clone", str(self.source), str(self.checkout))

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()

    def write_script(self, name, content):
        path = self.source / name
        path.write_text(content)
        path.chmod(0o755)

    def update(self, *args):
        return subprocess.run([str(self.checkout / "bin/bowser"), "update", *args],
                              cwd=self.base, capture_output=True, text=True, timeout=10)

    def remote_change(self):
        (self.source / "change.txt").write_text("new release")
        self.git(self.source, "add", ".")
        self.git(self.source, "commit", "-m", "release")

    def test_pull_installs_latest_code_from_any_directory(self):
        self.remote_change()
        result = self.update()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git(self.checkout, "rev-parse", "HEAD"), self.git(self.source, "rev-parse", "HEAD"))
        self.assertTrue((self.checkout / ".git/installed").exists())

    def test_local_changes_are_preserved_and_local_setup_works(self):
        path = self.checkout / "local.txt"
        path.write_text("keep this")
        self.remote_change()
        before = self.git(self.checkout, "rev-parse", "HEAD")
        result = self.update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("local changes", result.stderr)
        self.assertEqual(self.git(self.checkout, "rev-parse", "HEAD"), before)
        self.assertEqual(path.read_text(), "keep this")
        result = self.update("--local")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git(self.checkout, "rev-parse", "HEAD"), before)

    def test_divergence_stops_without_installing_or_rewriting(self):
        self.git(self.checkout, "config", "user.name", "Test")
        self.git(self.checkout, "config", "user.email", "test@example.invalid")
        self.git(self.checkout, "commit", "--allow-empty", "-m", "local work")
        before = self.git(self.checkout, "rev-parse", "HEAD")
        self.remote_change()
        result = self.update()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git(self.checkout, "rev-parse", "HEAD"), before)
        self.assertFalse((self.checkout / ".git/installed").exists())

    def test_doctor_failure_is_not_reported_as_success(self):
        (self.checkout / "bin/bowser-computer").write_text('#!/bin/sh\nprintf \'{"ok": false}\\n\'\n')
        result = self.update("--local")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Bowser updated.", result.stdout)

    def test_missing_upstream_has_actionable_error(self):
        self.git(self.checkout, "branch", "--unset-upstream")
        result = self.update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no upstream", result.stderr)

    def test_installer_failure_stops_the_update(self):
        (self.checkout / "install.sh").write_text("#!/bin/sh\nexit 7\n")
        result = self.update("--local")
        self.assertEqual(result.returncode, 7)
        self.assertNotIn("Bowser updated.", result.stdout)
