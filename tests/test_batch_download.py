# SPDX-License-Identifier: GPL-3.0-or-later
"""Batch copies use real temporary directories and a simulated provider."""

from pathlib import Path
import tempfile
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

import test_drive as google
import test_onedrive as microsoft
import test_providers as other
from gclsync_app import drive, onedrive, providers
from gclsync_app.batch_download import BatchDownload, SingleDownload
from gclsync_app.client import Client, FOLDER, GOOGLE, SHORTCUT, UserError
from gclsync_app.drive import Cancelled, DriveError, Stalled


def item(key, name=None, mime="text/plain", **fields):
    return dict(id=key, name=name or key, mimeType=mime, **fields)


class BatchDownloadTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "Downloads"
        self.out.mkdir()
        self.client = Client(Mock(), Event(), self.root / "data")
        self.api = self.client.api = Mock()
        self.api.download.side_effect = self.write
        self.api.list_files.return_value = []

    @staticmethod
    def write(entry, path):
        path.write_text(entry["id"])

    def names(self):
        return {str(p.relative_to(self.out)) for p in self.out.rglob("*")}

    def test_each_provider_lists_only_the_selected_folder_and_downloads_its_child(self):
        args = (Mock(return_value="fake"), self.client.progress, self.client.cancel)
        dbfile = other.dbfile(path_display="/Dir/Hello.txt")
        directory = other.davrow("/Dir", "10", folder=True)
        cases = [
            (drive.Drive(*args), "dir", "note.txt", b"hello", [
                google.response({"files": [dict(google.file(), parents=["dir"])]}),
                google.response(b"hello"),
            ]),
            (onedrive.OneDrive(*args), microsoft.ROOT, "test.txt", microsoft.DATA, [
                microsoft.reply({"value": [microsoft.file()]}),
                microsoft.redirect(), microsoft.reply(microsoft.DATA),
            ]),
            (providers.Dropbox(*args), "id:folder", "Hello.txt", other.DATA, [
                other.reply({"entries": [dbfile]}), other.dbread(meta=dbfile),
            ]),
            (providers.Nextcloud(other.SERVER, "ada", *args), "nc:10", "Hello.txt", other.DATA, [
                other.dav(directory), other.dav(directory, other.davrow("/Dir/Hello.txt")),
                other.reply(other.DATA, ETag=other.ETAG),
            ]),
        ]
        for api, key, name, data, replies in cases:
            self.addCleanup(api.close)
            provider = type(api).__name__
            folder = self.out / provider
            folder.mkdir()
            self.client.api = api
            with self.subTest(provider=provider), patch(
                "gclsync_app.network.request", side_effect=replies
            ) as send:
                batch = BatchDownload([item(key, "Dir", FOLDER)], folder)
                self.assertEqual(batch.run(self.client), (1, 1))
                self.assertEqual((folder / "Dir" / name).read_bytes(), data)
                self.assertEqual(send.call_count, len(replies))

    def test_explicit_mixed_selection_recreates_only_its_tree_and_exports(self):
        folder = item("a", "Reports", FOLDER, capabilities={"canDownload": False}, driveId="team")
        cloud = {
            "a": [
                item("b", "Team", FOLDER, parents=["a"]),
                item("empty", mime=FOLDER),
                item("notes", mime=GOOGLE + "document"),
            ],
            "b": [item("data", "Totals.xlsx", GOOGLE + "spreadsheet")],
            "empty": [],
            "other": [item("not-selected")],
        }
        self.api.list_files.side_effect = lambda parent, **_: cloud[parent]
        batch = BatchDownload([folder, item("z", "photo.jpg")], self.out)
        self.assertEqual(self.api.mock_calls, [])
        self.assertEqual(self.names(), set())
        self.assertEqual(batch.run(self.client), (3, 3))
        self.api.list_files.assert_any_call("a", drive_id="team")
        self.assertEqual(self.names(), {
            "Reports", "Reports/Team", "Reports/empty", "Reports/notes.docx",
            "Reports/Team/Totals.xlsx", "photo.jpg",
        })
        self.assertEqual((self.out / "Reports/Team/Totals.xlsx").read_text(), "data")
        self.assertFalse(self.client.base.exists())
        self.assertEqual(self.api.download.call_count, 3)
        self.assertTrue(any(c.args[0].startswith("Downloading ") for c in self.client.progress.call_args_list))

    def test_name_collisions_and_symbolic_links_never_overwrite_or_merge(self):
        (self.out / "old.txt").write_text("mine")
        (self.out / "Docs").mkdir()
        (self.out / "Docs" / "old").write_text("mine")
        (self.out / "link").symlink_to(self.root / "elsewhere")
        self.api.list_files.return_value = [item("entry")]
        batch = BatchDownload([
            item("1", "old.txt"), item("2", "old.txt"), item("3", "link"),
            item("4", "Docs", FOLDER), item("5", "old.txt"),
        ], self.out)
        self.assertEqual(batch.run(self.client), (5, 1))
        self.assertEqual((self.out / "old.txt").read_text(), "mine")
        self.assertEqual((self.out / "Docs/old").read_text(), "mine")
        self.assertEqual((self.out / "Docs (1)/entry").read_text(), "entry")
        self.assertTrue((self.out / "link").is_symlink())
        self.assertFalse((self.root / "elsewhere").exists())
        self.assertEqual((self.out / "link (1)").read_text(), "3")
        self.assertEqual([(self.out / f"old ({i}).txt").read_text() for i in (1, 2, 3)], ["1", "2", "5"])

    def test_dotted_folders_and_repeated_filenames_use_independent_counters(self):
        (self.out / "v1.0").mkdir()
        (self.out / "v1.0 (1)").touch()
        self.api.list_files.side_effect = lambda key, **_: [
            item(key + "-a", "notes", GOOGLE + "document"), item(key + "-b", "notes.docx")
        ]
        batch = BatchDownload([item("x", "v1.0", FOLDER), item("y", "v1.0", FOLDER)], self.out)
        self.assertEqual(batch.run(self.client), (4, 2))
        for num, key in ((2, "x"), (3, "y")):
            dest = self.out / f"v1.0 ({num})"
            self.assertEqual((dest / "notes.docx").read_text(), key + "-a")
            self.assertEqual((dest / "notes (1).docx").read_text(), key + "-b")

    def test_manual_download_retry_after_parent_swap_does_not_save_twice(self):
        original = self.root / "original"
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (self.out / "notes.txt").write_text("mine")

        def swap(entry, path):
            self.write(entry, path)
            self.out.rename(original)
            self.out.symlink_to(elsewhere, target_is_directory=True)

        self.api.download.side_effect = swap
        job = SingleDownload(item("remote"), self.out / "notes.txt")
        with self.assertRaisesRegex(UserError, "symbolic links"):
            job.run(self.client)
        self.assertFalse(list(elsewhere.iterdir()))
        self.out.unlink()
        original.rename(self.out)
        saved = job.run(self.client)
        self.assertEqual(saved, self.out / "notes (1).txt")
        self.assertEqual(saved.read_text(), "remote")
        self.assertEqual((self.out / "notes.txt").read_text(), "mine")
        self.api.download.assert_called_once()

    def test_manual_retry_numbers_a_new_conflict_and_stays_on_original_connection(self):
        job = SingleDownload(item("remote"), self.out / "notes.txt")
        self.api.download.side_effect = Stalled("Interrupted")
        with self.assertRaises(Stalled):
            job.run(self.client)
        (self.out / "notes.txt").write_text("local")
        self.client.api = Mock()
        with self.assertRaisesRegex(UserError, "original connection"):
            job.run(self.client)
        self.client.api.download.assert_not_called()
        self.client.api = self.api
        self.api.download.side_effect = self.write
        saved = job.run(self.client)
        self.assertEqual(saved.name, "notes (1).txt")
        self.assertEqual(saved.read_text(), "remote")
        self.assertEqual((self.out / "notes.txt").read_text(), "local")

    def test_untrusted_names_are_single_visible_local_components(self):
        selection = [
            item("1", "../outside"), item("2", ".."), item("3", "/absolute"),
            item("4", "folder\\evil\nfile"), item("5", "é" * 230 + ".png"),
        ]
        self.assertEqual(BatchDownload(selection, self.out).run(self.client), (5, 0))
        self.assertFalse((self.root / "outside").exists())
        self.assertEqual(len(self.names()), 5)
        for path in self.out.iterdir():
            self.assertTrue(path.is_file())
            self.assertTrue(path.name.isprintable())
            self.assertFalse(path.name.startswith("."))
            self.assertLessEqual(len(path.name.encode()), 255)

    def test_folder_cycles_denied_and_trash_do_not_pull_unselected_data(self):
        entries = [
            item("back", "Cross drive", SHORTCUT),
            item("folder", mime=FOLDER),
            item("private", capabilities={"canDownload": False}),
            item("form", mime=GOOGLE + "form"),
            item("deleted", trashed=True),
            item("ok"), item("ok"),
        ]
        self.api.list_files.return_value = entries
        batch = BatchDownload([item("folder", mime=FOLDER)], self.out)
        self.assertEqual(batch.run(self.client), (1, 1))
        self.assertEqual(batch.skipped, 4)
        self.assertEqual(self.names(), {"folder", "folder/ok"})
        self.api.resolve.assert_not_called()
        self.api.list_files.assert_called_once()
        self.api.download.assert_called_once()

    def test_explicit_shortcuts_only_resolve_to_files(self):
        self.api.resolve.side_effect = [
            item("outside", mime=FOLDER), item("original", mime=GOOGLE + "document")
        ]
        batch = BatchDownload([
            item("a", "Shared folder", SHORTCUT), item("b", "Notes", SHORTCUT)
        ], self.out)
        self.assertEqual(batch.run(self.client), (1, 0))
        self.assertEqual(batch.skipped, 1)
        self.assertEqual(self.names(), {"Notes.docx"})
        self.assertEqual((self.out / "Notes.docx").read_text(), "original")
        self.api.list_files.assert_not_called()

    def test_cancel_mid_file_and_retry_finish_without_duplicate_files_or_listings(self):
        def cancel_once(entry, path):
            self.write(entry, path)
            if entry["id"] == "two":
                self.client.cancel.set()

        self.api.list_files.return_value = [item("one"), item("two"), item("three")]
        self.api.download.side_effect = cancel_once
        batch = BatchDownload([item("tree", mime=FOLDER)], self.out)
        with self.assertRaises(Cancelled):
            batch.run(self.client)
        self.assertEqual(self.names(), {"tree", "tree/one"})
        self.client.cancel.clear()
        self.api.download.side_effect = self.write
        self.assertEqual(batch.run(self.client), (3, 1))
        self.assertEqual(batch.run(self.client), (3, 1))
        self.assertEqual(self.names(), {"tree", "tree/one", "tree/two", "tree/three"})
        self.assertEqual([c.args[0]["id"] for c in self.api.download.call_args_list],
                         ["one", "two", "two", "three"])
        self.api.list_files.assert_called_once()

    def test_failed_folder_retries_only_unfinished_selection(self):
        self.api.list_files.side_effect = [DriveError("Folder is unavailable"), [item("nested")]]
        batch = BatchDownload([item("folder", mime=FOLDER), item("saved")], self.out)
        with self.assertRaisesRegex(UserError, "1 unfinished.*Folder is unavailable"):
            batch.run(self.client)
        self.assertEqual(self.names(), {"saved"})
        self.assertEqual(batch.run(self.client), (2, 1))
        self.assertEqual(self.names(), {"folder", "saved", "folder/nested"})
        self.assertEqual(self.api.download.call_count, 2)

    def test_stall_stops_work_and_retry_refuses_account_switch_or_folder_substitution(self):
        self.api.list_files.return_value = [item("one"), item("two")]
        self.api.download.side_effect = Stalled("Server did not respond")
        batch = BatchDownload([item("folder", mime=FOLDER)], self.out)
        with self.assertRaisesRegex(UserError, "Server did not respond"):
            batch.run(self.client)
        self.api.download.assert_called_once()
        self.client.api = Mock()
        with self.assertRaisesRegex(UserError, "original connection"):
            batch.run(self.client)
        self.client.api = self.api
        (self.out / "folder").rename(self.root / "original")
        (self.out / "folder").mkdir()
        with self.assertRaisesRegex(UserError, "folder changed"):
            batch.run(self.client)
        self.api.download.assert_called_once()
        self.assertEqual(self.names(), {"folder"})

    def test_refuse_unsafe_destination_or_escape_from_folder(self):
        alias = self.root / "alias"
        alias.symlink_to(self.out, target_is_directory=True)
        (self.out / "subdir").mkdir()
        for directory in (alias / "subdir", self.out / "..", Path("relative"), self.client.base / "offline"):
            with self.subTest(directory=directory), self.assertRaises(UserError):
                BatchDownload([item("x")], directory).run(self.client)
        self.api.list_files.return_value = [item("escaped", parents=["other"])]
        with self.assertRaisesRegex(UserError, "outside the selected folder"):
            BatchDownload([item("folder", mime=FOLDER)], self.out).run(self.client)
        self.api.download.assert_not_called()

    def test_parent_swap_during_download_does_not_redirect_the_copy(self):
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()

        def substitute(entry, path):
            self.write(entry, path)
            self.out.rename(self.root / "original")
            self.out.symlink_to(elsewhere, target_is_directory=True)

        self.api.download.side_effect = substitute
        batch = BatchDownload([item("file")], self.out)
        with self.assertRaises(UserError):
            batch.run(self.client)
        with self.assertRaises(UserError):
            batch.run(self.client)
        self.assertFalse(list(elsewhere.iterdir()))
        self.out.unlink()
        (self.root / "original").rename(self.out)
        self.assertEqual(batch.run(self.client), (1, 0))
        self.api.download.assert_called_once()

    def test_malformed_folder_listing_is_retryable_and_never_downloads_a_partial_tree(self):
        batch = BatchDownload([item("tree", mime=FOLDER)], self.out)
        for listing in (
            None, [item("ok"), {}], [item("unsafe", parents="tree")],
            [item("bad", capabilities=None)], [item("bad", name="\udcff")],
        ):
            self.api.list_files.return_value = listing
            with self.subTest(listing=listing), self.assertRaisesRegex(UserError, "1 unfinished"):
                batch.run(self.client)
            self.assertFalse(self.names())
            self.api.download.assert_not_called()
        self.api.list_files.return_value = [item("ok")]
        self.assertEqual(batch.run(self.client), (1, 1))
        self.assertEqual(self.names(), {"tree", "tree/ok"})

    def test_cancellation_during_listing_does_not_create_a_folder(self):
        def listing(*args, **kwargs):
            self.client.cancel.set()
            return [item("one")]

        self.api.list_files.side_effect = listing
        with self.assertRaises(Cancelled):
            BatchDownload([item("folder", mime=FOLDER)], self.out).run(self.client)
        self.assertFalse(self.names())
        self.api.download.assert_not_called()
