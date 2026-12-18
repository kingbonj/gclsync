# SPDX-License-Identifier: GPL-3.0-or-later
"""GTK tab ownership, detach, focus and close behaviour with no cloud clients."""

import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


@unittest.skipUnless(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"), "needs GTK")
class TabTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import gi

            gi.require_version("Gtk", "3.0")
            from gi.repository import Gtk, Gio, GLib
        except (ImportError, ValueError):
            raise unittest.SkipTest("GTK 3 unavailable")
        if not Gtk.init_check()[0]:
            raise unittest.SkipTest("GTK cannot open this display")
        # Use an isolated, non-unique GTK application, without a tray service,
        # production bus name, profile, file monitors or cloud connections.
        cls.owner = Gtk.Application.new(None, Gio.ApplicationFlags.NON_UNIQUE)
        cls.owner.register(None)
        cls.context = GLib.MainContext.default()

    def setUp(self):
        from gclsync_app.app import Session
        from gclsync_app.preferences import Options
        from gclsync_app.tabs import Window

        app = self.owner
        app.panel = SimpleNamespace(available=False)
        app.sessions = []
        app.shutdown_all = Mock()
        app._update_panel = Mock()
        app.client_factory = lambda *_: SimpleNamespace(api=None, account=None)
        app.exiting = app.editing = app.invalid_settings = False
        self.home = Window(app)
        self.addCleanup(self.clean_windows)
        for provider in ("google", "onedrive"):
            service = Session()
            service._init_session(app, Options(provider=provider))
            app.sessions.append(service)
            service.present_window(target=self.home)
        self.first, self.second = app.sessions

    def clean_windows(self):
        while self.context.pending():
            self.context.iteration(False)
        for window in self.owner.get_windows():
            window.destroy()
        self.owner.sessions.clear()

    def test_switching_and_background_updates_keep_the_correct_controls(self):
        host, first, second = self.home, self.first, self.second
        self.assertIs(host.current, second.win)
        self.assertIs(second.win.controls.get_toplevel(), host)
        first.message("Only for Google Drive")
        first.render()
        self.assertIs(host.current, second.win)
        self.assertIn("OneDrive", host.get_title())
        self.assertFalse(second.win.warning.get_visible())
        first.present_window()
        self.assertIs(host.current, first.win)
        self.assertIs(first.win.controls.get_toplevel(), host)
        self.assertIsNone(second.win.controls.get_parent())
        self.assertTrue(first.win.warning.get_visible())

    def test_reorder_detach_and_merge_do_not_rebuild_the_page(self):
        host, page = self.home, self.second.win
        book = host.notebook
        book.reorder_child(page, 0)
        self.assertIs(book.get_nth_page(0), page)
        page.query.set_text("keep these search terms")
        host.move_page(page)
        other = page.host
        self.assertIsNot(other, host)
        self.assertIs(host.current, self.first.win)
        self.assertEqual(other.notebook.get_group_name(), book.get_group_name())
        other.move_page(page, host)
        while self.context.pending():
            self.context.iteration(False)
        self.assertNotIn(other, self.owner.get_windows())
        self.assertIs(host.current, page)
        self.assertTrue(book.get_tab_detachable(page))
        self.assertTrue(book.get_tab_reorderable(page))
        self.assertEqual(page.query.get_text(), "keep these search terms")

    def test_modal_dialog_keeps_its_parent_window(self):
        host, page = self.home, self.second.win
        with patch.object(self.first, "_modal", 1):
            host.move_page(page)
            host.close_tab(page)
            self.first.close_window()
        self.assertIs(page.host, host)
        self.assertEqual(host.notebook.get_n_pages(), 2)
        self.owner.shutdown_all.assert_not_called()

    def test_last_visible_window_prompts_even_with_several_tabs(self):
        self.first.connected = True
        with patch.object(self.second, "_dialog", return_value=False) as confirm:
            self.second.close_window()
            confirm.assert_called_once()
            self.assertTrue(self.home.get_visible())
            self.owner.shutdown_all.assert_not_called()
            confirm.return_value = True
            self.second.close_window()
            self.owner.shutdown_all.assert_called_once()

    def test_last_tab_with_a_tray_hides_and_restores_without_disconnect(self):
        self.owner.panel.available = True
        self.second.connected = True
        self.first.win.close_button.clicked()
        self.assertIsNone(self.first.host)
        self.second.win.close_button.clicked()
        self.assertFalse(self.home.get_visible())
        self.assertTrue(self.second.connected)
        self.second.present_window()
        self.first.present_window(target=self.home)
        self.assertTrue(self.home.get_visible())
        self.assertIs(self.home.current, self.first.win)
        self.owner.shutdown_all.assert_not_called()

    def test_another_visible_window_allows_closing_a_busy_window(self):
        self.home.move_page(self.second.win)
        self.second.busy = True
        self.second.close_window()
        self.assertTrue(self.home.get_visible())
        self.assertFalse(self.second.host.get_visible())
        self.assertFalse(self.second.cancel.is_set())
        self.owner.shutdown_all.assert_not_called()
