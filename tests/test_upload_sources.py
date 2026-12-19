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
            google.response(folder), google.init(), google.response(doc, ETag='"etag"'),
        ])
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0].kwargs["json"]["mimeType"], FOLDER)
        self.assertEqual(calls[1].kwargs["json"], {"name": "Hello.txt", "parents": ["newFolder"]})
        self.assertEqual(calls[2].kwargs["data"], other.DATA)

    def test_onedrive_uploads_into_the_new_folder_with_conflict_behavior_fail(self):
        meta = microsoft.folder()
        item = microsoft.file(other.DATA, name=self.file.name, parentReference={"id": meta["id"]})
        calls = self.upload(onedrive.OneDrive(*self.args), [
            microsoft.reply(meta, 201), microsoft.reply({"uploadUrl": microsoft.UPLOAD}),
            microsoft.reply(item, 201),
        ])
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0].kwargs["json"][microsoft.BEHAVIOR], "fail")
        self.assertIn(meta["id"] + ":/Hello.txt:", calls[1].args[2])
        self.assertEqual(calls[1].kwargs["json"]["item"][microsoft.BEHAVIOR], "fail")
        self.assertEqual(calls[2].kwargs["data"], other.DATA)

    def test_dropbox_adds_inside_created_folder_without_replacing_files(self):
        folder = other.dbdir()
        calls = self.upload(providers.Dropbox(*self.args), [
            other.reply({"metadata": folder}), other.reply(folder),
            other.reply(other.dbfile(path_display="/Dir/Hello.txt")),
        ])
        self.assertEqual(len(calls), 3)
        self.assertEqual(json.loads(calls[0].kwargs["data"])["path"], "/Dir")
        upload = json.loads(calls[-1].kwargs["headers"]["Dropbox-API-Arg"])
        self.assertEqual(upload["path"], "/Dir/Hello.txt")
        self.assertEqual(upload["mode"], "add")
        self.assertTrue(upload["strict_conflict"])
        self.assertEqual(calls[-1].kwargs["data"], other.DATA)

    def test_nextcloud_uses_mkcol_and_guarded_put(self):
        sent = []

        def request(session, method, url, cancel, **options):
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
