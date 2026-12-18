# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-connection credentials. Neither codes nor refresh tokens go to disk."""

from dataclasses import dataclass, field
import base64
import hashlib
import secrets
import time
from urllib.parse import urlencode

from .client import UserError
from .preferences import Options


def authorize(app_key):
    """Dropbox's no-redirect PKCE flow displays a code in the user's browser."""
    verifier = secrets.token_urlsafe(64)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode()
    )
    query = urlencode(
        dict(
            client_id=app_key,
            response_type="code",
            token_access_type="offline",
            code_challenge_method="S256",
            code_challenge=challenge,
        )
    )
    return "https://www.dropbox.com/oauth2/authorize?" + query, verifier


@dataclass(frozen=True)
class RemoteIdentity:
    provider: str
    id: str
    identity: str
    label: str


@dataclass
class Login:
    options: Options
    secret: str = field(repr=False)
    verifier: str = field(default="", repr=False)
    _refresh: str = field(default="", repr=False)
    _expiry: float = 0
    cancel: object = None

    def _exchange(self):
        import requests
        from . import network

        data = {"client_id": self.options.app_key}
        if self._refresh:
            data.update(grant_type="refresh_token", refresh_token=self._refresh)
        elif self.verifier:
            data.update(grant_type="authorization_code", code=self.secret, code_verifier=self.verifier)
        else:
            raise UserError("The Dropbox session expired. Disconnect and sign in again.")
        with requests.Session() as session:
            session.trust_env = False
            try:
                with network.request(
                    session,
                    "POST",
                    "https://api.dropboxapi.com/oauth2/token",
                    self.cancel,
                    data=data,
                    timeout=(8, 20),
                ) as reply:
                    if reply.status_code != 200:
                        raise ValueError
                    body = reply.json()
                    token = body["access_token"]
                    if not token or not isinstance(token, str) or any(c.isspace() for c in token):
                        raise ValueError
                    self._expiry = time.monotonic() + max(0, int(body.get("expires_in", 14400)) - 60)
                    self._refresh = body.get("refresh_token") or self._refresh
                    self.secret = token
                    self.verifier = ""
            except (requests.RequestException, TypeError, ValueError, KeyError):
                raise UserError(
                    "Dropbox sign-in failed. Check the app key and authorize again."
                ) from None

    def __call__(self, force=False):
        if not self.secret:
            raise UserError("The session is closed.")
        if self.options.provider == "dropbox" and (
            force or self.verifier or (self._expiry and time.monotonic() >= self._expiry)
        ):
            self._exchange()
        return self.secret

    def close(self):
        self.secret = self.verifier = self._refresh = ""
        self.cancel = None
        self._expiry = 0

    def open(self, progress, cancel):
        from .providers import Nextcloud, Dropbox

        self.cancel = cancel
        if self.options.provider == "nextcloud":
            return Nextcloud(self.options.server, self.options.username, self, progress, cancel)
        if self.options.provider == "dropbox":
            return Dropbox(self, progress, cancel)
        raise UserError("Choose a supported provider.")

    def identify(self, info):
        provider = self.options.provider
        user = info.get("user", {})
        key = user.get("permissionId")
        if not key:
            raise UserError("The provider did not identify this account. No offline files were opened.")
        # Remote user identity stays stable when the display name or email changes.
        return RemoteIdentity(
            provider,
            provider + ":" + str(key),
            user.get("emailAddress") or self.options.username or str(key),
            user.get("displayName") or self.options.label,
        )
