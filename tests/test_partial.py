# SPDX-License-Identifier: GPL-3.0-or-later
"""User-triggered retry must respect version, offset and account boundaries."""

from tempfile import TemporaryDirectory
from pathlib import Path
from threading import Event
from unittest import TestCase
from unittest.mock import patch
from gclsync_app import providers
from gclsync_app.drive import Cancelled, Conflict
from test_providers import DATA, ETAG, SERVER, dbfile, dbread, reply


class PrefixTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "copy"
        self.cancel = Event()

    def interrupted(self, cls):
        def update(text, done, total):
            if done and "Resuming" not in text:
                self.cancel.set()

        args = (lambda *_: "test", update, self.cancel)
        if cls is providers.Dropbox:
            api = cls(*args)
            item = api._item(dbfile())
            response = dbread(DATA[:2])
        else:
            api = cls(SERVER, "ada", *args)
            item = {"id": "nc:5", "etag": ETAG, "mimeType": "text/plain", "size": "6"}
            api._paths["nc:5"] = "/example.txt"
            response = reply(DATA[:2], ETag=ETAG)
        self.addCleanup(api.close)
        with patch.object(api, "_read", return_value=response), self.assertRaises(Cancelled):
            api.download(item, self.out)
        self.assertFalse(self.out.exists())
        saved = api._downloads[item["id"]]
        self.assertFalse(saved.handle.closed)
        self.assertEqual(saved.offset, 2)
        api.release_connections()
        self.cancel.clear()
        api.progress = lambda *args: None
        return api, item, saved

    def test_reopen_both_services_from_confirmed_offset(self):
        for cls in (providers.Dropbox, providers.Nextcloud):
            with self.subTest(cls=cls):
                api, item, saved = self.interrupted(cls)
                headers = {"Content-Range": "bytes 2-5/6"}
                response = (
                    dbread(DATA[2:], status=206, **headers)
                    if cls is providers.Dropbox
                    else reply(DATA[2:], 206, ETag=ETAG, **headers)
                )
                with patch.object(api, "_read", return_value=response) as read:
                    api.download(item, self.out)
                read.assert_called_once_with(item, 2)
                self.assertEqual(self.out.read_bytes(), DATA)
                self.assertTrue(saved.handle.closed)
                self.out.unlink()

    def test_new_version_restarts_at_zero(self):
        api, item, saved = self.interrupted(providers.Nextcloud)
        item["etag"] = '"different"'
        with patch.object(api, "_read", return_value=reply(b"update", ETag=item["etag"])) as read:
            api.download(item, self.out)
        read.assert_called_once_with(item, 0)
        self.assertTrue(saved.handle.closed)
        self.assertEqual(self.out.read_bytes(), b"update")

    def test_disconnect_drops_checkpoint(self):
        api, item, saved = self.interrupted(providers.Dropbox)
        api.close()
        self.assertTrue(saved.handle.closed)
        self.assertFalse(api._downloads)

    def test_invalid_range_does_not_leave_saved_data(self):
        api, item, saved = self.interrupted(providers.Nextcloud)
        with patch.object(api, "_read", return_value=reply(DATA)), self.assertRaises(Conflict):
            api.download(item, self.out)
        self.assertTrue(saved.handle.closed)
        self.assertFalse(self.out.exists())
