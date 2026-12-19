# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise folder uploads through all four real adapters using in-memory HTTP replies."""

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

import test_drive as google
import test_onedrive as microsoft
import test_providers as other
from gclsync_app import drive, onedrive, providers
from gclsync_app.batch_upload import BatchUpload
from gclsync_app.client import Client, FOLDER


class UploadSourceTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "Dir"
        self.folder.mkdir()
        self.file = self.folder / "Hello.txt"
        self.file.write_bytes(other.DATA)
        self.client = Client(Mock(), Event(), self.root / "data")
        self.args = (Mock(return_value="fake"), self.client.progress, self.client.cancel)
        http = patch("gclsync_app.network.request", side_effect=AssertionError("unexpected request"))
        self.request = http.start()
        self.addCleanup(http.stop)

    def upload(self, provider, responses):
        self.addCleanup(provider.close)
        self.client.api = provider
        self.request.side_effect = responses
        plan = BatchUpload([self.folder], "root")
        plan.scan(self.client)
        self.request.assert_not_called()
        self.assertEqual(plan.run(self.client), (1, 1))
        self.assertEqual(self.file.read_bytes(), other.DATA)
        return self.request.call_args_list

    def conflict_upload(self, provider, responses, choice="replace"):
        self.addCleanup(provider.close)
        self.client.api = provider
        self.request.side_effect = responses
        plan = BatchUpload([self.file], "root").scan(self.client)
        decide = Mock(return_value=choice)
        self.assertEqual(plan.run(self.client, decide), (1, 0))
        decide.assert_called_once()
        self.assertTrue(decide.call_args.args[0].replaceable)
        self.assertEqual(self.file.read_bytes(), other.DATA)
        return self.request.call_args_list

    def test_replace_drive_uses_get_etag_and_never_renames(self):
        old = dict(google.file(b"old", version="1"), name=self.file.name, parents=["driveRoot"])
        row = google.response({"files": [old]})
        doc = google.response(old, ETag='"old"')
        new = dict(google.file(other.DATA), name=self.file.name, parents=["driveRoot"])
        calls = self.conflict_upload(drive.Drive(*self.args), [
            row, doc, row, doc, doc, google.init(), doc, google.response(new, ETag='"new"'),
        ])
        patch, put = calls[-3], calls[-1]
        self.assertEqual(patch.args[1:3], ("PATCH", drive.UPLOAD + "/blob"))
        self.assertEqual(patch.kwargs["json"], {})
        for write in (patch, put):
            self.assertEqual(write.kwargs["headers"]["If-Match"], '"old"')
        self.assertEqual(put.kwargs["data"], other.DATA)

    def test_keep_drive_copies_use_a_new_number_even_if_drive_allows_duplicate_names(self):
        doc = dict(google.file(b"old"), name=self.file.name)
        occupied = dict(doc, id="copy1", name="Hello (1).txt")
        listing = google.response({"files": [doc, occupied]})
        copy = dict(google.file(other.DATA), id="copy2", name="Hello (2).txt")
        calls = self.conflict_upload(drive.Drive(*self.args), [
            listing, google.response(doc, ETag='"old"'), listing,
            google.init(), google.response(copy, ETag='"new"'),
        ], "keep")
        create = calls[-2]
        self.assertEqual(create.args[1:3], ("POST", drive.UPLOAD))
        self.assertEqual(create.kwargs["json"], {"name": copy["name"], "parents": ["root"]})
        self.assertNotIn("If-Match", create.kwargs["headers"])

    def test_replace_onedrive_matches_case_insensitively_and_writes_by_id(self):
        old = microsoft.file(b"old", name="HELLO.txt")
        row, doc = microsoft.reply({"value": [old]}), microsoft.reply(old)
        calls = self.conflict_upload(onedrive.OneDrive(*self.args), [
            row, doc, row, doc, microsoft.reply({"uploadUrl": microsoft.UPLOAD}), doc,
            microsoft.reply(microsoft.file(other.DATA, name=old["name"], eTag='"v2"')),
        ])
        create = calls[-3]
        self.assertIn("/items/" + old["id"] + "/createUploadSession", create.args[2])
        self.assertEqual(create.kwargs["headers"]["If-Match"], microsoft.TAG)
        self.assertEqual(create.kwargs["json"]["item"][microsoft.BEHAVIOR], "replace")
        self.assertEqual(calls[-1].kwargs["data"], other.DATA)

    def test_replace_dropbox_matches_case_insensitively_and_checks_the_revision(self):
        old = other.dbfile(b"old", name="hello.TXT", path_display="/hello.TXT")
        row, doc = other.reply({"entries": [old]}), other.reply(old)
        calls = self.conflict_upload(providers.Dropbox(*self.args), [
            row, doc, row, doc, doc,
            other.reply(other.dbfile(rev="changed", name=old["name"], path_display="/hello.TXT")),
        ])
        commit = json.loads(calls[-1].kwargs["headers"]["Dropbox-API-Arg"])
        self.assertEqual(commit["path"], old["id"])
        self.assertEqual(commit["mode"], {".tag": "update", "update": old["rev"]})
        self.assertTrue(commit["strict_conflict"])
        self.assertFalse(commit["autorename"])

    def test_replace_nextcloud_puts_only_the_selected_version(self):
        written = []

        def request(session, method, url, cancel, **options):
            if url == other.BASE + "/":
                self.assertEqual(method, "PROPFIND")
                return other.dav(other.davrow("/", "1", folder=True), other.davrow())
            self.assertEqual(url, other.BASE + "/Hello.txt")
            if method == "PUT":
                self.assertEqual(options["headers"]["If-Match"], other.ETAG)
                written.append(b"".join(options["data"]))
                return other.reply(status=204, ETag='"new"')
            self.assertEqual(method, "PROPFIND")
            return other.dav(other.davrow(tag='"new"' if written else other.ETAG))

        self.conflict_upload(providers.Nextcloud(other.SERVER, "ada", *self.args), request)
        self.assertEqual(written, [other.DATA])

    def test_replaced_regular_file_does_not_send_bytes_on_any_provider(self):
        expected = drive._source_stamp(self.file.stat())
        replacement = self.root / "other"
        replacement.write_bytes(b"secret")
        replacement.replace(self.file)
        for api in (
            drive.Drive(*self.args), onedrive.OneDrive(*self.args), providers.Dropbox(*self.args),
            providers.Nextcloud(other.SERVER, "ada", *self.args),
        ):
            self.addCleanup(api.close)
            with self.subTest(api=type(api).__name__):
                self.assertTrue(api.checks_source_stamp)
                with self.assertRaisesRegex(drive.Conflict, "selected file changed"):
                    api.upload(self.file, "root", source_stamp=expected)
        self.request.assert_not_called()
        self.args[0].assert_not_called()

    def test_google_upload_uses_created_parent_and_original_basename(self):
        folder = dict(id="newFolder", name="Dir", mimeType=FOLDER, parents=["opaqueDriveRoot"])
        doc = dict(google.file(other.DATA), parents=["newFolder"], name=self.file.name)
        calls = self.upload(drive.Drive(*self.args), [
            google.response({"files": []}), google.response(folder),
            google.response({"files": []}), google.init(), google.response(doc, ETag='"etag"'),
        ])
        self.assertEqual(len(calls), 5)
        self.assertIn("'root' in parents", calls[0].kwargs["params"]["q"])
        self.assertEqual(calls[1].kwargs["json"]["mimeType"], FOLDER)
        self.assertIn("'newFolder' in parents", calls[2].kwargs["params"]["q"])
        self.assertEqual(calls[3].kwargs["json"], {"name": "Hello.txt", "parents": ["newFolder"]})
        self.assertEqual(calls[4].kwargs["data"], other.DATA)

    def test_onedrive_uploads_into_the_new_folder_with_conflict_behavior_fail(self):
        meta = microsoft.folder()
        item = microsoft.file(other.DATA, name=self.file.name, parentReference={"id": meta["id"]})
        calls = self.upload(onedrive.OneDrive(*self.args), [
            microsoft.reply({"value": []}), microsoft.reply(meta, 201),
            microsoft.reply({"value": []}),
            microsoft.reply({"uploadUrl": microsoft.UPLOAD}), microsoft.reply(item, 201),
        ])
        self.assertEqual(len(calls), 5)
        self.assertEqual(calls[1].kwargs["json"][microsoft.BEHAVIOR], "fail")
        self.assertTrue(calls[2].args[2].endswith(meta["id"] + "/children"))
        self.assertIn(meta["id"] + ":/Hello.txt:", calls[3].args[2])
        self.assertEqual(calls[3].kwargs["json"]["item"][microsoft.BEHAVIOR], "fail")
        self.assertEqual(calls[4].kwargs["data"], other.DATA)

    def test_dropbox_adds_inside_created_folder_without_replacing_files(self):
        folder = other.dbdir()
        calls = self.upload(providers.Dropbox(*self.args), [
            other.reply({"entries": []}), other.reply({"metadata": folder}),
            other.reply({"entries": []}), other.reply(folder),
            other.reply(other.dbfile(path_display="/Dir/Hello.txt")),
        ])
        self.assertEqual(len(calls), 5)
        self.assertEqual(json.loads(calls[1].kwargs["data"])["path"], "/Dir")
        self.assertEqual(json.loads(calls[2].kwargs["data"])["path"], folder["id"])
        upload = json.loads(calls[-1].kwargs["headers"]["Dropbox-API-Arg"])
        self.assertEqual(upload["path"], "/Dir/Hello.txt")
        self.assertEqual(upload["mode"], "add")
        self.assertTrue(upload["strict_conflict"])
        self.assertEqual(calls[-1].kwargs["data"], other.DATA)

    def test_nextcloud_uses_mkcol_and_guarded_put(self):
        sent = []

        def request(session, method, url, cancel, **options):
            if method == "PROPFIND" and url == other.BASE + "/":
                self.assertEqual(options["headers"]["Depth"], "1")
                return other.dav(other.davrow("/", "1", folder=True))
            if method == "MKCOL":
                self.assertTrue(url.endswith("/Dir"))
                self.assertEqual(options["headers"]["If-None-Match"], "*")
                return other.reply(status=201)
            if method == "PROPFIND" and url.endswith("/Dir"):
                return other.dav(other.davrow("/Dir", "10", folder=True))
            self.assertTrue(url.endswith("/Dir/Hello.txt"))
            if method == "PUT":
                self.assertEqual(options["headers"]["If-None-Match"], "*")
                sent.append(b"".join(options["data"]))
                return other.reply(status=201, ETag=other.ETAG)
            self.assertEqual(method, "PROPFIND")
            sha = hashlib.sha256(other.DATA).hexdigest()
            return other.dav(other.davrow("/Dir/Hello.txt", sha=sha))

        self.upload(providers.Nextcloud(other.SERVER, "ada", *self.args), request)
        self.assertEqual(sent, [other.DATA])
