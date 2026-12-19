# SPDX-License-Identifier: GPL-3.0-or-later
"""Resolve manual uploads against the actual destination on the transfer worker."""

from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from unicodedata import normalize

from .client import GOOGLE, UserError
from .conflict_names import numbered
from .drive import Cancelled


@dataclass(frozen=True)
class NameConflict:
    path: Path
    folder: bool
    size: int
    relative_parent: str
    duplicate: str
    matches: int
    existing_name: str
    existing_size: str | None
    modified: str | None
    replaceable: bool


def _editable(item):
    mime = item.get("mimeType")
    caps = item.get("capabilities", {})
    return (
        isinstance(mime, str) and bool(mime) and not mime.startswith(GOOGLE)
        and not item.get("trashed") and isinstance(caps, dict)
        and all(caps.get(flag, True) is True for flag in ("canEdit", "canModifyContent"))
    )


def _changed():
    return UserError("The destination changed. Review the online files and retry.")


class Destination:
    """One listing per group of siblings, including creates acknowledged in this batch."""

    def __init__(self, client, parent):
        self.client, self.parent = client, parent
        self.insensitive = getattr(type(client.api), "case_insensitive_names", False) is True
        self.names = {}
        self._refresh()

    def _key(self, name):
        return normalize("NFC", name).casefold() if self.insensitive else name

    def _check(self):
        if self.client.cancel.is_set():
            raise Cancelled("Upload cancelled.")

    def _refresh(self):
        self._check()
        rows = self.client.api.list_files(self.parent)
        self._check()
        if not isinstance(rows, list):
            raise UserError("Cannot check existing names. Refresh the folder and try again.")
        names = {}
        for item in rows:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("name"), str) or not item["name"]
                or not isinstance(item.get("id"), str) or not item["id"] or item.get("trashed")
                or (self.parent != "root" and "parents" in item and item["parents"] != [self.parent])
            ):
                raise UserError("Cannot check the destination listing. Refresh the folder and try again.")
            names.setdefault(self._key(item["name"]), []).append(item)
        # Retain acknowledged names even if a listing is slow to catch up.
        # Always use the fresh response for replacement authorization.
        self.names.update(names)
        self.checked = monotonic()
        return names

    def contains(self, name):
        return self._key(name) in self.names

    def remember(self, name, item):
        # Do not rely on a provider's listing immediately reflecting a write.
        self.names[self._key(name)] = [item]

    def _target(self, listed):
        if not _editable(listed):
            return None
        self._check()
        item = self.client.api.get(listed["id"])
        self._check()
        if not isinstance(item, dict) or any(
            key in listed and item.get(key) != listed[key]
            for key in ("id", "name", "version", "mimeType", "etag")
        ) or ("parents" in item and "parents" in listed and item["parents"] != listed["parents"]):
            raise _changed()
        tag = item.get("etag")
        if _editable(item) and isinstance(tag, str) and tag.strip() and not tag.startswith("W/"):
            return item
        return None

    def choose(self, entry, relative_parent, resolve):
        # Recheck after a long transfer, without scheduling any idle work.
        if monotonic() - self.checked > 30:
            self._refresh()
        name = entry.path.name
        key = self._key(name)
        matches = self.names.get(key, [])
        if not matches:
            return name, None
        if resolve is None:
            raise UserError("That name already exists. Choose how to handle the conflict.")
        target = self._target(matches[0]) if len(matches) == 1 and not entry.folder else None
        index = 1
        while self.contains(copy := numbered(name, index, folder=entry.folder)):
            self._check()
            index += 1
        existing = target or matches[0]
        self._check()
        choice = resolve(NameConflict(
            entry.path, entry.folder, entry.stamp[2], relative_parent, copy, len(matches),
            existing["name"], existing.get("size"), existing.get("modifiedTime"), target is not None,
        ))
        self._check()
        if choice == "skip":
            self.checked = float("-inf")
            return None
        if choice == "keep":
            if self._key(copy) in self._refresh():
                raise _changed()
            return copy, None
        if choice == "replace" and target is not None:
            # A modal can stay open indefinitely. Revalidate both the unique
            # directory entry and the exact revision the user saw.
            current = self._refresh().get(key, [])
            if len(current) != 1 or current[0]["id"] != target["id"]:
                raise _changed()
            fresh = self._target(current[0])
            if not fresh or any(
                fresh.get(k) != target.get(k) for k in ("name", "version", "etag", "mimeType")
            ):
                raise _changed()
            return target["name"], target
        raise Cancelled("Upload cancelled.")
