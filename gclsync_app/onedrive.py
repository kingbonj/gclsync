# SPDX-License-Identifier: GPL-3.0-or-later
"""OneDrive via delegated Microsoft Graph. Only explicit transfers fetch content."""

import base64
import hashlib
import os
from pathlib import Path
import re
from urllib.parse import parse_qsl, quote, unquote, urlsplit

import requests

from . import network
from .drive import Conflict, DriveError, FOLDER, NotFound, Stalled
from .providers import (
    _BINARY, _COMMON, _Interrupted, _Provider, _json, _mime, _name, _source, _source_stamp,
)

_DRIVE = "https://graph.microsoft.com/v1.0/me/drive"
_FIELDS = "id,name,eTag,size,file,folder,parentReference,lastModifiedDateTime,webUrl,remoteItem,deleted"
_BEHAVIOR = "@microsoft.graph.conflictBehavior"
_BLOCK = 16 * 320 * 1024  # Non-final Graph fragments must be multiples of 320 KiB.


class _ExpiredTransfer(DriveError):
    """An expired capability says nothing about the underlying driveItem."""


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_!-]{1,512}", value):
        raise DriveError("Invalid OneDrive identifier.")
    return value


def _endpoint(key):
    return _DRIVE + ("/root" if key == "root" else "/items/" + _id(key))


def _tag(value):
    if not isinstance(value, str) or not re.fullmatch(r'"[!#-~]{1,512}"|[a-zA-Z0-9!_.{}-]+', value):
        raise Conflict("OneDrive supplied no safe version for this item. Refresh and try again.")
    return value


def _host(url):
    if not isinstance(url, str) or re.search(r"[\s\\\x00-\x1f\x7f]", url):
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme == "https" and re.fullmatch(r"[a-zA-Z0-9.-]+", parts.netloc):
        return parts.netloc.lower()
    return ""


def web_link(item):
    """Only item web pages may enter the browser or clipboard."""
    url = item.get("webViewLink")
    host = _host(url)
    if host != "onedrive.live.com" and not host.endswith(".sharepoint.com"):
        return None
    parts = urlsplit(url)
    sensitive = {"tempauth", "access_token", "authkey", "token", "sig", "auth"}
    if any(key.casefold() in sensitive for key, _ in parse_qsl(parts.query, keep_blank_values=True)):
        return None
    if "/_api/" in parts.path.lower() or parts.path.lower().endswith("/download.aspx"):
        return None
    return url


def _transfer_url(url):
    host = _host(url)
    if host not in ("my.microsoftpersonalcontent.com", "storage.live.com") and not host.endswith(
        (".1drv.com", ".sharepoint.com", ".storage.live.com", ".onedrive.com")
    ):
        raise DriveError("OneDrive returned an unexpected transfer location.")
    return url


class _Digest:
    """Graph's QuickXorHash, plus SHA-1 where OneDrive provides it."""

    def __init__(self):
        self.sha = hashlib.sha1(usedforsecurity=False)
        self.length = self.folded = 0
        self.tail = b""

    def update(self, block):
        self.sha.update(block)
        self.length += len(block)
        # The 11-bit rotation repeats every 160 bytes. Fold complete periods
        # together before rotating to avoid per-byte Python work on large files.
        data = self.tail + block
        end = len(data) // 160 * 160
        for offset in range(0, end, 160):
            self.folded ^= int.from_bytes(data[offset : offset + 160], "little")
        self.tail = data[end:]

    def hexdigest(self):
        return self.sha.hexdigest()

    def quick_xor(self):
        folded = self.folded ^ int.from_bytes(self.tail, "little")
        value = self.length << 96
        for index, byte in enumerate(folded.to_bytes(160, "little")):
            value ^= byte << ((index * 11) % 160)
        value = (value & ((1 << 160) - 1)) ^ (value >> 160)
        return base64.b64encode(value.to_bytes(20, "little")).decode("ascii")


class OneDrive(_Provider):
    case_insensitive_names = True
    features = (_COMMON - {"copy"}) | {"web", "trash_item"}

    def __init__(self, token, progress=None, cancel=None):
        super().__init__(token, progress, cancel)
        self._drive_id = self._root_id = self._transfer_session = None
        self._uploads = {}

    def release_connections(self):
        if self._transfer_session is not None:
            self._transfer_session.close()
            self._transfer_session = None
        super().release_connections()

    def close(self):
        self._uploads.clear()
        super().close()

    def _authorization(self, token):
        if not token.isascii() or any(c.isspace() for c in token):
            raise DriveError("Invalid OneDrive sign-in.")
        return "Bearer " + token

    def _graph(self, method, url, **kwargs):
        with self._request(method, url, **kwargs) as response:
            return _json(response)

    def about(self):
        drive = self._graph("GET", _DRIVE, params={"$select": "id,name,owner,quota"})
        key = _id(drive.get("id"))
        if self._drive_id and key != self._drive_id:
            raise Conflict("OneDrive changed accounts. Reconnect before continuing.")
        self._drive_id = key
        owner = (drive.get("owner") or {}).get("user") or {}
        space = drive.get("quota") or {}
        quota = {"usage": str(space.get("used", 0))}
        if space.get("total"):
            quota["limit"] = str(space["total"])
        return {
            "user": {
                "permissionId": key,
                "emailAddress": owner.get("email") or "",
                "displayName": owner.get("displayName") or drive.get("name") or "OneDrive",
            },
            "storageQuota": quota,
        }

    def _item(self, raw, parent=None):
        if not isinstance(raw, dict):
            raise DriveError("OneDrive returned incomplete item metadata.")
        ref = raw.get("parentReference") or {}
        if raw.get("deleted") is not None or raw.get("remoteItem") is not None or (
            self._drive_id and ref.get("driveId") and ref["driveId"] != self._drive_id
        ):
            raise NotFound("This item is outside the connected OneDrive.")
        key, name = _id(raw.get("id")), _name(raw.get("name"))
        folder = isinstance(raw.get("folder"), dict)
        file = raw.get("file")
        ordinary = isinstance(file, dict) and not folder
        item = {
            "id": key,
            "name": name,
            "mimeType": FOLDER if folder else _mime(name, file.get("mimeType") if ordinary else None),
            "modifiedTime": raw.get("lastModifiedDateTime", ""),
            "capabilities": {
                "canDownload": ordinary,
                "canCopy": False,
                "canModifyContent": ordinary,
                "canEdit": ordinary,
                "canMoveItemWithinDrive": ordinary or folder,
                "canRename": ordinary or folder,
                "canTrash": ordinary or folder,
            },
        }
        if ref.get("id"):
            actual = _id(ref["id"])
            if parent == "root" and not self._root_id:
                self._root_id = actual
            elif parent and actual != self._real_parent(parent):
                raise Conflict("OneDrive returned an item from a different folder.")
            parent = "root" if actual == self._root_id else actual
        if parent:
            item["parents"] = [parent]
        if raw.get("eTag"):
            item["version"] = item["etag"] = _tag(raw["eTag"])
        if ordinary:
            if type(raw.get("size")) is not int or raw["size"] < 0:
                raise DriveError("OneDrive omitted the file size. Refresh and try again.")
            item["size"] = str(raw["size"])
            hashes = file.get("hashes") or {}
            item["_quick_xor"] = hashes.get("quickXorHash")
            item["_sha1"] = hashes.get("sha1Hash")
        link = web_link({"webViewLink": raw.get("webUrl")})
        if link:
            item["webViewLink"] = link
        return item

    def get(self, file_id):
        if file_id == "root":
            return {"id": "root", "name": "OneDrive", "mimeType": FOLDER}
        item = self._item(self._graph("GET", _endpoint(file_id), params={"$select": _FIELDS}))
        if item["id"] != file_id:
            raise Conflict("OneDrive returned another item. Refresh before continuing.")
        return item

    def _valid_page(self, url, view):
        if _host(url) != "graph.microsoft.com":
            return False
        path = unquote(urlsplit(url).path)
        if any(part in (".", "..") for part in path.split("/")):
            return False
        if not (path.startswith("/v1.0/me/drive/") or (
            self._drive_id and path.startswith(f"/v1.0/drives/{self._drive_id}/")
        )):
            return False
        return path.endswith("/children") if view == "folder" else "/search(" in path

    def list_files(self, parent="root", *, view="folder", query="", drive_id=None):
        if view == "folder":
            url = _endpoint(parent) + "/children"
        elif view == "search":
            if not query.strip():
                return []
            term = quote(query.strip().replace("'", "''"), safe="")
            url = _endpoint("root") + "/search(q='" + term + "')"
            parent = None
        else:
            raise DriveError("OneDrive does not support this view.")
        result, seen = {}, set()
        params = {"$select": _FIELDS}
        while True:
            page = self._graph("GET", url, params=params)
            if not isinstance(page.get("value"), list):
                raise DriveError("OneDrive returned an incomplete folder listing.")
            for raw in page["value"]:
                try:
                    item = self._item(raw, parent)
                except NotFound:  # Never traverse shortcuts into another drive.
                    continue
                result[item["id"]] = item
            url = page.get("@odata.nextLink")
            if not url:
                return list(result.values())
            if not self._valid_page(url, view) or url in seen:
                raise DriveError("OneDrive returned an invalid page. Refresh the folder.")
            seen.add(url)
            params = None  # The continuation already contains Graph's query options.
            self.progress(f"Loading OneDrive ({len(result)} items)", 0, 0)

    def create_folder(self, name, parent="root"):
        data = {"name": _name(name), "folder": {}, _BEHAVIOR: "fail"}
        raw = self._graph("POST", _endpoint(parent) + "/children", json=data)
        result = self._item(raw, parent)
        if result["mimeType"] != FOLDER:
            raise Conflict("OneDrive did not confirm folder creation.")
        return result

    def _real_parent(self, key):
        if key != "root":
            return _id(key)
        if not self._root_id:
            root = self._graph("GET", _endpoint("root"), params={"$select": "id"})
            self._root_id = _id(root.get("id"))
        return self._root_id

    def _change(self, old, data):
        headers = {"If-Match": _tag(old.get("etag"))}
        url = _endpoint(old["id"])
        if data is None:
            with self._request("DELETE", url, headers=headers):
                return dict(old, trashed=True)
        result = self._item(self._graph("PATCH", url, headers=headers, json=data))
        if result["id"] != old["id"]:
            raise Conflict("OneDrive changed a different item. Refresh to check both copies.")
        return result

    def update(self, file_id, **fields):
        if set(fields) == {"name"}:
            return self._change(self.get(file_id), {"name": _name(fields["name"])})
        if fields == {"trashed": True}:
            return self._change(self.get(file_id), None)
        raise DriveError("OneDrive does not support this change.")

    def move(self, file_id, old_parent, new_parent):
        old = self.get(file_id)
        if not old.get("parents") or (
            self._real_parent(old["parents"][0]) != self._real_parent(old_parent)
        ):
            raise Conflict("This item moved. Refresh before moving it again.")
        return self._change(old, {"parentReference": {"id": self._real_parent(new_parent)}})

    def _transfer(self, method, url, **kwargs):
        """Graph returns short-lived capability URLs. Never send OAuth or follow redirects here."""
        self._check()
        _transfer_url(url)
        if self._transfer_session is None:
            self._transfer_session = requests.Session()
            self._transfer_session.trust_env = False
            self._transfer_session.headers["Accept-Encoding"] = "identity"
        self._transfer_session.cookies.clear()
        try:
            result = network.request(
                self._transfer_session, method, url, self.cancel, allow_redirects=False, **kwargs
            )
        except requests.RequestException:
            raise _Interrupted("OneDrive transfer interrupted. Refresh before retrying.") from None
        code = result.status_code
        if code in (200, 201, 202, 206):
            return result
        result.close()
        if code in (409, 412, 416, 423):
            raise Conflict("OneDrive found a conflict. Refresh before retrying.")
        if code in (401, 403, 404, 410):
            raise _ExpiredTransfer("The OneDrive transfer link expired. Retry to request a new one.")
        if code >= 500:
            raise _Interrupted("OneDrive did not confirm the transfer. Refresh before retrying.")
        raise DriveError(f"OneDrive declined the transfer (HTTP {code}).")

    def _read(self, item, offset):
        # Graph redirects /content to a preauthenticated download URL. Range
        # belongs on the actual stream request, not on the Graph request.
        with self._request(
            "GET", _endpoint(item["id"]) + "/content", accept=(302,), stream=True
        ) as response:
            if response.status_code != 302:
                raise DriveError("OneDrive did not provide a download location.")
            url = response.headers.get("Location")
        headers = {"Range": f"bytes={offset}-"} if offset else {}
        return self._transfer("GET", url, headers=headers, stream=True)

    def _verify_read(self, item, response):
        # The content host's ETag need not be the Graph driveItem's eTag.
        if response.headers.get("Content-Encoding", "identity") != "identity":
            raise DriveError("Unexpected OneDrive download encoding.")

    def _digest(self, item):
        return _Digest()

    def _verify_hash(self, item, checksum):
        if (item.get("_quick_xor") and item["_quick_xor"] != checksum.quick_xor()) or (
            item.get("_sha1") and item["_sha1"].lower() != checksum.hexdigest()
        ):
            raise Conflict("The OneDrive content checksum did not match. Check both copies.")
        if not (item.get("_quick_xor") or item.get("_sha1")):
            if self.get(item["id"]).get("etag") != _tag(item.get("etag")):
                raise Conflict("OneDrive changed during this transfer. Refresh and try again.")

    @staticmethod
    def _position(raw, low, high, size):
        ranges = raw.get("nextExpectedRanges")
        if isinstance(ranges, list) and len(ranges) == 1:
            for start in (low, high):
                if start < size and ranges[0] in (f"{start}-", f"{start}-{size - 1}"):
                    return start
        raise Conflict("OneDrive could not confirm the uploaded position. Restart the upload.")

    def _check_replace(self, file_id, headers, parent):
        if file_id is None:
            return
        current = self.get(file_id)
        if (
            current.get("etag") != headers["If-Match"]
            or not current["capabilities"]["canModifyContent"]
            or (parent is not None and current.get("parents") != [parent])
        ):
            raise Conflict("OneDrive changed during upload. Check both copies.")

    def _upload_session(self, dest, headers, behavior, src, size, unchanged, digest, file_id, parent):
        stamp = _source_stamp(os.fstat(src.fileno()))
        prior = self._uploads.pop(dest, None)
        position, url = 0, None
        if prior and prior[:2] == (stamp, headers):
            _, _, url, low, high = prior
            try:
                with self._transfer("GET", url) as status:
                    position = self._position(_json(status), low, high, size)
            except _ExpiredTransfer:
                url = None  # Expired, uncommitted session. Start again safely.
        if url is None:
            raw = self._graph(
                "POST", dest + "/createUploadSession", headers=headers,
                json={"item": {_BEHAVIOR: behavior}},
            )
            url = _transfer_url(raw.get("uploadUrl"))
        while src.tell() < position:
            self._check()
            part = src.read(min(_BLOCK, position - src.tell()))
            unchanged()
            if not part:
                raise Conflict("The file changed before upload could resume.")
            digest.update(part)
            self.progress("Checking uploaded prefix", src.tell(), size)
        self.progress("Resuming upload" if position else "Uploading", position, size)
        while position < size:
            self._check()
            data = src.read(min(_BLOCK, size - position))
            unchanged()
            end = position + len(data)
            if not data:
                raise Conflict("The local file changed during upload.")
            digest.update(data)
            last = end == size
            if last:
                # Graph checks If-Match at session creation. Check again at
                # commit time, even when the file fits in one fragment.
                self._uploads.pop(dest, None)  # Never replay an uncertain commit.
                self._check_replace(file_id, headers, parent)
                unchanged()
            else:
                if len(self._uploads) >= 8 and dest not in self._uploads:
                    self._uploads.pop(next(iter(self._uploads)))
                self._uploads[dest] = (stamp, headers, url, position, end)
            fragment = {"Content-Range": f"bytes {position}-{end - 1}/{size}", "Content-Type": _BINARY}
            try:
                with self._transfer("PUT", url, headers=fragment, data=data) as response:
                    raw = _json(response)
                    if last and response.status_code in (200, 201):
                        return raw
                    if last or response.status_code != 202:
                        raise Conflict("Unexpected OneDrive upload reply. Refresh before retrying.")
                    position = self._position(raw, end, end, size)
            except (Conflict, _ExpiredTransfer):
                self._uploads.pop(dest, None)
                raise
            except (_Interrupted, Stalled):
                if last:
                    raise Conflict(
                        "OneDrive may have saved this file. Refresh before retrying."
                    ) from None
                raise
            self.progress("Uploading", position, size)

    def upload(self, path, parent, *, name=None, file_id=None, etag=None, source_stamp=None):
        self._check()
        if file_id is not None:
            dest, headers, behavior = _endpoint(file_id), {"If-Match": _tag(etag)}, "replace"
        else:
            name = _name(Path(path).name if name is None else name)
            dest = _endpoint(parent) + ":/" + quote(name, safe="") + ":"
            headers, behavior = {}, "fail"
        digest = _Digest()
        approved_parent = parent if source_stamp is not None else None
        with _source(path, source_stamp) as (src, size, unchanged):
            if size:
                raw = self._upload_session(
                    dest, headers, behavior, src, size, unchanged, digest, file_id, approved_parent
                )
            else:
                # Empty files have no valid byte range for a session PUT.
                self._check_replace(file_id, headers, approved_parent)
                unchanged()
                raw = self._graph(
                    "PUT", dest + "/content", params={_BEHAVIOR: behavior},
                    headers={"Content-Type": _BINARY, **(headers or {"If-None-Match": "*"})}, data=b"",
                )
        result = self._item(raw, None if file_id else parent)
        if (
            (file_id and result["id"] != file_id)
            or result.get("size") != str(size)
            or not result.get("etag")
        ):
            raise Conflict("OneDrive could not confirm this file. Refresh before retrying.")
        self._verify_hash(result, digest)
        self.progress("Uploading", size, size)
        return result
