# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the real idle/worker transitions with local stand-ins for dialogs and GitHub."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch


@unittest.skipUnless(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"), "needs GTK")
class UpdateControls(unittest.TestCase):
    def setUp(self):
        try:
            import gi

            gi.require_version("Gtk", "3.0")
            from gi.repository import GLib, Gtk
        except (ImportError, ValueError):
            self.skipTest("requires GTK 3")
        if not Gtk.init_check()[0]:
            self.skipTest("GTK cannot open this display")
        from gclsync_app.app import Gclsync
        from gclsync_app import updates

        self.GLib, self.Gtk = GLib, Gtk
        self.updates = updates
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        profile = patch.dict(os.environ, XDG_CONFIG_HOME=self.tmp.name, XDG_STATE_HOME=self.tmp.name)
        profile.start()
        self.addCleanup(profile.stop)
        self.a = Gclsync(True)
        self.a.win = Mock()
        self.a._dialog = Mock(return_value=False)
        self.a.client.discover = Mock(side_effect=AssertionError("No cloud connection expected"))
        self.a.tray = Mock()
        self.a.use_xapp = True
        self.a.update()

    def wait(self):
        deadline = time.monotonic() + 4
        context = self.GLib.MainContext.default()
        while self.a.busy and time.monotonic() < deadline:
            context.iteration(False)
            time.sleep(0.01)
        self.assertFalse(self.a.busy)
        self.assertFalse(self.a.connected)
        self.a.client.discover.assert_not_called()

    def test_check_from_tray_while_disconnected_and_retry(self):
        a = self.a
        with patch.object(
            self.updates, "check", side_effect=[self.updates.UpdateError("offline"), None]
        ) as check:
            tray = next(
                item for item in a.tray_menu.get_children() if item.get_label() == "Check for updates…"
            )
            self.assertFalse(check.called)
            tray.activate()
            self.wait()
            self.assertIn("offline", a.error)
            self.assertTrue(a.retries)
            a.retry_transfer()
            self.wait()
            self.assertFalse(a.retries)
            self.assertFalse(a.error)
            self.assertEqual(check.call_count, 2)
            self.assertIn("No newer", a.status)

    def test_download_prompt_and_selected_destination(self):
        a = self.a
        release = self.updates.Release(
            "1.2.3", "gclsync_1.2.3_all.deb", 1234, "https://example.invalid", "a" * 64
        )
        path = Path(self.tmp.name) / release.filename
        with (
            patch.object(self.updates, "check", return_value=release),
            patch.object(self.updates, "download", return_value=path) as download,
            patch.object(self.Gtk.FileChooserNative, "new") as chooser,
        ):
            a.check_updates()
            self.wait()
            chooser.assert_not_called()
            download.assert_not_called()
            a._dialog.side_effect = [True, False]
            a._run_modal = Mock(return_value=self.Gtk.ResponseType.ACCEPT)
            chooser.return_value.get_filename.return_value = self.tmp.name
            a.check_updates()
            self.wait()
            self.assertEqual(download.call_args.args[:2], (release, path))
            self.assertEqual(a.status, "Verified " + release.filename)
            self.assertFalse(a.error)
