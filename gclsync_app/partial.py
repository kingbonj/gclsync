# SPDX-License-Identifier: GPL-3.0-or-later
"""Small per-connection partial download cache for revision-aware cloud backends."""

from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path

from .drive import Conflict, DriveError


@dataclass
class Partial:
    revision: tuple
    handle: object
    offset: int
    digest: str

    def close(self):
        self.handle.close()


@contextmanager
def destination(provider, item, path, checksum):
    """Resume into a new file only when identity, size and local prefix all match.

    Keep a duplicate descriptor to a failed, unlinked download. The kernel frees
    the blocks on close or process exit. No bearer tokens, paths or public cache.
    """
    size = int(item["size"])
    key = item["id"]
    revision = (
        item["etag"], size, item.get("_sha256"), item.get("_dropbox_hash"),
        item.get("_quick_xor"), item.get("_sha1"),
    )
    path = Path(path)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
    original = os.fstat(fd)
    cache = provider._downloads
    saved = cache.get(key)
    try:
        with os.fdopen(fd, "w+b") as output:
            if saved:
                if saved.revision != revision:
                    cache.pop(key).close()
                else:
                    saved.handle.seek(0)
                    while output.tell() < saved.offset:
                        provider._check()
                        block = saved.handle.read(min(1024 * 1024, saved.offset - output.tell()))
                        if not block:
                            raise Conflict("The saved download is incomplete. Restart the transfer.")
                        output.write(block)
                        checksum.update(block)
                    if checksum.hexdigest() != saved.digest:
                        raise Conflict("The local download changed. Restart the transfer.")
            try:
                yield output
                output.flush()
                os.fsync(fd)
            except Conflict:
                raise
            except DriveError:
                offset = output.tell()
                if 0 < offset < size and (
                    not saved or offset != saved.offset or saved.revision != revision
                ):
                    output.flush()
                    handle = os.fdopen(os.dup(fd), "rb")
                    if key in cache:
                        cache.pop(key).close()
                    if len(cache) >= 4:
                        cache.pop(next(iter(cache))).close()
                    cache[key] = Partial(revision, handle, offset, checksum.hexdigest())
                raise
            if key in cache:
                cache.pop(key).close()
    except BaseException as exc:
        if isinstance(exc, Conflict) and key in cache:
            cache.pop(key).close()
        try:
            if os.path.samestat(original, path.lstat()):
                path.unlink()
        except FileNotFoundError:
            pass
        raise
