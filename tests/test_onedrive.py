# SPDX-License-Identifier: GPL-3.0-or-later
"""OneDrive contracts exercised without accounts, browser login or a network."""

import base64
import hashlib
import json
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch

import requests

from gclsync_app import onedrive
from gclsync_app.drive import Cancelled, Conflict, DriveError, FOLDER, NotFound
from gclsync_app.offline import Store


BASE = "https://graph.microsoft.com/v1.0/me/drive"
DRIVE_ID = "b!drive-1"
KEY = "ABCD!123"
ROOT = "ABCD!101"
TAG = '"{04343434-1234-1234-1234-123456789012},1"'
WEB = "https://example-my.sharepoint.com/personal/a/Documents/test.txt"
DOWNLOAD = "https://a.files.1drv.com/path?auth=private"
UPLOAD = "https://example-my.sharepoint.com/personal/a/_api/upload?token=private"
BEHAVIOR = "@microsoft.graph.conflictBehavior"
DATA = b"hello!"


def reply(body=None, status=200, **headers):
    result = requests.Response()
    result.status_code = status
    result.headers.update(headers)
    result._content = body if isinstance(body, bytes) else json.dumps(body or {}).encode()
    result._content_consumed = True
    return result


def file(data=DATA, **extra):
    sha = hashlib.sha1(data, usedforsecurity=False).hexdigest().upper()
    return {
        "id": KEY,
        "name": "test.txt",
        "eTag": TAG,
        "size": len(data),
        "parentReference": {"id": ROOT, "driveId": DRIVE_ID},
        "file": {"mimeType": "text/plain", "hashes": {"sha1Hash": sha}},
        "webUrl": WEB,
        **extra,
    }


def folder(**extra):
    return {"id": "ABCD!900", "name": "Dir", "eTag": TAG, "folder": {}, **extra}


def redirect(url=DOWNLOAD):
    return reply(status=302, Location=url)


class OneDriveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.txt"
        self.cancel = Event()
        self.token = Mock(return_value="secret")
        self.progress = Mock()
        self.api = onedrive.OneDrive(self.token, self.progress, self.cancel)
        self.addCleanup(self.api.close)
        http = patch.object(onedrive.network, "request", side_effect=AssertionError("unexpected HTTP"))
        self.send = http.start()
        self.addCleanup(http.stop)

    def queue(self, *responses):
        self.send.reset_mock()
        self.send.side_effect = responses

    def call(self, n=-1):
        return self.send.call_args_list[n]

    def test_account_is_lazy_drive_scoped_and_disconnect_drops_sessions(self):
        self.assertFalse(self.send.called or self.token.called)
        self.assertIsNone(self.api._session)
        self.assertIsNone(self.api._transfer_session)
        self.queue(
            reply(status=401),
            reply({
                "id": DRIVE_ID,
                "owner": {"user": {"displayName": "Alex", "email": "alex@example.invalid"}},
                "quota": {"total": 70, "used": 12},
            }),
        )
        profile = self.api.about()
        self.assertEqual(profile["user"], {
            "permissionId": DRIVE_ID, "displayName": "Alex", "emailAddress": "alex@example.invalid",
        })
        self.assertEqual(profile["storageQuota"], {"usage": "12", "limit": "70"})
        self.assertEqual([call.args[0] for call in self.token.call_args_list], [False, True])
        self.assertEqual(self.call().args[1:3], ("GET", BASE))
        self.assertEqual(self.call().kwargs["headers"]["Authorization"], "Bearer secret")
        self.assertFalse(self.call().kwargs["allow_redirects"])
        self.assertFalse(self.call().args[0].trust_env)
        self.queue(reply({"id": DRIVE_ID}), reply({"id": "different"}))
        self.assertEqual(self.api.about()["user"]["displayName"], "OneDrive")
        with self.assertRaises(Conflict):
            self.api.about()
        self.api.close()
        self.assertIsNone(self.api._session)
        with self.assertRaises(Cancelled):
            self.api.about()

    def test_browse_and_search_are_metadata_only_and_scope_each_page(self):
        url = BASE + "/root/children?$skiptoken=test"
        self.queue(
            reply({"id": DRIVE_ID}),
            reply({"value": [
                folder(), file(**{"@microsoft.graph.downloadUrl": DOWNLOAD}),
                file(id="shortcut", remoteItem={}), file(id="gone", deleted={}),
                file(id="other", parentReference={"driveId": "unrelated"}),
            ], "@odata.nextLink": url}),
            reply({"value": [file()]}),
        )
        self.api.about()
        directory, item = self.api.list_files()
        self.assertEqual(directory["mimeType"], FOLDER)
        self.assertEqual(item["parents"], ["root"])
        self.assertEqual(item["version"], TAG)
        self.assertEqual(item["etag"], TAG)
        self.assertFalse(item["capabilities"]["canCopy"])
        self.assertNotIn("copy", self.api.features)
        self.assertNotIn("private", str(item))
        self.assertEqual(onedrive.web_link(item), WEB)
        self.assertEqual(self.call(1).args[2], BASE + "/root/children")
        self.assertNotIn("downloadUrl", self.call(1).kwargs["params"]["$select"])
        self.assertEqual(self.call().args[2], url)
        self.assertIsNone(self.call().kwargs["params"])
        self.assertIsNone(self.api._transfer_session)
        self.queue(reply({"value": [file()]}))
        self.assertEqual(len(self.api.list_files(view="search", query="Ada's #1/a")), 1)
        self.assertEqual(self.call().args[2], BASE + "/root/search(q='Ada%27%27s%20%231%2Fa')")
        self.assertEqual(self.api.list_files(view="search", query=" "), [])
        self.assertEqual(self.send.call_count, 1)
        self.queue(reply({"value": []}))
        self.api.list_files(directory["id"])
        self.assertEqual(self.call().args[2], BASE + "/items/ABCD!900/children")

    def test_pages_redirects_and_malformed_ids_cannot_forward_oauth(self):
        for url in (
            "http://graph.microsoft.com/v1.0/me/drive/",
            "https://graph.microsoft.com.evil.invalid/v1.0/me/drive/",
            "https://graph.microsoft.com@bad.invalid/v1.0/me/drive/",
            "https://example-my.sharepoint.com/next",
            "https://graph.microsoft.com/v1.0/me/messages",
            BASE + "/%2e%2e/messages",
            BASE + "/items/ABCD!123/content",
            "https://graph.microsoft.com/v1.0/drives/other/root/children",
        ):
            self.queue(reply({"value": [], "@odata.nextLink": url}))
            with self.assertRaises(DriveError):
                self.api.list_files()
            self.assertEqual(self.send.call_count, 1)
        page = {"value": [], "@odata.nextLink": BASE + "/root/children?$skiptoken=x"}
        self.queue(reply(page), reply(page))
        with self.assertRaises(DriveError):
            self.api.list_files()
        for key in ("..", "/else", "abc\r\n", "foo?x", "%2f", "#1"):
            with self.assertRaises(DriveError):
                self.api.get(key)
        self.assertEqual(self.send.call_count, 2)
        self.queue(reply(file(id="other")))
        with self.assertRaises(Conflict):
            self.api.get(KEY)

    def test_download_resumes_only_on_the_data_host_without_credentials(self):
        self.queue(
            redirect(), reply(DATA[:2]), redirect(),
            reply(DATA[2:], 206, **{"Content-Range": "bytes 2-5/6"}),
        )
        self.api.download(self.api._item(file()), self.path)
        self.assertEqual(self.path.read_bytes(), DATA)
        self.assertEqual(self.call(0).args[2], BASE + "/items/" + KEY + "/content")
        self.assertNotIn("Range", self.call(2).kwargs["headers"])
        self.assertEqual(self.call().args[2], DOWNLOAD)
        self.assertEqual(self.call().kwargs["headers"], {"Range": "bytes=2-"})
        self.assertIsNot(self.call(0).args[0], self.call(1).args[0])
        self.assertFalse(self.call().args[0].trust_env)
        self.assertNotIn("Authorization", self.call().args[0].headers)
        for call in self.send.call_args_list:
            self.assertFalse(call.kwargs["allow_redirects"])
            self.assertIs(call.args[3], self.cancel)
        self.api.release_connections()
        self.assertIsNone(self.api._transfer_session)
        self.assertIsNone(self.api._session)

    def test_migrated_personal_storage_supports_upload_and_download_without_oauth(self):
        location = "https://my.microsoftpersonalcontent.com/personal/a/_layouts/15/download.aspx"
        self.queue(redirect(location), reply(DATA), reply({"uploadUrl": location}), reply(file(), 201))
        self.api.download(self.api._item(file()), self.path)
        self.api.upload(self.path, "root")
        for index in (1, 3):
            self.assertEqual(self.call(index).args[2], location)
            self.assertNotIn("Authorization", self.call(index).kwargs["headers"])
        for link in (location, UPLOAD, WEB + "?tempauth=private", WEB + "?access_token=private"):
            self.assertIsNone(onedrive.web_link({"webViewLink": link}))

    def test_untrusted_links_and_errors_do_not_escape_or_disclose_the_url(self):
        item = self.api._item(file())
        for url in (
            "http://abc.1drv.com/a", "https://abc.1drv.com.evil.invalid/a",
            "https://fake@abc.sharepoint.com/a", "https://abc.sharepoint.com:8123",
            "https://evil.invalid\\@example.sharepoint.com/a", "file:///etc/passwd",
            "https://[::1]/", "https://127.0.0.1/", "https://example.sharepoint.com/\n",
            "https://my.microsoftpersonalcontent.com.evil.invalid/path",
        ):
            self.assertIsNone(onedrive.web_link({"webViewLink": url}))
            self.queue(redirect(url))
            with self.assertRaises(DriveError):
                self.api.download(item, self.path)
            self.assertEqual(self.send.call_count, 1)
            self.assertFalse(self.path.exists())
        for result in (requests.ConnectionError(DOWNLOAD), redirect(), reply(status=403)):
            self.queue(redirect(), result)
            with self.assertRaises(DriveError) as error:
                self.api.download(item, self.path)
            self.assertNotIn("private", str(error.exception))
            self.assertNotIsInstance(error.exception, NotFound)
            self.assertFalse(self.path.exists())

    def test_reject_corruption_ignored_range_and_changed_untagged_content(self):
        for responses in (
            [redirect(), reply(b"wrong!")],
            [redirect(), reply(b"he"), redirect(), reply(DATA)],
            [redirect(), reply(b"he"), redirect(), reply(DATA[2:], 206)],
        ):
            self.queue(*responses)
            with self.assertRaises(Conflict):
                self.api.download(self.api._item(file()), self.path)
            self.assertFalse(self.path.exists())
        self.queue(redirect(), reply(DATA), reply(file(eTag='"later"')))
        with self.assertRaises(Conflict):
            self.api.download(self.api._item(file(file={})), self.path)
        self.assertFalse(self.path.exists())

    def test_quickxor_hash_matches_direct_rotation_across_fragment_boundaries(self):
        data = bytes(range(256)) * 9 + b"tail"
        expected = len(data) << 96
        for i, byte in enumerate(data):
            value = byte << (i * 11 % 160)
            expected ^= ((value & ((1 << 160) - 1)) | (value >> 160))
        digest = onedrive._Digest()
        for i in range(0, len(data), 49):
            digest.update(data[i : i + 49])
        self.assertEqual(digest.quick_xor(), base64.b64encode(expected.to_bytes(20, "little")).decode())
        self.queue(redirect(), reply(data))
        raw = file(data, file={"hashes": {"quickXorHash": digest.quick_xor()}})
        self.api.download(self.api._item(raw), self.path)
        self.assertEqual(self.path.read_bytes(), data)

    def test_new_upload_uses_fail_semantics_and_never_authenticates_transfer_host(self):
        self.path.write_bytes(DATA)
        name = "Test #é%.txt"
        self.queue(reply({"uploadUrl": UPLOAD}), reply(file(name=name), 201))
        result = self.api.upload(self.path, "root", name=name)
        self.assertEqual(result["id"], KEY)
        self.assertEqual(
            self.call(0).args[2], BASE + "/root:/Test%20%23%C3%A9%25.txt:/createUploadSession"
        )
        self.assertEqual(self.call(0).kwargs["json"], {"item": {BEHAVIOR: "fail"}})
        self.assertEqual(self.call().args[1:3], ("PUT", UPLOAD))
        self.assertEqual(self.call().kwargs["headers"]["Content-Range"], "bytes 0-5/6")
        self.assertNotIn("Authorization", self.call().kwargs["headers"])
        self.assertEqual(self.call().kwargs["data"], DATA)
        self.assertFalse(self.api.can_resume)
        self.path.write_bytes(b"")
        self.queue(reply(file(b""), 201))
        self.api.upload(self.path, "root")
        self.assertEqual(self.call().kwargs["params"][BEHAVIOR], "fail")
        self.assertEqual(self.call().kwargs["headers"]["If-None-Match"], "*")
        self.assertEqual(self.call().kwargs["data"], b"")

    @patch.object(onedrive, "_BLOCK", 4)
    def test_resumes_nonfinal_interruption_at_server_confirmed_position(self):
        self.path.write_bytes(DATA)
        self.queue(reply({"uploadUrl": UPLOAD}), requests.ConnectionError(UPLOAD))
        with self.assertRaises(DriveError):
            self.api.upload(self.path, "root")
        self.assertTrue(self.api.can_resume)
        self.api.release_connections()
        self.queue(reply({"nextExpectedRanges": ["4-"]}), reply(file(), 201))
        self.api.upload(self.path, "root")
        self.assertEqual(self.call(0).args[1:3], ("GET", UPLOAD))
        self.assertEqual(self.call().kwargs["data"], DATA[4:])
        self.assertEqual(self.call().kwargs["headers"]["Content-Range"], "bytes 4-5/6")
        self.assertFalse(self.api.can_resume)
        self.assertTrue(any(c.args[0] == "Resuming upload" for c in self.progress.call_args_list))

    @patch.object(onedrive, "_BLOCK", 4)
    def test_cancel_retains_only_uncommitted_session_and_expiry_restarts_from_zero(self):
        self.path.write_bytes(DATA)
        self.queue(reply({"uploadUrl": UPLOAD}), Cancelled("cancelled"))
        with self.assertRaises(Cancelled):
            self.api.upload(self.path, "root")
        self.assertTrue(self.api.can_resume)
        self.queue(
            reply(status=410), reply({"uploadUrl": UPLOAD}),
            reply({"nextExpectedRanges": ["4-"]}, 202), reply(file(), 201),
        )
        self.api.upload(self.path, "root")
        self.assertEqual(self.call(0).args[1:3], ("GET", UPLOAD))
        self.assertEqual(self.call(1).args[1], "POST")
        self.assertEqual(self.call(2).kwargs["data"], DATA[:4])
        self.assertEqual(self.call().kwargs["data"], DATA[4:])
        self.assertFalse(self.api.can_resume)
        self.queue(reply({"uploadUrl": UPLOAD}), Cancelled("cancelled"))
        with self.assertRaises(Cancelled):
            self.api.upload(self.path, "root")
        self.api.close()
        self.assertFalse(self.api.can_resume)

    @patch.object(onedrive, "_BLOCK", 4)
    def test_no_unconfirmed_range_or_stale_replace_or_replayed_commit(self):
        self.path.write_bytes(DATA)
        self.queue(reply({"uploadUrl": UPLOAD}), reply({"nextExpectedRanges": ["5-"]}, 202))
        with self.assertRaises(Conflict):
            self.api.upload(self.path, "root")
        self.assertFalse(self.api.can_resume)
        self.queue(reply({"uploadUrl": UPLOAD}), reply({"nextExpectedRanges": ["4-"]}, 202),
                   reply(file(eTag='"later"')))
        with self.assertRaises(Conflict):
            self.api.upload(self.path, "root", file_id=KEY, etag=TAG)
        self.assertEqual(self.call(0).args[2], BASE + "/items/" + KEY + "/createUploadSession")
        self.assertEqual(self.call(0).kwargs["headers"]["If-Match"], TAG)
        self.assertEqual(self.call(0).kwargs["json"]["item"][BEHAVIOR], "replace")
        self.assertEqual(self.call().args[1], "GET")
        self.assertFalse(self.api.can_resume)
        self.queue(reply({"uploadUrl": UPLOAD}), reply({"nextExpectedRanges": ["4-"]}, 202),
                   requests.ConnectionError(UPLOAD))
        with self.assertRaisesRegex(Conflict, "may have saved"):
            self.api.upload(self.path, "root")
        self.assertFalse(self.api.can_resume)
        self.assertEqual(self.send.call_count, 3)

    def test_writes_require_safe_locations_and_exact_versions(self):
        self.path.write_bytes(DATA)
        for tag in (None, "*", 'W/"weak"', '"a","b"', '"ok"\r\nX: y'):
            with self.assertRaises(Conflict):
                self.api.upload(self.path, "root", file_id=KEY, etag=tag)
        self.assertFalse(self.send.called)
        self.queue(reply({"uploadUrl": "https://other.invalid/private"}))
        with self.assertRaises(DriveError):
            self.api.upload(self.path, "root")
        self.assertEqual(self.send.call_count, 1)
        self.queue(reply(status=412))
        with self.assertRaises(Conflict):
            self.api.upload(self.path, "root", file_id=KEY, etag=TAG)
        self.queue(reply({"uploadUrl": UPLOAD}), reply(file()), reply(file(id="wrong")))
        with self.assertRaises(Conflict):
            self.api.upload(self.path, "root", file_id=KEY, etag=TAG)
        self.queue(reply(status=404))
        with self.assertRaises(NotFound):
            self.api.get(KEY)

    def test_small_and_empty_replacements_recheck_before_committing(self):
        for body in (DATA, b""):
            self.path.write_bytes(body)
            session = [reply({"uploadUrl": UPLOAD})] if body else []
            self.queue(*session, reply(file(eTag='"later"')))
            with self.assertRaises(Conflict):
                self.api.upload(self.path, "root", file_id=KEY, etag=TAG)
            self.assertTrue(all(c.args[1] != "PUT" for c in self.send.call_args_list))
        self.queue(reply(file()), reply(file(b"", eTag='"v2"')))
        self.api.upload(self.path, "root", file_id=KEY, etag=TAG)
        self.assertEqual(self.call().kwargs["headers"]["If-Match"], TAG)

    def test_manual_replacement_cannot_follow_a_move_or_replace_a_folder(self):
        for item in (file(parentReference={"id": "other"}), folder(id=KEY)):
            for data in (DATA, b""):
                self.path.write_bytes(data)
                session = [reply({"uploadUrl": UPLOAD})] if data else []
                self.queue(*session, reply(item))
                with self.assertRaises(Conflict):
                    self.api.upload(
                        self.path, ROOT, file_id=KEY, etag=TAG,
                        source_stamp=onedrive._source_stamp(self.path.stat()),
                    )
                self.assertTrue(all(c.args[1] != "PUT" for c in self.send.call_args_list))

    def test_folders_rename_move_and_recycle_bin(self):
        self.queue(reply(folder(), 201))
        self.assertEqual(self.api.create_folder("Dir")["mimeType"], FOLDER)
        self.assertEqual(self.call().kwargs["json"][BEHAVIOR], "fail")
        self.queue(reply(file()), reply(file(name="Renamed")))
        self.api.update(KEY, name="Renamed")
        self.assertEqual(self.call().kwargs["headers"]["If-Match"], TAG)
        self.assertEqual(self.call().kwargs["json"], {"name": "Renamed"})
        self.queue(reply(file(parentReference={"id": "folder"})), reply({"id": ROOT}), reply(file()))
        self.api.move(KEY, "folder", "root")
        self.assertEqual(self.call(1).args[2], BASE + "/root")
        self.assertEqual(self.call().kwargs["json"], {"parentReference": {"id": ROOT}})
        self.assertEqual(self.call().kwargs["headers"]["If-Match"], TAG)
        self.queue(reply(file()))
        with self.assertRaises(Conflict):
            self.api.move(KEY, "other", "new")
        self.assertEqual(self.send.call_count, 1)
        self.queue(reply(file()), reply(status=204))
        self.assertTrue(self.api.update(KEY, trashed=True)["trashed"])
        self.assertEqual(self.call().args[1], "DELETE")
        self.assertEqual(self.call().kwargs["headers"]["If-Match"], TAG)

    def test_offline_edits_write_back_to_same_id_and_remote_conflicts_are_preserved(self):
        store = Store(
            self.path.parent / "offline", "onedrive:test", self.api, self.progress, self.cancel
        )
        self.addCleanup(store.close)
        self.queue(reply(file()), redirect(), reply(DATA), reply(file()))
        path = store.pin(self.api._item(file()))
        self.assertEqual(path.read_bytes(), DATA)
        path.write_bytes(b"local edit")
        self.queue(
            reply(file()), reply({"uploadUrl": UPLOAD}),
            reply(file()), reply(file(b"local edit", eTag='"v2"')),
        )
        self.assertEqual(store.sync()["uploaded"], 1)
        self.assertEqual(self.call(1).kwargs["headers"]["If-Match"], TAG)
        self.assertEqual(self.call().kwargs["data"], b"local edit")
        path.write_bytes(b"keep this edit")
        self.queue(reply(file(b"remote edit", eTag='"v3"')))
        self.assertEqual(store.sync()["conflicts"], 1)
        self.assertEqual(path.read_bytes(), b"keep this edit")
        self.assertEqual(self.send.call_count, 1)


if __name__ == "__main__":
    unittest.main()
