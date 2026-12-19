# SPDX-License-Identifier: GPL-3.0-or-later
"""On-demand Dropbox and Nextcloud adapters for the shared Gclsync file model.

No credential storage, mounts, background jobs, redirects or public share links.
Remote identities and conditional writes use the provider's own version scheme.
"""

from __future__ import annotations

import base64
from contextlib import contextmanager
from datetime import timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import stat
import uuid
from threading import Event
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

import requests

from . import __version__, network
from .drive import Cancelled, Conflict, DriveError, FOLDER, NotFound, Stalled, _source_stamp

_BLOCK = 4 * 1024 * 1024
_NC_CHUNK = 8 * 1024 * 1024
_BINARY = "application/octet-stream"
_COMMON = frozenset(("folder", "search", "upload", "pin", "rename", "move", "copy"))


def _name(name):
    if (
        not isinstance(name, str)
        or not name.strip()
        or name in (".", "..")
        or re.search(r"[/\\\x00-\x1f\x7f]", name)
    ):
        raise DriveError("Choose a valid, single file or folder name.")
    return name


def _mime(name, mime=None):
    mime = mime or mimetypes.guess_type(name)[0] or _BINARY
    # A remote MIME label cannot turn a regular file into a Drive native item.
    return _BINARY if mime.startswith("application/vnd.google-apps.") else mime


def _json(response):
    try:
        data = response.json()
        if isinstance(data, dict):
            return data
    except ValueError:
        pass
    raise DriveError("The provider returned incomplete metadata. Refresh and try again.")


@contextmanager
def _source(path, source_stamp=None):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise DriveError("Choose a regular file to upload.")
        if source_stamp is not None and _source_stamp(st) != source_stamp:
            raise Conflict("The selected file changed. Review it and start a new upload.")

        def unchanged():
            if _source_stamp(os.fstat(fd)) != _source_stamp(st):
                raise Conflict("The local file changed during upload. Check both copies.")

        yield stream, st.st_size, unchanged
        unchanged()


class _Interrupted(DriveError):
    """The provider may have accepted a request before the reply was lost."""


class _Offset(Conflict):
    def __init__(self, correct):
        self.correct = correct
        super().__init__("The Dropbox session has an unexpected position. Retry the upload.")


class _Provider:
    checks_source_stamp = True

    def __init__(self, token, progress=None, cancel=None):
        self._token = token
        self.cancel = cancel if cancel is not None else Event()
        self.progress = progress or (lambda *args: None)
        self._session = None
        self._paths = {"root": ""}
        self._downloads = {}

    def _check(self):
        if self._token is None or self.cancel.is_set():
            raise Cancelled("Transfer cancelled.")

    def release_connections(self):
        if self._session is not None:
            self._session.close()
            self._session = None

    def close(self):
        self._token = None
        for prefix in self._downloads.values():
            prefix.close()
        self._downloads.clear()
        self._paths.clear()
        self.release_connections()

    def resolve(self, item):
        return item

    @property
    def can_resume(self):
        return bool(self._downloads or self._uploads)

    def _request(self, method, url, *, headers=None, accept=(), **kwargs):
        # Calls that might have changed remote state are never blindly repeated.
        for force in (False, True):
            self._check()
            try:
                secret = self._token(force)
            except (DriveError, Cancelled):
                raise
            except Exception:
                raise DriveError("Sign-in failed. Reconnect this account.") from None
            if not isinstance(secret, str) or not secret or re.search(r"[\x00-\x1f\x7f]", secret):
                raise DriveError("A valid account credential is required.")
            auth = self._authorization(secret)
            self._check()
            if self._session is None:
                self._session = requests.Session()
                self._session.trust_env = False
                self._session.headers.update(
                    {"Accept-Encoding": "identity", "User-Agent": f"gclsync-volmar/{__version__}"}
                )
            try:
                result = network.request(
                    self._session,
                    method,
                    url,
                    self.cancel,
                    headers={**(headers or {}), "Authorization": auth},
                    allow_redirects=False,
                    timeout=(8, 40),
                    **kwargs,
                )
            except requests.RequestException:
                raise _Interrupted(
                    "Connection interrupted. Refresh the folder before retrying."
                ) from None
            if 200 <= result.status_code < 300 or result.status_code in accept:
                return result
            with result:
                code = result.status_code
                if code == 401 and not force and auth.startswith("Bearer "):
                    continue
                if code == 401:
                    raise DriveError("Sign-in expired. Reconnect this account.")
                if code in (404, 410):
                    raise NotFound("The remote item is missing or no longer accessible.")
                if code == 409:
                    try:
                        problem = result.json()
                        info = problem.get("error", {})
                        if (
                            info.get(".tag") == "incorrect_offset"
                            and type(info.get("correct_offset")) is int
                        ):
                            raise _Offset(info["correct_offset"])
                        if "not_found" in problem.get("error_summary", ""):
                            raise NotFound("The remote item is missing or no longer accessible.")
                    except (ValueError, TypeError, AttributeError):
                        pass
                if code in (409, 412, 416, 423):
                    raise Conflict(
                        "The item changed, is locked, or already exists. Refresh before retrying."
                    )
                if code in (413, 507):
                    raise DriveError("The server's upload size or storage limit was reached.")
                if code == 403:
                    raise DriveError("Permission denied. Check this account's access to the item.")
                if code >= 500:
                    raise _Interrupted(
                        "The server did not confirm this request. Refresh before retrying."
                    )
                if code == 429:
                    raise DriveError("The server is busy. Wait briefly and refresh before retrying.")
                raise DriveError(f"The server declined this request (HTTP {code}).")

    def download(self, item, path):
        self._check()
        if item["mimeType"] == FOLDER or item.get("capabilities", {}).get("canDownload") is False:
            raise DriveError("This item cannot be downloaded as a file.")
        if not item.get("etag"):
            raise Conflict("No reliable version is available for this file.")
        path = Path(path)
        size = int(item["size"])
        checksum = self._digest(item)
        from .partial import destination

        with destination(self, item, path, checksum) as output:
            offset = output.tell()
            for attempt in range(3):
                self._check()
                self.progress("Resuming download" if offset or attempt else "Downloading", offset, size)
                with self._read(item, offset) as response:
                    if offset:
                        expected = f"bytes {offset}-{size - 1}/{size}"
                        if (
                            response.status_code != 206
                            or response.headers.get("Content-Range") != expected
                        ):
                            raise Conflict("The server cannot safely resume this version.")
                    elif response.status_code != 200:
                        raise DriveError("Unexpected download response.")
                    self._verify_read(item, response)
                    try:
                        for chunk in network.iter_content(response, 256 * 1024, self.cancel):
                            self._check()
                            offset += len(chunk)
                            if offset > size:
                                raise Conflict("The remote file size changed during download.")
                            output.write(chunk)
                            checksum.update(chunk)
                            self.progress("Downloading", offset, size)
                    except requests.RequestException:
                        if offset >= size or attempt == 2:
                            raise DriveError("Download interrupted. Try again when connected.") from None
                        continue
                    if offset == size:
                        break
            self._check()
            if offset != size:
                raise DriveError("The server returned an incomplete file.")
            self._verify_hash(item, checksum)


class _DropboxHash:
    """Dropbox hashes the concatenated SHA-256 digests of 4 MiB blocks."""

    def __init__(self):
        self._digest = hashlib.sha256()
        self._pending = bytearray()

    def update(self, data):
        self._pending.extend(data)
        while len(self._pending) >= _BLOCK:
            self._digest.update(hashlib.sha256(self._pending[:_BLOCK]).digest())
            del self._pending[:_BLOCK]

    def hexdigest(self):
        result = self._digest.copy()
        if self._pending:
            result.update(hashlib.sha256(self._pending).digest())
        return result.hexdigest()


def _dbid(value):
    if not isinstance(value, str) or not re.fullmatch(r"id:[A-Za-z0-9_-]+", value):
        raise DriveError("Invalid Dropbox item ID.")
    return value


def _dbarg(data):
    return json.dumps(data, ensure_ascii=True, separators=(",", ":"))


class Dropbox(_Provider):
    case_insensitive_names = True
    features = _COMMON | {"trash_item", "web"}
    _api = "https://api.dropboxapi.com/2/"
    _content = "https://content.dropboxapi.com/2/files/"

    def __init__(self, token, progress=None, cancel=None):
        super().__init__(token, progress, cancel)
        # Only uncommitted sessions live here. Never persist a session ID,
        # a bearer token, a file body or an unconfirmed final write.
        self._uploads = {}

    def close(self):
        self._uploads.clear()
        super().close()

    def _authorization(self, token):
        if not token.isascii() or any(c.isspace() for c in token):
            raise DriveError("Invalid Dropbox sign-in.")
        return "Bearer " + token

    def _rpc(self, endpoint, data=None):
        with self._request(
            "POST",
            self._api + endpoint,
            data=_dbarg(data).encode(),
            headers={"Content-Type": "application/json"},
        ) as response:
            return _json(response)

    def about(self):
        account = self._rpc("users/get_current_account")
        if not account.get("account_id"):
            raise DriveError("Dropbox did not return an account identity.")
        usage = self._rpc("users/get_space_usage")
        allocation = usage.get("allocation", {})
        limit = allocation.get("allocated") or allocation.get("user_within_team_space_allocated")
        quota = {"usage": str(usage.get("used", 0))}
        if limit:
            quota["limit"] = str(limit)
        return {
            "user": {
                "permissionId": account["account_id"],
                "emailAddress": account.get("email", ""),
                "displayName": account.get("name", {}).get("display_name", ""),
            },
            "storageQuota": quota,
        }

    def _item(self, raw, parent=None):
        key = _dbid(raw.get("id"))
        folder = raw.get(".tag") == "folder"
        name = _name(raw["name"])
        path = raw.get("path_display") or raw.get("path_lower")
        if not path or not path.startswith("/"):
            raise DriveError("This Dropbox item has no accessible path.")
        self._paths[key] = path
        locked = raw.get("file_lock_info", {})
        writable = not raw.get("sharing_info", {}).get("read_only", False) and (
            not locked or locked.get("is_lockholder", False)
        )
        item = {
            "id": key,
            "name": name,
            "mimeType": FOLDER if folder else _mime(name),
            "capabilities": {
                "canModifyContent": writable and raw.get("is_downloadable", True),
                "canEdit": writable,
                "canMoveItemWithinDrive": writable,
                "canTrash": writable,
                "canDownload": not folder and raw.get("is_downloadable", True),
            },
        }
        preview = raw.get("preview_url", "")
        if isinstance(preview, str) and re.fullmatch(
            r"https://(?:www\.)?dropbox\.com/[^\s\\\x00-\x1f]+", preview
        ):
            item["webViewLink"] = preview
        if parent is not None:
            item["parents"] = [parent]
        elif path.count("/") == 1:
            item["parents"] = ["root"]
        if not folder:
            item.update(
                version=raw["rev"],
                etag=raw["rev"],
                size=str(raw["size"]),
                modifiedTime=raw.get("server_modified", ""),
                _dropbox_hash=raw.get("content_hash"),
            )
        return item

    def get(self, file_id):
        if file_id == "root":
            return {"id": "root", "name": "Dropbox", "mimeType": FOLDER}
        result = self._item(self._rpc("files/get_metadata", {"path": _dbid(file_id)}))
        if result["id"] != file_id:
            raise Conflict("Dropbox returned a different file identity.")
        return result

    def list_files(self, parent="root", *, view="folder", query="", drive_id=None):
        search = view == "search"
        if view not in ("search", "folder"):
            raise DriveError("Dropbox does not support this view.")
        if search and not query.strip():
            return []
        endpoint = "files/search_v2" if search else "files/list_folder"
        arg = (
            {"query": query.strip(), "options": {"filename_only": True}}
            if search
            else {"path": "" if parent == "root" else _dbid(parent), "recursive": False}
        )
        result, seen = {}, set()
        while True:
            page = self._rpc(endpoint, arg)
            for entry in page["matches" if search else "entries"]:
                raw = entry["metadata"].get("metadata", {}) if search else entry
                if raw.get(".tag") in ("file", "folder"):
                    item = self._item(raw, None if search else parent)
                    result[item["id"]] = item
            if not page.get("has_more"):
                return list(result.values())
            cursor = page.get("cursor")
            if not cursor or cursor in seen:
                raise DriveError("Dropbox repeated a page. Refresh the folder.")
            seen.add(cursor)
            endpoint = "files/search/continue_v2" if search else "files/list_folder/continue"
            arg = {"cursor": cursor}
            self.progress(f"Loading Dropbox ({len(result)} items)", 0, 0)

    def _folder(self, parent):
        if parent != "root" and self.get(parent)["mimeType"] != FOLDER:
            raise Conflict("The destination is no longer a folder.")
        return self._paths[parent]

    def create_folder(self, name, parent="root"):
        raw = self._rpc(
            "files/create_folder_v2",
            {"path": self._folder(parent) + "/" + _name(name), "autorename": False},
        )["metadata"]
        return self._item({**raw, ".tag": "folder"}, parent)

    def _relocate(self, method, file_id, name=None, parent=None, old_parent=None):
        old = self.get(_dbid(file_id))
        if (
            old_parent is not None
            and self._folder(old_parent).casefold() != self._paths[file_id].rsplit("/", 1)[0].casefold()
        ):
            raise Conflict("The item moved. Refresh before moving it again.")
        base = self._paths[file_id].rsplit("/", 1)[0] if parent is None else self._folder(parent)
        path = base + "/" + _name(name if name is not None else old["name"])
        raw = self._rpc(
            "files/" + method + "_v2", {"from_path": file_id, "to_path": path, "autorename": False}
        )["metadata"]
        return self._item(raw, parent)

    def copy(self, file_id, name, parent=None):
        return self._relocate("copy", file_id, name, parent)

    def move(self, file_id, old_parent, new_parent):
        return self._relocate("move", file_id, parent=new_parent, old_parent=old_parent)

    def update(self, file_id, **fields):
        if set(fields) == {"name"}:
            return self._relocate("move", file_id, name=fields["name"])
        if fields == {"trashed": True}:
            item = self.get(_dbid(file_id))
            args = {"path": file_id}
            if item.get("version"):
                args["parent_rev"] = item["version"]
            self._rpc("files/delete_v2", args)
            return dict(item, trashed=True)
        raise DriveError("Dropbox does not support this change.")

    def _read(self, item, offset):
        if not re.fullmatch("[a-zA-Z0-9]+", item["etag"]):
            raise Conflict("Invalid Dropbox revision.")
        headers = {"Dropbox-API-Arg": _dbarg({"path": "rev:" + item["etag"]})}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        return self._request("POST", self._content + "download", headers=headers, stream=True)

    def _verify_read(self, item, response):
        try:
            raw = json.loads(response.headers["Dropbox-API-Result"])
            if raw["rev"] != item["etag"] or raw["id"] != item["id"]:
                raise Conflict("Dropbox returned a different revision.")
        except (ValueError, KeyError, TypeError):
            raise DriveError("Dropbox omitted the download revision.") from None

    def _digest(self, item):
        return _DropboxHash()

    def _verify_hash(self, item, checksum):
        if not item.get("_dropbox_hash") or item["_dropbox_hash"] != checksum.hexdigest():
            raise Conflict("The Dropbox content hash could not be verified.")

    def _send(self, endpoint, arg, data):
        fragment = _DropboxHash()
        fragment.update(data)
        headers = {
            "Content-Type": _BINARY,
            "Dropbox-API-Arg": _dbarg(dict(arg, content_hash=fragment.hexdigest())),
        }
        with self._request("POST", self._content + endpoint, headers=headers, data=data) as response:
            if endpoint != "upload_session/append_v2":
                return _json(response)

    def _append(self, session, position, data, unchanged):
        """One exact cursor may be replayed. Acknowledged bytes are never appended twice."""
        offset, end = position, position + len(data)
        for attempt in range(3):
            self._check()
            unchanged()
            try:
                self._send(
                    "upload_session/append_v2",
                    {"cursor": {"session_id": session, "offset": offset}},
                    data[offset - position :],
                )
                return
            except _Offset as exc:
                # The same session and source stamp bind these bytes to a
                # specific file. Never skip bytes outside the outstanding chunk.
                if not offset <= exc.correct <= end:
                    raise
                if exc.correct == end:
                    return
                offset = exc.correct
            except (_Interrupted, Stalled):
                if attempt == 2:
                    raise
            self.progress("Checking Dropbox upload position", offset, 0)
        raise Conflict("Dropbox could not confirm the uploaded position.")

    def _finish(self, cursor, commit, data, digest, size, file_id, etag):
        try:
            return self._send("upload_session/finish", {"cursor": cursor, "commit": commit}, data)
        except (_Interrupted, Stalled):
            # A lost final reply is never a reason to post a second commit.
            # Only an existing identity + changed revision + exact digest
            # can be accepted. A same-named new file could belong to someone else.
            try:
                remote = self._rpc("files/get_metadata", {"path": commit["path"]})
            except Cancelled:
                raise
            except DriveError:
                remote = {}
            if (
                file_id
                and remote.get("id") == file_id
                and remote.get("rev")
                and remote["rev"] != etag
                and remote.get("size") == size
                and remote.get("content_hash") == digest.hexdigest()
            ):
                return remote
            raise Conflict("Dropbox may have saved this file. Refresh before retrying.") from None

    def upload(self, path, parent, *, name=None, file_id=None, etag=None, source_stamp=None):
        self._check()
        if file_id is not None:
            if not etag or not re.fullmatch("[a-zA-Z0-9]+", etag):
                raise Conflict("A Dropbox revision is required to update this file.")
            dest = _dbid(file_id)
            mode = {".tag": "update", "update": etag}
        else:
            dest = self._folder(parent) + "/" + _name(Path(path).name if name is None else name)
            mode = "add"
        commit = {"path": dest, "mode": mode, "autorename": False, "strict_conflict": True}
        digest = _DropboxHash()
        with _source(path, source_stamp) as (src, size, unchanged):
            position, session = 0, None
            stamp = _source_stamp(os.fstat(src.fileno()))
            prior = self._uploads.pop(dest, None)
            if prior and prior[:2] == (etag, stamp):
                session, position = prior[2:]
                self._uploads[dest] = prior
                while src.tell() < position:
                    self._check()
                    part = src.read(min(_BLOCK, position - src.tell()))
                    unchanged()
                    if not part:
                        raise Conflict("The file changed before upload could resume.")
                    digest.update(part)
                    self.progress("Checking uploaded prefix", src.tell(), size)
            self.progress("Resuming upload" if position else "Uploading", position, size)
            while True:
                self._check()
                data = src.read(min(_BLOCK, size - position))
                unchanged()
                if not data and position < size:
                    raise Conflict("The file changed during upload.")
                digest.update(data)
                last = position + len(data) == size
                if last and file_id is not None and source_stamp is not None:
                    # A Dropbox file can move without changing its content revision.
                    # A manual replacement is scoped to the approved location,
                    # even after a long multipart upload or a resumed transfer.
                    approved = self._paths.get(file_id)
                    folder = self._folder(parent)
                    current = self.get(file_id)
                    if (
                        not approved or self._paths[file_id] != approved
                        or approved.rsplit("/", 1)[0].casefold() != folder.casefold()
                        or current.get("etag") != etag
                        or not current["capabilities"]["canModifyContent"]
                    ):
                        self._uploads.pop(dest, None)
                        raise Conflict("The Dropbox file moved or changed. Review the destination.")
                    unchanged()
                if session is None and last:
                    raw = self._send("upload", commit, data)
                elif session is None:
                    session = self._send("upload_session/start", {}, data)["session_id"]
                else:
                    cursor = {"session_id": session, "offset": position}
                    if last:
                        self._uploads.pop(dest, None)
                        raw = self._finish(cursor, commit, data, digest, size, file_id, etag)
                    else:
                        try:
                            self._append(session, position, data, unchanged)
                        except (NotFound, Conflict):
                            self._uploads.pop(dest, None)
                            raise
                position += len(data)
                if not last:
                    if len(self._uploads) >= 8 and dest not in self._uploads:
                        self._uploads.pop(next(iter(self._uploads)))
                    self._uploads[dest] = (etag, stamp, session, position)
                self.progress("Uploading", position, size)
                if last:
                    break
        result = self._item(raw, parent if file_id is None else None)
        if file_id is not None and result["id"] != file_id:
            raise Conflict("Dropbox returned a different file. Check the remote copy.")
        self._verify_hash(result, digest)
        return result


def validate_server(server: str) -> str:
    """Canonical HTTPS installation URL, e.g. https://cloud.example/nextcloud."""
    try:
        if not isinstance(server, str) or not server or re.search(r"[\s\\?#\x00-\x1f\x7f]", server):
            raise ValueError
        url = urlsplit(server)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or "%" in url.netloc
            or url.netloc.endswith(":")
        ):
            raise ValueError
        host = url.hostname.encode("idna").decode().lower()
        if ":" in host:
            host = "[" + host + "]"
        elif not re.fullmatch(r"[a-z0-9._-]+", host):
            raise ValueError
        if url.port not in (None, 443):
            if not url.port:
                raise ValueError
            host += f":{url.port}"
        path = ""
        for segment in url.path.strip("/").split("/") if url.path.strip("/") else ():
            name = _name(unquote(segment, errors="strict"))
            if re.search(r"%[a-fA-F0-9]{2}", name):
                raise ValueError
            path += "/" + quote(name, safe="")
        if re.search(r"/(?:remote\.php/(?:dav|webdav)|index\.php)(?:/|$)", path, re.I):
            raise ValueError
        return "https://" + host + path
    except (ValueError, UnicodeError, DriveError):
        raise DriveError(
            "Use your Nextcloud HTTPS installation URL without credentials or a WebDAV path."
        ) from None


_D = "{DAV:}"
_OC = "{http://owncloud.org/ns}"
_XML = 'xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns"'
_PROPS = """<d:prop><d:resourcetype/><d:getcontenttype/><d:getetag/>
<d:getlastmodified/><d:getcontentlength/><oc:fileid/><oc:permissions/>
<oc:favorite/><oc:checksums/></d:prop>"""
_FIND = f"<d:propfind {_XML}>{_PROPS}</d:propfind>"
_FAVORITES = f"""<oc:filter-files {_XML}>{_PROPS}
<oc:filter-rules><oc:favorite>1</oc:favorite></oc:filter-rules></oc:filter-files>"""
_STRONG = re.compile(r'"[\x21\x23-\x7e]+"\Z')


def _xml(response):
    try:
        body = response.content.decode("utf-8")
        if "<!DOCTYPE" in body or "<!ENTITY" in body:
            raise ValueError
        root = ET.fromstring(body)
        if root.tag == _D + "multistatus":
            return root
    except (ET.ParseError, ValueError, UnicodeError):
        pass
    raise DriveError("Nextcloud returned an invalid WebDAV response.")


def _dav_ok(status):
    return bool(re.match(r"HTTP/\S+ 2\d\d(?: |$)", status or ""))


def _ncid(value):
    if not isinstance(value, str) or not re.fullmatch("nc:[0-9]+", value):
        raise DriveError("Invalid Nextcloud file ID.")
    return value[3:]


def _etag(value):
    if not isinstance(value, str) or not _STRONG.fullmatch(value):
        raise Conflict("Nextcloud supplied no strong version tag. Refresh or choose a new file name.")
    return value


class _PutBody:
    """Bounded streaming body. The caller checks source identity before commit."""

    def __init__(self, client, source, size, unchanged, *, offset=0, total=None, digest=None):
        self.client, self.src, self.size, self.unchanged = client, source, size, unchanged
        self.offset = offset
        self.total = size if total is None else total
        self.digest = hashlib.sha256() if digest is None else digest

    def __len__(self):
        return self.size

    def __iter__(self):
        done = 0
        while done < self.size:
            self.client._check()
            block = self.src.read(min(256 * 1024, self.size - done))
            self.unchanged()
            if not block:
                raise Conflict("The local file changed during upload.")
            self.digest.update(block)
            done += len(block)
            yield block
            self.client.progress("Uploading", self.offset + done, self.total)


class Nextcloud(_Provider):
    features = _COMMON | {"star", "starred", "web"}

    def __init__(self, server, username, token, progress=None, cancel=None):
        super().__init__(token, progress, cancel)
        self.server = validate_server(server)
        self._dav = self.server + "/remote.php/dav"
        self._username = _name(username)
        if ":" in username:
            raise DriveError("Enter a valid Nextcloud username.")
        self._uid = self._username
        self._uploads = {}
        self._chunk_supported = True

    def close(self):
        # A disconnect must never initiate more network activity. The DAV
        # server reclaims abandoned upload directories after 24 hours.
        self._uploads.clear()
        super().close()

    def _authorization(self, secret):
        raw = (self._username + ":" + secret).encode("utf-8")
        return "Basic " + base64.b64encode(raw).decode("ascii")

    def about(self):
        with self._request(
            "GET",
            self.server + "/ocs/v2.php/cloud/user",
            headers={"OCS-APIRequest": "true", "Accept": "application/json"},
            params={"format": "json"},
        ) as response:
            ocs = _json(response).get("ocs", {})
        raw = ocs.get("data")
        if not isinstance(raw, dict) or not raw.get("id"):
            raise DriveError("Nextcloud did not return a signed-in account identity.")
        self._uid = _name(raw["id"])
        key = hashlib.sha256((self.server + "\0" + self._uid).encode()).hexdigest()
        user = {
            "permissionId": key,
            "emailAddress": raw.get("email") or self._username,
            "displayName": raw.get("display-name") or raw.get("displayname") or self._uid,
        }
        quota = raw.get("quota") or {}
        storage = {"usage": str(quota.get("used", 0))}
        if str(quota.get("total", "")).isdigit() and int(quota["total"]) > 0:
            storage["limit"] = str(quota["total"])
        return {"user": user, "storageQuota": storage}

    def _url(self, path):
        return self._dav + "/files/" + quote(self._uid, safe="") + (quote(path, safe="/") or "/")

    def _path(self, href):
        # Never follow remote hrefs. Parse and rebuild only this user's DAV path.
        try:
            parsed = urlsplit(href)
            if parsed.netloc and (
                parsed.scheme != "https" or parsed.netloc != urlsplit(self.server).netloc
            ):
                raise ValueError
            if parsed.query or parsed.fragment or not parsed.path.startswith("/"):
                raise ValueError
            prefix = unquote(urlsplit(self._url("")).path, errors="strict").rstrip("/")
            decoded = unquote(parsed.path, errors="strict").rstrip("/")
            if decoded == prefix:
                return ""
            if not decoded.startswith(prefix + "/") or re.search(r"%2f", parsed.path, re.I):
                raise ValueError
            return "".join("/" + _name(part) for part in decoded[len(prefix) + 1 :].split("/"))
        except (ValueError, UnicodeError):
            raise DriveError("Nextcloud returned an unexpected file path.") from None

    def _item(self, response):
        path = self._path(response.findtext(_D + "href", ""))
        props = {}
        for group in response.findall(_D + "propstat"):
            if _dav_ok(group.findtext(_D + "status")):
                props.update({p.tag: p for p in group.find(_D + "prop")})
        if not props:
            raise DriveError("Nextcloud did not grant access to all requested file metadata.")

        def prop(key, default=""):
            return (props[key].text or default).strip() if key in props else default

        number = prop(_OC + "fileid")
        if path and not re.fullmatch("[0-9]+", number):
            raise DriveError("Nextcloud did not provide stable file IDs.")
        key = "nc:" + number if path else "root"
        resource = props.get(_D + "resourcetype")
        folder = resource is not None and resource.find(_D + "collection") is not None
        name = path.rsplit("/", 1)[-1] or "Nextcloud"
        permissions = prop(_OC + "permissions")
        etag = prop(_D + "getetag")
        item = {
            "id": key,
            "name": name,
            "mimeType": FOLDER if folder else _mime(name, prop(_D + "getcontenttype")),
            "etag": etag,
            "version": etag,
            "starred": prop(_OC + "favorite") == "1",
            "webViewLink": self.server + "/index.php/f/" + number,
            "capabilities": {
                "canDownload": not folder and (not permissions or "G" in permissions),
                "canModifyContent": not permissions or "W" in permissions,
                "canRename": not permissions or "N" in permissions,
                "canAddChildren": not permissions or "C" in permissions,
                "canTrash": False,
            },
        }
        self._paths[key] = path
        if not folder:
            size = prop(_D + "getcontentlength")
            if not size.isdigit():
                raise DriveError("Nextcloud returned a file without its size.")
            item["size"] = size
            for value in props.get(_OC + "checksums", ()):
                if re.fullmatch(r"SHA256:[a-f0-9]{64}", value.text or "", re.I):
                    # This DAV property is supplied by clients. Keep it separate
                    # from the authoritative ETag used to detect remote changes.
                    item["_sha256"] = value.text.split(":", 1)[1].lower()
        try:
            modified = parsedate_to_datetime(prop(_D + "getlastmodified"))
            item["modifiedTime"] = modified.astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError, OverflowError):
            pass
        return item

    def _dav_items(self, method, url, body, depth=None):
        headers = {"Content-Type": "application/xml; charset=utf-8"}
        if depth is not None:
            headers["Depth"] = str(depth)
        with self._request(method, url, headers=headers, data=body.encode()) as response:
            root = _xml(response)
        items = []
        for response in root.findall(_D + "response"):
            self._check()
            items.append(self._item(response))
        return items

    def _search(self, condition):
        body = f"""<d:searchrequest {_XML}><d:basicsearch><d:select>{_PROPS}</d:select>
        <d:from><d:scope><d:href>/files/{escape(self._uid)}</d:href>
        <d:depth>infinity</d:depth></d:scope></d:from>
        <d:where>{condition}</d:where></d:basicsearch></d:searchrequest>"""
        return self._dav_items("SEARCH", self._dav + "/", body)

    def _stat(self, path):
        items = self._dav_items("PROPFIND", self._url(path), _FIND, 0)
        if len(items) != 1 or self._paths[items[0]["id"]] != path:
            raise Conflict("Nextcloud returned a different item. Refresh the folder.")
        return items[0]

    def get(self, file_id):
        if file_id == "root":
            return {"id": "root", "name": "Nextcloud", "mimeType": FOLDER}
        number = _ncid(file_id)
        if file_id in self._paths:
            try:
                item = self._stat(self._paths[file_id])
                if item["id"] == file_id:
                    return item
            except NotFound:
                pass
        # Resolve by immutable file ID across sessions and external renames.
        matches = self._search(
            f"<d:eq><d:prop><oc:fileid/></d:prop><d:literal>{number}</d:literal></d:eq>"
        )
        if len(matches) != 1 or matches[0]["id"] != file_id:
            raise NotFound("This Nextcloud item is missing or no longer accessible.")
        return matches[0]

    def _folder(self, parent):
        if self.get(parent)["mimeType"] != FOLDER:
            raise Conflict("The destination is no longer a folder.")
        return self._paths[parent]

    def list_files(self, parent="root", *, view="folder", query="", drive_id=None):
        if view == "search":
            if not query.strip():
                return []
            text = escape(query.strip())
            rows = self._search(
                f"<d:like><d:prop><d:displayname/></d:prop><d:literal>%{text}%</d:literal></d:like>"
            )
            return [r for r in rows if r["id"] != "root"]
        if view == "starred":
            return [
                r
                for r in self._dav_items("REPORT", self._url(""), _FAVORITES)
                if r["id"] != "root" and r["starred"]
            ]
        if view != "folder":
            raise DriveError("Nextcloud does not support this view.")
        path = self._folder(parent)
        items = self._dav_items("PROPFIND", self._url(path), _FIND, 1)
        if not any(r["id"] == parent for r in items):
            raise Conflict("The Nextcloud folder changed. Refresh before continuing.")
        result = []
        for item in items:
            if item["id"] != parent:
                if self._paths[item["id"]].rsplit("/", 1)[0] != path:
                    raise Conflict("Nextcloud returned an unexpected folder entry.")
                result.append(dict(item, parents=[parent]))
        return result

    def _write(self, method, path, **kwargs):
        with self._request(method, self._url(path), **kwargs) as response:
            if response.status_code == 207:
                root = _xml(response)
                statuses = root.findall(".//" + _D + "status")
                if not statuses or not all(_dav_ok(e.text) for e in statuses):
                    raise DriveError(
                        "Nextcloud could not complete every requested change. Refresh this folder."
                    )
            return response.headers.get("ETag") or response.headers.get("OC-ETag")

    def create_folder(self, name, parent="root"):
        path = self._folder(parent) + "/" + _name(name)
        self._write("MKCOL", path, headers={"If-None-Match": "*"})
        return dict(self._stat(path), parents=[parent])

    def _relocate(self, method, file_id, name=None, parent=None, old_parent=None):
        _ncid(file_id)
        item = self.get(file_id)
        source = self._paths[file_id]
        if old_parent is not None and self._folder(old_parent) != source.rsplit("/", 1)[0]:
            raise Conflict("The item moved. Refresh before moving it again.")
        base = source.rsplit("/", 1)[0] if parent is None else self._folder(parent)
        dest = base + "/" + _name(name if name is not None else item["name"])
        self._write(
            method,
            source,
            headers={"Destination": self._url(dest), "Overwrite": "F", "If-Match": _etag(item["etag"])},
        )
        result = self._stat(dest)
        if method == "MOVE" and result["id"] != file_id:
            raise Conflict("The moved item has a new identity. Review pinned copies.")
        return result

    def copy(self, file_id, name, parent=None):
        return self._relocate("COPY", file_id, name, parent)

    def move(self, file_id, old_parent, new_parent):
        return self._relocate("MOVE", file_id, parent=new_parent, old_parent=old_parent)

    def update(self, file_id, **fields):
        if set(fields) == {"name"}:
            return self._relocate("MOVE", file_id, name=fields["name"])
        if set(fields) == {"starred"} and type(fields["starred"]) is bool:
            _ncid(file_id)
            current = self.get(file_id)
            body = f"""<d:propertyupdate {_XML}><d:set><d:prop>
            <oc:favorite>{int(fields["starred"])}</oc:favorite></d:prop></d:set></d:propertyupdate>"""
            self._write(
                "PROPPATCH",
                self._paths[file_id],
                data=body.encode(),
                headers={"If-Match": _etag(current["etag"]), "Content-Type": "application/xml"},
            )
            return self.get(file_id)
        # A server may lack trashbin support. Never map "Move to trash" to DELETE.
        raise DriveError("Nextcloud does not safely support this change.")

    def _read(self, item, offset):
        if item["id"] not in self._paths:
            self.get(item["id"])
        headers = {"If-Match": _etag(item["etag"])}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        return self._request("GET", self._url(self._paths[item["id"]]), headers=headers, stream=True)

    def _verify_read(self, item, response):
        if response.headers.get("ETag", item["etag"]) != item["etag"]:
            raise Conflict("Nextcloud returned a different version.")

    def _digest(self, item):
        return hashlib.sha256()

    def _verify_hash(self, item, checksum):
        if item.get("_sha256") and item["_sha256"] != checksum.hexdigest():
            raise Conflict("The Nextcloud content checksum does not match.")

    def _not_present(self, target):
        try:
            self._stat(target)
        except NotFound:
            return
        raise Conflict("A file already exists at this location. Choose a different name.")

    def _chunked(self, parent, target, src, size, unchanged):
        """Nextcloud chunking v2 for creates only. MOVE cannot test a destination ETag."""
        span = max(_NC_CHUNK, (size + 9999) // 10000)
        if span > 5_000_000_000:
            raise DriveError("This file exceeds the Nextcloud chunking size limit.")
        headers = {"Destination": self._url(target), "OC-Total-Length": str(size)}
        stamp = _source_stamp(os.fstat(src.fileno()))
        digest = hashlib.sha256()
        prior = self._uploads.pop(target, None)
        self._not_present(target)
        resumed = bool(prior and prior[:2] == (parent, stamp))
        if resumed:
            _, _, location, position, expected = prior
            while src.tell() < position:
                self._check()
                block = src.read(min(256 * 1024, position - src.tell()))
                unchanged()
                if not block:
                    raise Conflict("The local upload source changed.")
                digest.update(block)
                self.progress("Checking uploaded prefix", src.tell(), size)
            if digest.digest() != expected:
                raise Conflict("The file no longer matches the staged upload.")
            self.progress("Resuming upload", position, size)
        else:
            location = (
                self._dav + "/uploads/" + quote(self._uid, safe="") + "/gclsync-" + uuid.uuid4().hex
            )
            with self._request("MKCOL", location, headers=headers, accept=(404, 405, 501)) as response:
                if response.status_code in (404, 405, 501):
                    # No session exists. Only this explicit capability failure
                    # may fall back to a conditional ordinary PUT.
                    self._chunk_supported = False
                    return None
                if response.status_code != 201:
                    raise DriveError("Nextcloud did not confirm the upload directory.")
            position = 0
        if len(self._uploads) >= 8:
            self._uploads.pop(next(iter(self._uploads)))
        while position < size:
            # This is the beginning of the first UNCONFIRMED numbered part.
            # Re-sending that same PUT replaces only our private staged part.
            self._uploads[target] = (parent, stamp, location, position, digest.digest())
            self._check()
            unchanged()
            length = min(span, size - position)
            part = location + f"/{position // span + 1:05d}"
            body = _PutBody(self, src, length, unchanged, offset=position, total=size, digest=digest)
            try:
                with self._request(
                    "PUT",
                    part,
                    data=body,
                    headers={**headers, "Content-Length": str(length), "Content-Type": _BINARY},
                ) as response:
                    if response.status_code not in (200, 201, 204) or src.tell() != position + length:
                        raise DriveError("Nextcloud did not confirm this upload part.")
            except (NotFound, Conflict):
                self._uploads.pop(target, None)
                raise
            position += length
        self._check()
        unchanged()
        self._uploads.pop(target, None)
        if parent != "root" and self._folder(parent) != target.rsplit("/", 1)[0]:
            raise Conflict("The destination folder moved during upload.")
        self._not_present(target)
        self._check()
        unchanged()
        # Any interruption from here onward is an uncertain commit. Never
        # replay MOVE, adopt a namesake, or silently switch to another PUT.
        self.progress("Assembling Nextcloud upload", size, size)
        with self._request(
            "MOVE", location + "/.file", headers={**headers, "Overwrite": "F"}
        ) as response:
            if response.status_code != 201:
                raise Conflict("The upload outcome is uncertain. Refresh before retrying.")
            receipt = response.headers.get("ETag") or response.headers.get("OC-ETag")
        return receipt, digest, resumed

    def _readback(self, item, digest, size):
        # Nextcloud's ordinary OC-Checksum property is client-supplied. A
        # resumed assembly needs an independent, version-locked byte check.
        actual = hashlib.sha256()
        count = 0
        with self._read(item, 0) as response:
            self._verify_read(item, response)
            if response.status_code != 200:
                raise Conflict("Nextcloud could not verify the uploaded file.")
            try:
                for block in network.iter_content(response, 256 * 1024, self.cancel):
                    self._check()
                    count += len(block)
                    if count > size:
                        raise Conflict("The assembled upload has an unexpected size.")
                    actual.update(block)
                    self.progress("Verifying assembled upload", count, size)
            except requests.RequestException:
                raise DriveError(
                    "Upload verification was interrupted. Refresh before retrying."
                ) from None
        if count != size or actual.digest() != digest.digest():
            raise Conflict("The assembled contents differ. Keep the local file and inspect Nextcloud.")

    def upload(self, path, parent, *, name=None, file_id=None, etag=None, source_stamp=None):
        self._check()
        if file_id is None:
            target = self._folder(parent) + "/" + _name(Path(path).name if name is None else name)
            headers = {"If-None-Match": "*"}
        else:
            expected = _etag(etag)
            _ncid(file_id)
            if source_stamp is not None:
                # Manual replacements may only write to the reviewed path.
                # get() follows moved files by ID for offline synchronization.
                target = self._paths.get(file_id)
                if not target or target.rsplit("/", 1)[0] != self._folder(parent):
                    raise Conflict("The Nextcloud file moved. Review the destination.")
                current = self._stat(target)
            else:
                current = self.get(file_id)
                target = self._paths[file_id]
            if (
                current["id"] != file_id or current["etag"] != expected
                or current["mimeType"] == FOLDER
                or not current["capabilities"]["canModifyContent"]
            ):
                raise Conflict("Nextcloud changed. Your local copy was preserved.")
            headers = {"If-Match": expected}
        with _source(path, source_stamp) as (src, size, unchanged):
            headers.update({"Content-Length": str(size), "Content-Type": _BINARY})
            self.progress("Uploading", 0, size)
            chunked = None
            if file_id is None and size > _NC_CHUNK and self._chunk_supported:
                chunked = self._chunked(parent, target, src, size, unchanged)
            if chunked is None:
                self._uploads.pop(target, None)
                body = _PutBody(self, src, size, unchanged)
                written = self._write("PUT", target, headers=headers, data=body if size else b"")
                digest, resumed = body.digest, False
            else:
                written, digest, resumed = chunked
        result = self._stat(target)
        if (
            (file_id and result["id"] != file_id)
            or int(result.get("size", -1)) != size
            or (written and written != result.get("etag"))
        ):
            raise Conflict("The upload result could not be verified. Refresh before retrying.")
        self._verify_hash(result, digest)
        if resumed or not written:
            self._readback(result, digest, size)
        self.progress("Uploaded", size, size)
        return dict(result, parents=[parent]) if file_id is None else result
