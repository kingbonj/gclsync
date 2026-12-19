# SPDX-License-Identifier: GPL-3.0-or-later
"""Drive transport contract. Every response is in memory and no account is touched."""

import hashlib
import io
import json
import socket
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest import mock

import requests

from gclsync_app import drive


SESSION = drive.UPLOAD + "?uploadType=resumable&upload_id=private-location"


def response(body=None, status=200, **headers):
    r = requests.Response()
    r.status_code = status
    r.headers.update(headers)
    content = body if isinstance(body, bytes) else json.dumps(body or {}).encode()
    r._content = content
    r._content_consumed = True
    r.raw = io.BytesIO(content)
    return r


def file(data=b"hello", key="blob", version="2"):
    return {
        "id": key,
        "name": "note.txt",
        "mimeType": "text/plain",
        "md5Checksum": hashlib.md5(data, usedforsecurity=False).hexdigest(),
        "sha256Checksum": hashlib.sha256(data).hexdigest(),
        "size": str(len(data)),
        "version": version,
        "parents": ["root"],
    }


def done(data=b"hello"):
    return response(file(data), ETag='"new"')


def init():
    return response(Location=SESSION)


class DriveTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "example.bin"
        self.token = mock.Mock(return_value="dummy-token")
        self.progress = mock.Mock()
        self.cancel = Event()
        self.api = drive.Drive(self.token, self.progress, self.cancel)
        self.addCleanup(self.api.close)
        self.req = self.api._session.request = mock.Mock(
            side_effect=AssertionError("unexpected HTTP request")
        )
        self.api._wait = mock.Mock()

    def queue(self, *replies):
        self.req.side_effect = replies

    def test_missing_drive_consent_has_actionable_message(self):
        self.queue(
            response({"error": {"details": [{"reason": "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}]}}, 403)
        )
        with self.assertRaisesRegex(drive.DriveError, "Drive consent"):
            self.api.about()
        self.assertEqual(self.req.call_count, 1)

    def call(self, number):
        return self.req.call_args_list[number]

    def test_no_activity_before_action_or_after_close(self):
        self.assertFalse(self.token.called)
        self.api.close()
        with self.assertRaises(drive.Cancelled):
            self.api.about()
        self.assertFalse(self.token.called)
        self.assertFalse(self.req.called)

    def test_release_idle_connections_reuses_only_within_one_job(self):
        self.queue(response({"nextPageToken": "next"}), response({"files": [file()]}))
        first = self.api._session
        with mock.patch.object(first, "close", wraps=first.close) as close:
            self.assertEqual(self.api.list_files(), [file()])
            self.assertEqual(self.req.call_count, 2)
            close.assert_not_called()
            self.api.release_connections()
            self.api.release_connections()
            close.assert_called_once()
        self.assertIsNone(self.api._session)
        with mock.patch.object(requests.Session, "request", return_value=response({"user": {}})) as send:
            self.assertEqual(self.api.about(), {"user": {}})
            self.assertIsNot(self.api._session, first)
            self.assertFalse(self.api._session.trust_env)
            self.assertEqual(self.api._session.headers["Accept-Encoding"], "identity")
            self.assertEqual(send.call_count, 1)
            self.api.release_connections()
            self.cancel.set()
            with self.assertRaises(drive.Cancelled):
                self.api.about()
            self.assertIsNone(self.api._session)
            self.assertEqual(send.call_count, 1)
            self.cancel.clear()
            self.api.close()
            with self.assertRaises(drive.Cancelled):
                self.api.about()
            self.assertEqual(send.call_count, 1)

    def test_real_http_pool_releases_its_idle_socket_without_network(self):
        # Supply a local socketpair in place of a TCP connection. Exercise
        # requests and urllib3 all the way through keep-alive and peer EOF.
        from urllib3.connection import HTTPConnection

        client = drive.Drive(self.token)
        self.addCleanup(client.close)
        local, peer = socket.socketpair()
        with (
            local,
            peer,
            mock.patch.object(drive, "API", "http://gclsync.invalid"),
            mock.patch.object(HTTPConnection, "_new_conn", return_value=local),
            mock.patch("socket.getaddrinfo", side_effect=AssertionError("network forbidden")),
        ):
            peer.settimeout(1)
            peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: keep-alive\r\n\r\n{}")
            self.assertEqual(client.about(), {})
            request = b""
            while not request.endswith(b"\r\n\r\n"):
                part = peer.recv(8192)
                self.assertTrue(part)
                request += part
            peer.setblocking(False)
            with self.assertRaises(BlockingIOError):
                peer.recv(1)
            client.release_connections()
            peer.settimeout(1)
            self.assertEqual(peer.recv(1), b"")

    def test_listing_paginates_empty_pages_and_escapes_query(self):
        self.queue(response({"nextPageToken": "cont"}), response({"files": [file()]}))
        out = self.api.list_files("folder", query=r"ad'am\test", drive_id="drive-1")
        self.assertEqual(out, [file()])
        p = self.call(0).kwargs["params"]
        self.assertNotIn("pageToken", p)
        self.assertEqual(
            p["q"], r"trashed = false and 'folder' in parents and name contains 'ad\'am\\test'"
        )
        self.assertEqual(p["corpora"], "drive")
        self.assertEqual(p["driveId"], "drive-1")
        self.assertEqual(p["spaces"], "drive")
        self.assertEqual(self.call(1).kwargs["params"]["pageToken"], "cont")
        self.assertFalse(self.call(0).kwargs["allow_redirects"])
        self.assertEqual(self.call(0).kwargs["headers"]["Authorization"], "Bearer dummy-token")

    def test_views(self):
        self.assertEqual(self.api.list_files(view="search"), [])
        for view, expected in [
            ("starred", "starred = true"),
            ("shared", "sharedWithMe"),
            ("trash", "trashed = true"),
            ("recent", "mimeType !="),
            ("search", "name contains"),
        ]:
            self.queue(response({"files": [file()]}))
            self.api.list_files(view=view, query="something" if view == "search" else "")
            self.assertIn(expected, self.call(-1).kwargs["params"]["q"])
        self.queue(response({"files": [file()] * 100, "nextPageToken": "extra"}))
        self.assertEqual(len(self.api.list_files(view="recent")), 100)

    def test_no_partial_or_infinite_list(self):
        self.queue(response({"nextPageToken": "same"}), response({"nextPageToken": "same"}))
        with self.assertRaises(drive.DriveError):
            self.api.list_files()
        self.queue(response({"incompleteSearch": True}))
        with self.assertRaises(drive.DriveError):
            self.api.list_files()

    def test_drives_and_profile(self):
        self.queue(response({"drives": [{"id": "d1"}]}), response({"storageQuota": {"limit": "10000"}}))
        self.assertEqual(self.api.shared_drives(), [{"id": "d1"}])
        self.assertIn("storageQuota", self.api.about())

    def test_queued_listing_remembers_shared_drive_for_root_and_created_folders(self):
        folder = dict(id="sub", name="Work", mimeType=drive.FOLDER, driveId="team")
        self.queue(
            response({"drives": [{"id": "team"}]}), response({"files": []}),
            response(folder), response({"nextPageToken": "next"}), response({"files": [file()]}),
            response({"files": []}),
        )
        self.api.shared_drives()
        self.api.list_files("team")
        self.api.create_folder("Work", "team")
        self.assertEqual(self.api.list_files("sub"), [file()])
        for n in (1, 3, 4):
            params = self.call(n).kwargs["params"]
            self.assertEqual((params["corpora"], params["driveId"]), ("drive", "team"))
        self.api.list_files("root")
        self.assertNotIn("driveId", self.call(-1).kwargs["params"])
        self.api.close()
        self.assertFalse(self.api._folder_drives)

    def test_refresh_token_once_on_401(self):
        self.queue(response(status=401), response(status=401))
        with self.assertRaises(drive.DriveError):
            self.api.about()
        self.assertEqual(self.token.call_args_list, [mock.call(False), mock.call(True)])

    def test_401_then_transport_retry_reuses_renewed_token(self):
        self.token.side_effect = lambda force: "new" if force or self.token.call_count > 1 else "old"
        self.queue(response(status=401), response(status=503), response({"user": {}}))
        self.assertEqual(self.api.about(), {"user": {}})
        self.assertEqual(self.token.call_args_list, [mock.call(False), mock.call(True), mock.call(False)])
        self.assertEqual(
            [call.kwargs["headers"]["Authorization"] for call in self.req.call_args_list],
            ["Bearer old", "Bearer new", "Bearer new"],
        )

    def test_401_after_transport_retry_does_not_repeat_refresh(self):
        self.queue(response(status=401), requests.Timeout(), response(status=401))
        with self.assertRaisesRegex(drive.DriveError, "expired"):
            self.api.about()
        self.assertEqual(self.token.call_args_list, [mock.call(False), mock.call(True), mock.call(False)])
        self.assertEqual(self.req.call_count, 3)

    def test_get_retries_quota_and_network_errors_but_write_once(self):
        self.queue(
            response({"error": {"errors": [{"reason": "userRateLimitExceeded"}]}}, 403),
            requests.Timeout("private-location"),
            done(),
        )
        self.assertEqual(self.api.get("blob")["etag"], '"new"')
        self.assertEqual(self.api._wait.call_count, 2)
        self.req.reset_mock()
        self.queue(requests.ConnectionError("private-location"))
        with self.assertRaises(drive.DriveError) as caught:
            self.api.create_folder("Example")
        self.assertNotIn("private-location", str(caught.exception))
        self.assertEqual(self.req.call_count, 1)

    def test_errors_do_not_print_body_or_authorization(self):
        for code, exc in [(403, drive.DriveError), (404, drive.NotFound), (412, drive.Conflict)]:
            self.queue(response({"error": {"message": "dummy-token"}}, code))
            with self.assertRaises(exc) as caught:
                self.api.get("blob")
            self.assertNotIn("dummy-token", str(caught.exception))

    def test_no_untrusted_api_paths_or_credentials_in_redirects(self):
        with self.assertRaises(drive.DriveError):
            self.api.get("../about")
        self.path.write_bytes(b"hello")
        for url in [
            "http://www.googleapis.com/upload/drive/v3/files",
            "https://www.googleapis.com@host.invalid/a",
            "https://other.invalid/upload/drive/v3/files",
            "",
        ]:
            self.queue(response(Location=url))
            with self.assertRaises(drive.DriveError):
                self.api.upload(self.path, "root")
        self.queue(response(status=302, Location="https://other.invalid"))
        with self.assertRaises(drive.DriveError):
            self.api.about()

    def test_shortcuts_resource_keys_and_cycle(self):
        item = {
            "id": "short",
            "mimeType": drive.SHORTCUT,
            "shortcutDetails": {"targetId": "blob", "targetResourceKey": "read-key"},
        }
        self.queue(done(), response(b"hello"))
        self.api.download(item, self.path)
        self.assertEqual(self.path.read_bytes(), b"hello")
        for i in (0, 1):
            self.assertEqual(
                self.call(i).kwargs["headers"]["X-Goog-Drive-Resource-Keys"], "blob/read-key"
            )
        self.queue(response(item))
        with self.assertRaises(drive.DriveError):
            self.api.resolve(item)

    def test_doc_export_has_correct_filename_and_mime(self):
        item = {"id": "doc", "name": "Draft", "mimeType": drive.GOOGLE + "document", "size": "1"}
        self.assertEqual(drive.export_name(item), "Draft.docx")
        self.assertEqual(drive.export_name(dict(item, name="Draft.DOCX")), "Draft.DOCX")
        self.queue(response(b"Office file"))
        self.api.download(item, self.path)
        self.assertTrue(self.call(0).args[1].endswith("/doc/export"))
        self.assertIn("wordprocessingml", self.call(0).kwargs["params"]["mimeType"])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(drive.DriveError):
            self.api.download(dict(item, mimeType=drive.GOOGLE + "form"), self.path)
        self.assertEqual(self.path.read_bytes(), b"Office file")

    def test_preexisting_destinations_never_truncated(self):
        self.path.write_bytes(b"old content")
        with self.assertRaises(FileExistsError):
            self.api.download(file(), self.path)
        other = self.path.with_suffix(".link")
        other.symlink_to(self.path)
        with self.assertRaises(FileExistsError):
            self.api.download(file(), other)
        self.assertEqual(self.path.read_bytes(), b"old content")
        self.assertFalse(self.req.called)

    def test_integrity_failure_removes_only_partial_download(self):
        self.queue(response(b"other"))
        with self.assertRaises(drive.Conflict):
            self.api.download(file(), self.path)
        self.assertFalse(self.path.exists())
        self.queue(response(b"bad", **{"Content-Length": "100"}))
        with self.assertRaises(drive.DriveError):
            self.api.download(file(), self.path)
        self.assertFalse(self.path.exists())

    def test_cancel_mid_download(self):
        self.queue(response(b"hello"))

        def progress(msg, done, total):
            if done:
                self.cancel.set()

        self.api.progress = progress
        with self.assertRaises(drive.Cancelled):
            self.api.download(file(), self.path)
        self.assertFalse(self.path.exists())

    def test_resumable_zero_length(self):
        self.path.write_bytes(b"")
        self.queue(init(), done(b""))
        self.api.upload(self.path, "root")
        self.assertEqual(self.call(1).kwargs["data"], b"")
        self.assertNotIn("Content-Range", self.call(1).kwargs["headers"])
        self.assertEqual(self.call(0).kwargs["headers"]["X-Upload-Content-Length"], "0")

    @mock.patch.object(drive, "_CHUNK", 4)
    def test_308_and_partial_acknowledgement(self):
        self.path.write_bytes(b"hello")
        self.queue(init(), response(status=308, Range="bytes=0-1"), done())
        self.assertEqual(self.api.upload(self.path, "root")["version"], "2")
        self.assertEqual(self.call(1).kwargs["data"], b"hell")
        self.assertEqual(self.call(2).kwargs["data"], b"llo")
        self.assertEqual(self.call(2).kwargs["headers"]["Content-Range"], "bytes 2-4/5")
        self.progress.assert_any_call("Uploading", 2, 5)

    def test_lost_ack_probes_session_before_resending(self):
        self.path.write_bytes(b"hello")
        self.queue(
            init(), requests.Timeout("private-location"), response(status=308, Range="bytes=0-2"), done()
        )
        self.api.upload(self.path, "root")
        self.assertEqual(self.call(2).kwargs["headers"]["Content-Range"], "bytes */5")
        self.assertEqual(self.call(3).kwargs["data"], b"lo")
        self.assertEqual([x.args[0] for x in self.req.call_args_list], ["POST", "PUT", "PUT", "PUT"])

    def test_lost_final_ack_recovers_without_duplicate_create(self):
        self.path.write_bytes(b"hello")
        self.queue(init(), response(status=503), done())
        self.assertEqual(self.api.upload(self.path, "root")["id"], "blob")
        self.assertEqual(self.call(2).kwargs["data"], b"")
        self.assertEqual(self.req.call_count, 3)

    def test_upload_stall_and_impossible_offsets_are_bounded(self):
        self.path.write_bytes(b"hello")
        self.queue(init(), *(response(status=308) for _ in range(3)))
        with self.assertRaises(drive.DriveError):
            self.api.upload(self.path, "root")
        self.queue(init(), response(status=308, Range="bytes=0-1000"))
        with self.assertRaises(drive.DriveError):
            self.api.upload(self.path, "root")

    def test_etag_required_and_checked_on_final_chunk(self):
        self.path.write_bytes(b"hello")
        for tag in [None, "*", 'W/"weak"', "1234", '"injected"\r\nBad: header']:
            with self.assertRaises(drive.Conflict):
                self.api.upload(self.path, "root", file_id="blob", etag=tag)
        self.assertFalse(self.req.called)
        self.queue(response(file(), ETag='"old"'), init(), done())
        with self.assertRaises(drive.Conflict):
            self.api.upload(self.path, "root", file_id="blob", etag='"old"')
        self.assertEqual([x.args[0] for x in self.req.call_args_list], ["GET", "PATCH", "GET"])

    def test_conditional_upload_if_match(self):
        self.path.write_bytes(b"hello")
        self.queue(response(file(), ETag='"old"'), init(), response(file(), ETag='"old"'), done())
        self.api.upload(self.path, "root", file_id="blob", etag='"old"')
        self.assertEqual(self.call(1).kwargs["headers"]["If-Match"], '"old"')
        self.assertEqual(self.call(3).kwargs["headers"]["If-Match"], '"old"')
        self.assertEqual(self.call(1).args[0], "PATCH")
        self.assertNotIn("parents", self.call(1).kwargs["json"])

    def test_same_version_tag_on_another_id_cannot_authorize_replacement(self):
        self.path.write_bytes(b"hello")
        self.queue(
            response(file(), ETag='"old"'), init(),
            response(file(key="namesake"), ETag='"old"'),
        )
        with self.assertRaisesRegex(drive.Conflict, "different item"):
            self.api.upload(self.path, "root", file_id="blob", etag='"old"')
        self.assertEqual([call.args[0] for call in self.req.call_args_list], ["GET", "PATCH", "GET"])
        self.queue(response(dict(id="opaque", mimeType=drive.FOLDER)))
        self.assertEqual(self.api.get("root")["id"], "opaque")

    def test_manual_replacement_cannot_follow_a_move_or_rename_during_transfer(self):
        self.path.write_bytes(b"hello")
        original = dict(file(), name=self.path.name, parents=["opaqueRoot"])
        for change in ({"parents": ["other"]}, {"name": "renamed.bin"}):
            self.req.reset_mock()
            self.queue(
                response(original, ETag='"old"'), init(),
                response(dict(original, **change), ETag='"old"'),
            )
            with self.assertRaisesRegex(drive.Conflict, "moved or was renamed"):
                self.api.upload(
                    self.path, "root", file_id="blob", etag='"old"',
                    source_stamp=drive._source_stamp(self.path.stat()),
                )
            self.assertEqual([c.args[0] for c in self.req.call_args_list], ["GET", "PATCH", "GET"])

    def test_metadata_changes_and_sharing_are_scoped(self):
        self.queue(
            *(done() for _ in range(7)), response({"permissions": [{"id": "x", "role": "reader"}]})
        )
        self.api.create_folder("Work", "team")
        self.api.create_native("Draft", "team", drive.GOOGLE + "document")
        self.api.update("blob", starred=True)
        self.api.update("blob", trashed=True)
        self.api.copy("blob", "Copy", "dest")
        self.api.move("blob", "src", "dest")
        self.api.share("blob", "name@example.invalid", "reader")
        self.assertEqual(self.api.permissions("blob")[0]["role"], "reader")
        self.assertEqual(self.call(0).kwargs["json"]["parents"], ["team"])
        self.assertEqual(self.call(1).kwargs["json"]["mimeType"], drive.GOOGLE + "document")
        self.assertEqual(self.call(3).kwargs["json"], {"trashed": True})
        self.assertEqual(self.call(5).kwargs["params"]["removeParents"], "src")
        self.assertEqual(self.call(5).kwargs["params"]["addParents"], "dest")
        self.assertEqual(self.call(6).kwargs["params"]["sendNotificationEmail"], "true")
        self.assertEqual(self.call(6).kwargs["json"]["type"], "user")
        self.assertNotIn("DELETE", [x.args[0] for x in self.req.call_args_list])
        with self.assertRaises(drive.DriveError):
            self.api.share("blob", "name@example.invalid", "owner")
        with self.assertRaises(drive.DriveError):
            self.api.share("blob", "name@example.invalid,other@example.invalid")
        with self.assertRaises(drive.DriveError):
            self.api.update("blob", trashed="false")

    def interrupt_download(self, item=None, data=b"he", tag='"media"'):
        partial = response(data, ETag=tag, **{"Content-Length": "5"})
        self.queue(partial)
        with self.assertRaises(drive.DriveError):
            self.api.download(item or file(), self.path)
        self.assertFalse(self.path.exists())

    def test_binary_download_resume_anonymous_checkpoint_and_pool_release(self):
        self.interrupt_download()
        self.assertTrue(self.api.can_resume)
        pending = self.api._downloads["blob"]
        self.assertGreaterEqual(pending.data.fileno(), 0)
        self.assertEqual(list(self.path.parent.iterdir()), [])
        self.api.release_connections()
        remaining = response(
            b"llo", status=206, ETag='"media"', **{"Content-Range": "bytes 2-4/5", "Content-Length": "3"}
        )
        with mock.patch.object(requests.Session, "request", return_value=remaining) as send:
            self.api.download(file(), self.path)
        headers = send.call_args.kwargs["headers"]
        self.assertEqual(headers["Range"], "bytes=2-")
        self.assertEqual(headers["If-Range"], '"media"')
        self.assertEqual(self.path.read_bytes(), b"hello")
        self.assertTrue(pending.data.closed)
        self.assertFalse(self.api.can_resume)
        self.progress.assert_any_call("Resuming download", 2, 5)

    def test_cancelled_partial_resumes_without_etag_using_complete_hash(self):
        self.queue(response(b"he"))

        def on_chunk(message, done, total):
            if done and message == "Downloading":
                self.cancel.set()

        self.api.progress = on_chunk
        with self.assertRaises(drive.Cancelled):
            self.api.download(file(), self.path)
        self.assertTrue(self.api.can_resume)
        self.assertFalse(self.path.exists())
        self.cancel.clear()
        self.api.progress = self.progress
        self.queue(response(b"llo", status=206, **{"Content-Range": "bytes 2-4/5"}))
        self.api.download(file(), self.path)
        self.assertEqual(self.path.read_bytes(), b"hello")
        self.assertNotIn("If-Range", self.call(-1).kwargs["headers"])
        self.assertFalse(self.api.can_resume)

    def test_ignored_range_restarts_from_zero_and_revision_change_drops_cache(self):
        self.interrupt_download()
        self.queue(response(b"hello"))
        self.api.download(file(), self.path)
        self.assertEqual(self.path.read_bytes(), b"hello")
        self.path.unlink()
        self.interrupt_download()
        self.queue(response(b"newer"))
        self.api.download(file(b"newer", version="3"), self.path)
        self.assertNotIn("Range", self.call(-1).kwargs["headers"])
        self.assertEqual(self.path.read_bytes(), b"newer")
        self.assertFalse(self.api.can_resume)

    def test_malformed_range_wrong_representation_and_bad_checksum_are_rejected(self):
        for content_range, tag, payload in (
            ("bytes 3-4/5", '"media"', b"lo"),
            ("bytes 2-4/5", '"other"', b"llo"),
            ("bytes 2-4/5", '"media"', b"bad"),
            ("bytes 2-6/7", '"media"', b"llo!!"),
        ):
            with self.subTest(range=content_range, tag=tag, data=payload):
                self.interrupt_download()
                self.queue(response(payload, status=206, ETag=tag, **{"Content-Range": content_range}))
                with self.assertRaises(drive.Conflict):
                    self.api.download(file(), self.path)
                self.assertFalse(self.api.can_resume)
                self.assertFalse(self.path.exists())

    def test_no_ranges_for_native_exports_or_weak_identity(self):
        for item in (
            {"id": "doc", "mimeType": drive.GOOGLE + "document", "version": "9"},
            {"id": "blob", "mimeType": "application/octet-stream", "size": "5"},
        ):
            self.interrupt_download(item, tag='W/"weak"')
            self.assertFalse(self.api.can_resume)
            self.queue(response(b"hello"))
            self.api.download(item, self.path)
            self.assertNotIn("Range", self.call(-1).kwargs["headers"])
            self.path.unlink()

    def test_expired_download_range_can_restart_on_next_retry(self):
        self.interrupt_download()
        self.queue(response(status=416))
        with self.assertRaises(drive.Conflict):
            self.api.download(file(), self.path)
        self.assertFalse(self.api.can_resume)
        self.queue(response(b"hello"))
        self.api.download(file(), self.path)
        self.assertNotIn("Range", self.call(-1).kwargs["headers"])
        self.assertEqual(self.path.read_bytes(), b"hello")

    def test_revision_only_download_revalidates_before_and_after_range(self):
        item = {"id": "blob", "mimeType": "text/plain", "size": "5", "version": "12"}
        self.interrupt_download(item, tag="")
        self.queue(
            response(item),
            response(b"llo", status=206, **{"Content-Range": "bytes 2-4/5"}),
            response(dict(item, version="13")),
        )
        with self.assertRaises(drive.Conflict):
            self.api.download(item, self.path)
        self.assertFalse(self.path.exists())
        self.assertFalse(self.api.can_resume)

    def pause_upload(self, **kwargs):
        self.path.write_bytes(b"hello")

        def paused(message, done, total):
            if message == "Uploading" and done:
                self.cancel.set()

        self.api.progress = paused
        first = (response(file(), ETag='"old"'),) if kwargs.get("file_id") else ()
        self.queue(*first, init(), response(status=308, Range="bytes=0-1"))
        with mock.patch.object(drive, "_CHUNK", 4), self.assertRaises(drive.Cancelled):
            self.api.upload(self.path, "root", **kwargs)
        self.assertTrue(self.api.can_resume)
        self.cancel.clear()
        self.api.progress = self.progress

    def test_resume_upload_handles_renamed_snapshot_and_server_acknowledged_prefix(self):
        self.pause_upload(name="same")
        self.api.release_connections()
        replacement = self.path.with_name("new-snapshot")
        replacement.write_bytes(b"hello")
        with mock.patch.object(
            requests.Session, "request", side_effect=[response(status=308, Range="bytes=0-2"), done()]
        ) as send:
            self.api.upload(replacement, "root", name="same")
        self.assertEqual([c.args[0] for c in send.call_args_list], ["PUT", "PUT"])
        self.assertEqual(send.call_args_list[0].kwargs["headers"]["Content-Range"], "bytes */5")
        self.assertEqual(send.call_args_list[1].kwargs["data"], b"lo")
        self.assertFalse(self.api.can_resume)
        self.progress.assert_any_call("Resuming upload", 3, 5)
        self.assertNotIn("private-location", str(self.progress.call_args_list))

    def test_same_size_changed_tail_never_uses_old_upload_session(self):
        self.pause_upload()
        self.path.write_bytes(b"hellX")
        count = self.req.call_count
        with self.assertRaises(drive.Conflict):
            self.api.upload(self.path, "root")
        self.assertEqual(self.req.call_count, count)
        self.assertFalse(self.api.can_resume)

    def test_pending_update_rechecks_remote_version_before_resending(self):
        self.pause_upload(file_id="blob", etag='"old"')
        self.queue(response(status=308, Range="bytes=0-1"), done(b"other"))
        with self.assertRaises(drive.Conflict):
            self.api.upload(self.path, "root", file_id="blob", etag='"old"')
        self.assertEqual(self.call(-1).args[0], "GET")
        self.assertFalse(self.api.can_resume)

    def test_cancelled_last_ack_and_lost_status_do_not_repeat_create(self):
        self.path.write_bytes(b"hello")
        self.queue(init(), requests.Timeout(), requests.Timeout())
        with self.assertRaises(drive.Stalled):
            self.api.upload(self.path, "root")
        self.assertTrue(self.api.can_resume)
        self.queue(done())
        self.api.upload(self.path, "root")
        self.assertEqual([c.args[0] for c in self.req.call_args_list], ["POST", "PUT", "PUT", "PUT"])
        self.assertEqual(self.call(-1).kwargs["data"], b"")
        self.assertFalse(self.api.can_resume)

    def test_lost_final_metadata_read_retries_by_id_only(self):
        self.path.write_bytes(b"hello")
        self.queue(init(), response({"id": "blob"}), *(requests.Timeout() for _ in range(3)))
        with self.assertRaises(drive.Stalled):
            self.api.upload(self.path, "root")
        self.assertTrue(self.api.can_resume)
        count = self.req.call_count
        self.queue(done())
        self.api.upload(self.path, "root")
        self.assertEqual(self.req.call_count, count + 1)
        self.assertEqual(self.call(-1).args[0], "GET")
        self.assertFalse(self.api.can_resume)

    def test_renewal_failure_after_commit_retries_verification_only(self):
        self.path.write_bytes(b"hello")
        self.queue(init(), response({"id": "blob"}), response(status=401), done())
        self.token.side_effect = ["ok", "ok", "old", RuntimeError("private"), "new"]
        with self.assertRaisesRegex(drive.DriveError, "retry") as caught:
            self.api.upload(self.path, "root")
        self.assertNotIn("private", str(caught.exception))
        self.assertTrue(self.api.can_resume)
        self.api.upload(self.path, "root")
        self.assertEqual([c.args[0] for c in self.req.call_args_list], ["POST", "PUT", "GET", "GET"])
        self.assertEqual(self.call(-1).args[1], drive.API + "/files/blob")
        self.assertFalse(self.api.can_resume)

    def test_renewal_failure_before_upload_chunk_keeps_same_session(self):
        self.path.write_bytes(b"hello")
        self.queue(init(), response(status=308), done())
        self.token.side_effect = ["ok", drive.DriveError("Retry renewal"), "new", "new"]
        with self.assertRaisesRegex(drive.DriveError, "Retry renewal"):
            self.api.upload(self.path, "root")
        self.assertTrue(self.api.can_resume)
        self.api.upload(self.path, "root")
        self.assertEqual([c.args[0] for c in self.req.call_args_list], ["POST", "PUT", "PUT"])
        self.assertEqual(self.call(1).args[1], SESSION)
        self.assertEqual(self.call(1).kwargs["headers"]["Content-Range"], "bytes */5")
        self.assertEqual(self.call(2).args[1], SESSION)
        self.assertFalse(self.api.can_resume)

    def test_expired_upload_never_reposts_automatically(self):
        self.pause_upload()
        self.queue(response(status=404))
        with self.assertRaisesRegex(drive.DriveError, "expired"):
            self.api.upload(self.path, "root")
        self.assertEqual(self.call(-1).args[0], "PUT")
        self.assertFalse(self.api.can_resume)

    def test_close_drops_all_checkpoints_and_other_instances_do_not_inherit_them(self):
        self.interrupt_download()
        pending = self.api._downloads["blob"]
        self.pause_upload()
        other = drive.Drive(mock.Mock(return_value="another-token"))
        self.addCleanup(other.close)
        self.assertFalse(other.can_resume)
        self.assertTrue(self.api.can_resume)
        self.api.close()
        self.assertTrue(pending.data.closed)
        self.assertFalse(self.api.can_resume)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])


if __name__ == "__main__":
    unittest.main()
