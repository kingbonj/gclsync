# SPDX-License-Identifier: GPL-3.0-or-later
"""One local scan and one approved, resumable upload. No watches or background sync."""

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import stat

from .client import FOLDER, UserError
from .drive import Cancelled, DriveError, _source_stamp
from .drops import _REFERENCES
from .upload_conflicts import Destination


@dataclass(frozen=True)
class _Entry:
    path: Path
    folder: bool
    stamp: tuple


def _changed(path):
    return UserError(f"“{path.name}” changed. Review the source and start a new upload.")


@contextmanager
def _directory(path, known):
    """Resolve each component without following links, including on a retry."""
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_PATH
    fd = os.open("/", flags)
    try:
        for component in path.parts[1:]:
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        st = os.fstat(fd)
        identity = st.st_dev, st.st_ino
        if known.setdefault(path, identity) != identity:
            raise _changed(path)
        yield fd
    finally:
        os.close(fd)


def _check(client):
    if client.cancel.is_set():
        raise Cancelled("Upload cancelled.")


def _allowed(name):
    return (
        name.strip() and name.isprintable() and "\\" not in name
        and Path(name).suffix.casefold() not in _REFERENCES and name.casefold() not in _REFERENCES
    )


class BatchUpload:
    """Keep a frozen plan in memory. Retry only unfinished work on the same connection."""

    def __init__(self, paths, parent):
        self.paths = tuple(dict.fromkeys(Path(p) for p in paths))
        self._roots = set(self.paths)
        self.parent = parent
        self.root_folders = set()
        self.files = self.folders = self.size = self.skipped = 0
        self.uploaded = self.created = 0
        self._api = None
        self._pending = deque()
        self._directories = {}
        self._visited = set()
        self._remote = {}
        self._used_ids = {"root", parent}
        self._uncertain_folder = None
        self._relative = {}
        self._skipped_files = self._skipped_folders = 0

    def scan(self, client):
        """Read local names and metadata only. Never contact the destination here."""
        if self._api is not None:
            raise UserError("This selection has already been scanned.")
        if not self.paths or not self.parent:
            raise UserError("Choose files or folders and an upload destination.")
        self._pending.clear()
        self._directories.clear()
        self._visited.clear()
        self.root_folders.clear()
        self.files = self.folders = self.size = self.skipped = 0
        _check(client)
        client.progress("Checking files and folders", 0, 0)
        try:
            for path in self.paths:
                _check(client)
                if (
                    path.anchor != "/" or not path.name or ".." in path.parts
                    or (path.parts[1:3] == ("run", "user") and "gvfs" in path.parts)
                    or not _allowed(path.name)
                ):
                    raise UserError("Choose local files or folders without temporary cloud links.")
                if any(p in self._roots for p in path.parents):
                    raise UserError("Select the containing folder once to include its contents.")
                with _directory(path.parent, self._directories) as fd:
                    st = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
                    if stat.S_ISDIR(st.st_mode):
                        self.root_folders.add(path)
                    elif not stat.S_ISREG(st.st_mode):
                        raise UserError("Remove symbolic links and special files from the selection.")
                    self._add(path, st)
            # Scan folders iteratively. Even deeply nested trees need only a few open FDs.
            todo = deque(e for e in self._pending if e.folder)
            while todo:
                _check(client)
                entry = todo.popleft()
                with _directory(entry.path, self._directories) as fd:
                    self._children(client, entry, fd, todo)
        except OSError:
            raise UserError(
                "Cannot read the selection. Check permissions and remove symbolic links from its path."
            ) from None
        _check(client)
        self._visited.clear()
        self._api = client.api
        return self

    def _add(self, path, st):
        folder = stat.S_ISDIR(st.st_mode)
        if folder:
            identity = st.st_dev, st.st_ino
            if identity in self._visited:
                if path in self.root_folders:
                    raise UserError("Choose each local folder only once.")
                self.skipped += 1
                return None
            self._visited.add(identity)
            self.folders += 1
            self._directories[path] = identity
        else:
            self.files += 1
            self.size += st.st_size
        entry = _Entry(path, folder, _source_stamp(st))
        self._pending.append(entry)
        return entry

    def _children(self, client, entry, fd, todo):
        # O_PATH descriptors can safely open a directory for reading via ".".
        readable = os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
        try:
            with os.scandir(readable) as children:
                for child in children:
                    _check(client)
                    if child.name.startswith(".") or not _allowed(child.name):
                        self.skipped += 1
                        continue
                    st = child.stat(follow_symlinks=False)
                    if st.st_dev != entry.stamp[0] or not (
                        stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)
                    ):
                        self.skipped += 1
                        continue
                    new = self._add(entry.path / child.name, st)
                    if new and new.folder:
                        todo.append(new)
                    if len(self._pending) % 128 == 0:
                        client.progress(f"Checking {self.files} files and {self.folders} folders", 0, 0)
            if _source_stamp(os.fstat(readable)) != entry.stamp:
                raise _changed(entry.path)
        finally:
            os.close(readable)

    def _create(self, client, path, parent, name, relative):
        self._uncertain_folder = name
        item = client.api.create_folder(name, parent)
        if (
            not isinstance(item, dict) or item.get("mimeType") != FOLDER or item.get("trashed")
            or not isinstance(item.get("id"), str) or not item["id"] or item["id"] in self._used_ids
            or item.get("name") != name
            or (parent != "root" and "parents" in item and item["parents"] != [parent])
        ):
            raise UserError("The service did not confirm the new folder. Check the destination.")
        self._remote[path] = item["id"]
        self._relative[path] = relative + name + "/"
        self._used_ids.add(item["id"])
        self._uncertain_folder = None
        self.created += 1
        return item

    @contextmanager
    def _source(self, entry):
        with _directory(entry.path.parent, self._directories) as fd:
            st = os.stat(entry.path.name, dir_fd=fd, follow_symlinks=False)
            valid = stat.S_ISDIR if entry.folder else stat.S_ISREG
            if not valid(st.st_mode) or _source_stamp(st) != entry.stamp:
                raise _changed(entry.path)
            if not entry.folder and not os.access(
                entry.path.name, os.R_OK, dir_fd=fd, follow_symlinks=False
            ):
                raise UserError("Check read permission on this file.")
            # The directory stays open even if renamed. Each real adapter also
            # uses O_NOFOLLOW on the leaf and compares the opened file's stamp.
            yield Path("/proc/self/fd") / str(fd) / entry.path.name

    def _skip(self, entry):
        if entry.folder:
            self._remote[entry.path] = None
            self._skipped_folders += 1
        else:
            self._skipped_files += 1
        self.skipped += 1
        self._pending.popleft()

    def run(self, client, resolve=None):
        if self._api is None or self._api is not client.api:
            raise UserError("Review the selection and upload on the original connection.")
        _check(client)
        try:
            # Catch edits made while the confirmation was open before creating
            # anything remotely. Do not rediscover newly added files on retry.
            for i, entry in enumerate(self._pending, 1):
                if i % 128 == 0:
                    client.progress(f"Checking {i} of {len(self._pending)} remaining items", 0, 0)
                _check(client)
                with self._source(entry):
                    pass
            destination = None
            while self._pending:
                _check(client)
                entry = self._pending[0]
                path = entry.path
                parent = self.parent if path in self._roots else self._remote[path.parent]
                if parent is None:
                    self._skip(entry)
                    continue
                relative = "" if path in self._roots else self._relative[path.parent]
                if destination is None or destination.parent != parent:
                    client.progress("Checking destination names", 0, 0)
                    destination = Destination(client, parent)
                if self._uncertain_folder:
                    # A lost reply might have created even a numbered copy.
                    if destination.contains(self._uncertain_folder):
                        raise UserError("Folder creation was not confirmed. Check the destination before retrying.")
                    self._uncertain_folder = None
                decision = destination.choose(entry, relative, resolve)
                if decision is None:
                    self._skip(entry)
                    continue
                name, target = decision
                status = (
                    f"Creating folder {self.created + self._skipped_folders + 1} of {self.folders}"
                    if entry.folder else f"Uploading {self.uploaded + self._skipped_files + 1} of {self.files}"
                )
                client.progress(f"{status} · {name}", 0, 0)
                _check(client)
                with self._source(entry) as src:
                    _check(client)
                    if entry.folder:
                        item = self._create(client, path, parent, name, relative)
                    else:
                        options = (
                            {"file_id": target["id"], "etag": target["etag"]}
                            if target else {"name": name}
                        )
                        if getattr(type(client.api), "checks_source_stamp", False) is True:
                            options["source_stamp"] = entry.stamp
                        item = client.api.upload(src, parent, **options)
                        self.uploaded += 1
                    destination.remember(name, item)
                self._pending.popleft()
        except Cancelled:
            raise
        except (DriveError, UserError, OSError) as exc:
            reason = str(exc) if not isinstance(exc, OSError) else "Check the local file and its permissions."
            raise UserError(
                f"Uploaded {self.uploaded} of {self.files} files. Created {self.created} of "
                f"{self.folders} folders. Stopped at “{entry.path.name}”. {reason}"
            ) from None
        return self.uploaded, self.created
