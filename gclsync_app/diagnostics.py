# SPDX-License-Identifier: GPL-3.0-or-later
"""Local error diagnostics. No startup I/O, periodic flushes or remote reporting."""

from collections import deque
import os
from pathlib import Path
import re
import stat
import sys
import threading
import time

from . import __version__


_LIMIT = 128 * 1024
_lock = threading.RLock()
_installed = False


def log_path():
    root = Path(os.environ.get("XDG_STATE_HOME") or "")
    if not root.is_absolute():
        root = Path.home() / ".local/state"
    return root / "gclsync/errors.log"


def _append(data):
    """Open only on error. Never follow a substituted log or write to a pipe."""
    path = log_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        folder = os.fstat(directory)
        if folder.st_uid != os.geteuid():
            return
        if stat.S_IMODE(folder.st_mode) != 0o700:
            os.fchmod(directory, 0o700)
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        for attempt in range(2):
            fd = os.open(path.name, flags, 0o600, dir_fd=directory)
            with os.fdopen(fd, "ab", buffering=0) as stream:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
                    return
                if stat.S_IMODE(info.st_mode) != 0o600:
                    os.fchmod(fd, 0o600)
                if info.st_size + len(data) <= _LIMIT:
                    stream.write(data)
                    return
            if not attempt:
                os.replace(path.name, path.name + ".1", src_dir_fd=directory, dst_dir_fd=directory)
    finally:
        os.close(directory)


def _symbol(name):
    return name if isinstance(name, str) and re.fullmatch(r"[a-zA-Z0-9_.<>-]{1,80}", name) else "?"


def record(stage, exc, tb=None, *, terminal=False):
    """Use only fixed stage identifiers. Never format exception text, paths, source or locals."""
    try:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        stage = stage if re.fullmatch(r"[a-z][a-z-]{0,31}", stage) else "unknown"
        kind = _symbol(type(exc).__name__)
        if isinstance(exc, OSError) and type(exc.errno) is int:
            kind += f" errno={exc.errno}"
        frames = deque(maxlen=12)
        tb = tb or exc.__traceback__
        while tb:
            frame = tb.tb_frame
            module = _symbol(frame.f_globals.get("__name__", "?"))
            frames.append(f"{module}.{_symbol(frame.f_code.co_name)}:{tb.tb_lineno}")
            tb = tb.tb_next
        version = f"{sys.version_info.major}.{sys.version_info.minor}"
        line = f"{stamp} Gclsync {__version__} Python {version} {stage} {kind} {' > '.join(frames)}\n"
        if terminal and sys.stderr is not None:
            try:
                sys.stderr.write(line)
            except (OSError, ValueError):
                pass
        with _lock:
            _append(line.encode("ascii"))
    except Exception:
        # A full disk or broken permissions must not mask the original failure.
        pass


def install():
    """Install once in the desktop entry point, before importing GTK."""
    global _installed
    if _installed:
        return
    _installed = True
    previous = sys.excepthook

    def main(kind, exc, tb):
        if issubclass(kind, (KeyboardInterrupt, SystemExit)):
            return previous(kind, exc, tb)
        record("uncaught", exc, tb, terminal=True)
        if previous is not sys.__excepthook__:
            previous(kind, exc, tb)

    def wrap(stage, original, default):
        def hook(args):
            if args.exc_type not in (KeyboardInterrupt, SystemExit):
                record(stage, args.exc_value, args.exc_traceback, terminal=True)
                if original is default:
                    return
            original(args)

        return hook

    sys.excepthook = main
    threading.excepthook = wrap("thread", threading.excepthook, threading.__excepthook__)
    sys.unraisablehook = wrap("unraisable", sys.unraisablehook, sys.__unraisablehook__)
