# SPDX-License-Identifier: GPL-3.0-or-later
"""Non-secret, per-user configuration. No network, credentials or service discovery."""

from dataclasses import dataclass, asdict
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from .client import stable_path, UserError
from .themes import NAMES

PROVIDERS = {
    "google": "Google Drive", "onedrive": "OneDrive", "dropbox": "Dropbox", "nextcloud": "Nextcloud"
}


@dataclass(frozen=True)
class Options:
    provider: str = "google"
    theme: str = "chromeos"
    dark: bool = True
    server: str = ""
    username: str = ""
    app_key: str = ""
    google_auth: str = "auto"
    google_client_file: str = ""
    onedrive_client_id: str = ""

    @property
    def label(self):
        return PROVIDERS[self.provider]

    def validate(self):
        if self.provider not in PROVIDERS or self.theme not in NAMES or type(self.dark) is not bool:
            raise UserError("Choose a supported provider, theme and appearance.")
        if self.onedrive_client_id:
            from .microsoft_login import validate_client_id

            validate_client_id(self.onedrive_client_id)
        if self.google_auth not in ("auto", "browser", "goa"):
            raise UserError("Choose a supported Google sign-in method.")
        if self.google_client_file and (
            Path(self.google_client_file).anchor != "/"
            or ".." in Path(self.google_client_file).parts
            or not self.google_client_file.isprintable()
        ):
            raise UserError("Choose a local Google Desktop app JSON file.")
        if self.app_key and not re.fullmatch(r"[a-zA-Z0-9_-]{4,128}", self.app_key):
            raise UserError("Enter a Dropbox public app key, or leave it blank for a session token.")
        if self.provider == "nextcloud" or self.server or self.username:
            try:
                u = urlsplit(self.server)
                valid = (
                    u.scheme == "https"
                    and u.hostname
                    and not u.username
                    and not u.password
                    and "@" not in u.netloc
                    and not u.query
                    and not u.fragment
                    and not any(x in (".", "..") for x in u.path.split("/"))
                    and not re.search(r"[\s\\\x00-\x1f]", self.server)
                    and not re.search(r"%(?:2f|2e|5c|00)", self.server, re.I)
                    and (u.port is None or u.port > 0)
                )
            except ValueError:
                valid = False
            if not valid:
                raise UserError(
                    "Use the HTTPS address of your Nextcloud installation without credentials or a query."
                )
            if not self.username or re.search(r"[/\\:\x00-\x1f]", self.username):
                raise UserError("Enter your Nextcloud username.")
        return self


def path():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "gclsync" / "settings.json"


def load():
    try:
        raw = json.loads(path().read_text(encoding="utf8"))
        if not isinstance(raw, dict):
            raise ValueError
        if not all(isinstance(v, str) for k, v in raw.items() if k != "dark"):
            raise ValueError
        return Options(**raw).validate()
    except FileNotFoundError:
        return Options()
    except (ValueError, TypeError, UserError, OSError):
        raise UserError("Could not read settings. Review and save Settings before connecting.") from None


def save(options):
    options.validate()
    _save_json(path(), asdict(options))


def _save_json(dest, values):
    handle, tmp, target = stable_path(dest.parent, dest.name)
    try:
        with handle:
            json.dump(values, handle, indent=2)
            handle.write("\n")
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def _view_path(provider):
    if provider not in PROVIDERS:
        raise ValueError("Unsupported service")
    return path().with_name(f"view-{provider}.json")


def load_view(provider):
    """Ignore invalid optional layout data without blocking sign-in."""
    try:
        src = _view_path(provider)
        if not src.is_symlink() and src.is_file() and src.stat().st_size <= 1024:
            raw = json.loads(src.read_text(encoding="utf8"))
            layout, widths = raw["layout"], raw["widths"]
            if (
                layout in ("list", "grid") and isinstance(widths, list) and len(widths) == 3
                and all(type(w) is int and 1 <= w <= 4096 for w in widths)
            ):
                return layout, tuple(widths)
    except (ValueError, TypeError, KeyError, OSError, RecursionError):
        pass
    return "list", None


def save_view(provider, layout, widths):
    """Persist just the view and column sizes, never file or account data."""
    _save_json(_view_path(provider), {"layout": layout, "widths": widths})
