# SPDX-License-Identifier: GPL-3.0-or-later
"""Selective local copies for Gclsync. No network activity until pin/sync/recover.

A folder is a positive opt-in for its descendants, except shortcuts that can
lead outside the selected tree. A local disappearance never deletes cloud data.
Identifiers and the last common version live outside the user-visible tree.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile
import unicodedata
import uuid

from . import diagnostics
from .drive import Cancelled, Conflict, DriveError, FOLDER, NotFound, SHORTCUT, export_name, is_native


def _name(value):
    # Keep the original Drive name in the index, even when a POSIX name differs.
    value = unicodedata.normalize("NFC", value)
    value = re.sub(r"[/\\\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", "_", value)
    value = value.strip().lstrip(".").strip() or "Untitled"
    if len(value.encode()) > 210:
        ext = Path(value).suffix
        ext = ext if len(ext.encode()) < 32 else ""
        value = value.encode()[: 210 - len(ext.encode())].decode(errors="ignore") + ext
    return value


def _version(item):
    for field in ("md5Checksum", "sha256Checksum", "version", "modifiedTime", "etag"):
        if item.get(field):
            return field + ":" + str(item[field])
    return ""


def _stamp(path):
    return _file_stamp(path.lstat())


def _file_stamp(st):
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise Conflict("Only regular files with no other links can be synced")
    return str((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns))


def _directory(path):
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise Conflict("A folder was replaced by a link or another file")
    return path


def _directory_stamp(path):
    try:
        st = path.lstat()
    except FileNotFoundError:
        raise Conflict("Missing local folder. Restore it or recover the containing pin") from None
    if not stat.S_ISDIR(st.st_mode):
        raise Conflict("A folder was replaced by a link or another file")
    return str((st.st_dev, st.st_ino, "directory"))


class Store:
    def __init__(self, root: Path, account_id: str, drive=None, progress=None, cancel=None):
        if not account_id:
            raise ValueError("Select a Google account first")
        self.drive = drive
        self.progress = progress
        self.cancel = cancel
        account = Path(root).expanduser().absolute() / hashlib.sha256(account_id.encode()).hexdigest()
        for part in reversed(account.parents):
            if part.is_symlink():
                raise Conflict("Use a local offline folder without symbolic links")
        self.folder = account / "Files"
        self.recovery = account / "Recovered"
        self._work = account / "Transfers"
        for p in (account, self.recovery, self._work):
            p.mkdir(mode=0o700, parents=True, exist_ok=True)
            _directory(p)
        if os.path.lexists(self.folder):
            _directory(self.folder)
        db = account / "index.sqlite3"
        if db.is_symlink():
            raise ValueError("Unsafe offline database path")
        self._db = sqlite3.connect(db, timeout=5, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute("""CREATE TABLE IF NOT EXISTS copies (
            id TEXT PRIMARY KEY, parent TEXT REFERENCES copies(id) ON DELETE CASCADE,
            name TEXT NOT NULL, mimeType TEXT NOT NULL, rel TEXT UNIQUE NOT NULL,
            version TEXT, digest TEXT, stamp TEXT, status TEXT NOT NULL)""")
        self._db.execute("CREATE INDEX IF NOT EXISTS parent_lookup ON copies(parent)")
        self._db.execute("CREATE INDEX IF NOT EXISTS stamp_lookup ON copies(stamp COLLATE NOCASE)")
        # Never adopt another Files tree just because it occupies the same path
        # after a restart. An empty account has no prior upload destinations.
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS anchor (id INTEGER PRIMARY KEY, stamp TEXT NOT NULL)"
        )
        anchor = self._db.execute("SELECT stamp FROM anchor WHERE id=1").fetchone()
        if anchor and self._db.execute("SELECT 1 FROM copies LIMIT 1").fetchone():
            self._root_stamp = anchor[0]
        else:
            self.folder.mkdir(mode=0o700, exist_ok=True)
            self._root_stamp = _directory_stamp(self.folder)
            if not anchor or anchor[0] != self._root_stamp:
                self._db.execute("INSERT OR REPLACE INTO anchor VALUES(1,?)", (self._root_stamp,))
        self._reset()

    def _reset(self):
        self._stats = dict(downloaded=0, uploaded=0, conflicts=0, errors=0, skipped=0, messages=[])

    def _notice(self, category, text, row=None):
        self._stats[category] += 1
        if len(self._stats["messages"]) < 100:
            self._stats["messages"].append(text)
        if row:
            self._db.execute("UPDATE copies SET status=? WHERE id=?", (text, row["id"]))

    def _check(self):
        if self.cancel is not None and self.cancel.is_set():
            raise Cancelled("Cancelled")

    def _tell(self, msg):
        self._check()
        if self.progress:
            self.progress(msg, 0, 0)

    def close(self):
        self._db.close()

    def _find(self, file_id):
        return self._db.execute("SELECT * FROM copies WHERE id=?", (file_id,)).fetchone()

    def _children(self, file_id):
        return self._db.execute(
            "SELECT * FROM copies WHERE parent IS ? ORDER BY rel", (file_id,)
        ).fetchall()

    def _checked_dir(self, path, row=None):
        if path == self.folder:
            expected = self._root_stamp
        else:
            row = row or self._by_path(path.relative_to(self.folder))
            if not row or row["mimeType"] != FOLDER:
                raise Conflict("The containing folder is no longer pinned")
            expected = row["stamp"]
        if _directory_stamp(path) != expected:
            raise Conflict(
                f"Folder {path.name} was replaced. Restore the original folder before syncing"
            )
        return path

    def _path(self, rel):
        p = Path(rel)
        if p.is_absolute() or not p.parts or ".." in p.parts:
            raise Conflict("Unsafe offline path")
        base = self._checked_dir(self.folder)
        for part in p.parts[:-1]:
            base = self._checked_dir(base / part)
        return base / p.name

    def entries(self):
        return [
            dict(
                id=row["id"],
                name=row["name"],
                path=str(self.folder / row["rel"]),
                status=row["status"],
                root=row["parent"] is None,
                mimeType=row["mimeType"],
            )
            for row in self._db.execute("SELECT * FROM copies ORDER BY rel")
        ]

    def watch_dirs(self):
        try:
            paths = [self._checked_dir(self.folder)]
        except (OSError, Conflict):
            return []
        for row in self._db.execute("SELECT * FROM copies WHERE mimeType=?", (FOLDER,)):
            try:
                paths.append(self._checked_dir(self._path(row["rel"]), row))
            except (OSError, Conflict):
                continue
        return paths

    def _target(self, item, parent):
        base = self._path(self._find(parent)["rel"]) if parent else self.folder
        self._checked_dir(base)
        raw = export_name(item) if is_native(item) else item["name"]
        name = _name(raw)
        candidate = base / name
        i = 1
        while (
            os.path.lexists(candidate)
            or self._db.execute(
                "SELECT 1 FROM copies WHERE rel=?", (str(candidate.relative_to(self.folder)),)
            ).fetchone()
        ):
            i += 1
            stem, ext = os.path.splitext(name)
            candidate = base / f"{stem} ({i}){ext}"
        return candidate

    def _save(self, item, path, parent, digest=None, stamp=None, status=None):
        if status is None:
            status = "Read-only export" if is_native(item) else "Available offline"
        if item["mimeType"] == FOLDER:
            stamp = _directory_stamp(path)
            prior = self._find(item["id"])
            if prior and prior["stamp"] != stamp:
                raise Conflict("Folder changed during sync. Restore the original folder")
        self._db.execute(
            """INSERT INTO copies VALUES (?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET name=excluded.name,mimeType=excluded.mimeType,
            version=excluded.version,digest=excluded.digest,stamp=excluded.stamp,
            status=excluded.status""",
            (
                item["id"],
                parent,
                item["name"],
                item["mimeType"],
                str(path.relative_to(self.folder)),
                _version(item),
                digest,
                stamp,
                status,
            ),
        )

    def _hash(self, path, snapshot=None):
        before = _stamp(path)
        sha, md5 = hashlib.sha256(), hashlib.md5(usedforsecurity=False)
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as inp:
            if _file_stamp(os.fstat(inp.fileno())) != before:
                raise Conflict("File changed before reading. Retry sync")
            for block in iter(lambda: inp.read(1024 * 1024), b""):
                self._check()
                sha.update(block)
                md5.update(block)
                if snapshot is not None:
                    snapshot.write(block)
        if before != _stamp(path):
            raise Conflict("File changed while being read. Retry sync")
        return sha.hexdigest(), md5.hexdigest(), before

    def _pull(self, item, path, parent, expected=None, preserve=False):
        self._tell("Downloading " + path.name)
        with tempfile.TemporaryDirectory(dir=_directory(self._work)) as tmp:
            temp = Path(tmp) / "content"
            self.drive.download(item, temp)
            sha, md5, _ = self._hash(temp)
            if not is_native(item):
                if (item.get("md5Checksum") and md5 != item["md5Checksum"]) or (
                    item.get("sha256Checksum") and sha != item["sha256Checksum"]
                ):
                    raise Conflict("Drive changed during download. Retry sync")
            if is_native(item) or not (item.get("md5Checksum") or item.get("sha256Checksum")):
                if _version(self.drive.get(item["id"])) != _version(item):
                    raise Conflict("Drive changed during download. Retry sync")
            temp.chmod(0o400 if is_native(item) else 0o600)
            self._check()
            self._path(path.relative_to(self.folder))
            if expected is not None:
                if _stamp(path) != expected:
                    raise Conflict("Local file changed during download")
                if preserve:
                    self._preserve(path)
                else:
                    os.replace(temp, path)
            if expected is None or preserve:
                # A simultaneous local create must never be overwritten.
                os.link(temp, path)
                temp.unlink()
            self._save(item, path, parent, sha, _stamp(path))
        self._stats["downloaded"] += 1

    def _push(self, path, parent, row=None, remote=None):
        self._tell("Uploading " + path.name)
        if row:
            remote = remote if remote and remote.get("etag") else self.drive.get(row["id"])
            etag = remote.get("etag")
            if remote.get("trashed") or not row["version"] or _version(remote) != row["version"]:
                raise Conflict("Drive also changed. Recover your local edits before continuing")
            if parent and "parents" in remote and parent not in remote["parents"]:
                raise Conflict("Moved on Drive. Local copy retained")
            if not etag or etag.startswith("W/"):
                raise Conflict("Drive supplied no safe update token. Recover your local edits")
            caps = remote.get("capabilities", {})
            if caps.get("canEdit") is False or caps.get("canModifyContent") is False:
                raise Conflict("This Drive file is read-only")
        with tempfile.TemporaryDirectory(dir=_directory(self._work)) as tmp:
            snap = Path(tmp) / path.name
            self._path(path.relative_to(self.folder))
            with snap.open("xb") as out:
                sha, md5, source_stamp = self._hash(path, out)
            self._path(path.relative_to(self.folder))
            self._check()
            if row:
                target = parent or next(iter(remote.get("parents", [])), "root")
                out_item = self.drive.upload(
                    snap, target, name=remote["name"], file_id=row["id"], etag=etag
                )
                if out_item["id"] != row["id"]:
                    raise Conflict("Drive returned a different file ID")
            else:
                out_item = self.drive.upload(snap, parent, name=path.name)
            if (out_item.get("md5Checksum") and md5 != out_item["md5Checksum"]) or (
                out_item.get("sha256Checksum") and sha != out_item["sha256Checksum"]
            ):
                raise Conflict("The uploaded version could not be verified")
            # The saved stamp belongs to the snapshot source. Concurrent edits
            # remain pending and will be picked up on the next change or sync.
            self._save(out_item, path, parent, sha, source_stamp)
            self._stats["uploaded"] += 1

    def _file(self, row, remote, inspected=None):
        path = self._path(row["rel"])
        if not os.path.lexists(path):
            raise Conflict("Missing locally. Recover to download again or unpin")
        stamp = _stamp(path)
        digest, md5 = row["digest"], None
        if stamp != row["stamp"]:
            digest, md5, stamp = inspected if inspected and inspected[2] == stamp else self._hash(path)
        local = digest != row["digest"]
        changed = _version(remote) != row["version"]
        identical = digest == remote.get("sha256Checksum") or (
            md5 is not None and md5 == remote.get("md5Checksum")
        )
        parent = row["parent"]
        if local and not identical:
            if is_native(remote):
                raise Conflict("Edited Google export. Recover to keep it as a separate file")
            if changed:
                raise Conflict("Both copies changed. Recover your local edits")
            self._push(path, parent, row, remote)
        elif changed and not identical:
            self._pull(remote, path, parent, expected=stamp)
        else:
            self._save(remote, path, parent, digest, stamp)

    def _visit(self, item, parent, row=None, inspected=None):
        self._check()
        if item.get("trashed"):
            raise Conflict("In Drive trash. Local copy retained")
        if parent and "parents" in item and parent not in item["parents"]:
            raise Conflict("Moved on Drive. Local copy retained")
        if item["mimeType"] == SHORTCUT:
            self._notice("skipped", "Shortcut skipped. Pin its target directly: " + item["name"])
            return None
        if row and item["mimeType"] != row["mimeType"]:
            raise Conflict("Drive file type changed. Local copy retained")
        path = self._path(row["rel"]) if row else self._target(item, parent)
        if item["mimeType"] == FOLDER:
            if row:
                if not os.path.lexists(path):
                    raise Conflict("Missing local folder. Recover to download again")
                self._checked_dir(path, row)
            else:
                path.mkdir(mode=0o700)
            if not row:
                self._save(item, path, parent, status="Sync pending")
            before = self._stats["errors"] + self._stats["conflicts"] + self._stats["skipped"]
            self._folder(item, path)
            after = self._stats["errors"] + self._stats["conflicts"] + self._stats["skipped"]
            self._save(
                item, path, parent, status="Some items need attention" if after > before else None
            )
        elif row:
            self._file(row, item, inspected)
        else:
            self._pull(item, path, parent)
        return path

    def _record_error(self, error, name, row=None):
        if isinstance(error, Cancelled):
            raise error
        conflict = isinstance(error, (Conflict, NotFound))
        if not conflict and not self._stats["errors"]:
            # Keep one useful traceback per batch, even for large folder failures.
            diagnostics.record("sync-file", error)
        detail = (
            "No longer accessible on Drive. Local copy retained"
            if isinstance(error, NotFound)
            else str(error)
        )
        label = "Conflict" if conflict else "Error"
        self._notice("conflicts" if conflict else "errors", f"{label}: {name} — {detail}", row)

    def _folder(self, item, path):
        folder_id = item["id"]
        self._tell("Checking " + path.name)
        listing = self.drive.list_files(folder_id, drive_id=item.get("driveId"))
        self._checked_dir(self._path(path.relative_to(self.folder)), self._find(folder_id))
        remote = {child["id"]: child for child in listing if not child.get("trashed")}
        indexed = {row["id"]: row for row in self._children(folder_id)}
        for key, row in indexed.items():
            if key not in remote:
                self._record_error(
                    Conflict("Removed or moved on Drive. Local copy retained"), row["name"], row
                )
        for key, child in remote.items():
            self._check()
            row = indexed.get(key)
            if not row and self._find(key):
                # Already pinned elsewhere. Do not duplicate that tree.
                continue
            try:
                self._visit(child, folder_id, row)
            except (DriveError, OSError) as exc:
                self._record_error(exc, child["name"], row)

        # Import new regular files only inside explicitly pinned folders.
        # Hidden, temporary and backup files are never implicit upload targets.
        known = {Path(r["rel"]).name for r in self._children(folder_id)}
        remote_names = {_name(r["name"]) for r in remote.values()}
        for sub in self._checked_dir(self._path(path.relative_to(self.folder))).iterdir():
            self._check()
            if sub.name in known or self._ignored(sub):
                continue
            try:
                self._import(sub, folder_id, remote_names)
            except (DriveError, OSError) as exc:
                self._record_error(exc, sub.name)

    @staticmethod
    def _ignored(path):
        return path.name.startswith((".", "~$")) or path.name.endswith(
            ("~", ".part", ".tmp", ".swp", ".crdownload")
        )

    def _import(self, path, parent, remote_names):
        self._path(path.relative_to(self.folder))
        if _name(path.name) in remote_names:
            raise Conflict("Untracked local name matches Drive. Rename before syncing")
        if path.is_symlink():
            raise Conflict("Links are not followed")
        # Inotify represents renames as separate old/new paths. Do not
        # interpret the new path as a request to duplicate the object in
        # another folder, which may have different sharing permissions.
        st = path.lstat()
        old = self._db.execute(
            "SELECT rel FROM copies WHERE stamp LIKE ? LIMIT 1", (f"({st.st_dev}, {st.st_ino}, %",)
        ).fetchone()
        if old:
            raise Conflict(
                "Local rename or move detected. Restore the original path or move the item in Drive"
            )
        if path.is_dir():
            self._tell("Creating " + path.name)
            new = self.drive.create_folder(path.name, parent)
            self._path(path.relative_to(self.folder))
            if _directory_stamp(path) != str((st.st_dev, st.st_ino, "directory")):
                raise Conflict("Local folder changed during creation. Check both copies")
            self._save(new, path, parent)
            self._stats["uploaded"] += 1
            self._folder(new, path)
        else:
            self._push(path, parent)
        remote_names.add(_name(path.name))

    def _by_path(self, rel):
        return self._db.execute("SELECT * FROM copies WHERE rel=?", (str(rel),)).fetchone()

    def sync_local(self, changed_paths):
        """Handle a batch of monitor events. Echoes of own writes are local no-ops.

        A new file requires one listing of its immediate parent to avoid
        duplicating an existing cloud name. Existing edits use only their ID.
        """
        self._reset()
        checked = {}
        for path in sorted({Path(p) for p in changed_paths}, key=lambda p: len(p.parts)):
            self._check()
            if path == self.folder or not path.is_relative_to(self.folder) or ".." in path.parts:
                continue
            rel = path.relative_to(self.folder)
            row = self._by_path(rel)
            try:
                if row:
                    path = self._path(rel)
                    if not os.path.lexists(path):
                        raise Conflict("Missing locally. Recover to download again or unpin")
                    if row["mimeType"] == FOLDER:
                        self._checked_dir(path, row)
                        continue
                    if _stamp(path) == row["stamp"]:
                        continue
                    inspected = self._hash(path)
                    if inspected[0] == row["digest"]:
                        self._db.execute(
                            "UPDATE copies SET stamp=? WHERE id=?", (inspected[2], row["id"])
                        )
                        continue
                    remote = self._selection(row["id"], row["mimeType"])
                    self._visit(remote, row["parent"], row, inspected)
                    continue
                if self._ignored(path) or rel.parent == Path("."):
                    continue
                parent = self._by_path(rel.parent)
                if not parent or parent["mimeType"] != FOLDER:
                    continue
                path = self._path(rel)
                if not os.path.lexists(path):
                    continue
                if path.is_symlink():
                    raise Conflict("Links are not followed")
                key = parent["id"]
                if key not in checked:
                    folder = self.drive.get(key)
                    if folder.get("trashed"):
                        raise Conflict("Parent is in Drive trash")
                    if (
                        parent["parent"]
                        and "parents" in folder
                        and parent["parent"] not in folder["parents"]
                    ):
                        raise Conflict("Parent moved on Drive. New file kept locally")
                    checked[key] = {
                        _name(child["name"])
                        for child in self.drive.list_files(key, drive_id=folder.get("driveId"))
                    }
                self._import(path, key, checked[key])
            except (DriveError, OSError) as exc:
                self._record_error(exc, path.name, row)
        return self._stats

    def _selection(self, file_id, mime_type):
        """Only an explicit folder selection authorizes recursive downloads."""
        item = self.drive.get(file_id)
        if item.get("id") != file_id or (item.get("mimeType") == FOLDER) != (mime_type == FOLDER):
            raise Conflict("The selected item changed. Refresh and check your selection.")
        return item

    def pin(self, item):
        self._reset()
        self._check()
        if item.get("mimeType") == SHORTCUT:
            item = self.drive.resolve(item)
        item = self._selection(item["id"], item.get("mimeType"))
        if item["mimeType"] == SHORTCUT:
            raise Conflict("Pin the shortcut target instead")
        row = self._find(item["id"])
        path = self._visit(item, row["parent"] if row else None, row)
        if self._stats["errors"] or self._stats["conflicts"]:
            raise Conflict("Some files need attention. " + self._stats["messages"][0])
        return path

    def sync(self):
        self._reset()
        for row in self._children(None):
            self._check()
            try:
                self._visit(self._selection(row["id"], row["mimeType"]), None, row)
            except (DriveError, OSError) as exc:
                self._record_error(exc, row["name"], row)
        return self._stats

    def _preserve(self, path):
        target = _directory(self.recovery) / (uuid.uuid4().hex[:12] + " " + _name(path.name))
        path.rename(target)
        return target

    def recover(self, file_id):
        """Keep local edits out of sync, and refresh from Drive if still available."""
        row = self._find(file_id)
        if not row:
            raise ValueError("Unknown offline file")
        self._check()
        if row["parent"] is None and not os.path.lexists(self.folder):
            # Recovering a top-level pin may recreate a missing root. Never
            # adopt a replacement directory with unknown contents.
            self.folder.mkdir(mode=0o700)
            self._root_stamp = _directory_stamp(self.folder)
            self._db.execute("UPDATE anchor SET stamp=? WHERE id=1", (self._root_stamp,))
        path = self._path(row["rel"])
        try:
            item = self._selection(file_id, row["mimeType"])
        except NotFound:
            item = None
        self._check()
        self._path(row["rel"])
        gone = (
            not item
            or item.get("trashed")
            or (row["parent"] and "parents" in item and row["parent"] not in item["parents"])
        )
        exists = os.path.lexists(path)
        if exists and path.is_symlink():
            raise Conflict("Remove the local link before recovery")
        if exists and row["mimeType"] == FOLDER:
            self._checked_dir(path, row)
        if gone or row["mimeType"] == FOLDER or item["mimeType"] != row["mimeType"]:
            # Preserve the complete subtree, including any untracked local files.
            if exists:
                self._preserve(path)
            self._db.execute("DELETE FROM copies WHERE id=?", (file_id,))
            if gone:
                return None
            return self._visit(item, row["parent"])
        self._pull(item, path, row["parent"], expected=_stamp(path) if exists else None, preserve=exists)
        return path

    def unpin(self, file_id):
        """Only remove verified duplicates. A local file can be the last copy."""
        row = self._find(file_id)
        if not row:
            return
        if row["parent"] is not None:
            raise Conflict("Unpin the containing folder")
        path = self._path(row["rel"])
        clean = []

        def refuse(r, reason):
            message = f"Conflict: {r['name']} — {reason}. Local copies retained"
            self._db.execute("UPDATE copies SET status=? WHERE id=?", (message, r["id"]))
            raise Conflict(message)

        def preflight(r, p, children_on_drive=None):
            self._check()
            if not os.path.lexists(p):
                return
            self._tell("Checking the Drive copy of " + p.name)
            try:
                remote = (
                    self.drive.get(r["id"])
                    if children_on_drive is None
                    else children_on_drive.get(r["id"])
                )
            except Cancelled:
                raise
            except (DriveError, OSError):
                refuse(r, "Could not verify the original in Drive")
            self._path(r["rel"])
            if (
                not remote
                or remote.get("id") != r["id"]
                or remote.get("trashed")
                or remote.get("mimeType") != r["mimeType"]
                or (r["parent"] and "parents" in remote and r["parent"] not in remote["parents"])
            ):
                refuse(r, "The original is missing, moved or in Trash")
            if r["mimeType"] == FOLDER:
                self._checked_dir(p, r)
                children = {Path(x["rel"]).name: x for x in self._children(r["id"])}
                try:
                    listing = self.drive.list_files(r["id"], drive_id=remote.get("driveId"))
                except Cancelled:
                    raise
                except (DriveError, OSError):
                    refuse(r, "Could not verify this folder in Drive")
                originals = {x["id"]: x for x in listing}
                self._checked_dir(self._path(r["rel"]), r)
                for child in p.iterdir():
                    if child.name not in children:
                        raise Conflict(f"Untracked file {child.name}. Move or sync it before unpinning")
                    preflight(children[child.name], child, originals)
                clean.append((p, r, None))
            else:
                sha, md5, stamp = self._hash(p)
                if sha != r["digest"]:
                    refuse(r, "Unsynced local edits. Sync or recover them before unpinning")
                if (
                    remote.get("capabilities", {}).get("canDownload") is False
                    or not r["version"]
                    or _version(remote) != r["version"]
                    or (remote.get("sha256Checksum") and remote["sha256Checksum"] != sha)
                    or (remote.get("md5Checksum") and remote["md5Checksum"] != md5)
                ):
                    refuse(r, "Drive changed or cannot be downloaded. Sync or recover first")
                clean.append((p, r, stamp))

        def recheck(p, r, stamp):
            self._path(r["rel"])
            if stamp is None:
                self._checked_dir(p, r)
            elif _stamp(p) != stamp:
                raise Conflict("File changed during unpin. Local edits retained")

        preflight(row, path)
        # Network checks may take time. Check the complete tree again before
        # deleting the first file, and recheck each path immediately before use.
        for entry in clean:
            self._check()
            recheck(*entry)
        self._check()
        for p, r, stamp in clean:
            recheck(p, r, stamp)
            if stamp is None:
                p.rmdir()
            else:
                p.unlink()
        self._db.execute("DELETE FROM copies WHERE id=?", (file_id,))
