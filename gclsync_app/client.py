# SPDX-License-Identifier: GPL-3.0-or-later
"""Only the worker touches GOA, HTTP or the offline index. No login at import."""

import json
import os
from pathlib import Path
import tempfile
import threading

# Connections run concurrently, but share the small local account index.
_accounts_lock = threading.Lock()

FOLDER = "application/vnd.google-apps.folder"
SHORTCUT = "application/vnd.google-apps.shortcut"
GOOGLE = "application/vnd.google-apps."
EDITORS = {
    "document": "Google Docs",
    "spreadsheet": "Google Sheets",
    "presentation": "Google Slides",
    "drawing": "Google Drawings",
}


class UserError(Exception):
    pass


def identity(account):
    provider = getattr(account, "provider", "google")
    # API-backed logins supply an immutable, namespaced provider ID.
    # Preserve all existing Online Accounts profile keys verbatim.
    if hasattr(account, "provider"):
        return {
            "id": account.id,
            "label": account.label,
            "email": account.identity,
            "provider": provider,
        }
    return {
        "id": account.id + ":" + account.identity.casefold(),
        "label": account.label or account.identity,
        "email": account.identity,
    }


def stable_path(folder, name):
    """Write a small private settings file without exposing other accounts."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder)
    return os.fdopen(fd, "w", encoding="utf8"), Path(tmp), folder / name


def bytes_text(n):
    try:
        n = float(n)
    except (ValueError, TypeError):
        return "—"
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if abs(n) < 1000 or unit == "PB":
            return f"{n:.0f} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000


class Client:
    def __init__(self, progress, cancel, base=None):
        self.base = Path(
            base or Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "gclsync"
        )
        self.progress, self.cancel = progress, cancel
        self.account = self.api = self.explorer = self.token = None
        self.info = {}
        self.views = {}

    def discover(self):
        from . import goa

        return goa.accounts()

    def _saved(self):
        try:
            data = json.loads((self.base / "accounts.json").read_text())
            return [
                x
                for x in data
                if isinstance(x, dict)
                and all(isinstance(x.get(k), str) for k in ("id", "email", "label"))
            ]
        except (FileNotFoundError, ValueError, TypeError):
            return []

    def local_accounts(self):
        return self._saved()

    def connect(self, account):
        from . import goa, drive

        if self.account:
            raise UserError("Disconnect the current account first.")
        from .google_login import BrowserLogin
        from .login import Login
        from .microsoft_login import MicrosoftLogin

        self.progress("Checking your account", 0, 0)
        try:
            if isinstance(account, (Login, BrowserLogin, MicrosoftLogin)):
                self.token = account
                self.api = account.open(self.progress, self.cancel)
                self.info = self.api.about()
                account = account.identify(self.info)
            else:
                self.token = goa.token_provider(account)
                self.api = drive.Drive(self.token, self.progress, self.cancel)
                self.info = self.api.about()
                email = self.info.get("user", {}).get("emailAddress", "")
                if not email or email.casefold() != account.identity.casefold():
                    raise UserError("Google returned another account. Reconnect it in Online Accounts.")
            if self.cancel.is_set():
                raise drive.Cancelled("Cancelled")
            self.account = account
            profile = identity(account)
            with _accounts_lock:
                previous = [v for v in self._saved() if v["id"] != profile["id"]]
                handle, tmp, dst = stable_path(self.base, "accounts.json")
                try:
                    with handle:
                        json.dump([profile] + previous, handle)
                    os.replace(tmp, dst)
                finally:
                    tmp.unlink(missing_ok=True)
            return profile, self.info
        except Exception:
            self.disconnect()
            raise

    def disconnect(self):
        try:
            if self.explorer:
                return self.explorer.close()
        finally:
            try:
                if self.api:
                    self.api.close()
            finally:
                if self.token is not None and hasattr(self.token, "close"):
                    self.token.close()
                self.account = self.api = self.token = self.explorer = None
                self.info = {}
                self.views.clear()

    def browse(self, view, parent="root", query="", drive_id=None):
        if view == "drives":
            return [
                dict(d, mimeType=FOLDER, driveId=d["id"], _team=True) for d in self.api.shared_drives()
            ]
        return self.api.list_files(parent, view=view, query=query, drive_id=drive_id)

    def local(self, operation="inspect", *args, profile=None):
        from .offline import Store

        a = profile or (identity(self.account) if self.account else None)
        if not a:
            return None, [], [], None, None
        # Never apply another account's OAuth token to offline records.
        api = self.api if self.account and a["id"] == identity(self.account)["id"] else None
        if api is None and operation != "inspect":
            raise UserError("Connect this account first.")
        store = Store(self.base / "offline", a["id"], api, self.progress, self.cancel)
        try:
            result = None
            if operation != "inspect":
                result = getattr(store, operation)(*args)
            return result, store.entries(), list(store.watch_dirs()), store.folder, store.recovery
        finally:
            store.close()

    def open_nemo(self, parent="root", title="My Drive", items=None):
        from . import goa, nemo

        if not self.explorer:
            from .preferences import PROVIDERS

            provider = getattr(self.account, "provider", "google")
            self.explorer = nemo.Explorer(
                self.progress, self.cancel, "My Drive" if provider == "google" else PROVIDERS[provider]
            )
        if items is None:
            items = self.views.get(parent)
            if items is None:
                items = self.browse("folder", parent)
        elif parent.startswith(":"):
            self.views[parent] = items
        path = self.explorer.show(parent, items, title)
        goa.open_path(path)

    def target(self, f):
        return self.api.resolve(f) if f.get("mimeType") == SHORTCUT else f

    def save_copy(self, f, dest, replace=False):
        """A cancelled download never leaves a partially written destination."""
        dest = Path(dest)
        if dest.is_symlink():
            raise UserError("Choose a file rather than a symbolic link.")
        original = dest.stat() if dest.exists() else None
        if original and not replace:
            raise UserError("That file already exists.")
        if isinstance(replace, os.stat_result) and (
            not original
            or not os.path.samestat(original, replace)
            or original.st_ctime_ns != replace.st_ctime_ns
        ):
            raise UserError("The selected destination changed. Choose a filename again.")
        with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".gclsync-") as tmp:
            part = Path(tmp) / "part"
            self.api.download(self.target(f), part)
            if self.cancel.is_set():
                from .drive import Cancelled

                raise Cancelled("Cancelled")
            if original:
                now = dest.lstat()
                if (now.st_dev, now.st_ino, now.st_ctime_ns, now.st_mtime_ns, now.st_size) != (
                    original.st_dev,
                    original.st_ino,
                    original.st_ctime_ns,
                    original.st_mtime_ns,
                    original.st_size,
                ):
                    raise UserError("The destination changed. Choose a different filename.")
                os.replace(part, dest)
            else:
                os.link(part, dest)
        return dest

    def upload(self, paths, parent, completed=None):
        # Reuse this set for user-initiated retries of a multi-file selection.
        if completed is None:
            completed = set()
        total = len(paths)
        for i, path in enumerate(paths, 1):
            if i in completed:
                continue
            if self.cancel.is_set():
                from .drive import Cancelled

                raise Cancelled("Cancelled")
            self.progress(f"Uploading {i} of {total} · {path.name}", 0, 0)
            if not path.is_file() or path.is_symlink():
                raise UserError("Select regular files for upload.")
            self.api.upload(path, parent)
            completed.add(i)
        return total
