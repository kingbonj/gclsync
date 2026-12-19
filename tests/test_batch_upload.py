# SPDX-License-Identifier: GPL-3.0-or-later
"""Local folder snapshots and resumable uploads to an in-memory provider."""

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch
import os

from gclsync_app.batch_upload import BatchUpload
from gclsync_app.client import Client, FOLDER, UserError
from gclsync_app.drive import Cancelled, DriveError, Stalled

if __package__:
    from .test_offline import FakeDrive
else:
    from test_offline import FakeDrive


class BatchUploadTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "SDR"
        self.folder.mkdir()
        self.file = self.folder / "notes.txt"
        self.file.write_bytes(b"abc")
        self.client = Client(Mock(), Event(), self.root / "state")
        self.api = self.client.api = FakeDrive()

    def plan(self, *paths):
        return BatchUpload(paths or [self.folder], "books").scan(self.client)

    def test_scan_is_local_metadata_only_and_mixed_upload_preserves_the_tree(self):
        leaf = self.folder / "A & B"
        leaf.mkdir()
        (leaf / "empty").mkdir()
        (leaf / "zero.txt").touch()
        extra = self.root / "other.pdf"
        extra.write_bytes(b"test")
        with patch.object(Path, "read_bytes", side_effect=AssertionError("file read during scan")):
            batch = self.plan(extra, self.folder, extra)
        self.assertEqual(self.api.calls, [])
        self.assertEqual(batch.paths, (extra, self.folder))
        self.assertEqual(batch.root_folders, {self.folder})
        self.assertEqual((batch.files, batch.folders, batch.size, batch.skipped), (3, 3, 7, 0))
        self.assertEqual(batch.run(self.client), (3, 3))
        items = {f["name"]: f for f in self.api.objects.values()}
        for name, parent in (
            ("SDR", "books"), ("other.pdf", "books"), ("notes.txt", items["SDR"]["id"]),
            ("A & B", items["SDR"]["id"]), ("empty", items["A & B"]["id"]),
            ("zero.txt", items["A & B"]["id"]),
        ):
            self.assertEqual(items[name]["parents"], [parent])
        self.assertEqual(self.api.contents[items["notes.txt"]["id"]], b"abc")
        self.assertEqual(self.api.contents[items["zero.txt"]["id"]], b"")
        self.assertEqual(extra.read_bytes(), b"test")
        self.assertFalse(self.client.base.exists())
        self.assertEqual(len(self.api.calls), 9)
        self.assertEqual([c for c in self.api.calls if c[0] == "list"], [
            ("list", "books"), ("list", items["SDR"]["id"]), ("list", items["A & B"]["id"]),
        ])

    def test_duplicate_remote_name_is_never_adopted_or_overwritten(self):
        old = self.api.create("SDR", "books", mime=FOLDER)
        sibling = self.api.create("notes.txt", old["id"], data=b"original")
        resolve = Mock(return_value="keep")
        self.assertEqual(self.plan().run(self.client, resolve), (1, 1))
        self.assertFalse(resolve.call_args.args[0].replaceable)
        self.assertEqual(self.api.objects["3"]["name"], "SDR (1)")
        self.assertEqual(self.api.contents[sibling["id"]], b"original")
        self.assertEqual(len(self.api.objects), 4)
        self.assertEqual(self.api.calls, [
            ("list", "books"), ("list", "books"), ("mkdir", "books"), ("list", "3"), ("upload", None)
        ])
        self.assertNotIn(old["id"], self.api.objects["4"]["parents"])

    def test_skip_hidden_links_references_and_special_nodes_without_following_them(self):
        (self.folder / ".private").mkdir()
        (self.folder / ".private" / "private.txt").touch()
        (self.folder / ".passwords").touch()
        (self.folder / "item.GCLSYNC-FOLDER").touch()
        (self.folder / "file-link").symlink_to(self.file)
        (self.folder / "cycle").symlink_to(self.folder)
        os.mkfifo(self.folder / "fifo")
        batch = self.plan()
        self.assertEqual(batch.skipped, 6)
        self.assertEqual(batch.run(self.client), (1, 1))
        self.assertEqual(set(f["name"] for f in self.api.objects.values()), {"SDR", "notes.txt"})

    def test_explicit_dotfile_upload_is_allowed(self):
        p = self.root / ".settings"
        p.write_text("chosen")
        self.assertEqual(self.plan(p).run(self.client), (1, 0))
        self.assertEqual(self.api.objects["1"]["name"], ".settings")

    def test_reject_explicit_unsafe_sources_before_any_remote_call(self):
        alias = self.root / "folder-link"
        alias.symlink_to(self.folder)
        link = self.root / "file-link"
        link.symlink_to(self.file)
        ref = self.root / "temporary.gclsync"
        ref.touch()
        fifo = self.root / "fifo"
        os.mkfifo(fifo)
        with self.assertRaises(UserError):
            self.plan(self.file, self.folder)
        for bad in (
            alias, alias / self.file.name, link, ref, fifo, self.root / "absent", Path("/"),
            Path("/run/user/1234/gvfs/cloud/file"), Path("relative"), self.root / ".." / "outside",
        ):
            with self.subTest(bad=bad), self.assertRaises(UserError):
                self.plan(self.file, bad)
        self.assertEqual(self.api.calls, [])

    def test_bind_mount_cycle_is_not_enqueued_twice(self):
        # Model a nested mount that reports the already-visited parent's identity.
        batch = BatchUpload([self.folder], "books")
        st = self.folder.stat()
        batch._add(self.folder, st)
        self.assertIsNone(batch._add(self.folder / "alias", st))
        self.assertEqual((batch.folders, batch.skipped), (1, 1))

    def test_later_edited_file_prevents_all_creates_and_uploads(self):
        batch = self.plan()
        with patch("os.access", return_value=False):
            with self.assertRaisesRegex(UserError, "read permission"):
                batch.run(self.client)
        self.assertEqual(self.api.calls, [])
        self.file.write_text("changed")
        with self.assertRaisesRegex(UserError, "changed"):
            batch.run(self.client)
        self.assertEqual(self.api.calls, [])

    def test_same_name_source_or_parent_substitution_rejected(self):
        batch = self.plan(self.file)
        old = self.folder.rename(self.root / "moved")
        self.folder.symlink_to(old)
        with self.assertRaises(UserError):
            batch.run(self.client)
        self.folder.unlink()
        self.folder.mkdir()
        self.file.write_bytes(b"abc")
        with self.assertRaises(UserError):
            batch.run(self.client)
        self.assertEqual(self.api.calls, [])

    def test_pinned_parent_blocks_path_redirect_during_upload(self):
        batch = self.plan(self.file)
        other = self.root / "other"
        other.mkdir()
        (other / self.file.name).write_bytes(b"not selected")

        def swap():
            self.folder.rename(self.root / "moved")
            self.folder.symlink_to(other)

        self.api.before_upload = swap
        self.assertEqual(batch.run(self.client), (1, 0))
        self.assertEqual(self.api.contents["1"], b"abc")

    def test_upload_cannot_start_without_scan_or_after_account_change(self):
        batch = BatchUpload([self.folder], "books")
        with self.assertRaises(UserError):
            batch.run(self.client)
        batch.scan(self.client)
        self.client.api = FakeDrive()
        with self.assertRaises(UserError):
            batch.run(self.client)
        self.assertEqual(self.api.calls + self.client.api.calls, [])

    def test_cancel_scan_and_large_batch_revalidation_send_nothing(self):
        for n in range(510):
            (self.folder / str(n)).touch()

        def stop(*_):
            self.client.cancel.set()

        self.client.progress.side_effect = stop
        with self.assertRaises(Cancelled):
            self.plan()
        self.client.cancel.clear()
        self.client.progress.side_effect = None
        batch = self.plan()
        self.assertEqual(batch.files, 511)
        self.client.progress.side_effect = stop
        with self.assertRaises(Cancelled):
            batch.run(self.client)
        self.assertIn("remaining items", self.client.progress.call_args.args[0])
        self.assertEqual(self.api.calls, [])

    def test_cancel_between_items_and_retry_do_not_duplicate_confirmed_work(self):
        (self.folder / "next.txt").touch()
        batch = self.plan()
        self.api.before_upload = self.client.cancel.set
        with self.assertRaises(Cancelled):
            batch.run(self.client)
        self.assertEqual((batch.uploaded, batch.created), (1, 1))
        self.client.cancel.clear()
        self.assertEqual(batch.run(self.client), (2, 1))
        self.assertEqual(batch.run(self.client), (2, 1))
        self.assertEqual(self.api.calls, [
            ("list", "books"), ("mkdir", "books"), ("list", "1"), ("upload", None),
            ("list", "1"), ("upload", None),
        ])

    def test_stalled_file_retries_inside_original_folder_without_crawling_new_files(self):
        batch = self.plan()
        with patch.object(self.api, "upload", side_effect=Stalled("No reply.")):
            with self.assertRaisesRegex(UserError, "Created 1 of 1"):
                batch.run(self.client)
        (self.folder / "not-approved").touch()
        self.assertEqual(batch.run(self.client), (1, 1))
        self.assertEqual(self.api.calls, [
            ("list", "books"), ("mkdir", "books"), ("list", "1"), ("list", "1"), ("upload", None)
        ])
        self.assertEqual(self.api.objects["2"]["parents"], ["1"])
        self.assertEqual(self.api.objects["2"]["name"], "notes.txt")

    def test_uncertain_folder_create_never_adopts_or_duplicates_a_namesake(self):
        batch = self.plan()
        create = self.api.create_folder

        def lost_reply(name, parent):
            create(name, parent)
            raise Stalled("No reply.")

        with patch.object(self.api, "create_folder", side_effect=lost_reply):
            with self.assertRaisesRegex(UserError, "No reply"):
                batch.run(self.client)
        with self.assertRaisesRegex(UserError, "Check the destination"):
            batch.run(self.client)
        self.assertEqual(self.api.calls, [("list", "books"), ("mkdir", "books"), ("list", "books")])

    def test_retry_after_unconfirmed_create_checks_that_no_folder_exists(self):
        batch = self.plan()
        with patch.object(self.api, "create_folder", side_effect=DriveError("Temporary failure.")):
            with self.assertRaisesRegex(UserError, "Temporary failure"):
                batch.run(self.client)
        self.assertEqual(batch.run(self.client), (1, 1))
        self.assertEqual(self.api.calls, [
            ("list", "books"), ("list", "books"), ("mkdir", "books"), ("list", "1"), ("upload", None)
        ])

    def test_bad_folder_reply_may_not_redirect_children(self):
        good = dict(name="SDR", mimeType=FOLDER, id="created", parents=["books"])
        for item in (
            None, {}, dict(good, name="wrong"), dict(good, mimeType="text/plain"),
            dict(good, id="books"), dict(good, parents=["other"]), dict(good, trashed=True),
        ):
            with self.subTest(item=item), patch.object(self.api, "create_folder", return_value=item):
                with self.assertRaisesRegex(UserError, "did not confirm"):
                    self.plan().run(self.client)
        self.assertEqual(self.api.calls, [("list", "books")] * 7)
