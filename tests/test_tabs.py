# SPDX-License-Identifier: GPL-3.0-or-later
"""GTK tab ownership, detach, focus and close behaviour with no cloud clients."""

import os
import tempfile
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
            from gi.repository import Gtk, GLib
        except (ImportError, ValueError):
            raise unittest.SkipTest("GTK 3 unavailable")
        if not Gtk.init_check()[0]:
            raise unittest.SkipTest("GTK cannot open this display")
        # Use an isolated, non-unique GTK application, without a tray service,
        # production bus name, profile, file monitors or cloud connections.
        if __package__:
            from .gtk_fixture import gtk_application
        else:
            from gtk_fixture import gtk_application
        cls.owner = gtk_application()
        cls.context = GLib.MainContext.default()

    def setUp(self):
        from gclsync_app.app import Session
        from gclsync_app.preferences import Options
        from gclsync_app.tabs import Window

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        config = patch.dict(os.environ, XDG_CONFIG_HOME=folder.name)
        config.start()
        self.addCleanup(config.stop)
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

    def test_detaching_from_managed_windows_uses_normal_restore_size(self):
        from gi.repository import Gdk

        for state in (Gdk.WindowState.MAXIMIZED, Gdk.WindowState.TILED, Gdk.WindowState.FULLSCREEN):
            with self.subTest(state=state), patch.object(self.home, "_state", return_value=state), \
                    patch.object(self.home, "get_size", return_value=(1536, 749)):
                child = self.home._new_host()
                self.assertEqual(tuple(child.get_default_size()), (990, 675))
                child.destroy()
        with patch.object(self.home, "_state", return_value=0), \
                patch.object(self.home, "get_size", return_value=(932, 591)):
            child = self.home._new_host()
            self.assertEqual(tuple(child.get_default_size()), (932, 591))
            child.destroy()

    def test_restore_iconified_tab_without_hiding_other_services(self):
        from gi.repository import Gdk
        from gclsync_app.app import Gclsync

        self.home.move_page(self.second.win)
        other = self.second.host
        with (
            patch.object(other, "_state", return_value=Gdk.WindowState.ICONIFIED),
            patch.object(other, "deiconify") as restore,
            patch.object(other, "present_with_time") as present,
            patch.object(self.owner, "get_windows", return_value=[other, self.home]),
        ):
            self.assertIs(Gclsync.preferred_window(self.owner), self.home)
            self.second.present_window()
            restore.assert_called_once()
            present.assert_called_once()
            self.assertTrue(self.home.get_visible())
            self.assertIs(self.home.current, self.first.win)
            self.assertIs(other.current, self.second.win)

    def test_tray_minimises_then_maximises_each_host_once_without_switching_tabs(self):
        from gclsync_app.app import Gclsync
        from contextlib import ExitStack

        self.home.move_page(self.second.win)
        other = self.second.host
        self.first.connected = self.second.connected = self.first.busy = True
        with ExitStack() as scope:
            def watch(host, name):
                return scope.enter_context(patch.object(host, name))

            toggle = lambda: Gclsync.toggle_windows(self.owner)
            calls = {
                w: [watch(w, method) for method in ("iconify", "maximize", "reveal", "is_minimised")]
                for w in (self.home, other)
            }
            for _, _, _, state in calls.values():
                state.return_value = False
            toggle()
            for hide, expand, reveal, state in calls.values():
                hide.assert_called_once()
                expand.assert_not_called()
                reveal.assert_not_called()
                state.return_value = True
            toggle()
            for hide, expand, reveal, _ in calls.values():
                hide.assert_called_once()
                expand.assert_called_once()
                reveal.assert_called_once()
            self.assertIs(self.home.current, self.first.win)
            self.assertIs(other.current, self.second.win)
            self.assertTrue(self.first.connected and self.second.connected and self.first.busy)
            self.assertFalse(self.first.cancel.is_set())

    def test_tray_never_buries_a_modal_dialog(self):
        from gclsync_app.app import Gclsync
        from gi.repository import Gtk

        dialog = Mock()
        with (
            patch.object(self.first, "_modal", 1),
            patch.object(Gtk.Window, "list_toplevels", return_value=[dialog]),
            patch.object(self.home, "iconify") as minimise,
        ):
            Gclsync.toggle_windows(self.owner)
            dialog.present_with_time.assert_called_once()
            minimise.assert_not_called()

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
