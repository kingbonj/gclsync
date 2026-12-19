# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline Dropbox and Nextcloud contracts. No credentials or live endpoints."""

import hashlib
import io
import json
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch
from urllib.parse import quote
from xml.sax.saxutils import escape

import requests

from gclsync_app import providers
from gclsync_app.drive import Cancelled, Conflict, DriveError, FOLDER, NotFound

SERVER = "https://nc.invalid/app"
DAV = SERVER + "/remote.php/dav"
BASE = DAV + "/files/ada"
DATA = b"hello!"
ETAG = '"tag"'
DBID = "id:abc_X"
REV = "a1b2c3"


def reply(data=None, status=200, **headers):
    r = requests.Response()
    r.status_code = status
    r.headers.update(headers)
    r._content = data if isinstance(data, bytes) else json.dumps(data or {}).encode()
    r._content_consumed = True
    r.raw = io.BytesIO(r._content)
    return r


def dbhash(data):
    step = 4 * 1024 * 1024
    hashes = [hashlib.sha256(data[i : i + step]).digest() for i in range(0, len(data), step)]
    return hashlib.sha256(b"".join(hashes)).hexdigest()


def dbfile(data=DATA, **changes):
    result = {
        ".tag": "file",
        "id": DBID,
        "name": "Hello.txt",
        "path_display": "/Hello.txt",
        "rev": REV,
        "content_hash": dbhash(data),
        "size": len(data),
    }
    return {**result, **changes}


def dbdir():
    return {".tag": "folder", "id": "id:folder", "name": "Dir", "path_display": "/Dir"}


def dbread(data=DATA, meta=None, status=200, **headers):
    return reply(data, status, **{"Dropbox-API-Result": json.dumps(meta or dbfile()), **headers})


def davrow(path="/Hello.txt", key="5", tag=ETAG, size=6, folder=False, star=False, href=None, sha=None):
    href = href or "/app/remote.php/dav/files/ada" + quote(path)
    kind = "<d:collection/>" if folder else ""
    checksum = f"<oc:checksum>SHA256:{sha}</oc:checksum>" if sha else ""
    return f"""<d:response><d:href>{escape(href)}</d:href><d:propstat><d:prop>
        <d:resourcetype>{kind}</d:resourcetype><d:getetag>{escape(tag)}</d:getetag>
        <oc:fileid>{key}</oc:fileid><d:getcontentlength>{size}</d:getcontentlength>
        <d:getlastmodified>Sun, 17 Dec 2023 10:00:00 GMT</d:getlastmodified>
        <oc:permissions>RGNW</oc:permissions><oc:favorite>{int(star)}</oc:favorite>
        <oc:checksums>{checksum}</oc:checksums></d:prop>
        <d:status>HTTP/1.1 200 OK</d:status></d:propstat>
        <d:propstat><d:prop><d:getcontenttype/></d:prop><d:status>HTTP/1.1 404 Not Found</d:status>
        </d:propstat></d:response>"""


def dav(*rows):
    xml = '<d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
    return reply((xml + "".join(rows) + "</d:multistatus>").encode(), 207)


class ProviderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "file.bin"
        self.cancel = Event()
        self.token = Mock(return_value="fake")
        self.progress = Mock()
        self.db = providers.Dropbox(self.token, self.progress, self.cancel)
        self.nc = providers.Nextcloud(SERVER, "ada", self.token, self.progress, self.cancel)
        self.addCleanup(self.db.close)
        self.addCleanup(self.nc.close)
        http = patch.object(providers.network, "request", side_effect=AssertionError("unexpected HTTP"))
        self.send = http.start()
        self.addCleanup(http.stop)

    def queue(self, *responses):
        self.send.side_effect = responses

    def call(self, n=-1):
        return self.send.call_args_list[n]

    def args(self, n=-1):
        return json.loads(self.call(n).kwargs["data"])

    def content_args(self, n=-1):
        return json.loads(self.call(n).kwargs["headers"]["Dropbox-API-Arg"])

    def test_lazy_and_authenticated_only_on_demand(self):
        self.assertFalse(self.token.called)
        self.assertIsNone(self.db._session)
        self.assertIsNone(self.nc._session)
        self.queue(
            reply({"account_id": "dbid:123", "email": "a@example.invalid"}),
            reply({"used": 21, "allocation": {"allocated": 34}}),
        )
        profile = self.db.about()
        self.assertEqual(profile["user"]["permissionId"], "dbid:123")
        self.assertEqual(profile["storageQuota"], {"usage": "21", "limit": "34"})
        self.assertEqual(self.call().kwargs["headers"]["Authorization"], "Bearer fake")
        self.assertFalse(self.db._session.trust_env)
        self.assertFalse(self.call().kwargs["allow_redirects"])
        self.assertIs(self.call().args[3], self.cancel)
        self.db.release_connections()
        self.assertIsNone(self.db._session)
        self.db.close()
        with self.assertRaises(Cancelled):
            self.db.about()

    def test_errors_and_redirects_never_expose_credentials(self):
        self.queue(reply(status=401), reply({"entries": []}))
        self.assertEqual(self.db.list_files(), [])
        self.assertEqual([call.args[0] for call in self.token.call_args_list], [False, True])
        for status in (301, 401, 403, 429, 500):
            self.queue(reply({"sensitive": "fake"}, status, Location="https://unsafe.invalid"))
            with self.assertRaises(DriveError) as error:
                self.nc.list_files()
            self.assertNotIn("fake", str(error.exception))
            self.assertFalse(self.call().kwargs["allow_redirects"])
        self.queue(reply({"error_summary": "path/not_found/"}, 409))
        with self.assertRaises(NotFound):
            self.db.get(DBID)
        self.cancel.set()
        with self.assertRaises(Cancelled):
            self.nc.about()

    def test_db_folder_and_search_cursors(self):
        self.queue(
            reply({"entries": [dbdir()], "has_more": True, "cursor": "after"}),
            reply({"entries": [dbfile()]}),
        )
        folder, file = self.db.list_files()
        self.assertEqual(folder["mimeType"], FOLDER)
        self.assertEqual(file["parents"], ["root"])
        self.assertEqual(file["version"], REV)
        self.assertEqual(self.args(0)["path"], "")
        self.assertTrue(self.call().args[2].endswith("list_folder/continue"))
        self.assertEqual(self.args(), {"cursor": "after"})
        self.queue(
            reply(
                {
                    "matches": [{"metadata": {".tag": "metadata", "metadata": dbfile()}}],
                    "has_more": True,
                    "cursor": "next",
                }
            ),
            reply({"matches": []}),
        )
        (found,) = self.db.list_files(view="search", query="Hello")
        self.assertEqual(found["id"], DBID)
        self.assertTrue(self.call().args[2].endswith("search/continue_v2"))
        self.queue(*[reply({"entries": [], "has_more": True, "cursor": "x"}) for _ in range(2)])
        with self.assertRaises(DriveError):
            self.db.list_files()

    def test_db_guarded_range_resume_and_hash(self):
        item = self.db._item(dbfile())
        self.queue(dbread(DATA[:2]), dbread(DATA[2:], status=206, **{"Content-Range": "bytes 2-5/6"}))
        self.db.download(item, self.out)
        self.assertEqual(self.out.read_bytes(), DATA)
        self.assertEqual(self.content_args(), {"path": "rev:" + REV})
        self.assertEqual(self.call().kwargs["headers"]["Range"], "bytes=2-")
        self.assertNotIn("Authorization", self.content_args())
        with self.assertRaises(FileExistsError):
            self.db.download(item, self.out)
        self.assertEqual(self.out.read_bytes(), DATA)

    def test_reject_wrong_version_hash_or_ignored_range(self):
        item = self.db._item(dbfile())
        for responses in (
            [dbread(meta=dbfile(rev="evil"))],
            [dbread(b"wrong!")],
            [dbread(b"he"), dbread(DATA)],
            [dbread(b"he"), dbread(b"llo!", status=206)],
        ):
            self.queue(*responses)
            with self.assertRaises(DriveError):
                self.db.download(item, self.out)
            self.assertFalse(self.out.exists())

    def test_db_upload_add_never_overwrites_and_empty_file_hash(self):
        self.out.write_bytes(b"")
        self.queue(reply(dbfile(b"")))
        self.db.upload(self.out, "root", name="a\u00e9")
        arg = self.content_args()
        self.assertEqual(arg["path"], "/a\u00e9")
        self.assertEqual(arg["mode"], "add")
        self.assertTrue(arg["strict_conflict"])
        self.assertFalse(arg["autorename"])
        self.assertEqual(arg["content_hash"], hashlib.sha256(b"").hexdigest())
        self.assertTrue(self.call().kwargs["headers"]["Dropbox-API-Arg"].isascii())

    def test_db_chunked_update_commits_once_to_revision(self):
        data = b"x" * (2 * providers._BLOCK + 7)
        self.out.write_bytes(data)
        self.queue(reply({"session_id": "session"}), reply(), reply(dbfile(data)))
        self.db.upload(self.out, "root", file_id=DBID, etag=REV)
        self.assertEqual(
            [c.args[2].split("/")[-1] for c in self.send.call_args_list],
            ["start", "append_v2", "finish"],
        )
        self.assertEqual(self.content_args()["cursor"]["offset"], 2 * providers._BLOCK)
        commit = self.content_args()["commit"]
        self.assertEqual(commit["path"], DBID)
        self.assertTrue(commit["strict_conflict"])
        self.assertEqual(commit["mode"], {".tag": "update", "update": REV})
        for call in self.send.call_args_list:
            headers = json.loads(call.kwargs["headers"]["Dropbox-API-Arg"])
            self.assertEqual(headers["content_hash"], dbhash(call.kwargs["data"]))

    def test_db_missing_preconditions_or_lost_commit(self):
        self.out.write_bytes(DATA)
        with self.assertRaises(Conflict):
            self.db.upload(self.out, "root", file_id=DBID)
        self.assertFalse(self.send.called)
        self.queue(requests.ConnectionError("fake"))
        with self.assertRaises(DriveError):
            self.db.upload(self.out, "root")
        self.assertEqual(self.send.call_count, 1)
        self.queue(reply(status=409))
        with self.assertRaises(Conflict):
            self.db.upload(self.out, "root", file_id=DBID, etag=REV)

    @patch.object(providers, "_BLOCK", 4)
    def test_db_manual_replacement_rechecks_location_at_final_commit(self):
        self.out.write_bytes(DATA)
        for current in (
            dbfile(path_display="/Elsewhere/Hello.txt"),
            dbfile(path_display="/Renamed.txt", name="Renamed.txt"), dbfile(rev="changed"),
            dbfile(is_downloadable=False),
        ):
            self.db._item(dbfile())
            self.send.reset_mock()
            self.queue(reply({"session_id": "session"}), reply(current))
            with self.assertRaisesRegex(Conflict, "moved or changed"):
                self.db.upload(
                    self.out, "root", file_id=DBID, etag=REV,
                    source_stamp=providers._source_stamp(self.out.stat()),
                )
            self.assertEqual(
                [c.args[2].split("/")[-1] for c in self.send.call_args_list],
                ["start", "get_metadata"],
            )
            self.assertEqual(self.args()["path"], DBID)
            self.assertFalse(self.db.can_resume)

    def test_db_folder_rename_copy_move_delete(self):
        folder = dbdir()
        del folder[".tag"]
        self.queue(reply({"metadata": folder}))
        self.assertEqual(self.db.create_folder("Dir")["mimeType"], FOLDER)
        for action, suffix in (
            (lambda: self.db.update(DBID, name="new"), "move_v2"),
            (lambda: self.db.move(DBID, "root", "root"), "move_v2"),
            (lambda: self.db.copy(DBID, "copy"), "copy_v2"),
        ):
            self.queue(reply(dbfile()), reply({"metadata": dbfile()}))
            action()
            self.assertTrue(self.call().args[2].endswith(suffix))
            self.assertEqual(self.args()["from_path"], DBID)
            self.assertFalse(self.args()["autorename"])
        self.queue(reply(dbfile()), reply({"metadata": dbfile()}))
        self.assertTrue(self.db.update(DBID, trashed=True)["trashed"])
        self.assertTrue(self.call().args[2].endswith("delete_v2"))
        self.assertEqual(self.args()["parent_rev"], REV)

    def test_https_installation_only(self):
        self.assertEqual(
            providers.validate_server("https://NC.invalid:443/nextcloud/"),
            "https://nc.invalid/nextcloud",
        )
        self.assertEqual(providers.validate_server("https://[::1]:8443"), "https://[::1]:8443")
        for value in (
            "http://bad.invalid",
            "//bad",
            "https://secret@nc.invalid",
            "https://nc.invalid/../x",
            "https://nc.invalid/%2e%2e",
            "https://nc.invalid/a%2fb",
            "https://nc.invalid:99999",
            "https://nc.invalid?secret",
            "https://nc.invalid#secret",
            "https://nc.invalid/remote.php/dav/",
            "https://nc.invalid\\@bad.invalid",
            "https://nc.invalid/%252f",
            "https://nc.invalid/%00",
        ):
            with self.subTest(value=value), self.assertRaises(DriveError):
                providers.validate_server(value)

    def test_nc_authenticated_identity_and_quota(self):
        self.queue(
            reply(
                {
                    "ocs": {
                        "data": {"id": "user", "display-name": "Ada", "quota": {"used": 5, "total": 8}}
                    }
                }
            )
        )
        profile = self.nc.about()
        key = hashlib.sha256((SERVER + "\0user").encode()).hexdigest()
        self.assertEqual(profile["user"]["permissionId"], key)
        self.assertEqual(profile["storageQuota"], {"usage": "5", "limit": "8"})
        self.assertEqual(profile["user"]["emailAddress"], "ada")
        self.assertEqual(self.call().kwargs["headers"]["Authorization"], "Basic YWRhOmZha2U=")
        self.assertEqual(self.call().args[2], SERVER + "/ocs/v2.php/cloud/user")
        self.assertEqual(self.nc._url(""), DAV + "/files/user/")

    def test_nc_scoped_folder_listing_and_stable_lookup_after_move(self):
        self.queue(dav(davrow("/", "1", folder=True), davrow("/A & B.txt")))
        (item,) = self.nc.list_files()
        self.assertEqual(item["id"], "nc:5")
        self.assertEqual(item["name"], "A & B.txt")
        self.assertEqual(item["parents"], ["root"])
        self.assertEqual(item["webViewLink"], SERVER + "/index.php/f/5")
        self.assertEqual(self.call().kwargs["headers"]["Depth"], "1")
        self.queue(reply(status=404), dav(davrow("/Elsewhere.txt")))
        moved = self.nc.get("nc:5")
        self.assertEqual(self.call(-2).args[2], BASE + "/A%20%26%20B.txt")
        self.assertEqual(self.call().args[1:3], ("SEARCH", DAV + "/"))
        self.assertIn(b"<oc:fileid/>", self.call().kwargs["data"])
        self.assertEqual(moved["name"], "Elsewhere.txt")
        self.queue(dav(davrow("/Elsewhere.txt", key="12")), dav())
        with self.assertRaises(NotFound):
            self.nc.get("nc:5")

    def test_nc_bad_xml_or_href_is_never_followed(self):
        for href in (
            "https://evil.invalid/app/remote.php/dav/files/ada/x",
            "/app/remote.php/dav/files/different/x",
            "/app/remote.php/dav/files/ada/%2E%2e/another",
            "/app/remote.php/dav/files/ada/x%2fy",
        ):
            self.queue(dav(davrow(href=href)))
            with self.assertRaises(DriveError):
                self.nc.get("nc:5")
            self.assertTrue(self.call().args[2].startswith(SERVER + "/"))
        self.queue(reply(b"<!DOCTYPE doc><root/>", 207))
        with self.assertRaises(DriveError):
            self.nc.list_files()

    def test_nc_search_and_starred(self):
        self.queue(dav(davrow()), dav(davrow(star=True)))
        self.assertEqual(len(self.nc.list_files(view="search", query="a <&>")), 1)
        self.assertIn(b"a &lt;&amp;&gt;", self.call().kwargs["data"])
        self.assertTrue(self.nc.list_files(view="starred")[0]["starred"])
        self.assertEqual(self.call().args[1], "REPORT")
        self.assertNotIn("trash_item", self.nc.features)
        with self.assertRaises(DriveError):
            self.nc.update("nc:5", trashed=True)

    def test_nc_guarded_read_resume_and_cancel(self):
        self.queue(
            dav(davrow(sha=hashlib.sha256(DATA).hexdigest())),
            reply(b"he", ETag=ETAG),
            reply(b"llo!", 206, ETag=ETAG, **{"Content-Range": "bytes 2-5/6"}),
        )
        item = self.nc.get("nc:5")
        self.nc.download(item, self.out)
        self.assertEqual(self.out.read_bytes(), DATA)
        self.assertEqual(self.call().kwargs["headers"]["If-Match"], ETAG)
        self.assertEqual(self.call().kwargs["headers"]["Range"], "bytes=2-")
        self.out.unlink()
        self.queue(reply(b"wrong!"))
        with self.assertRaises(Conflict):
            self.nc.download(item, self.out)
        self.assertFalse(self.out.exists())
        self.queue(reply(DATA))
        self.progress.side_effect = lambda message, done, total: self.cancel.set() if done else None
        with self.assertRaises(Cancelled):
            self.nc.download(item, self.out)
        self.assertFalse(self.out.exists())

    def test_nc_upload_stream_and_matching_version(self):
        self.out.write_bytes(DATA)
        received = []

        def send(session, method, url, cancel, **kwargs):
            if method == "PUT":
                received.append(b"".join(kwargs["data"]))
                return reply(status=201, ETag='"new"')
            if method == "SEARCH":
                return dav(davrow())
            return dav(davrow(tag='"new"', sha=hashlib.sha256(DATA).hexdigest()))

        self.send.side_effect = send
        result = self.nc.upload(self.out, "root", file_id="nc:5", etag=ETAG)
        self.assertEqual(result["etag"], '"new"')
        self.assertEqual(received, [DATA])
        self.assertEqual(self.call(1).kwargs["headers"]["If-Match"], ETAG)
        self.assertEqual(self.call(1).kwargs["headers"]["Content-Length"], "6")
        self.assertEqual(self.call(1).args[2], BASE + "/Hello.txt")
        self.assertEqual(self.call().kwargs["headers"]["Depth"], "0")

    def test_nc_no_clobber_and_empty_file(self):
        self.out.write_bytes(b"")
        self.queue(reply(status=201, ETag=ETAG), dav(davrow("/file.bin", size=0)))
        self.assertEqual(self.nc.upload(self.out, "root")["size"], "0")
        self.assertEqual(self.call(0).kwargs["data"], b"")
        self.assertEqual(self.call(0).kwargs["headers"]["If-None-Match"], "*")
        with self.assertRaises(Conflict):
            self.nc.upload(self.out, "root", file_id="nc:5", etag='W/"weak"')
        self.queue(dav(davrow("/file.bin", tag='"different"')))
        with self.assertRaises(Conflict):
            self.nc.upload(self.out, "root", file_id="nc:5", etag=ETAG)
        self.queue(reply(status=412))
        with self.assertRaises(Conflict):
            self.nc.upload(self.out, "root")

    def test_nc_manual_replacement_never_follows_moves_or_adopts_a_namesake(self):
        self.out.write_bytes(DATA)
        for original, responses in (
            ("/Elsewhere/Hello.txt", []),
            ("/Hello.txt", [dav(davrow(key="6"))]),
            ("/Hello.txt", [reply(status=404)]),
        ):
            self.nc._paths["nc:5"] = original
            self.send.reset_mock()
            self.queue(*responses)
            with self.assertRaises((Conflict, NotFound)):
                self.nc.upload(
                    self.out, "root", file_id="nc:5", etag=ETAG,
                    source_stamp=providers._source_stamp(self.out.stat()),
                )
            self.assertEqual(self.send.call_count, len(responses))
            self.assertTrue(all(c.args[1] == "PROPFIND" for c in self.send.call_args_list))

    def test_nc_folder_create_copy_rename_star(self):
        self.queue(reply(status=201), dav(davrow("/Dir", "2", folder=True)))
        result = self.nc.create_folder("Dir")
        self.assertEqual(result["mimeType"], FOLDER)
        self.assertEqual(self.call(0).args[1], "MKCOL")
        self.queue(dav(davrow()), reply(status=201), dav(davrow("/other", key="8")))
        self.nc.copy("nc:5", "other")
        self.assertEqual(self.call(-2).args[1], "COPY")
        self.assertEqual(self.call(-2).kwargs["headers"]["Overwrite"], "F")
        self.assertEqual(self.call(-2).kwargs["headers"]["Destination"], BASE + "/other")
        self.queue(dav(davrow()), reply(status=201), dav(davrow("/new")))
        self.nc.update("nc:5", name="new")
        self.assertEqual(self.call(-2).args[1], "MOVE")
        self.assertEqual(self.call(-2).kwargs["headers"]["If-Match"], ETAG)
        updated = b'<d:multistatus xmlns:d="DAV:"><d:status>HTTP/1.1 200 OK</d:status></d:multistatus>'
        self.queue(dav(davrow("/new")), reply(updated, 207), dav(davrow("/new", star=True)))
        self.assertTrue(self.nc.update("nc:5", starred=True)["starred"])
        self.assertEqual(self.call(-2).args[1], "PROPPATCH")
        self.assertIn(b"<oc:favorite>1</oc:favorite>", self.call(-2).kwargs["data"])

    def test_provider_names_cannot_escape_destination(self):
        for api in (self.db, self.nc):
            for name in ("", "../escape", ".", "..", "a/b", "a\\b", "wrong\nname"):
                with self.assertRaises(DriveError):
                    api.create_folder(name)
        self.assertFalse(self.send.called)

    def test_dropbox_lost_append_ack_reconciles_only_that_chunk(self):
        data = b"z" * (providers._BLOCK * 2 + 5)
        self.out.write_bytes(data)
        offset = {".tag": "incorrect_offset", "correct_offset": providers._BLOCK * 2}
        self.queue(
            reply({"session_id": "first"}),
            requests.ConnectionError(),
            reply({"error": offset}, 409),
            reply(dbfile(data, rev="new")),
        )
        self.db.upload(self.out, "root", file_id=DBID, etag=REV)
        self.assertEqual(self.content_args(1)["cursor"], self.content_args(2)["cursor"])
        self.assertEqual(self.content_args()["cursor"]["offset"], 2 * providers._BLOCK)
        self.assertFalse(self.db._uploads)
        self.queue(
            reply({"session_id": "other"}),
            reply({"error": dict(offset, correct_offset=len(data) + 1)}, 409),
        )
        with self.assertRaises(Conflict):
            self.db.upload(self.out, "root")
        self.assertFalse(self.db._uploads)

    def test_dropbox_restart_uses_same_source_stamp_revision_and_session(self):
        data = b"r" * (providers._BLOCK * 2 + 3)
        self.out.write_bytes(data)
        self.queue(reply({"session_id": "original"}), *[requests.ConnectionError() for _ in range(3)])
        with self.assertRaises(DriveError):
            self.db.upload(self.out, "root", file_id=DBID, etag=REV)
        self.db.release_connections()
        self.queue(reply(), reply(dbfile(data, rev="new")))
        self.db.upload(self.out, "root", file_id=DBID, etag=REV)
        self.assertEqual(
            self.content_args(-2)["cursor"], {"session_id": "original", "offset": providers._BLOCK}
        )
        self.assertFalse(self.db._uploads)
        for num, rev in enumerate([REV, "different", "different"]):
            if num == 2:
                self.out.write_bytes(data[:-1] + b"k")
            self.queue(reply({"session_id": str(num)}), reply(status=429))
            with self.assertRaises(DriveError):
                self.db.upload(self.out, "root", file_id=DBID, etag=rev)
            self.assertTrue(self.call(-2).args[2].endswith("session/start"))
        self.assertTrue(self.db._uploads)
        self.db.close()
        self.assertFalse(self.db._uploads)

    def test_dropbox_uncertain_final_write_never_replays(self):
        data = b"q" * (providers._BLOCK + 1)
        self.out.write_bytes(data)
        for file_id, result_id, rev, success in (
            (DBID, DBID, "new", True),
            (DBID, DBID, REV, False),
            (DBID, "id:other", "new", False),
            (None, DBID, "new", False),
        ):
            self.queue(
                reply({"session_id": "one"}),
                requests.ConnectionError(),
                reply(dbfile(data, id=result_id, rev=rev)),
            )
            before = self.send.call_count
            if success:
                item = self.db.upload(self.out, "root", file_id=file_id, etag=REV)
                self.assertEqual(item["version"], rev)
            else:
                with self.assertRaises(Conflict):
                    self.db.upload(self.out, "root", file_id=file_id, etag=REV if file_id else None)
            self.assertEqual(self.send.call_count - before, 3)
            self.assertTrue(self.call(-2).args[2].endswith("/finish"))
            self.assertTrue(self.call().args[2].endswith("/get_metadata"))
            self.assertFalse(self.db._uploads)

    def test_db_only_trusted_preview_urls(self):
        url = "https://www.dropbox.com/preview/demo"
        self.assertEqual(self.db._item(dbfile(preview_url=url))["webViewLink"], url)
        for value in (
            "http://www.dropbox.com/x",
            "https://www.dropbox.com@bad.invalid/x",
            "https://bad.invalid/x",
            "file:///home/ada/.secret",
        ):
            self.assertNotIn("webViewLink", self.db._item(dbfile(preview_url=value)))

    def test_store_dropbox_real_pin_edit_sync_and_conflict(self):
        from gclsync_app.offline import Store

        store = Store(self.out.parent / "pins", "db-account", self.db)
        self.addCleanup(store.close)
        self.queue(reply(dbfile()), dbread(), reply(dbfile()))
        path = store.pin({"id": DBID})
        self.assertEqual(path.read_bytes(), DATA)
        path.write_bytes(b"edited")
        self.queue(reply(dbfile()), reply(dbfile(b"edited", rev="new")))
        stats = store.sync()
        self.assertEqual(stats["uploaded"], 1, stats)
        self.assertEqual(self.content_args()["mode"]["update"], REV)
        path.write_bytes(b"uncommitted")
        self.queue(reply(dbfile(b"other version", rev="remote")))
        stats = store.sync()
        self.assertEqual(stats["conflicts"], 1, stats)
        self.assertEqual(path.read_bytes(), b"uncommitted")

    def test_store_nextcloud_real_pin_edit_sync_and_conflict(self):
        from gclsync_app.offline import Store

        store = Store(self.out.parent / "pins", "nc-account", self.nc)
        self.addCleanup(store.close)
        self.queue(dav(davrow()), reply(DATA, ETag=ETAG), dav(davrow()))
        path = store.pin({"id": "nc:5"})
        self.assertEqual(path.read_bytes(), DATA)
        path.write_bytes(b"edited")
        current = [ETAG]

        def send(session, method, url, cancel, **kwargs):
            if method == "PUT":
                self.assertEqual(kwargs["headers"]["If-Match"], ETAG)
                self.assertEqual(b"".join(kwargs["data"]), b"edited")
                current[0] = '"latest"'
                return reply(status=204, ETag=current[0])
            return dav(davrow(tag=current[0]))

        self.send.side_effect = send
        stats = store.sync()
        self.assertEqual(stats["uploaded"], 1, stats)
        path.write_bytes(b"uncommitted")
        current[0] = '"remote-edit"'
        stats = store.sync()
        self.assertEqual(stats["conflicts"], 1, stats)
        self.assertEqual(path.read_bytes(), b"uncommitted")

    def _mock_nc_uploads(self, **config):
        state = {
            "directories": [],
            "parts": {},
            "puts": [],
            "commits": 0,
            "whole": 0,
            "readbacks": 0,
            "target": None,
            **config,
        }

        def send(session, method, url, cancel, **kwargs):
            headers = kwargs["headers"]
            if method == "PROPFIND":
                self.assertEqual(url, BASE + "/file.bin")
                if state["target"] is None:
                    return reply(status=404)
                return dav(davrow("/file.bin", size=len(state["target"])))
            if method == "GET":
                state["readbacks"] += 1
                self.assertEqual(headers["If-Match"], ETAG)
                return reply(state.get("readback", state["target"]), ETag=ETAG)
            if method == "PUT" and url == BASE + "/file.bin":
                state["whole"] += 1
                if state.get("existing"):
                    self.assertEqual(headers["If-Match"], ETAG)
                else:
                    self.assertEqual(headers["If-None-Match"], "*")
                state["target"] = b"".join(kwargs["data"])
                return reply(status=201, ETag=ETAG)
            self.assertEqual(headers["Destination"], BASE + "/file.bin")
            self.assertTrue(url.startswith(DAV + "/uploads/ada/gclsync-"))
            if method == "MKCOL":
                state["directories"].append(url)
                return reply(status=state.get("mkcol", 201))
            self.assertEqual(url.rsplit("/", 1)[0], state["directories"][-1])
            if method == "PUT":
                name = url.split("/")[-1]
                self.assertRegex(name, r"^\d{5}$")
                state["puts"].append(name)
                state["parts"][name] = b"".join(kwargs["data"])
                self.assertEqual(len(state["parts"][name]), int(headers["Content-Length"]))
                if state.get("fail") == name:
                    state["fail"] = None
                    raise requests.ConnectionError()
                return reply(status=201)
            self.assertEqual(method, "MOVE")
            self.assertTrue(url.endswith("/.file"))
            self.assertEqual(headers["Overwrite"], "F")
            state["commits"] += 1
            if state.get("reject_move"):
                return reply(status=412)
            state["target"] = b"".join(state["parts"][k] for k in sorted(state["parts"]))
            self.assertEqual(int(headers["OC-Total-Length"]), len(state["target"]))
            if state.get("lost_reply"):
                raise requests.ConnectionError()
            return reply(status=201) if state.get("no_etag") else reply(status=201, ETag=ETAG)

        self.send.side_effect = send
        return state

    def test_nc_chunk_v2_order_destination_lengths_and_no_overwrite(self):
        data = b"a" * providers._NC_CHUNK + b"end"
        self.out.write_bytes(data)
        state = self._mock_nc_uploads()
        self.nc.upload(self.out, "root")
        self.assertGreaterEqual(len(state["parts"]["00001"]), 5 * 1024 * 1024)
        self.assertEqual(state["parts"]["00002"], b"end")
        self.assertEqual(state["target"], data)
        self.assertEqual(state["whole"], 0)
        self.assertEqual(state["commits"], 1)
        self.assertEqual(state["readbacks"], 0)
        self.assertFalse(self.nc.can_resume)

    @patch.object(providers, "_NC_CHUNK", 8)
    def test_nc_resume_replays_only_unconfirmed_part_then_verifies_bytes(self):
        data = b"12345678abcdefgh!"
        self.out.write_bytes(data)
        state = self._mock_nc_uploads(fail="00002")
        with self.assertRaises(DriveError):
            self.nc.upload(self.out, "root")
        self.assertTrue(self.nc.can_resume)
        self.nc.release_connections()
        self.assertTrue(self.nc.can_resume)
        self.nc.upload(self.out, "root")
        self.assertEqual(len(state["directories"]), 1)
        self.assertEqual(state["puts"], ["00001", "00002", "00002", "00003"])
        self.assertEqual(state["target"], data)
        self.assertEqual(state["readbacks"], 1)
        self.assertFalse(self.nc.can_resume)

    @patch.object(providers, "_NC_CHUNK", 8)
    def test_nc_changed_source_starts_another_random_session(self):
        self.out.write_bytes(b"abcdefghijkl")
        state = self._mock_nc_uploads(fail="00002")
        with self.assertRaises(DriveError):
            self.nc.upload(self.out, "root")
        self.out.write_bytes(b"another source!")
        self.nc.upload(self.out, "root")
        self.assertEqual(len(set(state["directories"])), 2)
        self.assertEqual(state["puts"].count("00001"), 2)
        self.assertEqual(state["target"], self.out.read_bytes())
        self.assertFalse(self.nc.can_resume)

    @patch.object(providers, "_NC_CHUNK", 8)
    def test_nc_no_fallback_after_staging_or_ambiguous_commit(self):
        self.out.write_bytes(b"abcdefghijklm")
        for options in (
            {"reject_move": True},
            {"lost_reply": True},
            {"no_etag": True, "readback": b"WRONGcontent!"},
        ):
            state = self._mock_nc_uploads(**options)
            with self.assertRaises(DriveError):
                self.nc.upload(self.out, "root")
            self.assertEqual(state["commits"], 1)
            self.assertEqual(state["whole"], 0)
            self.assertFalse(self.nc.can_resume)
        state = self._mock_nc_uploads(target=b"unrelated")
        with self.assertRaises(Conflict):
            self.nc.upload(self.out, "root")
        self.assertFalse(state["directories"])

    @patch.object(providers, "_NC_CHUNK", 8)
    def test_nc_explicitly_unsupported_falls_back_or_conditional_overwrite(self):
        self.out.write_bytes(b"abcdefghijkl")
        blocked = self._mock_nc_uploads(mkcol=403)
        with self.assertRaises(DriveError):
            self.nc.upload(self.out, "root")
        self.assertEqual(blocked["whole"], 0)
        state = self._mock_nc_uploads(mkcol=405)
        self.nc.upload(self.out, "root")
        self.assertEqual(state["target"], self.out.read_bytes())
        self.assertEqual(state["whole"], 1)
        self.assertEqual(state["commits"], 0)
        self.nc._chunk_supported = True
        self.nc._paths["nc:5"] = "/file.bin"
        state = self._mock_nc_uploads(target=b"original", existing=True)
        self.nc.upload(self.out, "root", file_id="nc:5", etag=ETAG)
        self.assertFalse(state["directories"])
        self.assertEqual(state["whole"], 1)

    @patch.object(providers, "_NC_CHUNK", 8)
    def test_nc_close_forgets_uncommitted_state_without_network(self):
        self.out.write_bytes(b"12345678abcdefgh")
        self._mock_nc_uploads(fail="00002")
        with self.assertRaises(DriveError):
            self.nc.upload(self.out, "root")
        self.assertTrue(self.nc.can_resume)
        before = self.send.call_count
        self.nc.close()
        self.assertFalse(self.nc.can_resume)
        self.assertEqual(self.send.call_count, before)

    def test_partial_download_is_resumeable_only_with_matching_revision(self):
        item = self.db._item(dbfile())
        self.queue(dbread(b"he"))
        self.progress.side_effect = lambda label, done, total: self.cancel.set() if done else None
        with self.assertRaises(Cancelled):
            self.db.download(item, self.out)
        self.assertFalse(self.out.exists())
        self.assertTrue(self.db.can_resume)
        self.cancel.clear()
        self.progress.side_effect = None
        self.db.release_connections()
        self.queue(dbread(DATA[2:], status=206, **{"Content-Range": "bytes 2-5/6"}))
        self.db.download(item, self.out)
        self.assertEqual(self.call().kwargs["headers"]["Range"], "bytes=2-")
        self.assertEqual(self.out.read_bytes(), DATA)
        self.assertFalse(self.db.can_resume)
        self.out.unlink()
        self.queue(dbread(b"he"))
        self.progress.side_effect = lambda label, done, total: self.cancel.set() if done else None
        with self.assertRaises(Cancelled):
            self.db.download(item, self.out)
        self.cancel.clear()
        self.progress.side_effect = None
        latest = dbfile(b"new", rev="r2")
        self.queue(dbread(b"new", meta=latest))
        self.db.download(self.db._item(latest), self.out)
        self.assertNotIn("Range", self.call().kwargs["headers"])
        self.assertEqual(self.out.read_bytes(), b"new")
        self.assertFalse(self.db.can_resume)
