# SPDX-License-Identifier: GPL-3.0-or-later
"""On-demand Google desktop OAuth. Only the browser handles Google sign-in."""

import base64
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
from urllib.parse import urlencode

import requests

from . import network, preferences, token_clock
from .client import UserError
from .drive import Cancelled, Drive, DriveError
from .login import RemoteIdentity

_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN = "https://oauth2.googleapis.com/token"
_SCOPE = "https://www.googleapis.com/auth/drive"
_SYSTEM = Path("/etc/gclsync/google-client.json")
_MAX_FILE = 64 * 1024


@dataclass(frozen=True, repr=False)
class DesktopClient:
    client_id: str
    client_secret: str


def read_client(filename=""):
    """Read a selected client or a local default. Never accept custom OAuth endpoints."""
    paths = [Path(filename)] if filename else [
        preferences.path().with_name("google-client.json"), _SYSTEM,
    ]
    for path in paths:
        try:
            if (
                path.anchor != "/" or ".." in path.parts or ".gvfs" in path.parts
                or (path.parts[1:3] == ("run", "user") and "gvfs" in path.parts)
                or any(p.is_symlink() for p in reversed(path.parents))
            ):
                raise ValueError
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_FILE:
                    raise ValueError
                raw = stream.read(_MAX_FILE + 1)
            if len(raw) > _MAX_FILE:
                raise ValueError
            obj = json.loads(raw)["installed"]
            key = obj["client_id"]
            secret = obj.get("client_secret", "")
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,180}\.apps\.googleusercontent\.com", key):
                raise ValueError
            if not re.fullmatch(r"[!-~]{0,256}", secret):
                raise ValueError
            return DesktopClient(key, secret)
        except FileNotFoundError:
            if not filename:
                continue
            raise UserError("Google client file not found. Choose it again in Settings.") from None
        except (OSError, TypeError, ValueError, KeyError, RecursionError):
            raise UserError(
                "Choose a local Google OAuth Desktop app JSON file in Settings. "
                "Web and service account credentials cannot be used."
            ) from None
    return None


class BrowserLogin:
    """A single browser consent followed by lazy token renewal until disconnect."""

    def __init__(self, client, launch):
        self._client = client
        self._launch = launch
        self._access = self._refresh = ""
        self._expiry = 0
        self._cancel = None

    def open(self, progress, cancel):
        from .loopback import receive_code

        if not self._launch or self._client is None:
            raise DriveError("Start a new Google sign-in.")
        self._cancel = cancel
        launch, self._launch = self._launch, None
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")

        def begin(redirect):
            if cancel.is_set():
                raise Cancelled("Sign-in cancelled.")
            query = urlencode(dict(
                client_id=self._client.client_id, response_type="code", redirect_uri=redirect,
                scope=_SCOPE, state=state, code_challenge_method="S256", code_challenge=challenge,
                access_type="offline", prompt="select_account consent",
            ))
            progress("Finish Google sign-in in your browser", 0, 0)
            launch(_AUTH + "?" + query)

        code, redirect = receive_code(begin, state, cancel)
        progress("Checking Google Drive access", 0, 0)
        self._exchange(
            grant_type="authorization_code", code=code, redirect_uri=redirect, code_verifier=verifier
        )
        return Drive(self, progress, cancel)

    def _exchange(self, **fields):
        if self._client is None:
            raise DriveError("Google Drive is disconnected.")
        if self._cancel.is_set():
            raise Cancelled("Sign-in cancelled.")
        fields["client_id"] = self._client.client_id
        if self._client.client_secret:
            fields["client_secret"] = self._client.client_secret
        started = token_clock.now()
        with requests.Session() as session:
            session.trust_env = False
            try:
                with network.request(
                    session, "POST", _TOKEN, self._cancel, data=fields,
                    timeout=(8, 20), allow_redirects=False,
                ) as reply:
                    if reply.status_code in (408, 429) or 500 <= reply.status_code < 600:
                        raise DriveError("Google is temporarily unavailable. Wait a moment and retry.")
                    if reply.status_code != 200:
                        raise ValueError
                    data = reply.json()
                access = data["access_token"]
                refresh = data.get("refresh_token", self._refresh)
                ttl = data["expires_in"]
                if (
                    data.get("token_type", "").lower() != "bearer"
                    or not re.fullmatch(r"[!-~]{1,8192}", access)
                    or not re.fullmatch(r"[!-~]{0,8192}", refresh)
                    or type(ttl) is not int or ttl <= 0
                ):
                    raise ValueError
                if "scope" in data and _SCOPE not in data["scope"].split():
                    raise DriveError("Grant Google Drive access in your browser and reconnect.")
            except requests.RequestException:
                raise DriveError("Could not reach Google. Check your connection and retry.") from None
            except (AttributeError, KeyError, TypeError, ValueError):
                raise DriveError(
                    "Google sign-in failed. Check the Desktop app client and reconnect in your browser."
                ) from None
        if self._client is None or self._cancel.is_set():
            raise Cancelled("Sign-in cancelled.")
        self._access, self._refresh = access, refresh
        self._expiry = started + max(1, ttl - 60)

    def __call__(self, force=False):
        if not self._access:
            raise DriveError("Google Drive is disconnected.")
        if force or token_clock.now() >= self._expiry:
            # A 401 may precede the deadline. If renewal fails, the next user
            # request must retry it before sending the rejected token again.
            self._expiry = 0
            if not self._refresh:
                raise DriveError("Your Google session expired. Reconnect in your browser.")
            self._exchange(grant_type="refresh_token", refresh_token=self._refresh)
        return self._access

    def identify(self, info):
        # A browser identity must never reuse an Online Accounts offline directory,
        # even if a previous Google user had the same email address.
        user = info.get("user")
        key = user.get("permissionId") if isinstance(user, dict) else None
        email = user.get("emailAddress") if isinstance(user, dict) else None
        if not (
            isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,256}", key)
            and isinstance(email, str) and re.fullmatch(r"[^@\s/:?#]+@[^@\s/:?#]+", email)
        ):
            raise UserError("Google did not identify this account. No offline files were opened.")
        return RemoteIdentity("google", "google-browser:" + key, email, "Google Drive · Browser")

    def close(self):
        self._access = self._refresh = ""
        self._client = self._launch = self._cancel = None
        self._expiry = 0
