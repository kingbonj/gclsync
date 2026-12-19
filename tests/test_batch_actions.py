# SPDX-License-Identifier: GPL-3.0-or-later
"""Batch confirmations, provider restrictions and worker completion in GTK."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

if __package__:
    from .test_file_views import FileViewFixture
else:
    from test_file_views import FileViewFixture


class BatchActionsTests(FileViewFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.s = self.session
        for item in self.s.items:
            item["parents"] = ["root"]
        self.page.selection.select_all()
        self.items = tuple(self.page.selected_items())

    def actions(self):
        return self.s.selection_actions(self.items)

    def test_window_shortcuts_respect_text_fields_and_trash(self):
        s, p = self.s, self.page
        event = self.Gdk.Event.new(self.Gdk.EventType.KEY_PRESS)
        event.keyval, event.state = self.Gdk.KEY_Delete, 0
        self.home.notebook.grab_focus()
        with patch.object(s, "_review", return_value=False) as review:
            self.assertTrue(self.home._keys(self.home, event))
            self.assertEqual(review.call_args.args[0], self.items)
            review.reset_mock()
            s.view = "trash"
            self.assertFalse(self.home._keys(self.home, event))
            review.assert_not_called()
            s.view = "folder"
            p.query.show()
            p.query.grab_focus()
            self.assertFalse(self.home._keys(self.home, event))
            review.assert_not_called()
            p.clear_selection()
            event.keyval, event.state = self.Gdk.KEY_a, self.Gdk.ModifierType.CONTROL_MASK
            self.assertFalse(self.home._keys(self.home, event))
            self.assertFalse(p.selected_items())
            self.home.notebook.grab_focus()
            self.assertTrue(self.home._keys(self.home, event))
            self.assertEqual(tuple(p.selected_items()), self.items)
            event.keyval, event.state = self.Gdk.KEY_Escape, 0
            self.assertTrue(self.home._keys(self.home, event))
            self.assertFalse(p.selected_items())

    def test_stale_menu_after_refresh_selection_change_disconnect_or_busy_is_a_noop(self):
        old_actions = self.actions()
        with patch.object(self.s, "submit") as submit, patch.object(self.s, "_review") as review:
            for attr, value in (("busy", True), ("connected", False), ("generation", 5)):
                with patch.object(self.s, attr, value):
                    for _, run in old_actions:
                        run()
            self.page.clear_selection()
            for _, run in old_actions:
                run()
            self.s.items = [dict(f) for f in self.items]
            self.s.render()
            self.page.selection.select_all()
            for _, run in old_actions:
                run()
            submit.assert_not_called()
            review.assert_not_called()
            self.assertFalse(self.s.pending_move)

    def test_cannot_run_a_subset_of_an_ineligible_selection(self):
        for extra in ({"id": "root"}, {"_team": True}, {"trashed": True}, {"id": "dir"}):
            with self.subTest(extra=extra):
                rows = self.s.selection_actions((self.items[0], dict(self.items[1], **extra)))
                self.assertFalse(any(action for _, action in rows))

    def test_provider_confirmation_and_nextcloud_protection(self):
        from gclsync_app.providers import Dropbox, Nextcloud
        from gclsync_app.onedrive import OneDrive

        for name, api, button, op in (
            ("google", None, "Move to Trash", "trash"),
            ("onedrive", OneDrive, "Move to recycle bin", "trash"),
            ("dropbox", Dropbox, "Delete from Dropbox", "delete"),
            ("nextcloud", Nextcloud, "Move to Trash", None),
        ):
            self.s.options = replace(self.s.options, provider=name)
            self.s.client.api = api
            download, move, (label, remove) = self.actions()
            self.assertTrue(download[1] and move[1])
            self.assertEqual(label, button + "…")
            with patch.object(self.s, "_review", return_value=False) as review, patch.object(
                self.s, "_change_selection"
            ) as change:
                if not op:
                    self.assertIsNone(remove)
                    self.s.trash_selection(self.items)
                    review.assert_not_called()
                    change.assert_not_called()
                    continue
                remove()
                change.assert_not_called()
                self.assertIn("folder contents", review.call_args.args[2])
                review.return_value = True
                remove()
                change.assert_called_once_with(button, self.items, op)

    def test_restore_only_google_and_never_delete_from_trash(self):
        self.s.view = "trash"
        for item in self.items:
            item["trashed"] = True
        self.assertEqual(self.actions()[-1][0], "Restore…")
        with patch.object(self.s, "_review", return_value=True), patch.object(
            self.s, "_change_selection"
        ) as change:
            self.actions()[-1][1]()
            change.assert_called_once_with("Restore", self.items, "restore")
        self.items[-1]["capabilities"] = {"canUntrash": False}
        self.assertTrue(all(action is None for _, action in self.actions()))

    def test_tray_disconnect_during_confirmation_aborts_mutations(self):
        def invalidate(*args):
            self.s.generation += 1
            return True

        with patch.object(self.s, "_review", invalidate), patch.object(self.s, "submit") as submit:
            self.actions()[-1][1]()
            submit.assert_not_called()

    def test_choose_download_once_and_retry_the_same_batch_only_after_confirmation(self):
        chooser = Mock()
        chooser.get_filename.return_value = "/tmp/example"
        with (
            patch.object(self.Gtk.FileChooserNative, "new", return_value=chooser),
            patch.object(self.s, "_run_modal", return_value=self.Gtk.ResponseType.CANCEL) as modal,
            patch.object(self.s, "_review", return_value=False) as review,
            patch("gclsync_app.batch_actions.BatchDownload") as batch,
            patch.object(self.s, "submit") as submit,
        ):
            download = self.actions()[0][1]
            download()
            review.assert_not_called()
            modal.return_value = self.Gtk.ResponseType.ACCEPT
            download()
            batch.assert_not_called()
            submit.assert_not_called()
            review.return_value = True
            download()
            chooser.set_local_only.assert_called_with(True)
            self.assertEqual(chooser.destroy.call_count, 3)
            title, work, then = submit.call_args.args
            self.assertEqual(submit.call_args.kwargs["retry"], "download")
            self.assertIn("3 items", title)
            batch.return_value.run.assert_not_called()
            work()
            work()
            batch.assert_called_once_with(self.items, "/tmp/example")
            self.assertEqual(batch.return_value.run.call_count, 2)
            batch.return_value.skipped = 1
            then((2, 1))
            self.assertIn("Skipped 1", self.s.error)

    def test_save_a_copy_never_prompts_for_overwrite_and_reports_actual_name(self):
        from gclsync_app.client import Client

        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        dest = Path(folder.name) / "Same.jpg"
        dest.write_bytes(b"original")
        chooser = Mock()
        chooser.get_filename.return_value = str(dest)
        client = Client(Mock(), self.s.cancel, Path(folder.name) / "data")
        client.api = Mock()
        client.api.download.side_effect = lambda item, path: path.write_bytes(b"download")
        with (
            patch.object(self.s, "client", client),
            patch.object(self.Gtk.FileChooserNative, "new", return_value=chooser),
            patch.object(self.s, "_run_modal", return_value=self.Gtk.ResponseType.CANCEL) as modal,
            patch.object(self.s, "submit") as submit,
        ):
            self.s.save(self.items[1])
            submit.assert_not_called()
            modal.return_value = self.Gtk.ResponseType.ACCEPT
            self.s.save(self.items[1])
            chooser.set_do_overwrite_confirmation.assert_called_with(False)
            chooser.set_current_name.assert_called_with("Same.jpg")
            self.assertEqual(submit.call_args.kwargs["retry"], "download")
            _, work, then = submit.call_args.args
            saved = work()
            then(saved)
            self.assertEqual(saved, dest.with_name("Same (1).jpg"))
            self.assertEqual(saved.read_bytes(), b"download")
            self.assertEqual(dest.read_bytes(), b"original")
            self.assertEqual(self.s.status, "Saved Same (1).jpg")
            self.assertEqual(work(), saved)
            client.api.download.assert_called_once()

    def test_large_review_lists_every_name_and_defaults_to_cancel(self):
        items = [dict(self.items[1], name=f"file-{i}") for i in range(200)]

        def inspect(dialog):
            self.assertEqual(dialog.get_default_widget(),
                             dialog.get_widget_for_response(self.Gtk.ResponseType.CANCEL))
            scroller = dialog.get_message_area().get_children()[-1]
            buf = scroller.get_child().get_buffer()
            self.assertEqual(buf.get_line_count(), 200)
            self.assertIn("file-199", buf.get_text(*buf.get_bounds(), False))
            return self.Gtk.ResponseType.CANCEL

        with patch.object(self.s, "_run_modal", inspect):
            self.assertFalse(self.s._review(items, "Remove?", "Review files.", "Remove"))

    def test_partial_cancel_refreshes_metadata_and_never_offers_retry(self):
        from gclsync_app.batch_change import ChangeReport

        s = self.s
        with patch.object(s, "submit") as submit:
            s._change_selection("Move", self.items, "move", "dest")
            title, job, then = submit.call_args.args
            self.assertFalse(submit.call_args.kwargs.get("retry"))
        s.cancel.set()
        s.busy = True
        with patch.object(s, "refresh") as refresh, patch.object(s.owner, "tray", None, create=True):
            s._finish(title, ChangeReport(1, 3, "Cancelled"), None, then, False, False, job, None)
            refresh.assert_called_once_with(sync=False)
        self.assertFalse(s.retries or s.cancel.is_set() or s.win.selected_items())
        self.assertIn("1 of 3 confirmed", s.error)
