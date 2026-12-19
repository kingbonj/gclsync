# SPDX-License-Identifier: GPL-3.0-or-later
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock

from gclsync_app.client import Client, GOOGLE, UserError
from gclsync_app import drops


class DropTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)

    def test_file_uris_roundtrip_and_deduplicate(self):
        a, b = self.base / "a #1+é.txt", self.base / "two%20.txt"
        self.assertEqual(drops.incoming([a.as_uri(), b.as_uri(), a.as_uri()]), [a, b])
        self.assertEqual(drops.local_uri("file://localhost/tmp/a.txt"), Path("/tmp/a.txt"))

    def test_nonlocal_and_malformed_drops_are_rejected(self):
        for uri in [
            None,
            "https://example.org/x",
            "smb://other/share",
            "file://evil/tmp/x",
            "file:/tmp/a%00b",
            "file:/tmp/%ff",
            "file:relative",
            "file:////server/a",
            "file:/tmp/%2e%2e/private",
            "file:/tmp/x?query",
            "file:///tmp/a#b",
            "file:/tmp/%what",
            "file:///run/user/1000/gvfs/google-drive/account/doc",
            "file:/tmp/a%0Ab",
        ]:
            with self.subTest(uri=uri), self.assertRaises(UserError):
                drops.local_uri(uri)

    def test_no_reference_or_unbounded_uploads(self):
        for items in [
            [],
            ["file:///tmp/link.GCLSYNC"],
            ["file:///tmp/link.clysync-folder"],
            ["file:///tmp/file"] * 501,
            ["file:///tmp/file", "file:///tmp/link.gfolder"],
        ]:
            with self.assertRaises(UserError):
                drops.incoming(items)

    def test_batch_accepts_local_trees_and_rejects_explicit_symlinks(self):
        f = self.base / "f"
        f.write_text("test")
        link = self.base / "symlink"
        link.symlink_to(f)
        directory = self.base / "sub"
        directory.mkdir()
        (directory / "inside").touch()
        alias = self.base / "alias"
        alias.symlink_to(directory)
        from gclsync_app.batch_upload import BatchUpload

        client = Client(Mock(), Event(), self.base)
        client.api = Mock()
        batch = BatchUpload([f, directory], "root")
        batch.scan(client)
        self.assertEqual((batch.files, batch.folders), (2, 1))
        for bad in [link, alias, alias / "inside"]:
            with self.assertRaises(UserError):
                BatchUpload([f, bad], "root").scan(client)
        self.assertFalse(client.api.mock_calls)

    def test_xds_destination_must_match_the_proposed_name(self):
        self.assertEqual(drops.destination("file:///tmp/part%201", "part 1"), Path("/tmp/part 1"))
        for uri in [
            "file:///tmp/replacement",
            "file:///tmp/.config/part%201",
            "file://host/foo/part%201",
        ]:
            with self.assertRaises(UserError):
                drops.destination(uri, "part 1")

    def test_suggested_names_and_native_exports(self):
        doc = {"name": "../Budget", "mimeType": GOOGLE + "spreadsheet"}
        self.assertEqual(drops.suggested_name(doc), "_Budget.xlsx")
        self.assertEqual(drops.suggested_name({"name": "..."}), "Download")
        name = drops.suggested_name({"name": "é" * 180 + ".pdf"})
        self.assertLessEqual(len(os.fsencode(name)), 240)
        self.assertTrue(name.endswith(".pdf"))
        self.assertNotIn("\u202e", drops.suggested_name({"name": "a\u202e.pdf"}))

    def test_direct_save_numbers_duplicates_and_preserves_the_original(self):
        from gclsync_app.batch_download import SingleDownload

        client = Client(Mock(), Event(), self.base)
        client.api = Mock()
        client.api.download.side_effect = lambda item, path: path.write_text("download")
        dst = self.base / "report.txt"
        dst.write_text("existing")
        job = SingleDownload({"id": "abc"}, drops.destination(dst.as_uri(), dst.name))
        saved = job.run(client)
        self.assertEqual(saved.name, "report (1).txt")
        self.assertEqual(saved.read_text(), "download")
        self.assertEqual(dst.read_text(), "existing")
        self.assertEqual(job.run(client), saved)
        client.api.download.assert_called_once()

    def test_drop_queue_is_scoped_to_the_current_upload_and_its_metadata_refresh(self):
        app = Mock(connected=True, busy=True, stopping=False, exiting=False, _modal=0, view="folder")
        for task in ("upload", "upload-scan", "upload-refresh"):
            app._task_kind = task
            self.assertTrue(drops.accepts_uploads(app))
            self.assertFalse(drops.available(app))
        for task in ("download", "sync", "update", None):
            app._task_kind = task
            self.assertFalse(drops.accepts_uploads(app))
        app._task_kind = "upload"
        for key, value in (("connected", False), ("stopping", True), ("exiting", True),
                           ("_modal", 1), ("view", "trash")):
            with self.subTest(key=key):
                old = getattr(app, key)
                setattr(app, key, value)
                self.assertFalse(drops.accepts_uploads(app))
                setattr(app, key, old)

    def test_drop_only_in_idle_connected_session(self):
        app = Mock(connected=True, busy=False, stopping=False, exiting=False, _modal=0)
        self.assertTrue(drops.available(app))
        for key in ("busy", "stopping", "exiting", "_modal"):
            setattr(app, key, True)
            self.assertFalse(drops.available(app))
            setattr(app, key, False)
        app.connected = False
        self.assertFalse(drops.available(app))
