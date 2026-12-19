# SPDX-License-Identifier: GPL-3.0-or-later
"""Numbered copies for a chosen name, shared by uploads and downloads."""

import os
from pathlib import Path

from .drive import Cancelled


def numbered(name, index, *, folder=False, limit=255):
    """Insert a number before the extension and fit a UTF-8 directory entry."""
    if index < 1:
        raise ValueError("Copy numbers start at 1.")
    stem, ext = (name, "") if folder else os.path.splitext(name)
    suffix = f" ({index})"
    available = limit - len(suffix)
    if len(ext.encode()) >= available:
        stem, ext = name, ""
    room = available - len(ext.encode())
    clipped = stem.encode()[:room].decode(errors="ignore") if room > 0 else ""
    if not clipped:
        if room < 1:
            raise ValueError("No room for a numbered copy.")
        clipped = "_"
    return clipped + suffix + ext


def publish_copy(part, destination, cancel, *, counters=None):
    """Link an already complete file without ever replacing an occupied name."""
    dest = Path(destination)
    index = counters.get(dest.name, 0) if counters is not None else 0
    while True:
        if cancel.is_set():
            raise Cancelled("Download cancelled.")
        path = dest.with_name(numbered(dest.name, index)) if index else dest
        try:
            os.link(part, path)
        except FileExistsError:
            index += 1
            continue
        if counters is not None and index:
            counters[dest.name] = index + 1
        return path
