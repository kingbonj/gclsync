# SPDX-License-Identifier: GPL-3.0-or-later
"""One-shot copies of selected cloud trees. No pins, watchers or speculative requests."""

from collections import deque
from contextlib import contextmanager
import os
from pathlib import Path
import stat

from .client import FOLDER, SHORTCUT, UserError
from .conflict_names import numbered
from .drive import Cancelled, DriveError, Stalled, can_export, is_native
from .drops import suggested_name


def _validate_root(root, client):
    if (
        root.anchor != "/" or ".." in root.parts
        or (root.parts[1:3] == ("run", "user") and "gvfs" in root.parts)
        or root.is_relative_to(client.base / "offline")
    ):
        raise UserError("Choose a local destination outside managed offline files.")


def _directory_id(info):
    if not stat.S_ISDIR(info.st_mode):
        raise UserError("Choose a local folder without symbolic links.")
    return info.st_dev, info.st_ino


@contextmanager
def _directory(path, known):
    # Pin the containing directory for the entire transfer. A directory renamed
    # and replaced by a symlink mid-download must not redirect the final link().
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_PATH
    fd = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        current = _directory_id(os.fstat(fd))
        if known.setdefault(path, current) != current:
            raise UserError("The download folder changed. Restore the original folder before retrying.")
        yield Path("/proc/self/fd") / str(fd)
        if _directory_id(path.lstat()) != current:
            raise UserError("The destination moved during the download. Check your local copies.")
    finally:
        os.close(fd)


def _item_id(item):
    if (
        not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]
        or not isinstance(item.get("name"), str) or not isinstance(item.get("mimeType"), str)
        or not isinstance(item.get("capabilities", {}), dict)
        or not isinstance(item.get("parents", []), list)
    ):
        raise DriveError("Incomplete item information. Refresh the folder before trying again.")
    try:
        item["name"].encode()
    except UnicodeEncodeError:
        raise DriveError("The provider returned an invalid filename.") from None
    return item["id"]


class SingleDownload:
    """Save As and X Direct Save share the same pinned, retryable destination."""

    def __init__(self, item, destination):
        self.item = dict(item)
        self.destination = Path(destination)
        self._folders = {}
        self._api = None
        self._saved = None

    def run(self, client):
        if client.cancel.is_set():
            raise Cancelled("Download cancelled.")
        if client.api is None or (self._api is not None and self._api is not client.api):
            raise UserError("Retry only on the original connection.")
        self._api = client.api
        dest = self.destination
        _validate_root(dest.parent, client)
        with _directory(dest.parent, self._folders) as anchor:
            if self._saved is None:
                saved = client.save_copy(self.item, anchor / dest.name)
                # A late cancellation or a moved parent can trigger Retry after
                # the link succeeded. Never publish a second copy for this job.
                self._saved = dest.with_name(saved.name)
        return self._saved


class BatchDownload:
    """Keep only unfinished work and completion IDs for the current connection."""

    def __init__(self, items, directory):
        self.directory = Path(directory)
        self._pending = deque((dict(item), self.directory) for item in items)
        self._done = set()
        self._folders = {}
        self._file_numbers = {}
        self._folder_numbers = {}
        self._api = None
        self.files = self.folders = self.skipped = 0

    @staticmethod
    def _check(client):
        if client.cancel.is_set():
            raise Cancelled("Download cancelled.")

    def _create_folder(self, client, anchor, parent, name):
        key = (parent, name)
        number = self._folder_numbers.get(key, 0)
        while True:
            self._check(client)
            candidate = anchor / (numbered(name, number, folder=True) if number else name)
            try:
                candidate.mkdir(mode=0o700)
            except FileExistsError:
                number += 1
                continue
            if number:
                self._folder_numbers[key] = number + 1
            return candidate

    def _visit(self, client, item, parent):
        key = _item_id(item)
        if key in self._done:
            # A completed copy can be pending if its parent moved at publication.
            # Confirm the original directory is back before reporting success.
            with _directory(parent, self._folders):
                return
        local = item
        if item["mimeType"] == SHORTCUT and parent == self.directory and not item.get("trashed"):
            # Only explicitly selected file shortcuts may leave the chosen tree.
            target = client.target(item)
            _item_id(target)
            if target["mimeType"] not in (FOLDER, SHORTCUT):
                local = target
        folder = local["mimeType"] == FOLDER
        if (
            local.get("trashed") or local["mimeType"] == SHORTCUT
            or (not folder and local.get("capabilities", {}).get("canDownload") is False)
            or (is_native(local) and not can_export(local))
        ):
            self.skipped += 1
            return

        name = suggested_name(dict(local, name=item["name"]))
        self._check(client)
        with _directory(parent, self._folders) as anchor:
            if folder:
                client.progress(f"Checking folder · {name}", 0, 0)
                listing = client.api.list_files(key, drive_id=item.get("driveId"))
                self._check(client)
                if not isinstance(listing, list):
                    raise DriveError("The provider returned an incomplete folder listing.")
                for entry in listing:
                    self._check(client)
                    _item_id(entry)
                    if "parents" in entry and key not in entry["parents"]:
                        raise DriveError("A file moved outside the selected folder. Refresh and retry.")
                dest = self._create_folder(client, anchor, parent, name)
                child = parent / dest.name
                self._folders[child] = _directory_id(dest.lstat())
                self.folders += 1
                self._pending.extend((entry, child) for entry in listing)
            else:
                client.progress(f"Downloading {self.files + 1} · {name}", 0, 0)
                self._check(client)
                counters = self._file_numbers.setdefault(parent, {})
                client.save_copy(local, anchor / name, counters=counters)
                self.files += 1
            # A repeated listing or a cycle must never duplicate a completed tree.
            self._done.add(key)

    def run(self, client):
        self._check(client)
        if client.api is None or (self._api is not None and self._api is not client.api):
            raise UserError("Retry only on the original connection.")
        self._api = client.api
        _validate_root(self.directory, client)
        failed = []
        reason = None
        try:
            while self._pending:
                self._check(client)
                item, parent = self._pending[0]
                try:
                    self._visit(client, item, parent)
                except Cancelled:
                    raise
                except (DriveError, UserError, OSError) as exc:
                    if not failed:
                        detail = (
                            "Check folder permissions, symbolic links and free space."
                            if isinstance(exc, OSError) else str(exc)
                        )
                        try:
                            _item_id(item)
                        except DriveError:
                            reason = detail
                        else:
                            reason = f"{suggested_name(item)} — {detail}"
                    failed.append(self._pending.popleft())
                    if isinstance(exc, (OSError, Stalled)):
                        break
                else:
                    self._pending.popleft()
        finally:
            self._pending.extendleft(reversed(failed))
        if failed:
            raise UserError(
                f"Saved {self.files} files and {self.folders} folders. "
                f"{len(self._pending)} unfinished. {reason}"
            )
        return self.files, self.folders
