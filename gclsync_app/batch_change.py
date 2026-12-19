# SPDX-License-Identifier: GPL-3.0-or-later
"""Ordered metadata operations. Never retry an ambiguous cloud mutation."""

from dataclasses import dataclass

from . import diagnostics
from .client import FOLDER, UserError
from .drive import Cancelled, DriveError


def item_name(item):
    # A name containing newlines or directional controls cannot impersonate a
    # second row or part of the confirmation text.
    return "".join(c if c.isprintable() else "�" for c in item["name"])


def can_move(items):
    ids = {f["id"] for f in items}
    return bool(items) and all(
        isinstance(f.get("parents"), list)
        and len(f["parents"]) == 1
        and isinstance(f["parents"][0], str)
        and f["parents"][0]
        and f["parents"][0] not in ids
        and f.get("capabilities", {}).get("canMoveItemWithinDrive", True)
        for f in items
    )


def invalid_destination(items, origin, dest, history):
    if not dest or dest == origin or any(dest in f["parents"] for f in items):
        return "Choose a different destination folder."
    folders = {f["id"] for f in items if f["mimeType"] == FOLDER}
    # Back history can cross a search. Only the trailing folder chain
    # describes the destination's known ancestors.
    ancestors = {dest}
    for view, parent, *_ in reversed(history):
        if view != "folder":
            break
        ancestors.add(parent)
    if not folders.isdisjoint(ancestors):
        return "A folder cannot be moved into itself or one of its subfolders."
    return ""


@dataclass(frozen=True)
class ChangeReport:
    completed: int
    total: int
    problem: str = ""

    def summary(self, title):
        text = f"{title} · {self.completed} of {self.total} confirmed"
        return text + (" · " + self.problem if self.problem else "")


def change_items(client, items, operation, destination=None):
    """Stop on the first failure. An interrupted request may have been applied."""
    verb = {"move": "Moving", "trash": "Trashing", "restore": "Restoring", "delete": "Deleting"}[
        operation
    ]
    total = len(items)
    for index, item in enumerate(items):
        if client.cancel.is_set():
            return ChangeReport(index, total, "Cancelled before the next item.")
        name = item_name(item)
        client.progress(f"{verb} {index + 1} of {total} · {name}", 0, 0)
        if client.cancel.is_set():
            return ChangeReport(index, total, "Cancelled before the next item.")
        try:
            if operation == "move":
                client.api.move(item["id"], item["parents"][0], destination)
            else:
                client.api.update(item["id"], trashed=operation != "restore")
        except Exception as exc:
            if isinstance(exc, Cancelled) or client.cancel.is_set():
                reason = "Cancelled"
            else:
                diagnostics.record("batch-" + operation, exc)
                reason = str(exc) if isinstance(exc, (DriveError, UserError)) else "Request failed"
            return ChangeReport(
                index, total, f"Stopped at “{name}”. {reason} Check the cloud before trying again."
            )
    return ChangeReport(total, total)
