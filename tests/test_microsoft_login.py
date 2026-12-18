# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline Microsoft sign-in checks. The only live socket is the local redirect."""

import base64
from concurrent.futures import ThreadPoolExecutor
import errno
import hashlib
from http.client import HTTPConnection
import json
from pathlib import Path
from queue import Queue
import socket
import subprocess
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

from gclsync_app import drive, loopback, network
from gclsync_app.client import Client, UserError, identity
from gclsync_app.microsoft_login import MicrosoftLogin, validate_client_id


CLIENT_ID = "01234567-89ab-cdef-0123-456789abcdef"
REDIRECT = "http://localhost:12345/"
FILES = "https://graph.microsoft.com/Files.ReadWrite"
TOKEN = {
    "access_token": "mock-access", "refresh_token": "mock-refresh",
    "token_type": "Bearer", "scope": "Files.ReadWrite", "expires_in": 3600,
}


def reply(body, status=200):
    response = MagicMock(status_code=status)
    response.json.return_value = body
    response.__enter__.return_value = response
    return response


class MicrosoftLoginTests(unittest.TestCase):
    def setUp(self):
        self.cancel = Event()
        self.web = Mock()
        self.login = MicrosoftLogin(CLIENT_ID, self.web)
        self.addCleanup(self.login.close)

    def redirect(self, launch, state, cancel, *, provider):
        self.assertEqual(provider, "Microsoft")
        self.assertIs(cancel, self.cancel)
        launch(REDIRECT)
        url = urlsplit(self.web.call_args.args[0])
        self.assertEqual((url.scheme, url.netloc, url.path), (
            "https", "login.microsoftonline.com", "/common/oauth2/v2.0/authorize",
        ))
        params = parse_qs(url.query, strict_parsing=True)
        self.assertEqual(params["client_id"], [CLIENT_ID])
        self.assertEqual(params["state"], [state])
        self.assertGreaterEqual(len(state), 40)
        self.assertEqual(params["scope"], [FILES + " offline_access"])
        self.assertEqual(params["prompt"], ["select_account"])
        self.assertEqual(params["redirect_uri"], [REDIRECT])
        self.assertEqual(params["response_type"], ["code"])
        self.assertEqual(params["response_mode"], ["query"])
        self.assertEqual(params["code_challenge_method"], ["S256"])
        self.assertNotIn("client_secret", params)
        self.assertNotIn("code_verifier", params)
        return "mock-code", REDIRECT

    def test_public_client_id_validation_needs_no_http_or_desktop_libraries(self):
        self.assertEqual(validate_client_id(" " + CLIENT_ID.upper() + " "), CLIENT_ID)
        for bad in (None, "", "00000000-0000-0000-0000-000000000000", CLIENT_ID + "/other",
                    "https://example.invalid", CLIENT_ID.replace("-", ""), "mock-secret"):
            with self.assertRaises(UserError) as failed:
                MicrosoftLogin(bad, self.web)
            self.assertNotIn("mock-", str(failed.exception))
        self.web.assert_not_called()
        subprocess.run([
            sys.executable, "-BS", "-c",
            "import sys; from gclsync_app.microsoft_login import validate_client_id; "
            "assert not {'requests', 'gi', 'gclsync_app.network'}.intersection(sys.modules)",
        ], check=True, cwd=Path(__file__).resolve().parents[1])

    def test_browser_pkce_token_exchange_refresh_rotation_and_close(self):
        self.web.assert_not_called()
        renewed = dict(TOKEN, scope=FILES, access_token="mock-fresh", refresh_token="mock-new")
        with (
            patch.object(loopback, "receive_code", side_effect=self.redirect) as receive,
            patch.object(network, "request", side_effect=[
                reply(TOKEN), reply(renewed), reply(dict(renewed, access_token="mock-last")),
            ]) as request,
        ):
            api = self.login.open(Mock(), self.cancel)
            self.addCleanup(api.close)
            self.assertEqual(self.login(), "mock-access")
            request.assert_called_once()
            first = request.call_args
            self.assertFalse(first.args[0].trust_env)
            self.assertFalse(first.kwargs["allow_redirects"])
            self.assertEqual(first.args[1:], (
                "POST", "https://login.microsoftonline.com/common/oauth2/v2.0/token", self.cancel,
            ))
            fields = first.kwargs["data"]
            self.assertEqual(fields["grant_type"], "authorization_code")
            self.assertEqual(fields["client_id"], CLIENT_ID)
            self.assertEqual(fields["redirect_uri"], REDIRECT)
            self.assertEqual(fields["code"], "mock-code")
            self.assertNotIn("client_secret", fields)
            verifier = fields["code_verifier"]
            self.assertTrue(43 <= len(verifier) <= 128)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
            url = self.web.call_args.args[0]
            self.assertEqual(parse_qs(urlsplit(url).query)["code_challenge"], [challenge.decode()])
            self.assertNotIn(verifier, url)
            self.login._expiry = 0
            self.assertEqual(self.login(), "mock-fresh")
            self.assertEqual(self.login(force=True), "mock-last")
            for call, token in zip(request.call_args_list[1:], ("mock-refresh", "mock-new")):
                self.assertEqual(call.kwargs["data"], {
                    "grant_type": "refresh_token", "client_id": CLIENT_ID,
                    "scope": FILES + " offline_access", "refresh_token": token,
                })
            self.web.assert_called_once()
            receive.assert_called_once()
        self.login.close()
        self.assertFalse(self.login._access or self.login._refresh or self.login._client_id)
        with self.assertRaisesRegex(drive.DriveError, "disconnected"):
            self.login()

    def test_expiry_without_refresh_never_relaunches_browser(self):
        data = dict(TOKEN)
        del data["refresh_token"]
        with (
            patch.object(loopback, "receive_code", side_effect=self.redirect),
            patch.object(network, "request", return_value=reply(data)) as request,
        ):
            api = self.login.open(Mock(), self.cancel)
            self.addCleanup(api.close)
            self.login._expiry = 0
            with self.assertRaisesRegex(drive.DriveError, "Reconnect"):
                self.login()
            request.assert_called_once()
            self.web.assert_called_once()

    def test_identity_only_uses_stable_drive_id(self):
        user = {"permissionId": "b!abc-123_xyz", "emailAddress": "a@example.invalid", "displayName": "A"}
        profile = identity(self.login.identify({"user": user}))
        self.assertEqual(profile["id"], "onedrive:b!abc-123_xyz")
        self.assertEqual(profile["provider"], "onedrive")
        self.assertEqual(profile["email"], user["emailAddress"])
        other = self.login.identify({"user": dict(user, permissionId="123ABC")})
        self.assertNotEqual(profile["id"], other.id)
        renamed = self.login.identify({"user": dict(user, emailAddress="")})
        self.assertEqual(renamed.id, profile["id"])
        self.assertEqual(renamed.identity, "A")
        for invalid in (None, {}, {"user": None}, {"user": {}}, {"user": dict(user, permissionId="../a")}):
            with self.assertRaises(UserError):
                self.login.identify(invalid)

    def test_graph_challenge_reconnects_without_touching_matching_google_profile(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        client = Client(Mock(), self.cancel, root)
        self.addCleanup(client.disconnect)
        google = {
            "provider": "google", "id": "google-browser:1234",
            "label": "Google Drive", "email": "a@example.invalid",
        }
        accounts = root / "accounts.json"
        accounts.write_text(json.dumps([google]))
        ms_drive = {
            "id": "1234", "name": "OneDrive", "quota": {"used": 12, "total": 120},
            "owner": {"user": {"email": google["email"], "displayName": "A"}},
        }
        with (
            patch.object(loopback, "receive_code", side_effect=self.redirect),
            patch.object(network, "request", side_effect=[
                reply(TOKEN), reply({}, 401), reply(dict(TOKEN, access_token="mock-new")), reply(ms_drive),
            ]) as request,
            patch("gclsync_app.goa.token_provider", side_effect=AssertionError("unexpected GOA sign-in")),
        ):
            profile, info = client.connect(self.login)
            self.assertEqual(profile["id"], "onedrive:1234")
            self.assertEqual(info["storageQuota"], {"usage": "12", "limit": "120"})
            self.assertEqual(client.local_accounts(), [profile, google])
            self.assertNotIn(CLIENT_ID, accounts.read_text())
            self.assertNotIn("mock-", accounts.read_text())
            for call, token in zip(request.call_args_list[1::2], ("mock-access", "mock-new")):
                self.assertEqual(call.args[1:3], ("GET", "https://graph.microsoft.com/v1.0/me/drive"))
                self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer " + token)
            self.assertEqual(request.call_count, 4)
            self.web.assert_called_once()
            with self.assertRaises(UserError):
                client.local("sync", profile=google)
        client.disconnect()
        self.assertFalse(self.login._access or self.login._refresh)

    def test_failed_or_unsafe_responses_do_not_expose_credentials(self):
        for body, status in (
            (TOKEN, 307), ({"error_description": "mock-secret"}, 400), ([], 200),
            (dict(TOKEN, scope="Files.Read"), 200), (dict(TOKEN, scope="Files.ReadWrite.All"), 200),
            (dict(TOKEN, scope="https://example.invalid/Files.ReadWrite"), 200),
            (dict(TOKEN, token_type="Basic"), 200), (dict(TOKEN, access_token="mock-\n"), 200),
            (dict(TOKEN, refresh_token="mock unsafe"), 200), (dict(TOKEN, expires_in=True), 200),
        ):
            login = MicrosoftLogin(CLIENT_ID, self.web)
            with (
                patch.object(loopback, "receive_code", side_effect=self.redirect),
                patch.object(network, "request", return_value=reply(body, status)) as request,
                self.assertRaises(drive.DriveError) as failed,
            ):
                login.open(Mock(), self.cancel)
            request.assert_called_once()
            self.assertNotIn("mock-", str(failed.exception))
            self.assertFalse(login._access or login._refresh)

    def test_cancel_ignores_late_browser_and_token_responses(self):
        def after_redirect(*args, **kwargs):
            self.cancel.set()
            return "mock-code", REDIRECT

        def after_exchange(*args, **kwargs):
            self.cancel.set()
            return reply(TOKEN)

        for redirect, expected_count in ((after_redirect, 0), (self.redirect, 1)):
            self.cancel.clear()
            login = MicrosoftLogin(CLIENT_ID, self.web)
            with (
                patch.object(loopback, "receive_code", side_effect=redirect),
                patch.object(network, "request", side_effect=after_exchange) as request,
                self.assertRaises(drive.Cancelled),
            ):
                login.open(Mock(), self.cancel)
            self.assertEqual(request.call_count, expected_count)
            self.assertFalse(login._access or login._refresh)

    def test_localhost_redirect_checks_host_and_state_then_closes(self):
        try:
            with socket.socket() as listener, socket.socket() as probe:
                listener.bind(("127.0.0.1", 0))
                listener.listen(1)
                probe.settimeout(1)
                probe.connect(listener.getsockname())
        except OSError as exc:
            if exc.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.EADDRNOTAVAIL):
                self.skipTest("loopback is disabled")
            raise
        launches = Queue()
        pool = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(pool.shutdown)
        self.addCleanup(self.cancel.set)
        for value in ("code=mock-code", "error=access_denied"):
            future = pool.submit(
                loopback.receive_code, launches.put, "mock-state", self.cancel, 5, provider="Microsoft"
            )
            uri = launches.get(timeout=2)
            port = urlsplit(uri).port
            self.assertEqual(uri, f"http://localhost:{port}/")
            for host, state, expected in (
                ("127.0.0.1", "mock-state", 400), ("localhost", "other", 400),
                ("localhost", "mock-state", 200),
            ):
                browser = HTTPConnection("127.0.0.1", port, timeout=2)
                try:
                    browser.request("GET", f"/?{value}&state={state}", headers={"Host": f"{host}:{port}"})
                    with browser.getresponse() as response:
                        self.assertEqual(response.status, expected)
                        self.assertEqual(response.getheader("Cache-Control"), "no-store")
                        self.assertNotIn(b"mock-", response.read())
                finally:
                    browser.close()
            if value.startswith("code="):
                self.assertEqual(future.result(timeout=2), ("mock-code", uri))
            else:
                with self.assertRaisesRegex(drive.Cancelled, "Microsoft"):
                    future.result(timeout=2)
            with self.assertRaises(ConnectionRefusedError):
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
