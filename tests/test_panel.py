# SPDX-License-Identifier: GPL-3.0-or-later
"""Desktop lifecycle checks with the real GTK widgets and no cloud accounts."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch


@unittest.skipUnless(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"), "needs GTK")
class PanelTests(unittest.TestCase):
    def setUp(self):
        try:
            import gi

            gi.require_version("Gtk", "3.0")
            from gi.repository import Gtk
        except (ImportError, ValueError):
            self.skipTest("requires GTK 3")
        if not Gtk.init_check()[0]:
            self.skipTest("GTK cannot open this display")
        from gclsync_app import panel
        from gclsync_app.app import Gclsync

        self.panel = panel
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name, "gclsync/errors.log")
        profile = patch.dict(os.environ, XDG_CONFIG_HOME=tmp.name, XDG_STATE_HOME=tmp.name)
        profile.start()
        self.addCleanup(profile.stop)
        self.a = a = Gclsync(True)
        a.panel = panel.Panel(a)
        a.quit = Mock()
        a.present_window = Mock()
        a.shutdown = Mock()
        a._dialog = Mock()
        self.addCleanup(a._stop_tray_timers)
        self.addCleanup(a.panel.close)

    def test_no_host_exits_only_if_the_app_is_inactive_and_hidden(self):
        a = self.a
        a.panel._no_host()
        a.quit.assert_called_once()
        a.quit.reset_mock()
        a.win = Mock()
        a.host.get_visible.return_value = True
        a.panel._no_host()
        a.present_window.assert_not_called()
        a.host.get_visible.return_value = False
        a.connected = True
        a.panel._no_host()
        a.present_window.assert_called_once()
        a.quit.assert_not_called()

    def test_window_only_close_asks_before_abandoning_work(self):
        a = self.a
        a.win = Mock()
        a.host.has_dialog.return_value = False
        a.busy = True
        a._dialog.return_value = False
        self.assertTrue(a.close_window())
        a._dialog.assert_called_once()
        a.shutdown.assert_not_called()
        a.host.hide.assert_not_called()
        a._dialog.return_value = True
        a.close_window()
        a.shutdown.assert_called_once()
        a.shutdown.reset_mock()
        a.panel.available = True
        a.close_window()
        a.host.hide.assert_called_once()
        a.shutdown.assert_not_called()
        a.busy = a.panel.available = False
        a._dialog.reset_mock()
        a.close_window()
        a._dialog.assert_not_called()
        a.shutdown.assert_called_once()

    def test_wayland_does_not_create_a_legacy_tray(self):
        a, panel = self.a, self.panel
        with (
            patch.object(panel.Gdk.Display, "get_default", return_value=object()),
            patch.object(panel.Gtk, "StatusIcon") as legacy,
            patch.object(panel, "_indicator_module", return_value=None) as loader,
        ):
            a.panel._set_host(False)
            loader.assert_not_called()
            a.panel._set_host(True)
            loader.assert_called_once()
            legacy.assert_not_called()
            self.assertIsNone(a.tray)

    def test_status_notifier_menu_and_progress_survive_host_changes(self):
        a, panel = self.a, self.panel
        module = Mock()
        indicator = module.Indicator.new.return_value
        with patch.object(panel, "_indicator_module", return_value=module):
            a.panel._set_host(True)
            self.assertFalse(a.panel.available)
            self.assertTrue(a.panel.grace)
            connected = indicator.connect.call_args.args[1]
            connected(indicator, True)
            self.assertTrue(a.panel.available)
            self.assertFalse(a.panel.grace)
            self.assertFalse(a.tray.status.get_sensitive())
            self.assertIn("Disconnected", a.tray.status.get_label())
            a.busy = True
            a._operation = "Downloading A & B <v2>.txt"
            a._tick(a.serial, "Downloading", 5, 10)
            menu = a.tray_menu
            a._tick(a.serial, "Downloading", 9, 10)
            self.assertIs(menu, a.tray_menu)
            self.assertIn("90%", a.tray.status.get_label())
            self.assertIn(a._operation, a.tray.status.get_label())
            indicator.set_title.assert_called_with(a._last_tooltip)
            self.assertEqual(indicator.set_icon_full.call_args.args[1], "")
            a.panel._set_host(False)
            self.assertFalse(a.panel.available)
            self.assertFalse(a._rotation_source)
            self.assertTrue(a.panel.grace)
            a.panel._set_host(True)
            self.assertTrue(a.panel.available)
            self.assertFalse(a.panel.grace)
            module.Indicator.new.assert_called_once()
            a.panel.close()
            indicator.set_status.assert_called_with(module.IndicatorStatus.PASSIVE)

    def test_task_and_render_errors_are_private_and_cancel_is_quiet(self):
        a = self.a
        a._folder = Mock()
        a._dialog.return_value = True
        a.error_log()
        a._folder.assert_not_called()
        self.assertFalse(self.log.exists())
        a.cancel.set()
        a._finish("Private.txt", None, RuntimeError("secret"), None, False, False, None, None)
        self.assertFalse(self.log.exists())
        a.cancel.clear()
        a._finish("Private.txt", None, RuntimeError("secret"), None, False, False, None, "upload")
        a._finish("Private.txt", None, None, Mock(side_effect=ValueError("secret")),
                  False, False, None, None)
        text = self.log.read_text()
        self.assertIn("upload RuntimeError", text)
        self.assertIn("display-result ValueError", text)
        self.assertNotIn("Private.txt", text)
        self.assertNotIn("secret", text)
        a.error_log()
        a._folder.assert_called_once_with(self.log.parent)
