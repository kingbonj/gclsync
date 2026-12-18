# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise tray motion and hover text with a GTK loop and no remote accounts."""

import os
from pathlib import Path
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import Mock, patch

from gclsync_app import themes


@unittest.skipUnless(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"), "needs GTK")
class TrayAnimationTests(unittest.TestCase):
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

        self.loop = GLib.MainContext.default()
        self.settings = Gtk.Settings.get_default()
        key = "gtk-enable-animations"
        self.addCleanup(self.settings.set_property, key, self.settings.get_property(key))
        self.settings.set_property(key, True)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}):
            self.app = Gclsync(tray_only=True)
        self.app.tray = Mock()
        self.app.use_xapp = True
        self.app.update()
        self.addCleanup(self.app._stop_tray_timers)

    def advance_until(self, condition):
        deadline = time.monotonic() + 3
        while not condition() and time.monotonic() < deadline:
            self.loop.iteration(False)
            time.sleep(0.005)
        self.assertTrue(condition())

    def test_idle_disconnected_and_error_tooltips_ignore_old_footer(self):
        a = self.app
        tooltip = a.tray.set_tooltip_text
        tooltip.assert_called_once_with("Gclsync · Disconnected\nGoogle Drive")
        a.connected = True
        a.status = "Saved previous-file.pdf"
        a.update()
        tooltip.assert_called_with("Gclsync · Idle\nConnected to Google Drive")
        a.update()
        self.assertEqual(tooltip.call_count, 2)
        a.message("Can't open <draft> & notes.pdf")
        self.assertIn("Needs attention", tooltip.call_args.args[0])
        self.assertIn("&lt;draft&gt; &amp; notes.pdf", tooltip.call_args.args[0])
        a.message("Downloading " + "a" * 80 + ".pdf failed · The server stopped responding.")
        self.assertIn(".pdf failed\nThe server stopped responding.", tooltip.call_args.args[0])
        a.connected = False
        a.message("")
        tooltip.assert_called_with("Gclsync · Disconnected\nGoogle Drive")

    def test_live_operation_progress_and_escaping(self):
        a = self.app
        a.connected = True
        a.error = "An earlier error"
        a.busy = True
        a.serial = 2
        a._operation = "Downloading R&D <draft>.pdf"
        a._tick(2, "Downloading", 632000, 1245532)
        tooltip = a.tray.set_tooltip_text
        tooltip.assert_called_with(
            "Gclsync · Working\nDownloading R&amp;D &lt;draft&gt;.pdf\n51% · 632.0 KB of 1.2 MB"
        )
        menu = a.tray_menu
        a._tick(2, "Downloading", 900000, 1245532)
        self.assertIn("72%", tooltip.call_args.args[0])
        self.assertIs(a.tray_menu, menu)
        old = tooltip.call_count
        a._tick(1, "Downloading stale.pdf", 1, 1)
        self.assertEqual(tooltip.call_count, old)
        a._last_activity = time.monotonic() - 15
        a._watch_stall()
        self.assertIn("Waiting\nDownloading R&amp;D", tooltip.call_args.args[0])
        a.cancel_task()
        self.assertIn("Cancelling\nDownloading R&amp;D", tooltip.call_args.args[0])
        a.disable()
        tooltip.assert_called_with("Gclsync · Disconnecting\nGoogle Drive")

    def test_batch_filename_survives_fast_generic_ticks_and_gtk_plain_text(self):
        a = self.app
        a.use_xapp = False
        a.busy = True
        a._progress("Uploading 1 of 2 · first.txt")
        a._progress("Uploading", 4, 4)
        a._progress("Uploading 2 of 2 · notes & <draft>\nfile.txt")
        a._progress("Uploading", 500, 1000)
        self.advance_until(lambda: a.done == 500)
        a.tray.set_tooltip_text.assert_called_with(
            "Gclsync · Working\nUploading 2 of 2 · notes & <draft> file.txt\n50% · 500 B of 1.0 KB"
        )
        a._tick(a.serial, "Downloading " + "x" * 200 + ".zip", 4096, 0)
        text = a.tray.set_tooltip_text.call_args.args[0]
        self.assertIn(".zip\n4.1 KB", text)
        self.assertNotIn("%", text)
        self.assertLessEqual(max(map(len, text.splitlines())), 64)

    def test_progress_menu_wait_resume_and_cancel(self):
        a = self.app
        self.assertFalse(a._rotation_source)
        a.busy = True
        a.update()
        first = a._rotation_source
        menu = a.tray_menu
        self.assertTrue(first)
        self.advance_until(lambda: a._rotation_index >= 2)
        frames = themes.busy_frames(a.theme, a.dark)
        calls = a.tray.set_icon_name.call_args_list
        self.assertEqual([Path(c.args[0]) for c in calls[1:4]], list(frames[:3]))
        for done in range(10):
            a._tick(a.serial, "Syncing", done, 10)
        self.assertEqual(a._rotation_source, first)
        self.assertIs(a.tray_menu, menu)
        self.assertEqual(a.tray.set_secondary_menu.call_count, 2)
        a._last_activity = time.monotonic() - 15
        a._watch_stall()
        self.assertFalse(a._rotation_source)
        self.assertIsNone(self.loop.find_source_by_id(first))
        self.assertEqual(Path(calls[-1].args[0]).name, "waiting.svg")
        a._tick(a.serial, "Resumed", 9, 10)
        self.addCleanup(self.loop.find_source_by_id(a._stall_source).destroy)
        self.assertTrue(a._rotation_source)
        self.advance_until(lambda: a._rotation_index > 0)
        a.cancel_task()
        self.assertFalse(a._rotation_source)
        self.assertEqual(Path(calls[-1].args[0]).name, "waiting.svg")

    def test_local_operation_and_next_job_share_no_idle_timer(self):
        a = self.app
        a.use_xapp = False
        for title in ("Updating offline files", "Preparing links for Nemo"):
            done = Event()
            a.submit(title, lambda: done.wait(3), quiet=True)
            try:
                self.advance_until(lambda: a._rotation_index > 0)
                source = a._rotation_source
                icon = a.tray.set_from_gicon.call_args.args[0]
                self.assertEqual(Path(icon.get_file().get_path()).name, "busy-01.svg")
            finally:
                done.set()
            self.advance_until(lambda: not a.busy)
            self.assertFalse(a._rotation_source)
            self.assertIsNone(self.loop.find_source_by_id(source))
            icon = a.tray.set_from_gicon.call_args.args[0]
            self.assertEqual(Path(icon.get_file().get_path()).name, "off.svg")

    def test_disable_stops_immediately_and_reduced_motion_keeps_busy_badge(self):
        a = self.app
        a.busy = True
        a.update()
        source = a._rotation_source
        self.assertTrue(source)
        a.disable()
        self.assertFalse(a._rotation_source)
        self.assertIsNone(self.loop.find_source_by_id(source))
        self.assertTrue(a._disconnect_icon_source)
        self.advance_until(lambda: not a._disconnect_icon_source)
        self.assertEqual(Path(a.tray.set_icon_name.call_args.args[0]).name, "waiting.svg")
        a.busy = a.stopping = False
        a.cancel.clear()
        a.update()
        self.settings.set_property("gtk-enable-animations", False)
        a.busy = True
        a.update()
        self.assertFalse(a._rotation_source)
        self.assertEqual(Path(a.tray.set_icon_name.call_args.args[0]).name, "busy.svg")

    def test_fast_disconnect_updates_text_without_flashing_a_waiting_icon(self):
        a = self.app
        a.connected = True
        a.update()
        a.tray.set_icon_name.reset_mock()
        a.client.disconnect = Mock(return_value=[])
        a.disable()
        self.assertIn("Disconnecting", a._last_tooltip)
        source = a._disconnect_icon_source
        self.assertTrue(source)
        self.advance_until(lambda: not a.stopping)
        self.assertIsNone(self.loop.find_source_by_id(source))
        self.assertFalse(a._disconnect_icon_source)
        self.assertIn("Disconnected", a._last_tooltip)
        a.tray.set_icon_name.assert_called_once_with(str(themes.tray_icon(a.theme, a.dark, "off")))
