# SPDX-License-Identifier: GPL-3.0-or-later
"""Run real GTK workers with cancellable barriers and a recording Drive."""

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
from unittest import TestCase
from unittest.mock import Mock, patch

from gclsync_app.client import Client, UserError
from gclsync_app.drive import Cancelled
from gclsync_app import drops

if __package__:
    from .test_file_views import FileViewFixture
    from .test_offline import FakeDrive
else:
    from test_file_views import FileViewFixture
    from test_offline import FakeDrive


class UploadQueueTests(FileViewFixture, TestCase):
    def setUp(self):
        super().setUp()
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.a = a = self.session
        tray = patch.object(a.owner, "tray", None, create=True)
        tray.start()
        self.addCleanup(tray.stop)
        a.client = Client(a._progress, a.cancel, self.root / "local")
        self.api = a.client.api = FakeDrive()
        self.api.release_connections = Mock()
        self.api.close = Mock()
        self.entered, self.release = Event(), Event()
        self.calls = []
        self.failure = None
        send = self.api.upload

        def blocked(path, parent, **kw):
            self.calls.append((kw.get("name") or self.api.objects[kw["file_id"]]["name"], parent))
            if not self.entered.is_set():
                self.entered.set()
                if not self.release.wait(6):
                    raise AssertionError("test barrier timed out")
                if a.cancel.is_set():
                    raise Cancelled("Cancelled")
                if self.failure:
                    raise self.failure
            return send(path, parent, **kw)

        self.api.upload = blocked
        self.addCleanup(self.release.set)
        self.a._dialog = Mock(return_value=True)
        self.a.profile = {"email": "demo@example.org", "label": "Demo"}
        for name in ("one", "two", "three", "four"):
            (self.root / name).write_text(name)

    def until(self, condition):
        ctx = self.GLib.MainContext.default()
        limit = time.monotonic() + 5
        while not condition() and time.monotonic() < limit:
            ctx.iteration(False)
            time.sleep(.002)
        self.assertTrue(condition(), (self.a.status, self.a.error, self.calls))

    def idle(self):
        self.until(lambda: not self.a.busy and not self.a.uploads
                   and not self.a.uploads.checking and not self.a.uploads.reviewing)

    def drop(self, *names, parent="root", destination="My Drive"):
        self.a.upload_paths([self.root / name for name in names], parent, destination=destination)

    def begin(self):
        self.drop("one", "two")
        self.until(self.entered.is_set)
        self.assertTrue(self.a.busy)
        self.assertTrue(drops.accepts_uploads(self.a))
        self.assertFalse(drops.available(self.a))
        self.assertEqual(self.calls, [("one", "root")])

    def test_fifo_confirmation_preserves_worker_and_individual_targets(self):
        self.begin()
        serial = self.a.serial
        self.drop("three", parent="books", destination="Books")
        self.drop("four")
        self.until(lambda: len(self.a.uploads.ready) == 2)
        self.assertEqual(self.a.serial, serial)
        self.assertFalse(self.a.cancel.is_set())
        self.assertEqual(self.calls, [("one", "root")])
        self.assertIn("2 queued", self.a._tray_tooltip())
        self.assertTrue(self.page.queue_button.get_visible())
        self.assertEqual(self.page.queue_count.get_text(), "2 queued")
        self.assertIn("Books", self.a._dialog.call_args_list[1].args[1])
        self.assertEqual(self.a._dialog.call_args_list[1].kwargs["accept"], "Add to queue")
        self.release.set()
        self.idle()
        self.assertEqual(self.calls, [
            ("one", "root"), ("two", "root"), ("three", "books"), ("four", "root")
        ])
        # One name check per batch targeting root, then one final view refresh.
        self.assertEqual(self.api.calls.count(("list", "root")), 3)
        self.assertFalse(self.page.queue_button.get_visible())
        self.assertFalse(self.a.retries or self.a.error)

    def test_cancel_current_preserves_later_upload_then_retry(self):
        self.begin()
        self.drop("three")
        self.until(lambda: len(self.a.uploads.ready) == 1)
        self.a.cancel_task()
        self.release.set()
        self.idle()
        self.assertEqual(self.calls, [("one", "root"), ("three", "root")])
        self.assertEqual(len(self.a.retries), 1)
        self.a.retry_transfer()
        self.idle()
        self.assertEqual(self.calls[2:], [("one", "root"), ("two", "root")])
        self.assertFalse(self.a.retries)

    def test_queued_names_checked_at_dispatch_and_decided_on_gtk_thread(self):
        from threading import get_ident

        gtk_thread = get_ident()
        prompts = []

        def resolve(info, destination):
            prompts.append((get_ident(), info.duplicate, destination, self.a.waiting, self.a._stall_source))
            return "keep"

        self.a._resolve_upload = resolve
        self.begin()
        self.drop("one")
        self.drop("three")
        self.until(lambda: len(self.a.uploads.ready) == 2)
        self.assertFalse(prompts)
        self.release.set()
        self.idle()
        self.assertEqual(prompts, [(gtk_thread, "one (1)", "My Drive", True, 0)])
        self.assertEqual([c[0] for c in self.calls], ["one", "two", "one (1)", "three"])
        self.assertFalse(self.a.waiting or self.a.error or self.a.retries)

    def test_conflict_cancel_keeps_later_batches_and_retry_rechecks_the_name(self):
        self.a._resolve_upload = Mock(side_effect=["cancel", "replace"])
        self.api.create("two", data=b"old")
        self.begin()
        self.drop("four")
        self.until(lambda: len(self.a.uploads.ready) == 1)
        self.release.set()
        self.idle()
        self.assertEqual(self.api.contents["1"], b"old")
        self.assertEqual([c[0] for c in self.calls], ["one", "four"])
        self.assertEqual(len(self.a.retries), 1)
        self.a.retry_transfer()
        self.idle()
        self.assertEqual(self.a._resolve_upload.call_count, 2)
        self.assertEqual([c[0] for c in self.calls], ["one", "four", "two"])
        self.assertEqual(self.api.contents["1"], b"two")
        self.assertFalse(self.a.retries)

    def test_background_conflict_waits_for_add_to_queue_review_to_close(self):
        self.a._resolve_upload = Mock(return_value="skip")
        self.api.create("two")
        self.begin()

        def review(*args, **kwargs):
            self.a._modal += 1
            try:
                self.release.set()
                self.until(lambda: self.a.uploads.question is not None)
                self.a._resolve_upload.assert_not_called()
            finally:
                self.a._modal -= 1
                self.a._plan()
            return True

        self.a._dialog.side_effect = review
        self.drop("three")
        self.idle()
        self.a._resolve_upload.assert_called_once()
        self.assertEqual([c[0] for c in self.calls], ["one", "three"])
        self.assertFalse(self.a.error or self.a.retries)

    def test_disconnect_while_waiting_for_another_dialog_releases_worker(self):
        self.a._resolve_upload = Mock(return_value="replace")
        self.api.create("two")
        self.begin()
        self.a._modal += 1
        try:
            self.release.set()
            self.until(lambda: self.a.uploads.question is not None)
            self.a.disable()
            self.idle()
        finally:
            self.a._modal -= 1
        self.a._resolve_upload.assert_not_called()
        self.assertFalse(self.a.connected or self.a.retries or self.a.uploads.question)
        self.assertEqual(self.calls, [("one", "root")])

    def test_failure_does_not_lose_next_job_or_original_retry(self):
        self.failure = UserError("Temporary failure")
        self.begin()
        self.drop("three")
        self.until(lambda: len(self.a.uploads.ready) == 1)
        self.release.set()
        self.idle()
        self.assertEqual(self.calls, [("one", "root"), ("three", "root")])
        self.assertEqual(len(self.a.retries), 1)
        self.assertIn("Temporary failure", self.a.error)
        self.a.retry_transfer()
        self.idle()
        self.assertEqual(self.calls[2:], [("one", "root"), ("two", "root")])

    def test_decline_and_remove_never_cancel_the_active_upload(self):
        self.begin()
        self.a._dialog.return_value = False
        self.drop("three")
        self.until(lambda: self.a._dialog.call_count == 2)
        self.assertFalse(self.a.uploads)
        self.a._dialog.return_value = True
        self.drop("four")
        self.until(lambda: len(self.a.uploads.ready) == 1)
        label, remove = self.a.uploads.menu()[0]
        self.assertIn("four", label)
        remove()
        remove()
        self.assertFalse(self.a.uploads or self.a.cancel.is_set())
        self.release.set()
        self.idle()
        self.assertEqual(self.calls, [("one", "root"), ("two", "root")])

    def test_original_finishes_during_nested_review_loop(self):
        self.begin()

        def review(*args, **kw):
            self.a._modal += 1
            try:
                self.release.set()
                self.until(lambda: not self.a.busy)
                self.assertEqual(self.api.calls.count(("list", "root")), 1)
            finally:
                self.a._modal -= 1
                self.a._plan()
            return True

        self.a._dialog.side_effect = review
        self.drop("three")
        self.idle()
        self.assertEqual(self.calls, [("one", "root"), ("two", "root"), ("three", "root")])
        self.assertEqual(self.api.calls.count(("list", "root")), 3)

    def test_disconnect_clears_queued_and_unconfirmed_uploads(self):
        self.begin()
        self.drop("three")
        self.until(lambda: len(self.a.uploads.ready) == 1)
        self.drop("four")
        self.a.disable()
        self.release.set()
        self.idle()
        self.assertFalse(self.a.connected or self.a.retries or self.a.uploads)
        self.assertEqual(self.calls, [("one", "root")])

    def test_scan_behind_transfer_waits_for_modal_and_keeps_the_captured_drop_target(self):
        self.begin()
        self.drop("three", parent="books", destination="Books")
        self.a._modal += 1
        self.until(lambda: self.a.uploads.checking is None)
        self.assertEqual(self.a._dialog.call_count, 1)
        self.assertEqual(len(self.a.uploads.pending), 1)
        self.a._modal -= 1
        self.a._plan()
        self.assertEqual(self.a._dialog.call_count, 2)
        self.assertEqual(len(self.a.uploads.ready), 1)
        self.release.set()
        self.idle()
        self.assertEqual(self.calls[-1], ("three", "books"))

    def test_invalid_addition_does_not_touch_active_or_confirmed_uploads(self):
        self.begin()
        self.drop("three")
        self.until(lambda: len(self.a.uploads.ready) == 1)
        (self.root / "alias").symlink_to(self.root / "four")
        self.drop("alias")
        self.until(lambda: self.a.uploads.checking is None)
        self.assertIn("Could not queue", self.a.error)
        self.assertFalse(self.a.cancel.is_set())
        self.release.set()
        self.idle()
        self.assertEqual(self.calls, [("one", "root"), ("two", "root"), ("three", "root")])

    def test_drop_during_first_scan_is_visible_and_follows_in_order(self):
        self.drop("one")
        self.assertEqual(self.a._task_kind, "upload-scan")
        self.drop("two")
        self.assertTrue(self.page.queue_button.get_visible())
        self.assertEqual(self.page.queue_count.get_text(), "1 queued")
        self.until(lambda: self.entered.is_set() and len(self.a.uploads.ready) == 1)
        self.release.set()
        self.idle()
        self.assertEqual(self.calls, [("one", "root"), ("two", "root")])

    def test_accepted_drop_survives_navigation_before_uri_delivery(self):
        self.a.view = "activity"
        self.assertFalse(drops.accepts_uploads(self.a))
        self.release.set()
        self.drop("four", parent="books", destination="Books")
        self.idle()
        self.assertEqual(self.calls, [("four", "books")])

    def test_folder_picker_reviews_counts_and_cancelling_sends_nothing(self):
        folder = self.root / "SDR"
        folder.mkdir()
        (folder / "report").write_bytes(b"1234")
        (folder / "empty").mkdir()
        (folder / ".hidden").touch()
        chooser = Mock()
        chooser.get_filenames.return_value = [str(folder)]
        chooser.run.return_value = self.Gtk.ResponseType.ACCEPT
        self.a._dialog.return_value = False
        actions = dict(item for item in self.a.new_actions() if item)
        with patch.object(self.Gtk.FileChooserNative, "new", return_value=chooser) as pick:
            actions["Upload folders…"]()
            self.idle()
        self.assertEqual(pick.call_args.args[2], self.Gtk.FileChooserAction.SELECT_FOLDER)
        chooser.set_local_only.assert_called_once_with(True)
        chooser.set_select_multiple.assert_called_once_with(True)
        chooser.destroy.assert_called_once()
        text = self.a._dialog.call_args.args[1]
        for part in ("1 file", "2 folders", "4 B", "Skipped 1", "demo@example.org", "SDR"):
            self.assertIn(part, text)
        self.assertFalse(self.api.calls or self.calls or self.a.retries)
