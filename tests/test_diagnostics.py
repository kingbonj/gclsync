# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise error recording in isolated state directories and fresh interpreters."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from gclsync_app import __version__, diagnostics


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux log permissions")
class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, {"HOME": tmp.name, "XDG_STATE_HOME": str(self.root / "state")})
        env.start()
        self.addCleanup(env.stop)
        self.log = self.root / "state/gclsync/errors.log"

    def run_child(self, script):
        # Skip system hooks such as Apport to check the default handling in isolation.
        return subprocess.run(
            [sys.executable, "-BS", "-c", "from gclsync_app import diagnostics as d\n" + script],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_install_is_lazy_and_ignores_relative_state_home(self):
        child = self.run_child("d.install(); d.install()")
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertFalse(self.log.parent.exists())
        self.assertEqual(diagnostics.log_path(), self.log)
        for value in ("", "relative"):
            with patch.dict(os.environ, XDG_STATE_HOME=value):
                self.assertEqual(diagnostics.log_path(), self.root / ".local/state/gclsync/errors.log")

    def test_handled_error_keeps_location_without_paths_or_messages(self):
        try:
            raise PermissionError(13, "private-token", "/home/secret/Family Photos.jpg")
        except PermissionError as exc:
            diagnostics.record("transfer", exc)
            diagnostics.record("Downloading text.jpg\nforged", exc)
        self.assertEqual(self.log.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.log.parent.stat().st_mode & 0o777, 0o700)
        text = self.log.read_text()
        self.assertIn(f"Gclsync {__version__}", text)
        self.assertIn("transfer PermissionError errno=13", text)
        self.assertIn("test_handled_error_keeps_location_without_paths_or_messages:", text)
        self.assertIn("unknown PermissionError", text)
        self.assertEqual(len(text.splitlines()), 2)
        self.assertNotRegex(text, r"private-token|/home|secret|\.jpg|forged")

    def test_real_process_thread_and_unraisable_exceptions(self):
        child = self.run_child(
            """import threading
d.install()
d.install()
def work():
    raise RuntimeError("bearer-secret")
t = threading.Thread(target=work, name="private-name")
t.start()
t.join()
class Cleanup:
    def __del__(self):
        raise ValueError("private-email")
Cleanup()
raise KeyError("private-file")
"""
        )
        self.assertEqual(child.returncode, 1, child.stderr)
        text = self.log.read_text()
        self.assertEqual(len(text.splitlines()), 3)
        self.assertIn("thread RuntimeError", text)
        self.assertIn("__main__.work:", text)
        self.assertIn("unraisable ValueError", text)
        self.assertIn("uncaught KeyError", text)
        self.assertNotRegex(text + child.stderr, r"bearer-secret|private-|/home/")

    def test_custom_hooks_and_clean_exit_are_preserved(self):
        child = self.run_child(
            """import sys, threading
sys.excepthook = lambda *args: print("previous")
d.install()
sys.excepthook(ValueError, ValueError(), None)
t = threading.Thread(target=sys.exit)
t.start()
t.join()
"""
        )
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertEqual(child.stdout, "previous\n")
        self.assertEqual(len(self.log.read_text().splitlines()), 1)

    def test_keep_only_one_private_backup(self):
        with patch.object(diagnostics, "_LIMIT", 256):
            for _ in range(24):
                diagnostics.record("sync", RuntimeError())
        self.assertEqual({p.name for p in self.log.parent.iterdir()}, {"errors.log", "errors.log.1"})
        for path in self.log.parent.iterdir():
            self.assertIn("sync RuntimeError", path.read_text())
            self.assertLessEqual(path.stat().st_size, 256)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_unsafe_or_unavailable_log_never_masks_failure(self):
        self.log.parent.mkdir(parents=True)
        target = self.root / "other"
        target.write_text("untouched")
        self.log.symlink_to(target)
        diagnostics.record("transfer", ValueError())
        self.log.unlink()
        os.link(target, self.log)
        diagnostics.record("transfer", ValueError())
        self.assertEqual(target.read_text(), "untouched")
        self.log.unlink()
        self.log.parent.rmdir()
        self.log.parent.symlink_to(self.root, target_is_directory=True)
        diagnostics.record("transfer", ValueError())
        self.assertFalse((self.root / "errors.log").exists())
        with patch.object(diagnostics, "_append", side_effect=OSError("disk full")):
            diagnostics.record("transfer", ValueError())
