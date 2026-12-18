# SPDX-License-Identifier: GPL-3.0-or-later
"""Lazy GNOME Google login for the Drive API and the local file manager.

Nothing contacts Online Accounts until the user selects Connect. The OAuth
interface works independently of the desktop's Files integration. File
locations from account metadata are never retained, resolved or opened.
"""

from dataclasses import dataclass
from pathlib import Path
import re
import shutil

from . import token_clock


_GOA = "org.gnome.OnlineAccounts"
_ROOT = "/org/gnome/OnlineAccounts"
_BASE = _GOA + ".Account"
_FILES = _GOA + ".Files"
_OAUTH = _GOA + ".OAuth2Based"


class GoaError(RuntimeError):
    """A safe user-facing message, without D-Bus errors or credentials."""


@dataclass(frozen=True)
class Account:
    id: str
    identity: str
    label: str
    files_enabled: bool = False
    attention: bool = False


def _gio():
    try:
        from gi.repository import Gio, GLib
    except ImportError:
        raise GoaError("Install python3-gi and the GLib introspection bindings.") from None
    return Gio, GLib


def _call(path, interface, method, signature, timeout_ms=12000):
    Gio, GLib = _gio()
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        return bus.call_sync(
            _GOA,
            path,
            interface,
            method,
            None,
            GLib.VariantType.new(signature),
            Gio.DBusCallFlags.NONE,
            timeout_ms,
            None,
        ).unpack()
    except GLib.Error:
        if method == "GetManagedObjects":
            raise GoaError(
                "GNOME Online Accounts is unavailable. Check the desktop session and goa-daemon."
            ) from None
        raise GoaError(
            "Google authorization failed. Reconnect the Google account in Online Accounts."
        ) from None


def accounts():
    """List Google OAuth identities, including accounts with Files switched off."""
    (objects,) = _call(
        _ROOT, "org.freedesktop.DBus.ObjectManager", "GetManagedObjects", "(a{oa{sa{sv}}})"
    )
    result = []
    for path, obj in objects.items():
        info = obj.get(_BASE, {})
        if info.get("ProviderType") != "google" or _OAUTH not in obj:
            continue
        key = info.get("Id", "")
        identity = info.get("Identity", "")
        if (
            not re.fullmatch(r"[A-Za-z0-9_]+", key)
            or path != f"{_ROOT}/Accounts/{key}"
            or not re.fullmatch(r"[^@\s/:?#]+@[^@\s/:?#]+", identity)
        ):
            continue
        result.append(
            Account(
                key,
                identity,
                info.get("PresentationIdentity") or identity,
                _FILES in obj and not info.get("FilesDisabled", False),
                bool(info.get("AttentionNeeded")),
            )
        )
    return sorted(result, key=lambda a: (a.label.casefold(), a.id))


def _current(account):
    for candidate in accounts():
        if candidate.id == account.id and candidate.identity == account.identity:
            if candidate.attention:
                raise GoaError("Google needs you to sign in again in Online Accounts.")
            return candidate
    raise GoaError("The selected Google account is unavailable. Check Online Accounts.")


class _TokenProvider:
    def __init__(self, account):
        self._account = account
        self._token = None
        self._until = 0
        self._closed = False

    def __call__(self, force=False):
        if self._closed:
            raise GoaError("Google Drive is disconnected.")
        if not force and self._token and token_clock.now() < self._until:
            return self._token
        self._token = None
        selected = _current(self._account)
        path = f"{_ROOT}/Accounts/{selected.id}"
        if force:
            _call(path, _BASE, "EnsureCredentials", "(i)", 60000)
        started = token_clock.now()
        value, ttl = _call(path, _OAUTH, "GetAccessToken", "(si)", 60000)
        if self._closed:
            raise GoaError("Google Drive is disconnected.")
        if not value or any(c.isspace() for c in value):
            raise GoaError("Online Accounts did not return a usable Google authorization.")
        # GOA alone owns refresh tokens. There is no refresh timer, disk
        # credential cache or background network access.
        self._until = started + max(0, ttl - 90)
        if started < self._until:
            self._token = value
        return value

    def close(self):
        self._closed = True
        self._token = None
        self._until = 0


def token_provider(account):
    """Return a lazy per-connection token source. Call close() on disconnect."""
    return _TokenProvider(account)


def _launch(command, *args):
    exe = shutil.which(command)
    if not exe:
        raise GoaError(f"{command} is not installed.")
    Gio, _ = _gio()
    try:
        Gio.Subprocess.new(
            [exe, *args],
            Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_SILENCE,
        )
    except Exception:
        raise GoaError(f"Could not start {command}.") from None


def open_accounts():
    """Use a standalone Online Accounts frontend outside GNOME."""
    if shutil.which("gnome-online-accounts-gtk"):
        _launch("gnome-online-accounts-gtk")
    elif shutil.which("gnome-control-center"):
        _launch("gnome-control-center", "online-accounts")
    else:
        raise GoaError("Add Google in GNOME Settings or install gnome-online-accounts-gtk. "
                       "For browser sync, supply your own OAuth client in Gclsync Settings.")


def open_path(path):
    """Give the default directory handler only a validated local folder."""
    target = Path(path).expanduser()
    if (
        not target.is_absolute()
        or target.anchor != "/"
        or ".." in target.parts
        or ".gvfs" in target.parts
        or target.match("/run/user/*/gvfs")
        or any(p.match("/run/user/*/gvfs") for p in target.parents)
    ):
        raise GoaError("Select a local folder.")
    try:
        # Refuse aliases before resolving children. Resolving a symlink into
        # the desktop's remote file namespace can itself trigger network I/O.
        for part in (*reversed(target.parents), target):
            if part.is_symlink():
                raise GoaError("Select a local folder without symbolic links.")
        if not target.is_dir():
            raise GoaError("The local folder is unavailable.")
    except (ValueError, OSError):
        raise GoaError("The local folder is unavailable.") from None
    Gio, GLib = _gio()
    try:
        manager = Gio.AppInfo.get_default_for_type("inode/directory", False)
        if not manager or manager.get_id() == "org.volmar.gclsync.desktop":
            raise GoaError("Choose a default file manager for local folders in desktop settings.")
        if not manager.launch([Gio.File.new_for_path(str(target))], None):
            raise GoaError("The file manager could not open this folder.")
    except GLib.Error:
        raise GoaError("The file manager could not open this folder.") from None
