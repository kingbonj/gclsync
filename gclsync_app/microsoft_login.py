# SPDX-License-Identifier: GPL-3.0-or-later
"""Microsoft public desktop client. One interactive sign-in per connection."""

import base64
import hashlib
import re
import secrets
import time
from urllib.parse import urlencode

from .client import UserError

_BASE = "https://login.microsoftonline.com/common/oauth2/v2.0/"
_FILES = "https://graph.microsoft.com/Files.ReadWrite"
_SCOPE = _FILES + " offline_access"


def validate_client_id(value):
    """Validate the public application ID without loading the HTTP client."""
    key = value.strip().lower() if isinstance(value, str) else ""
    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", key) or (
        key == "00000000-0000-0000-0000-000000000000"
    ):
        raise UserError("Enter your Microsoft application (client) ID for OneDrive in Settings.")
    return key


class MicrosoftLogin:
    """Use PKCE and retain rotating tokens only until disconnect."""

    def __init__(self, client_id, launch):
        self._client_id = validate_client_id(client_id)
        self._launch = launch
        self._cancel = None
        self._access = self._refresh = ""
        self._expiry = 0

    def open(self, progress, cancel):
        from .drive import Cancelled, DriveError
        from .loopback import receive_code
        from .onedrive import OneDrive

        if not self._launch:
            raise DriveError("Start a new Microsoft sign-in.")
        launch, self._launch = self._launch, None
        self._cancel = cancel
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")

        def begin(redirect):
            if cancel.is_set():
                raise Cancelled("Microsoft sign-in cancelled.")
            query = urlencode(dict(
                client_id=self._client_id, redirect_uri=redirect, response_type="code",
                response_mode="query", scope=_SCOPE, prompt="select_account", state=state,
                code_challenge_method="S256", code_challenge=challenge,
            ))
            progress("Finish Microsoft sign-in in your browser", 0, 0)
            launch(_BASE + "authorize?" + query)

        code, redirect = receive_code(begin, state, cancel, provider="Microsoft")
        progress("Checking OneDrive access", 0, 0)
        self._exchange(
            grant_type="authorization_code", code=code, redirect_uri=redirect, code_verifier=verifier
        )
        return OneDrive(self, progress, cancel)

    def _exchange(self, **fields):
        import requests
        from . import network
        from .drive import Cancelled, DriveError

        cancel = self._cancel
        if cancel is None or cancel.is_set():
            raise Cancelled("Microsoft sign-in cancelled.")
        fields.update(client_id=self._client_id, scope=_SCOPE)
        started = time.monotonic()
        with requests.Session() as session:
            session.trust_env = False
            try:
                with network.request(
                    session, "POST", _BASE + "token", cancel, data=fields,
                    timeout=(8, 20), allow_redirects=False,
                ) as response:
                    if response.status_code != 200:
                        raise ValueError
                    data = response.json()
                access = data["access_token"]
                refresh = data.get("refresh_token", self._refresh)
                ttl = data["expires_in"]
                if (
                    data.get("token_type", "").lower() != "bearer"
                    or not re.fullmatch(r"[!-~]{1,32768}", access)
                    or not re.fullmatch(r"[!-~]{0,32768}", refresh)
                    or type(ttl) is not int or not 0 < ttl <= 2**31 - 1
                ):
                    raise ValueError
                # Microsoft may return short names or Graph-qualified permissions.
                granted = data.get("scope", _FILES).split()
                if not {_FILES, "Files.ReadWrite"}.intersection(granted):
                    raise DriveError("Grant OneDrive file access in your browser and reconnect.")
            except (
                requests.RequestException, AttributeError, KeyError, TypeError, ValueError, RecursionError,
            ):
                raise DriveError(
                    "Microsoft sign-in failed. Check the desktop application ID and reconnect."
                ) from None
        if self._cancel is not cancel or cancel.is_set():
            raise Cancelled("Microsoft sign-in cancelled.")
        self._access, self._refresh = access, refresh
        self._expiry = started + max(1, ttl - 60)

    def __call__(self, force=False):
        from .drive import DriveError

        if not self._access:
            raise DriveError("OneDrive is disconnected.")
        if force or time.monotonic() >= self._expiry:
            if not self._refresh:
                raise DriveError("Your Microsoft session expired. Reconnect in your browser.")
            self._exchange(grant_type="refresh_token", refresh_token=self._refresh)
        return self._access

    def identify(self, info):
        from .login import RemoteIdentity

        user = info.get("user") if isinstance(info, dict) else None
        key = user.get("permissionId") if isinstance(user, dict) else None
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_!-]{1,512}", key):
            raise UserError("OneDrive did not identify this drive. No offline files were opened.")
        # Graph can omit the email address. Scope local data to the drive ID
        # even when a personal and a work account share the same email.
        for field in ("emailAddress", "displayName"):
            name = user.get(field)
            if isinstance(name, str) and name.isprintable() and name.strip():
                break
        else:
            name = key
        return RemoteIdentity("onedrive", "onedrive:" + key, name.strip(), "OneDrive")

    def close(self):
        self._access = self._refresh = self._client_id = ""
        self._launch = self._cancel = None
        self._expiry = 0
