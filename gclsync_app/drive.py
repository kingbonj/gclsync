# SPDX-License-Identifier: GPL-3.0-or-later
"""Google Drive v3, used only inside Gclsync's explicitly connected worker.

The caller supplies an in-memory token callback. This module has no configuration
file, token store, background thread, timer, or implicit network activity.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import mimetypes
import os
from pathlib import Path
import re
import stat
from threading import Event
from urllib.parse import urlsplit

import requests

from . import __version__, network


API = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
GOOGLE = "application/vnd.google-apps."
FOLDER = GOOGLE + "folder"
SHORTCUT = GOOGLE + "shortcut"
_OFFICE = "application/vnd.openxmlformats-officedocument."
_EXPORTS = {
    GOOGLE + "document": (".docx", _OFFICE + "wordprocessingml.document"),
    GOOGLE + "spreadsheet": (".xlsx", _OFFICE + "spreadsheetml.sheet"),
    GOOGLE + "presentation": (".pptx", _OFFICE + "presentationml.presentation"),
    GOOGLE + "drawing": (".png", "image/png"),
    GOOGLE + "script": (".json", GOOGLE + "script+json"),
}
_FIELDS = (
    "id,name,mimeType,size,modifiedTime,version,parents,driveId,trashed,starred,"
    "webViewLink,resourceKey,md5Checksum,sha256Checksum,"
    "shortcutDetails(targetId,targetMimeType,targetResourceKey),"
    "capabilities(canAddChildren,canCopy,canDownload,canEdit,canModifyContent,"
    "canMoveItemWithinDrive,canRename,canShare,canTrash,canUntrash)"
)
_CHUNK = 4 * 1024 * 1024
_BLOB = "application/octet-stream"
_TRANSIENT = {408, 429, 500, 502, 503, 504}
_ID = re.compile(r"[A-Za-z0-9_-]+\Z")
_ETAG = re.compile(r'"[\x21\x23-\x7e]+"\Z')


class DriveError(Exception):
    """A message that may be shown to the user without exposing HTTP details."""


class Conflict(DriveError):
    """A safe replacement is not possible."""


class Cancelled(DriveError):
    pass


class Stalled(DriveError):
    """An inactive transport was stopped. Keep a safe checkpoint for manual retry."""


class NotFound(DriveError):
    pass


class _Authorization(DriveError):
    """Keep resumable upload state while the user can still retry in this connection."""


class _Transient(DriveError):
    pass


@dataclass(repr=False)
class _Download:
    identity: tuple
    data: object
    offset: int
    tag: str | None
    digest: bytes


@dataclass(repr=False)
class _Upload:
    location: str
    digest: bytes
    etag: str | None
    media_type: str
    approved: tuple | None = None
    sent: int = 0
    accepted: int = 0
    result: dict | None = None


def _id(raw):
    if not isinstance(raw, str) or not _ID.fullmatch(raw):
        raise DriveError("Invalid Drive identifier.")
    return raw


def _quote(raw):
    return "'" + raw.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _name(raw):
    if not isinstance(raw, str) or not raw.strip() or "\0" in raw:
        raise DriveError("Choose a nonempty file name.")
    return raw


def is_native(item):
    return item.get("mimeType", "").startswith(GOOGLE) and item.get("mimeType") not in (FOLDER, SHORTCUT)


def can_export(item):
    return item.get("mimeType") in _EXPORTS


def export_name(item):
    name = item["name"]
    suffix = _EXPORTS.get(item.get("mimeType"), ("", None))[0]
    return name if name.lower().endswith(suffix) else name + suffix


def _safe_json(response):
    try:
        data = response.json()
    except ValueError:
        raise DriveError("Drive returned an unreadable response.") from None
    if not isinstance(data, dict):
        raise DriveError("Drive returned incomplete metadata.")
    return data


def _entity(response):
    data = _safe_json(response)
    _id(data.get("id"))
    tag = response.headers.get("ETag", "")
    data["etag"] = tag if _ETAG.fullmatch(tag) else None
    return data


def _session_url(url):
    try:
        parsed = urlsplit(url)
    except (ValueError, TypeError):
        raise DriveError("Drive returned an invalid upload location.") from None
    if not (
        parsed.scheme == "https"
        and parsed.netloc in {"www.googleapis.com", "upload.googleapis.com"}
        and parsed.path.startswith("/upload/drive/v3/files")
        and not parsed.fragment
    ):
        raise DriveError("Drive returned an unexpected upload location.")
    return url


def _source_stamp(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


class Drive:
    checks_source_stamp = True

    def __init__(self, token, progress=None, cancel=None):
        self._token = token
        self.progress = progress or (lambda message, done, total: None)
        self.cancel = cancel if cancel is not None else Event()
        self._session = self._new_session()
        self._keys = {}
        self._folder_drives = {}
        # Only this connected account can resume these transfers. No sidecars,
        # serialized session URLs, timers, or persistent connections.
        self._downloads = {}
        self._uploads = {}
        self._closed = False

    @property
    def can_resume(self):
        return bool(self._downloads or self._uploads)

    @staticmethod
    def _new_session():
        session = requests.Session()
        # Never read .netrc credentials or pass GOA credentials to redirects.
        session.trust_env = False
        session.headers.update(
            {"User-Agent": f"gclsync-volmar/{__version__}", "Accept-Encoding": "identity"}
        )
        return session

    def release_connections(self):
        """The worker calls this after a whole job, including cancellation.

        Keep TLS reuse within one operation, then drop the HTTP pool, cookies
        and any idle sockets. A new session is created only by the next request.
        """
        if self._session is not None:
            self._session.close()
            self._session = None

    def close(self):
        self._closed = True
        self._token = None
        self._keys.clear()
        self._folder_drives.clear()
        self._uploads.clear()
        for pending in self._downloads.values():
            pending.data.close()
        self._downloads.clear()
        self.release_connections()

    def _check(self):
        if self._closed or self.cancel.is_set():
            raise Cancelled("Transfer cancelled.")

    def _wait(self, attempt):
        if self.cancel.wait(0.6 * (2**attempt)):
            raise Cancelled("Transfer cancelled.")
        self._check()

    def _remember(self, item):
        key = item.get("resourceKey")
        if key and _ID.fullmatch(key):
            self._keys[_id(item.get("id"))] = key
        if item.get("mimeType") == FOLDER and item.get("driveId"):
            self._folder_drives[_id(item["id"])] = _id(item["driveId"])
        return item

    def _request(self, method, url, *, ids=(), headers=None, allow_308=False, retry=None, **kwargs):
        """Retry reads and status checks only. Never blindly repeat a mutation."""
        if retry is None:
            retry = method == "GET"
        force = reauthorized = False
        attempts = 0
        while True:
            self._check()
            try:
                token = self._token(force)
                # A transport retry must reuse the renewed token. A later
                # 401 on this request must not start another renewal loop.
                force = False
            except (Cancelled, Stalled):
                raise
            except DriveError as exc:
                raise _Authorization(str(exc)) from None
            except Exception:
                raise _Authorization(
                    "Google authorization failed. Check your connection and retry. "
                    "If this persists, check Online Accounts."
                ) from None
            if not token or not isinstance(token, str) or any(c.isspace() for c in token):
                raise _Authorization("Google sign-in is unavailable. Check your sign-in settings.")
            auth = {"Authorization": "Bearer " + token, **(headers or {})}
            keys = ",".join(i + "/" + self._keys[i] for i in ids if i in self._keys)
            if keys:
                auth["X-Goog-Drive-Resource-Keys"] = keys
            self._check()
            try:
                if self._session is None:
                    self._session = self._new_session()
                response = network.request(
                    self._session,
                    method,
                    url,
                    self.cancel,
                    headers=auth,
                    allow_redirects=False,
                    timeout=(8, 40),
                    **kwargs,
                )
            except (requests.RequestException, Stalled) as exc:
                self._check()
                if retry and attempts < 2 and (method == "GET" or not isinstance(exc, Stalled)):
                    self._wait(attempts)
                    attempts += 1
                    continue
                if isinstance(exc, Stalled):
                    raise
                raise _Transient(
                    "Drive did not respond. Check the connection and refresh before retrying."
                ) from None
            code = response.status_code
            if (
                code in (200, 201, 204)
                or (allow_308 and code == 308)
                or (code == 206 and method == "GET" and "Range" in auth)
            ):
                return response
            with response:
                if code == 401 and not reauthorized:
                    force = reauthorized = True
                    continue
                reasons = set()
                if code == 403:
                    try:
                        error = response.json()["error"]
                        for field in ("errors", "details"):
                            reasons.update(x.get("reason") for x in error.get(field, ()))
                    except (AttributeError, KeyError, TypeError, ValueError):
                        pass
                if code in _TRANSIENT or reasons & {"rateLimitExceeded", "userRateLimitExceeded"}:
                    if retry and attempts < 2:
                        self._wait(attempts)
                        attempts += 1
                        continue
                    raise _Transient("Drive is busy. Wait briefly and try again.")
                if code == 401:
                    raise _Authorization("Google sign-in expired. Reconnect Google Drive.")
                if "ACCESS_TOKEN_SCOPE_INSUFFICIENT" in reasons or (
                    code == 403 and "insufficient_scope" in response.headers.get("WWW-Authenticate", "")
                ):
                    raise _Authorization(
                        "Google has not granted Drive access. Check Drive consent. "
                        "Some GNOME Online Accounts builds omit Drive. See Google setup for browser sign-in."
                    )
                if "storageQuotaExceeded" in reasons:
                    raise DriveError("Google Drive has insufficient storage space.")
                if "exportSizeLimitExceeded" in reasons:
                    raise DriveError(
                        "This Google document exceeds the export limit. Open it in a browser."
                    )
                if code == 403:
                    raise DriveError(
                        "Drive denied access. Check the item permissions and Google authorization."
                    )
                if code in (404, 410):
                    raise NotFound("This item is missing or no longer accessible.")
                if code in (409, 412):
                    raise Conflict("The Drive item changed. Refresh it before trying again.")
                if code == 416 and "Range" in auth:
                    raise Conflict("Drive no longer accepts that download range. Refresh and retry.")
                raise DriveError(f"Drive rejected the request (HTTP {code}).")

    def about(self):
        with self._request(
            "GET",
            API + "/about",
            params={"fields": "user(displayName,emailAddress,permissionId),storageQuota"},
        ) as r:
            return _safe_json(r)

    def get(self, file_id):
        with self._request(
            "GET",
            API + "/files/" + _id(file_id),
            ids=(file_id,),
            params={"fields": _FIELDS, "supportsAllDrives": "true"},
        ) as r:
            item = _entity(r)
            # "root" is an alias. Every other lookup must return its exact ID,
            # including the last version check just before a replacement.
            if file_id != "root" and item["id"] != file_id:
                raise Conflict("Drive returned a different item. Refresh before continuing.")
            return self._remember(item)

    def resolve(self, item):
        seen = set()
        while item.get("mimeType") == SHORTCUT:
            target = item.get("shortcutDetails") or {}
            dest = _id(target.get("targetId"))
            if dest in seen or len(seen) >= 12:
                raise DriveError("Cannot follow a circular or deeply nested shortcut.")
            seen.add(dest)
            self._remember({"id": dest, "resourceKey": target.get("targetResourceKey")})
            item = self.get(dest)
        return item

    def _pages(self, endpoint, field, params, *, ids=(), limit=None):
        out, seen = [], set()
        while True:
            with self._request("GET", API + endpoint, params=dict(params), ids=ids) as r:
                page = _safe_json(r)
            if page.get("incompleteSearch"):
                raise DriveError("Drive returned a partial search. Select a specific drive and retry.")
            for entry in page.get(field, []):
                if not isinstance(entry, dict) or not entry.get("id"):
                    raise DriveError("Drive returned incomplete file information.")
                out.append(self._remember(entry))
                if limit and len(out) == limit:
                    return out
            token = page.get("nextPageToken")
            if not token:
                return out
            if token in seen:
                raise DriveError("Drive repeated a page. Refresh the folder.")
            seen.add(token)
            params["pageToken"] = token
            self.progress(f"Loading Drive ({len(out)} items)", 0, 0)

    def shared_drives(self):
        drives = self._pages(
            "/drives",
            "drives",
            {
                "fields": "nextPageToken,drives(id,name)",
                "pageSize": 100,
            },
        )
        for drive in drives:
            key = _id(drive["id"])
            self._folder_drives[key] = key
        return drives

    def list_files(self, parent="root", *, view="folder", query="", drive_id=None):
        filters = ["trashed = true" if view == "trash" else "trashed = false"]
        order = "folder,name_natural"
        if view == "folder":
            filters.append(_quote(_id(parent)) + " in parents")
            # A queued upload has a destination ID but no current browser tab.
            # A shared drive's full folder listing needs its own corpus.
            drive_id = drive_id or self._folder_drives.get(parent)
        elif view == "shared":
            filters.append("sharedWithMe")
        elif view == "starred":
            filters.append("starred = true")
        elif view == "recent":
            filters.append("mimeType != " + _quote(FOLDER))
            order = "viewedByMeTime desc"
        elif view not in ("search", "trash"):
            raise DriveError("Unknown Drive location.")
        if query.strip():
            filters.append("name contains " + _quote(query.strip()))
        elif view == "search":
            return []
        params = {
            "q": " and ".join(filters),
            "spaces": "drive",
            "orderBy": order,
            "fields": "nextPageToken,incompleteSearch,files(" + _FIELDS + ")",
            "pageSize": 100 if view == "recent" else 1000,
            "includeItemsFromAllDrives": "true",
            "supportsAllDrives": "true",
        }
        if drive_id:
            params.update(corpora="drive", driveId=_id(drive_id))
        items = self._pages(
            "/files", "files", params, ids=(parent,), limit=100 if view == "recent" else None
        )
        if drive_id and view == "folder" and parent != "root":
            self._folder_drives[parent] = drive_id
        return items

    def _mutation(self, method, suffix, data, ids=(), **params):
        params.update(supportsAllDrives="true", fields=_FIELDS)
        with self._request(method, API + "/files" + suffix, params=params, json=data, ids=ids) as r:
            return self._remember(_entity(r))

    def create_folder(self, name, parent="root"):
        return self._mutation(
            "POST", "", {"name": _name(name), "parents": [_id(parent)], "mimeType": FOLDER}, (parent,)
        )

    def update(self, file_id, **fields):
        if not fields or set(fields) - {"name", "starred", "trashed"}:
            raise DriveError("This file property cannot be changed.")
        if "name" in fields:
            _name(fields["name"])
        if any(type(fields[k]) is not bool for k in ("starred", "trashed") if k in fields):
            raise DriveError("Invalid file setting.")
        return self._mutation("PATCH", "/" + _id(file_id), fields, (file_id,))

    def copy(self, file_id, name, parent=None):
        data = {"name": _name(name)}
        if parent is not None:
            data["parents"] = [_id(parent)]
        return self._mutation("POST", "/" + _id(file_id) + "/copy", data, (file_id, parent))

    def move(self, file_id, old_parent, new_parent):
        return self._mutation(
            "PATCH",
            "/" + _id(file_id),
            {},
            (file_id, old_parent, new_parent),
            addParents=_id(new_parent),
            removeParents=_id(old_parent),
        )

    def create_native(self, name, parent, mime_type):
        if mime_type not in {GOOGLE + suffix for suffix in ("document", "spreadsheet", "presentation")}:
            raise DriveError("Choose a Google document, spreadsheet or presentation.")
        return self._mutation(
            "POST", "", {"name": _name(name), "parents": [_id(parent)], "mimeType": mime_type}, (parent,)
        )

    def permissions(self, file_id):
        return self._pages(
            "/files/" + _id(file_id) + "/permissions",
            "permissions",
            {
                "supportsAllDrives": "true",
                "pageSize": 100,
                "fields": "nextPageToken,permissions(id,type,role,emailAddress,displayName,domain)",
            },
            ids=(file_id,),
        )

    def share(self, file_id, email, role="reader"):
        email = email.strip()
        if role not in ("reader", "commenter", "writer") or not re.fullmatch(
            r"[^@\s,;]+@[^@\s,;]+", email
        ):
            raise DriveError("Choose one email address and a valid permission.")
        with self._request(
            "POST",
            API + "/files/" + _id(file_id) + "/permissions",
            ids=(file_id,),
            params={
                "supportsAllDrives": "true",
                "sendNotificationEmail": "true",
                "fields": "id,type,role,emailAddress,displayName",
            },
            json={"type": "user", "role": role, "emailAddress": email},
        ) as response:
            return _safe_json(response)

    def _forget_download(self, file_id):
        pending = self._downloads.pop(file_id, None)
        if pending:
            pending.data.close()

    def _check_revision(self, file_id, version):
        current = self.get(file_id)
        if (
            not version
            or current.get("id") != file_id
            or current.get("version") != version
            or current.get("trashed")
        ):
            raise Conflict("The Drive version changed. Refresh before downloading it again.")

    def download(self, item, path: Path):
        """Publish only a verified fresh file. Never mix bytes across revisions.

        Interrupted binary downloads retain an anonymous open file descriptor
        on this connection. Workspace exports do not support byte ranges.
        """
        self._check()
        item = self._remember(self.resolve(item))
        file_id = _id(item.get("id"))
        resource = API + "/files/" + file_id
        if item.get("mimeType") == FOLDER:
            raise DriveError("Select files in this folder to download them.")
        if item.get("capabilities", {}).get("canDownload") is False or item.get("trashed"):
            self._forget_download(file_id)
            raise DriveError("This item is in Trash or cannot be downloaded.")
        native = is_native(item)
        if native:
            if not can_export(item):
                raise DriveError("This Google item is available only in the browser.")
            resource += "/export"
            params = {"mimeType": _EXPORTS[item["mimeType"]][1]}
        else:
            params = {"alt": "media", "supportsAllDrives": "true"}
        identity = tuple(
            item.get(k) for k in ("version", "etag", "size", "sha256Checksum", "md5Checksum", "mimeType")
        )
        pending = self._downloads.get(file_id)
        if pending and (native or pending.identity != identity):
            self._forget_download(file_id)
            pending = None
        expected = 0 if native else int(item.get("size") or 0)
        strong_hash = bool(re.fullmatch(r"[0-9a-fA-F]{64}", item.get("sha256Checksum") or ""))
        headers = {}
        if pending:
            headers["Range"] = f"bytes={pending.offset}-"
            if pending.tag:
                headers["If-Range"] = pending.tag
        label = "Exporting" if native else "Downloading"
        self.progress(
            "Resuming download" if pending else label, pending.offset if pending else 0, expected
        )
        # O_EXCL also refuses symlinks. Never unlink a pre-existing or replaced file.
        path = Path(path)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
        original = os.fstat(fd)
        count, total, tag = 0, expected, None
        md5 = hashlib.md5(usedforsecurity=False)
        sha = hashlib.sha256()
        try:
            with os.fdopen(fd, "w+b") as out:
                if pending and not (strong_hash or pending.tag):
                    self._check_revision(file_id, item.get("version"))
                with self._request(
                    "GET", resource, ids=(file_id,), params=params, stream=True, headers=headers
                ) as response:
                    raw_tag = response.headers.get("ETag", "")
                    tag = raw_tag if _ETAG.fullmatch(raw_tag) else None
                    length = int(response.headers.get("Content-Length") or 0)
                    if response.status_code == 206:
                        match = re.fullmatch(
                            r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", "")
                        )
                        if not pending or not match:
                            raise Conflict("Drive returned an invalid partial download.")
                        start, end, total = map(int, match.groups())
                        if (
                            start != pending.offset
                            or end != total - 1
                            or start > end
                            or (expected and expected != total)
                            or (length and length != total - start)
                            or (pending.tag and tag != pending.tag and (tag or not strong_hash))
                        ):
                            raise Conflict(
                                "Drive returned a different version or range. Refresh and retry."
                            )
                        pending.data.seek(0)
                        while count < start:
                            self._check()
                            block = pending.data.read(min(1024 * 1024, start - count))
                            if not block:
                                raise Conflict("Incomplete local checkpoint. Restart this download.")
                            out.write(block)
                            sha.update(block)
                            md5.update(block)
                            count += len(block)
                        if sha.digest() != pending.digest:
                            raise Conflict("Local checkpoint changed. Restart this download.")
                    else:
                        # A server may ignore Range or return a new full representation.
                        # In either case the output is still empty.
                        total = length or expected
                    self._forget_download(file_id)
                    try:
                        try:
                            for block in network.iter_content(response, 256 * 1024, self.cancel):
                                self._check()
                                if not block:
                                    continue
                                out.write(block)
                                count += len(block)
                                if not native:
                                    md5.update(block)
                                    sha.update(block)
                                self.progress(label, count, total)
                        except requests.RequestException:
                            self._check()
                            raise _Transient(
                                "Download interrupted. Check the connection and retry."
                            ) from None
                        self._check()
                        if total and count != total:
                            raise _Transient("The download was incomplete. Try again.")
                    except (Cancelled, Stalled, _Transient):
                        if (
                            not native
                            and not self._closed
                            and count
                            and (not total or count < total)
                            and (strong_hash or tag or item.get("version"))
                        ):
                            out.flush()
                            st = os.fstat(fd)
                            if (
                                st.st_nlink == 1
                                and st.st_size == count
                                and os.path.lexists(path)
                                and os.path.samestat(st, path.lstat())
                            ):
                                # Retain no pathname. Limit the number of open, unlinked
                                # partials if many folder children fail in one operation.
                                path.unlink()
                                if len(self._downloads) >= 4:
                                    self._forget_download(next(iter(self._downloads)))
                                self._downloads[file_id] = _Download(
                                    identity, os.fdopen(os.dup(fd), "rb"), count, tag, sha.digest()
                                )
                        raise
                    if native and not count:
                        raise DriveError("Drive returned an empty document export.")
                    if not native:
                        if any(
                            (item.get(key) and item[key].lower() != digest.hexdigest())
                            for key, digest in (("md5Checksum", md5), ("sha256Checksum", sha))
                        ):
                            raise Conflict(
                                "The downloaded content differs from the selected Drive version."
                            )
                        if item.get("size") is not None and count != int(item["size"]):
                            raise Conflict("The file changed during download. Refresh it and try again.")
                        if pending and not strong_hash and not (tag and tag == pending.tag):
                            self._check_revision(file_id, item.get("version"))
                    out.flush()
                    os.fsync(fd)
        except BaseException as exc:
            if isinstance(exc, (Conflict, NotFound)):
                self._forget_download(file_id)
            try:
                if os.path.samestat(original, path.lstat()):
                    path.unlink()
            except FileNotFoundError:
                pass
            raise

    def _require_version(self, file_id, etag, approved=None):
        if not isinstance(etag, str) or not _ETAG.fullmatch(etag):
            raise Conflict("Drive did not provide a strong version tag. Upload a separate copy.")
        item = self.get(file_id)
        if item.get("etag") != etag or item.get("trashed"):
            raise Conflict("The online file changed. Your local copy was preserved.")
        if approved is not None and (item.get("name"), item.get("parents")) != approved:
            raise Conflict("The Drive file moved or was renamed. Review the destination.")
        if item.get("mimeType", "").startswith(GOOGLE):
            raise Conflict("Google documents and shortcuts cannot be replaced with local files.")
        if item.get("capabilities", {}).get("canModifyContent") is False:
            raise Conflict("This item is read-only. Upload your changes as a separate copy.")
        return item

    def _upload_status(self, state, conditional, size):
        self._check()
        self.progress("Checking upload position", state.accepted, size)
        return self._request(
            "PUT",
            state.location,
            headers={**conditional, "Content-Length": "0", "Content-Range": f"bytes */{size}"},
            data=b"",
            allow_308=True,
            retry=True,
        )

    def _send_upload(self, source, unchanged, state, size, file_id, resume):
        conditional = {"If-Match": state.etag} if file_id else {}
        stalls = 0
        while state.result is None:
            self._check()
            offset = state.accepted
            if resume:
                # A cancelled or lost PUT might already have committed. Always
                # consult the same session before resending even one byte.
                response = self._upload_status(state, conditional, size)
            else:
                source.seek(offset)
                chunk = source.read(min(_CHUNK, size - offset))
                end = offset + len(chunk)
                if not chunk and end != size:
                    raise Conflict("The local file changed during upload.")
                if file_id and end == size:
                    self._require_version(file_id, state.etag, state.approved)
                unchanged()
                headers = {
                    **conditional,
                    "Content-Length": str(len(chunk)),
                    "Content-Type": state.media_type,
                }
                # The official Python transport omits Content-Range for an empty file.
                if size:
                    headers["Content-Range"] = f"bytes {offset}-{end - 1}/{size}"
                state.sent = end
                try:
                    response = self._request(
                        "PUT", state.location, headers=headers, data=chunk, allow_308=True
                    )
                except (_Transient, Stalled):
                    response = self._upload_status(state, conditional, size)
            with response:
                if response.status_code != 308:
                    state.result = self._remember(_entity(response))
                    break
                raw = response.headers.get("Range", "")
                match = re.fullmatch(r"bytes=0-(\d+)", raw)
                if raw and not match:
                    raise DriveError("Invalid upload acknowledgement. Refresh Drive before retrying.")
                received = int(match[1]) + 1 if match else 0
                if received > state.sent or received < offset or (size and received >= size):
                    raise DriveError("Upload position is uncertain. Refresh Drive before trying again.")
            if resume:
                if file_id:
                    self._require_version(file_id, state.etag, state.approved)
                self.progress("Resuming upload", received, size)
                resume = False
            elif received == offset:
                if stalls >= 2:
                    raise DriveError("Upload stalled. Refresh Drive before trying again.")
                self._wait(stalls)
                stalls += 1
            else:
                stalls = 0
            state.accepted = received
            self.progress("Uploading", received, size)
        result = state.result
        if (file_id and result["id"] != file_id) or state.sent != size:
            raise Conflict("Drive returned an unexpected upload result. Check the remote copy.")
        if (
            not result.get("etag")
            or not result.get("version")
            or not (result.get("sha256Checksum") or result.get("md5Checksum"))
        ):
            # Keep the completed ID through a failed verification read, so retry
            # never duplicates an already committed create.
            result = self.get(result["id"])
            if result["id"] != state.result["id"]:
                raise Conflict("Drive returned a different item. Check the online copy.")
        return result

    def upload(self, path: Path, parent, *, name=None, file_id=None, etag=None, source_stamp=None):
        """Upload or resume a regular file, binding a session to its complete content.

        Recheck the original before committing. Drive v3 does not document an
        atomic compare-and-swap guarantee for resumable media uploads.
        """
        self._check()
        path = Path(path)
        creating = file_id is None
        if creating:
            metadata = {"name": _name(name if name is not None else path.name), "parents": [_id(parent)]}
        else:
            _id(file_id)
            metadata = {} if name is None else {"name": _name(name)}
        manual_replace = not creating and source_stamp is not None
        key = (file_id, parent, metadata.get("name"), manual_replace)
        state = self._uploads.get(key)
        if state and state.etag != etag:
            del self._uploads[key]
            raise Conflict("The Drive revision changed. Check the online copy before retrying.")
        before = {} if creating or state else self._require_version(file_id, etag)
        approved = None
        if manual_replace and not state:
            # Drive expands "root" to an opaque ID. Pin that resolved location
            # and the requested name through the last chunk, including retries.
            parents = before.get("parents")
            if (
                before.get("name") != path.name or not isinstance(parents, list)
                or len(parents) != 1 or (parent != "root" and parents != [parent])
            ):
                raise Conflict("The Drive file moved or was renamed. Review the destination.")
            approved = (path.name, parents)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            initial = os.fstat(fd)
            if not stat.S_ISREG(initial.st_mode):
                raise DriveError("Upload a regular file.")
            if source_stamp is not None and _source_stamp(initial) != source_stamp:
                raise Conflict("The selected file changed. Review it and start a new upload.")
            size = initial.st_size

            def unchanged():
                current = os.fstat(fd)
                if (
                    not os.path.samestat(initial, path.lstat())
                    or initial.st_size != current.st_size
                    or initial.st_mtime_ns != current.st_mtime_ns
                    or initial.st_ctime_ns != current.st_ctime_ns
                ):
                    raise Conflict(
                        "The local file changed during upload. Retry once editing has finished."
                    )

            # Store supplies a fresh immutable snapshot pathname on every retry.
            # Use complete content identity, never just a basename or timestamp.
            sha = hashlib.sha256()
            md5 = hashlib.md5(usedforsecurity=False)
            self.progress("Checking file for upload", 0, size)
            for block in iter(lambda: source.read(_CHUNK), b""):
                self._check()
                sha.update(block)
                md5.update(block)
                self.progress("Checking file for upload", source.tell(), size)
            self._check()
            unchanged()
            resume = state is not None
            if state and state.digest != sha.digest():
                del self._uploads[key]
                raise Conflict("The local file changed. Check Drive before starting a new upload.")
            if not state:
                media_type = (
                    before.get("mimeType")
                    or mimetypes.guess_type(metadata.get("name") or path.name)[0]
                    or _BLOB
                )
                if media_type.startswith(GOOGLE):
                    media_type = _BLOB
                conditional = {} if creating else {"If-Match": etag}
                self.progress("Uploading", 0, size)
                with self._request(
                    "POST" if creating else "PATCH",
                    UPLOAD if creating else UPLOAD + "/" + file_id,
                    params={"uploadType": "resumable", "supportsAllDrives": "true", "fields": _FIELDS},
                    ids=(file_id, parent),
                    json=metadata,
                    headers={
                        **conditional,
                        "X-Upload-Content-Type": media_type,
                        "X-Upload-Content-Length": str(size),
                    },
                ) as response:
                    location = _session_url(response.headers.get("Location", ""))
                state = _Upload(location, sha.digest(), etag, media_type, approved)
            self._uploads.pop(key, None)
            try:
                result = self._send_upload(source, unchanged, state, size, file_id, resume)
                if (result.get("size") is not None and int(result["size"]) != size) or any(
                    result.get(k) and result[k].lower() != digest.hexdigest()
                    for k, digest in (("sha256Checksum", sha), ("md5Checksum", md5))
                ):
                    raise Conflict(
                        "Upload verification failed. Check the online version before retrying."
                    )
            except (Cancelled, Stalled, _Transient, _Authorization):
                if not self._closed:
                    if len(self._uploads) >= 8 and key not in self._uploads:
                        self._uploads.pop(next(iter(self._uploads)))
                    self._uploads[key] = state
                raise
            except NotFound:
                raise DriveError("Upload session expired. Refresh Drive before trying again.") from None
            self.progress("Uploaded", size, size)
            return result
