# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the GTK file views with metadata fixtures and no cloud credentials."""

import os
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


@unittest.skipUnless(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"), "needs GTK")
class FileViewFixture:
    """An isolated service page shared with the multi-selection tests."""

    @classmethod
    def setUpClass(cls):
        try:
            import gi

            gi.require_version("Gtk", "3.0")
            gi.require_version("Gdk", "3.0")
            from gi.repository import Gdk, GLib, Gtk
        except (ImportError, ValueError):
            raise unittest.SkipTest("GTK 3 unavailable")
        if not Gtk.init_check()[0]:
            raise unittest.SkipTest("GTK cannot open this display")
        cls.Gtk, cls.Gdk, cls.GLib = Gtk, Gdk, GLib
        if __package__:
            from .gtk_fixture import gtk_application
        else:
            from gtk_fixture import gtk_application
        cls.owner = gtk_application()

    def setUp(self):
        from gclsync_app import network
        from gclsync_app.app import Session
        from gclsync_app.client import FOLDER
        from gclsync_app.preferences import Options
        from gclsync_app.tabs import Window

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        profile = patch.dict(os.environ, XDG_CONFIG_HOME=tmp.name, XDG_STATE_HOME=tmp.name)
        profile.start()
        self.addCleanup(profile.stop)
        # Even a thumbnail request would be a regression. Never start a real worker.
        transport = patch.object(network, "request", side_effect=AssertionError("unexpected HTTP"))
        http = transport.start()
        self.addCleanup(transport.stop)
        self.addCleanup(http.assert_not_called)
        app = self.owner
        app.panel = SimpleNamespace(available=False)
        app.sessions = []
        app._update_panel = Mock()
        app.client_factory = lambda *_: SimpleNamespace(api=None, account=None)
        app.exiting = app.editing = app.invalid_settings = False
        self.home = Window(app)
        self.addCleanup(self.clean_windows)
        self.session = Session()
        self.session._init_session(app, Options())
        app.sessions.append(self.session)
        self.session.connected = True
        self.session.view = "folder"
        self.session.items = [
            {"id": "dir", "name": "Photos", "mimeType": FOLDER},
            {"id": "a", "name": "Same.jpg", "mimeType": "image/jpeg", "size": "4100"},
            {"id": "b", "name": "Same.jpg", "mimeType": "image/jpeg", "starred": True},
        ]
        self.session.present_window(target=self.home)
        self.page = self.session.win

    def clean_windows(self):
        for window in self.owner.get_windows():
            window.destroy()
        self.owner.sessions.clear()
        context = self.GLib.MainContext.default()
        while context.pending():
            context.iteration(False)

    def layout_frame(self):
        # Wait for an actual GTK layout pass before measuring allocations.
        loop = self.GLib.MainLoop()
        window = self.page.host
        clock = window.get_frame_clock()
        timer = self.GLib.timeout_add(2000, lambda: loop.quit())
        signal = clock.connect("after-paint", lambda *_: loop.quit())
        try:
            window.queue_resize()
            window.queue_draw()
            loop.run()
        finally:
            clock.disconnect(signal)
        self.assertTrue(self.GLib.source_remove(timer), "window did not complete a frame")


class FileViewTests(FileViewFixture, unittest.TestCase):
    def widths(self):
        page = self.page
        # The body may reserve a scrollbar during layout. Give GTK time to
        # apply the corresponding header margin before measuring both sides.
        for _ in range(6):
            self.layout_frame()
            if page.headers.get_allocated_width() == page.rows.get_allocated_width():
                break
        headers = [label for label in page.columns.labels if label.get_visible()]
        for row in page.rows.get_children():
            self.assertEqual(len(row.cells), len(headers))
            for cell, header in zip(row.cells, headers):
                self.assertGreater(cell.get_allocated_width(), 1)
                self.assertAlmostEqual(
                    cell.translate_coordinates(page, 0, 0)[0],
                    header.translate_coordinates(page, 0, 0)[0],
                    delta=1,
                )
                self.assertAlmostEqual(
                    cell.get_allocated_width(), header.get_allocated_width(), delta=1
                )
        return [label.get_allocated_width() for label in headers]

    def test_resizing_realigns_every_row_and_clamps_extreme_drags(self):
        page = self.page
        default = self.widths()
        self.assertEqual(len(default), 4)
        for index in range(3):
            with self.subTest(divider=index):
                page.columns.resize(index, -18)
                resized = self.widths()
                self.assertNotEqual(resized[index], default[index])
                page.columns.resize(index, 10000)
                bounded = self.widths()
                self.assertLessEqual(sum(bounded), page.get_allocated_width())
                page.columns.reset()
                self.assertEqual(self.widths(), default)

    def test_wide_columns_scroll_with_rows_and_the_header_is_not_a_drop_target(self):
        page = self.page
        page.scroll.set_overlay_scrolling(False)
        self.session.items.extend(dict(self.session.items[0], id=str(i)) for i in range(32))
        self.session.render()
        self.widths()
        page.columns.set_widths(page.columns.MAXIMUM)
        self.widths()
        horizontal = page.listpane.get_child_by_name("list").get_hadjustment()
        horizontal.set_value(100)
        page.scroll.get_vadjustment().set_value(250)
        self.assertEqual(self.widths()[1:], list(page.columns.MAXIMUM))
        self.assertIsNone(page.drop_row(60, 16))
        hit = page.drop_row(60, page.headers.get_allocated_height() + 12)
        self.assertIsNotNone(hit)
        self.assertGreater(hit.get_index(), 0)

    def test_keyboard_resize_and_reset_follow_the_same_limits(self):
        default = self.widths()
        handle = self.page.columns.handles[0]
        self.assertTrue(handle.get_can_focus())
        key = self.Gdk.Event.new(self.Gdk.EventType.KEY_PRESS)
        key.keyval = self.Gdk.KEY_Left
        self.assertTrue(handle.emit("key-press-event", key))
        self.assertNotEqual(self.widths()[0], default[0])
        key.keyval = self.Gdk.KEY_Home
        self.assertTrue(handle.emit("key-press-event", key))
        self.assertEqual(self.widths(), default)

    def test_selection_survives_view_changes_even_with_duplicate_names(self):
        page = self.page
        self.assertEqual(page.layout, "list")
        page.rows.select_row(page.rows.get_row_at_index(2))
        page.grid_button.clicked()
        self.assertEqual(page.listpane.get_visible_child_name(), "grid")
        self.assertEqual([c.item["id"] for c in page.grid.get_selected_children()], ["b"])
        self.assertFalse(page.headers.get_visible())
        # MULTIPLE selection adds to the previous selection by default.
        page.grid.unselect_all()
        page.grid.select_child(page.grid.get_child_at_index(1))
        page.list_button.clicked()
        self.assertEqual(page.listpane.get_visible_child_name(), "list")
        self.assertEqual([row.item["id"] for row in page.rows.get_selected_rows()], ["a"])
        self.assertTrue(page.headers.get_visible())

    def test_grid_actions_and_drop_target_follow_the_tile_under_the_pointer(self):
        page = self.page
        page.set_layout("grid")
        self.layout_frame()
        children = page.grid.get_children()
        self.assertEqual(len(children), 3)
        for child in children:
            x, y = child.translate_coordinates(
                page.listpane, child.get_allocated_width() // 2, child.get_allocated_height() // 2
            )
            self.assertIs(page.drop_row(x, y), child)
        with patch.object(self.session, "open_item") as opened:
            page.grid.emit("child-activated", children[0])
            opened.assert_called_once_with(self.session.items[0])
        page.grid.select_child(children[2])
        with (
            patch.object(self.session, "file_actions", return_value=[("Test", None)]) as actions,
            patch.object(page, "show_menu") as menu,
        ):
            self.assertTrue(page.grid.emit("popup-menu"))
            actions.assert_called_once_with(self.session.items[2])
            menu.assert_called_once()

    def test_layout_is_local_to_each_tab_and_survives_reparenting(self):
        from gclsync_app.app import Session
        from gclsync_app.preferences import Options

        page = self.page
        self.layout_frame()
        page.columns.resize(0, -30)
        resized = self.widths()
        page.set_layout("grid")
        other = Session()
        other._init_session(self.owner, Options(provider="onedrive"))
        self.owner.sessions.append(other)
        other.present_window(target=self.home)
        self.assertEqual(other.win.layout, "list")
        self.home.move_page(page)
        self.assertIsNot(page.host, self.home)
        self.assertEqual(page.layout, "grid")
        page.host.move_page(page, self.home)
        self.assertIs(self.home.current, page)
        self.assertEqual(page.layout, "grid")
        page.set_layout("list")
        self.assertEqual(self.widths()[1:], resized[1:])

    def test_drag_saves_only_on_release_and_a_new_page_restores_the_service(self):
        from gclsync_app import preferences
        from gclsync_app.app import Session

        page = self.page
        self.layout_frame()
        handle = page.columns.handles[1]
        press = self.Gdk.Event.new(self.Gdk.EventType.BUTTON_PRESS)
        press.button, press.x_root = 1, 180
        motion = self.Gdk.Event.new(self.Gdk.EventType.MOTION_NOTIFY)
        release = self.Gdk.Event.new(self.Gdk.EventType.BUTTON_RELEASE)
        release.button, release.x_root = 1, 200
        with patch.object(preferences, "save_view", wraps=preferences.save_view) as save:
            self.assertTrue(handle.emit("button-press-event", press))
            for x in (184, 192, 200):
                motion.x_root = x
                self.assertTrue(handle.emit("motion-notify-event", motion))
            save.assert_not_called()
            self.assertTrue(handle.emit("button-release-event", release))
            widths = page.columns.widths
            self.assertNotEqual(widths, page.columns.DEFAULT)
            save.assert_called_once_with("google", "list", widths)
            page.set_layout("grid")
            self.assertEqual(preferences.load_view("google"), ("grid", widths))
            self.assertEqual(preferences.load_view("onedrive"), ("list", None))
            save.reset_mock()
            fresh = Session()
            fresh._init_session(self.owner, self.session.options)
            self.owner.sessions.append(fresh)
            fresh.present_window(target=self.home)
            self.assertEqual(fresh.win.layout, "grid")
            self.assertEqual(fresh.win.columns.widths, widths)
            save.assert_not_called()

    def test_offline_columns_and_activity_do_not_change_folder_layout(self):
        page, session = self.page, self.session
        session.pins = {"a": dict(session.items[1], status="Available offline")}
        session.view = "offline"
        session.render()
        self.assertEqual(len(self.widths()), 2)
        self.assertEqual([h.get_visible() for h in page.columns.handles], [True, False, False])
        page.set_layout("grid")
        self.assertEqual([c.item["id"] for c in page.grid.get_children()], ["a"])
        session.log("Transfer complete")
        session.goto("activity")
        self.assertEqual(page.listpane.get_visible_child_name(), "list")
        self.assertFalse(page.headers.get_visible())
        self.assertEqual(len(page.rows.get_children()), 1)
        session.view = "folder"
        session.render()
        self.assertEqual(page.listpane.get_visible_child_name(), "grid")
        page.set_layout("list")
        self.assertEqual(len(self.widths()), 4)

    def test_grid_paging_and_empty_results_clear_stale_tiles(self):
        page = self.page
        page.set_layout("grid")
        page.limit = 2
        page.render(keep=True)
        tiles = page.grid.get_children()
        self.assertEqual([c.item["id"] for c in tiles[:-1]], ["dir", "a"])
        self.assertIsNone(tiles[-1].item)
        tiles[-1].get_child().clicked()
        self.assertEqual([c.item["id"] for c in page.grid.get_children()], ["dir", "a", "b"])
        self.session.items = []
        self.session.render()
        self.assertEqual(page.listpane.get_visible_child_name(), "empty")
        self.assertFalse(page.grid.get_children())
