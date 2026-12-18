# SPDX-License-Identifier: GPL-3.0-or-later
"""An explicit, local file manager view. No mounts, polling or directory-open hooks.

The file manager sees only ordinary directories and inert references. A reference cannot
express an action, URL or Drive ID. Only this Explorer can redeem one, at its
original path, before disconnect. Nothing here opens a file manager or network.
"""

from copy import deepcopy
from dataclasses import dataclass, field
import errno
import os
from pathlib import Path
import secrets
import shutil
import stat
import tempfile
import unicodedata

_FOLDER = "application/vnd.google-apps.folder"
_SHORTCUT = "application/vnd.google-apps.shortcut"
_DIRECTORY = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY


def _clean(text):
    # Avoid invisible extensions, dotfiles and names that escape a directory.
    label = "".join("_" if c in "/\\" or unicodedata.category(c).startswith("C") else c for c in text)
    return label.strip(" .").encode("utf-8")[:200].decode("utf-8", "ignore") or "Untitled"


def _folder_id(item):
    if item.get("mimeType") == _FOLDER:
        return item["id"]
    details = item.get("shortcutDetails", {})
    if item.get("mimeType") == _SHORTCUT and details.get("targetMimeType") == _FOLDER:
        return details.get("targetId")
    return None


def _identity(st):
    return st.st_dev, st.st_ino


def _signature(st):
    # A user who edited even a reference file is entitled to keep the result.
    return (_identity(st), st.st_mtime_ns, st.st_ctime_ns, st.st_mode, st.st_nlink, st.st_size)


@dataclass
class _Link:
    nonce: bytes
    signature: tuple
    item: dict
    back: bool


@dataclass
class _Page:
    path: Path
    identity: tuple
    links: dict[str, _Link] = field(default_factory=dict)

    def open(self):
        fd = os.open(self.path, _DIRECTORY)
        if _identity(os.fstat(fd)) != self.identity:
            os.close(fd)
            raise OSError("The local browsing folder was replaced. Reconnect Gclsync.")
        return fd

    @staticmethod
    def matches(fd, name, ref):
        try:
            if _signature(os.stat(name, dir_fd=fd, follow_symlinks=False)) != ref.signature:
                return False
            src = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            try:
                return _signature(os.fstat(src)) == ref.signature and secrets.compare_digest(
                    os.read(src, 65), ref.nonce
                )
            finally:
                os.close(src)
        except OSError:
            return False

    def refresh(self, entries, checkpoint=None):
        total = len(entries)
        if checkpoint:
            checkpoint(0, total)
        fd = self.open()
        try:
            os.fchmod(fd, 0o700)
            for name, ref in list(self.links.items()):
                if checkpoint:
                    checkpoint()
                key = (ref.back, ref.item["id"])
                fresh = entries.get(key)
                if self.matches(fd, name, ref):
                    if (
                        fresh
                        and fresh["name"] == ref.item["name"]
                        and bool(_folder_id(fresh)) == bool(_folder_id(ref.item))
                    ):
                        ref.item = deepcopy(entries.pop(key))
                        continue
                    os.unlink(name, dir_fd=fd)
                # A changed or replaced reference becomes an unrelated local file.
                del self.links[name]

            next_number = {}
            prepared = total - len(entries)
            for (back, _), item in entries.items():
                if checkpoint:
                    checkpoint()
                prefix = "\u2191 Back to " if back else ("\u25b8 " if _folder_id(item) else "")
                label = prefix + _clean(item["name"])
                nonce = secrets.token_hex(32).encode("ascii")
                while True:
                    number = next_number.get(label, 1)
                    next_number[label] = number + 1
                    suffix = "" if number == 1 else f" ({number})"
                    name = label + suffix + (".gclsync-folder" if _folder_id(item) else ".gclsync")
                    try:
                        out = os.open(
                            name, os.O_WRONLY | os.O_EXCL | os.O_CREAT | os.O_NOFOLLOW, 0o400, dir_fd=fd
                        )
                        break
                    except FileExistsError:
                        continue
                with os.fdopen(out, "wb") as dst:
                    dst.write(nonce)
                    dst.flush()
                    signature = _signature(os.fstat(dst.fileno()))
                self.links[name] = _Link(nonce, signature, deepcopy(item), back)
                prepared += 1
                if checkpoint and prepared % 200 == 0 and prepared < total:
                    checkpoint(prepared, total)
            if checkpoint:
                checkpoint(total, total)
        finally:
            try:
                os.fchmod(fd, 0o500)
            finally:
                os.close(fd)


class Explorer:
    def __init__(self, progress=None, cancel=None, root_title="My Drive"):
        self._root_title = root_title
        self._progress = progress
        self._cancel = cancel
        base = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
        info = base.lstat()
        if (
            not base.is_absolute()
            or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise OSError("Gclsync needs a private login runtime directory for browsing.")
        self.root = Path(tempfile.mkdtemp(prefix="gclsync-", dir=base))
        self._identity = _identity(self.root.lstat())
        self._pages = {}
        self._paths = {}
        self._parents = {}
        self._closed = False
        self._leftovers = None

    def _checkpoint(self, done=None, total=None):
        if self._cancel is not None and self._cancel.is_set():
            from .drive import Cancelled

            raise Cancelled("Preparing the local folder was cancelled.")
        if done is not None and self._progress:
            self._progress(f"Preparing local links ({done:,} of {total:,})", 0, 0)

    def _intact(self):
        try:
            return _identity(self.root.lstat()) == self._identity
        except OSError:
            return False

    def show(self, parent_id: str, items: list[dict], title: str = "My Drive") -> Path:
        if self._closed or not self._intact():
            raise OSError("Reconnect Gclsync to open this folder.")
        self._checkpoint()
        if parent_id not in self._pages:
            label = _clean(title)
            number = 1
            while True:
                path = self.root / (label if number == 1 else f"{label} ({number})")
                try:
                    path.mkdir(mode=0o700)
                    break
                except FileExistsError:
                    number += 1
            page = _Page(path, _identity(path.lstat()))
            self._pages[parent_id] = self._paths[path] = page
        page = self._pages[parent_id]
        entries = {}
        if parent_id != "root":
            back = self._parents.get(
                parent_id, {"id": "root", "name": self._root_title, "mimeType": _FOLDER}
            )
            entries[True, back["id"]] = back
        for item in items:
            self._checkpoint()
            entries[False, item["id"]] = item
            child = _folder_id(item)
            if (
                child
                and child not in (parent_id, "root")
                and (item.get("mimeType") == _FOLDER or child not in self._parents)
            ):
                self._parents[child] = {"id": parent_id, "name": title, "mimeType": _FOLDER}
        page.refresh(entries, self._checkpoint)
        return page.path

    def resolve(self, path: Path) -> dict | None:
        if self._closed or not self._intact():
            return None
        path = Path(path)
        page = self._paths.get(path.parent)
        if page is None or path.name not in page.links:
            return None
        ref = page.links[path.name]
        try:
            fd = page.open()
        except OSError:
            return None
        try:
            return deepcopy(ref.item) if page.matches(fd, path.name, ref) else None
        finally:
            os.close(fd)

    def _recover(self):
        base = Path(os.environ.get("XDG_DATA_HOME") or "")
        if not base.is_absolute():
            base = Path.home() / ".local/share"
        recovered = base / "gclsync/Recovered"
        recovered.mkdir(mode=0o700, parents=True, exist_ok=True)
        destination = Path(tempfile.mkdtemp(prefix="Links-", dir=recovered)) / "Files"
        try:
            self.root.rename(destination)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            # A runtime directory is usually tmpfs. Never delete originals after
            # a cross-filesystem copy, even if another program is still writing.
            shutil.copytree(self.root, destination, symlinks=True)
        return destination

    def close(self) -> Path | None:
        if self._closed:
            return self._leftovers
        self._closed = True
        try:
            if not self._intact():
                return None
            for page in self._pages.values():
                try:
                    page.refresh({})
                    page.path.rmdir()
                except OSError:
                    # Unknown, edited or relocated content must survive disconnect.
                    pass
            try:
                self.root.rmdir()
            except OSError:
                try:
                    self._leftovers = self._recover()
                except OSError:
                    self._leftovers = self.root
            return self._leftovers
        finally:
            self._parents.clear()
            self._pages.clear()
            self._paths.clear()
