# SPDX-License-Identifier: GPL-3.0-or-later
"""GTK selection tests with synthetic Drive metadata and no live credentials."""

import unittest
from unittest.mock import Mock, patch

if __package__:
    from .test_file_views import FileViewFixture
else:
    from test_file_views import FileViewFixture


class SelectionTests(FileViewFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.ctrl = self.Gdk.ModifierType.CONTROL_MASK
        self.shift = self.Gdk.ModifierType.SHIFT_MASK

    def children(self):
        page = self.page
        return (page.grid if page.layout == "grid" else page.rows).get_children()

    def assert_selection(self, *ids):
        # Check the model, native GTK highlighting and visible checkmarks together.
        page = self.page
        self.assertEqual([f["id"] for f in page.selected_items()], list(ids))
        for row in self.children():
            if row.item:
                selected = row.item["id"] in ids
                self.assertEqual(row.is_selected(), selected)
                self.assertEqual(row.check.get_active(), selected)
                self.assertTrue(row.check.get_visible())

    def key(self, keyval, modifiers=0):
        page = self.page
        target = page.grid if page.layout == "grid" else page.rows
        event = self.Gdk.Event.new(self.Gdk.EventType.KEY_PRESS)
        event.keyval, event.state = keyval, modifiers
        target.grab_focus()
        return target.emit("key-press-event", event)

    def test_plain_control_shift_and_noncontiguous_toggle(self):
        p = self.page
        for layout in ("list", "grid"):
            with self.subTest(layout=layout):
                p.set_layout(layout)
                folder, first, second = self.children()
                p.selection.click(folder)
                self.assert_selection("dir")
                p.selection.click(second, self.ctrl)
                self.assert_selection("dir", "b")
                p.selection.click(folder, self.ctrl)
                self.assert_selection("b")
                p.selection.click(first)
                self.assert_selection("a")
                p.selection.click(second)
                p.selection.click(folder, self.ctrl)
                p.selection.click(first, self.shift | self.ctrl)
                self.assert_selection("dir", "a", "b")
                p.selection.click(second)
                p.selection.click(folder, self.shift)
                self.assert_selection("dir", "a", "b")
                p.clear_selection()
                self.assert_selection()

    def test_native_gtk_selections_update_the_checkmarks_in_both_views(self):
        p = self.page
        for layout, rows, select in (
            ("list", p.rows, p.rows.select_row),
            ("grid", p.grid, p.grid.select_child),
        ):
            with self.subTest(layout=layout):
                p.set_layout(layout)
                folder, _, second = self.children()
                select(second)
                select(folder)
                self.assert_selection("dir", "b")
                rows.unselect_all()
                self.assert_selection()
                self.assertIsNot(p.action_stack.get_visible_child(), p.selection_bar)

    def test_checkboxes_header_mixed_state_and_clear(self):
        p = self.page
        for layout, header in (("list", p.select_all), ("grid", p.grid_select_all)):
            with self.subTest(layout=layout):
                p.set_layout(layout)
                folder, first, second = self.children()
                folder.check.clicked()
                second.check.clicked()
                self.assert_selection("dir", "b")
                self.assertTrue(header.get_inconsistent())
                self.assertIs(p.action_stack.get_visible_child(), p.selection_bar)
                self.assertIn("2", p.selection_count.get_text())
                first.check.clicked()
                self.assert_selection("dir", "a", "b")
                self.assertFalse(header.get_inconsistent())
                self.assertTrue(header.get_active())
                header.clicked()
                self.assert_selection()
                header.clicked()
                self.assert_selection("dir", "a", "b")
                p.clear_button.clicked()
                self.assert_selection()
                self.assertFalse(header.get_active())
                self.assertFalse(header.get_inconsistent())

    def test_select_all_shortcut_and_escape_do_not_activate_files(self):
        p = self.page
        with patch.object(self.session, "open_item") as opened:
            for layout in ("list", "grid"):
                p.set_layout(layout)
                self.layout_frame()
                self.assertTrue(self.key(self.Gdk.KEY_a, self.ctrl))
                self.assert_selection("dir", "a", "b")
                self.assertTrue(self.key(self.Gdk.KEY_Escape))
                self.assert_selection()
            opened.assert_not_called()

    def test_multi_selection_survives_view_changes_and_detach(self):
        from gclsync_app.app import Session
        from gclsync_app.preferences import Options

        p = self.page
        self.children()[0].check.clicked()
        self.children()[2].check.clicked()
        p.grid_button.clicked()
        self.assert_selection("dir", "b")
        other = Session()
        other._init_session(self.owner, Options(provider="onedrive"))
        self.owner.sessions.append(other)
        other.present_window(target=self.home)
        self.assertFalse(other.win.selected_items())
        self.home.move_page(p)
        self.assert_selection("dir", "b")
        p.host.move_page(p, self.home)
        p.list_button.clicked()
        self.assert_selection("dir", "b")

    def test_drag_rectangle_works_in_both_directions_and_adds_to_a_base(self):
        p = self.page
        for layout in ("list", "grid"):
            with self.subTest(layout=layout):
                p.set_layout(layout)
                self.layout_frame()
                self.layout_frame()
                container = p.rows if layout == "list" else p.grid
                coords = [
                    child.translate_coordinates(
                        container, child.get_allocated_width() // 2, child.get_allocated_height() // 2
                    )
                    for child in self.children()
                ]
                start = (coords[0][0] - 3, coords[0][1] - 3)
                end = (coords[1][0] + 3, coords[1][1] + 3)
                p.selection.rectangle(start, end)
                self.assert_selection("dir", "a")
                p.selection.rectangle(end, start, base=("b",))
                self.assert_selection("dir", "a", "b")
                # Recompute against the original base as the pointer reverses.
                p.selection.rectangle(start, coords[0], base=("b",))
                self.assert_selection("dir", "b")
                p.clear_selection()

    def pointer(self, source, action, point):
        event_type, signal = {
            "press": (self.Gdk.EventType.BUTTON_PRESS, "button-press-event"),
            "motion": (self.Gdk.EventType.MOTION_NOTIFY, "motion-notify-event"),
            "release": (self.Gdk.EventType.BUTTON_RELEASE, "button-release-event"),
        }[action]
        event = self.Gdk.Event.new(event_type)
        top = self.page.host.get_window()
        ox, oy = top.get_origin()[-2:]
        event.x_root, event.y_root = ox + point[0], oy + point[1]
        if action != "motion":
            event.button = 1
        else:
            event.state = self.Gdk.ModifierType.BUTTON1_MASK
        self.assertTrue(source.emit(signal, event))

    def centre(self, widget):
        return widget.translate_coordinates(
            self.page.host, widget.get_allocated_width() // 2, widget.get_allocated_height() // 2
        )

    def test_pointer_drag_shows_box_and_release_keeps_selected_rows(self):
        p = self.page
        for layout in ("list", "grid"):
            with self.subTest(layout=layout):
                p.set_layout(layout)
                self.layout_frame()
                self.layout_frame()
                folder, file, _ = self.children()
                source = folder.get_child()
                self.pointer(source, "press", self.centre(folder))
                self.assertFalse(p.selection._band.get_visible())
                end = self.centre(file)
                self.pointer(source, "motion", end)
                self.assertTrue(p.selection._band.get_visible())
                self.assert_selection("dir", "a")
                self.pointer(source, "release", end)
                self.assertFalse(p.selection._band.get_visible())
                self.assert_selection("dir", "a")
                p.clear_selection()

    def test_escaping_an_edge_drag_stops_autoscroll_and_dismisses_the_box(self):
        p = self.page
        self.session.items.extend(dict(self.session.items[0], id=str(i)) for i in range(36))
        self.session.render()
        self.layout_frame()
        self.layout_frame()
        first = self.children()[0]
        source = first.get_child()
        self.pointer(source, "press", self.centre(first))
        end = p.scroll.translate_coordinates(self.home, 30, p.scroll.get_allocated_height() - 2)
        self.pointer(source, "motion", end)
        timer = p.selection._scroll_id
        self.assertTrue(timer)
        self.assertTrue(self.key(self.Gdk.KEY_Escape))
        self.assertFalse(p.selection._band.get_visible())
        self.assertFalse(p.selection._scroll_id)
        self.assertIsNone(self.GLib.MainContext.default().find_source_by_id(timer))
        self.assert_selection()

    def test_full_folder_selection_includes_unrendered_items_but_not_show_more(self):
        p = self.page
        p.limit = 2
        p.render(keep=True)
        self.assertIsNone(self.children()[-1].item)
        p.selection.select_all()
        self.assert_selection("dir", "a", "b")
        self.assertEqual(len(self.children()), 3)
        p.set_layout("grid")
        self.assert_selection("dir", "a", "b")
        more = self.children()[-1]
        self.assertIsNone(more.item)
        more.get_child().clicked()
        self.assert_selection("dir", "a", "b")
        self.assertEqual(len(self.children()), 3)
        self.children()[1].check.clicked()
        self.assert_selection("dir", "b")

    def test_right_click_and_keyboard_menu_use_entire_selection(self):
        p = self.page
        batch = [("Download…", Mock()), ("Move to…", Mock()), ("Move to Trash…", Mock())]
        with (
            patch.object(p, "show_menu") as show,
            patch.object(self.session, "selection_actions", return_value=batch) as actions,
            patch.object(self.session, "file_actions", return_value=[("Open", Mock())]) as single,
        ):
            for layout in ("list", "grid"):
                p.set_layout(layout)
                folder, first, second = self.children()
                p.clear_selection()
                folder.check.clicked()
                second.check.clicked()
                event = self.Gdk.Event.new(self.Gdk.EventType.BUTTON_PRESS)
                event.button = 3
                self.assertTrue(second.emit("button-press-event", event))
                self.assert_selection("dir", "b")
                self.assertEqual(list(actions.call_args.args[0]), [folder.item, second.item])
                self.assertEqual(show.call_args.args[1], batch)
                self.assertTrue(p.selection.container.emit("popup-menu"))
                self.assertEqual(show.call_args.args[1], batch)
                self.assertTrue(first.emit("button-press-event", event))
                self.assert_selection("a")
                single.assert_called_with(first.item)

    def test_toolbar_uses_ordered_selection_and_ineligible_actions_stay_disabled(self):
        p = self.page
        downloads, moves = Mock(), Mock()
        offered = [("Download…", downloads), ("Move to…", moves), ("Move to Trash…", None)]
        with patch.object(self.session, "selection_actions", return_value=offered) as actions:
            self.children()[2].check.clicked()
            self.children()[0].check.clicked()
            self.assert_selection("dir", "b")
            self.assertEqual(list(actions.call_args.args[0]), p.selected_items())
            download, move, trash = p.selection_buttons
            self.assertTrue(download.get_sensitive() and move.get_sensitive())
            self.assertFalse(trash.get_sensitive())
            download.clicked()
            downloads.assert_called_once()
            moves.assert_not_called()

    def test_mixed_move_can_be_cancelled_then_confirmed_in_an_empty_destination(self):
        p, session = self.page, self.session
        for f in session.items:
            f["parents"] = [session.parent_id]
        folder, _, file = self.children()
        for cancel in (True, False):
            file.check.clicked()
            folder.check.clicked()
            chosen = (folder.item, file.item)
            move = p.selection_buttons[1]
            self.assertTrue(move.get_sensitive())
            move.clicked()
            self.assertEqual(session.pending_move, chosen)
            self.assert_selection()
            self.assertTrue(p.move_bar.get_visible())
            self.assertIn("2", p.move_count.get_text())
            if cancel:
                p.cancel_move_button.clicked()
                self.assertFalse(p.move_bar.get_visible())
                self.assertFalse(session.pending_move)
        session.parent_id, session.items = "destination", []
        session.render()
        self.assertTrue(p.move_here_button.is_sensitive())
        with (
            patch.object(session, "_review", return_value=True) as review,
            patch.object(session, "_change_selection") as transfer,
        ):
            p.move_here_button.clicked()
            self.assertEqual(review.call_args.args[0], chosen)
            transfer.assert_called_once_with("Move", chosen, "move", "destination")
        self.assertFalse(session.pending_move)

    def test_permissions_busy_state_and_trash_restrict_the_whole_selection(self):
        p, session = self.page, self.session
        download, move, remove = p.selection_buttons
        session.items[2]["capabilities"] = {"canDownload": False, "canTrash": False}
        p.selection.select_all()
        self.assertFalse(any(button.get_sensitive() for button in p.selection_buttons))
        self.children()[2].check.clicked()
        self.assertTrue(download.get_sensitive() and remove.get_sensitive())
        self.assertFalse(move.get_sensitive(), "move needs a known parent for every item")
        session.busy = True
        session.update()
        self.assertFalse(any(button.get_sensitive() for button in p.selection_buttons))
        self.assertFalse(p.select_all.get_sensitive())
        session.busy = False
        session.update()
        self.assertTrue(download.get_sensitive() and remove.get_sensitive())
        session.view = "trash"
        session.items = [dict(f, trashed=True) for f in session.items]
        session.render()
        p.selection.select_all()
        self.assertFalse(download.get_sensitive() or move.get_sensitive())
        self.assertTrue(remove.get_sensitive())
        self.assertIn("Restore", remove.get_tooltip_text())

    def test_folder_refresh_disconnect_activity_and_offline_clear_old_selection(self):
        p, session = self.page, self.session
        for layout in ("list", "grid"):
            with self.subTest(layout=layout):
                session.view, session.connected = "folder", True
                session.render()
                p.set_layout(layout)
                p.selection.select_all()
                self.assert_selection("dir", "a", "b")
                session.parent_id = "another-folder"
                session.items = [dict(item) for item in session.items]
                session.render()
                self.assert_selection()
                p.selection.select_all()
                session.view = "offline"
                session.pins = {"a": dict(session.items[1], status="Available offline")}
                session.render()
                self.assert_selection()
                p.selection.select_all()
                self.assert_selection("a")
                self.assertFalse(any(button.get_sensitive() for button in p.selection_buttons))
                session.log("Local activity")
                session.goto("activity")
                self.assertFalse(p.selected_items())
                self.assertIsNot(p.action_stack.get_visible_child(), p.selection_bar)
                session.view, session.connected = "home", False
                session.render()
                self.assertFalse(p.selected_items())
                self.assertIsNot(p.action_stack.get_visible_child(), p.selection_bar)


if __name__ == "__main__":
    unittest.main()
