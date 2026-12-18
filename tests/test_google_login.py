# SPDX-License-Identifier: GPL-3.0-or-later
"""Google desktop sign-in contract. Use fixtures only, without contacting Google."""

import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

from gclsync_app import drive, goa, google_login as google, loopback, network, preferences, token_clock
from gclsync_app.client import Client, UserError, identity


CLIENT_ID = "12345-fixture.apps.googleusercontent.com"
USER = {"permissionId": "1001", "emailAddress": "alex@example.invalid"}
REDIRECT = "http://127.0.0.1:12345/"
TOKEN = {
    "access_token": "mock-access",
    "refresh_token": "mock-refresh",
    "token_type": "Bearer",
    "scope": "https://www.googleapis.com/auth/drive",
    "expires_in": 3600,
}


def reply(body, status=200):
    result = MagicMock(status_code=status)
    result.json.return_value = body
    result.__enter__.return_value = result
    return result


class BrowserTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for fixture in [
            patch.dict(os.environ, XDG_CONFIG_HOME=tmp.name),
            patch.object(google, "_SYSTEM", self.root / "admin.json"),
        ]:
            fixture.start()
            self.addCleanup(fixture.stop)
        self.path = self.root / "Desktop client.json"
        self.json = json.dumps({"installed": {
            "client_id": CLIENT_ID, "client_secret": "mock-secret",
            "token_uri": "https://untrusted.invalid/token",
            "auth_uri": "https://untrusted.invalid/authorize",
        }})
        self.path.write_text(self.json)
        self.cancel = Event()
        self.web = Mock()
        self.login = google.BrowserLogin(google.read_client(self.path), self.web)
        self.client = Client(Mock(), self.cancel, self.root / "data")
        self.addCleanup(self.client.disconnect)
        self.addCleanup(self.login.close)

    def redirect(self, launch, state, cancel):
        self.assertIs(self.cancel, cancel)
        launch(REDIRECT)
        parts = urlsplit(self.web.call_args.args[0])
        self.assertEqual((parts.scheme, parts.netloc, parts.path),
                         ("https", "accounts.google.com", "/o/oauth2/v2/auth"))
        params = parse_qs(parts.query, strict_parsing=True)
        self.assertEqual(params["state"], [state])
        self.assertGreaterEqual(len(state), 40)
        self.assertEqual(params["redirect_uri"], [REDIRECT])
        self.assertEqual(params["scope"], [TOKEN["scope"]])
        self.assertEqual(params["client_id"], [CLIENT_ID])
        self.assertEqual(params["response_type"], ["code"])
        self.assertEqual(params["code_challenge_method"], ["S256"])
        self.assertNotIn("mock-secret", parts.query)
        return "mock-code", REDIRECT

    def test_lazy_private_sign_in_refresh_and_close(self):
        self.web.assert_not_called()
        self.assertNotIn("mock-secret", repr(self.login._client))
        with (
            patch.object(loopback, "receive_code", side_effect=self.redirect) as receive,
            patch.object(network, "request", side_effect=[
                reply(TOKEN), reply({"user": USER}), reply(dict(TOKEN, access_token="renewed")),
            ]) as request,
            patch.object(goa, "accounts", side_effect=AssertionError("unexpected GOA discovery")),
            patch.object(goa, "token_provider", side_effect=AssertionError("unexpected GOA auth")),
        ):
            profile, _ = self.client.connect(self.login)
            self.assertEqual(profile["id"], "google-browser:1001")
            self.assertEqual(profile["provider"], "google")
            self.assertEqual(profile["email"], USER["emailAddress"])
            first, about = request.call_args_list
            self.assertFalse(first.args[0].trust_env)
            self.assertFalse(first.kwargs["allow_redirects"])
            self.assertEqual(first.args[1:3], ("POST", "https://oauth2.googleapis.com/token"))
            fields = first.kwargs["data"]
            self.assertEqual(fields["client_secret"], "mock-secret")
            self.assertEqual(fields["code"], "mock-code")
            self.assertEqual(fields["redirect_uri"], REDIRECT)
            url = self.web.call_args.args[0]
            verifier = fields["code_verifier"]
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
            self.assertEqual(parse_qs(urlsplit(url).query)["code_challenge"], [challenge.decode()])
            self.assertNotIn(verifier, url)
            self.assertEqual(about.args[2], drive.API + "/about")
            self.assertEqual(about.kwargs["headers"]["Authorization"], "Bearer mock-access")
            self.assertEqual(self.login(), "mock-access")
            self.assertEqual(request.call_count, 2)
            self.assertEqual(self.login(force=True), "renewed")
            refresh = request.call_args.kwargs["data"]
            self.assertEqual(refresh["refresh_token"], "mock-refresh")
            self.assertNotIn("code", refresh)
            self.web.assert_called_once()
            receive.assert_called_once()
        saved = (self.root / "data/accounts.json").read_text()
        self.assertNotRegex(saved, r"mock-|apps.googleusercontent|Desktop client")
        self.client.disconnect()
        self.assertFalse(self.login._access or self.login._refresh or self.login._client)
        with self.assertRaises(drive.DriveError):
            self.login()

    def test_profile_bound_to_drive_id_never_to_matching_goa_email(self):
        first = identity(self.login.identify({"user": USER}))
        changed_email = identity(self.login.identify({"user": dict(USER, emailAddress="new@a.invalid")}))
        second = identity(self.login.identify({"user": dict(USER, permissionId="2002")}))
        old = identity(goa.Account("1001", USER["emailAddress"], "Alex"))
        self.assertEqual(old["id"], "1001:alex@example.invalid")
        self.assertEqual(first["id"], changed_email["id"])
        self.assertEqual(len({old["id"], first["id"], second["id"]}), 3)
        self.client.account = self.login.identify({"user": USER})
        for other in (old, second):
            with self.assertRaises(UserError):
                self.client.local("sync", profile=other)
        for user in (None, {}, {"emailAddress": USER["emailAddress"]},
                     dict(USER, permissionId="../other"), dict(USER, emailAddress="")):
            with self.assertRaises(UserError):
                self.login.identify({"user": user})

    def test_default_configuration_selected_file_and_settings_migration(self):
        self.assertIsNone(google.read_client())
        google._SYSTEM.write_text(self.json)
        self.assertEqual(google.read_client().client_id, CLIENT_ID)
        default = preferences.path().with_name("google-client.json")
        default.parent.mkdir()
        default.write_text(self.json.replace("12345", "67890"))
        self.assertTrue(google.read_client().client_id.startswith("67890"))
        self.assertEqual(google.read_client(self.path).client_id, CLIENT_ID)
        preferences.path().write_text('{"provider":"google","theme":"srcery","dark":false}')
        self.assertEqual(preferences.load().google_auth, "auto")
        options = preferences.Options(google_auth="browser", google_client_file=str(self.path))
        preferences.save(options)
        self.assertEqual(preferences.load(), options)
        self.assertNotIn("mock-secret", preferences.path().read_text())
        for invalid in ("ftp://example.invalid/app", "/tmp/../untrusted", "relative"):
            with self.assertRaises(UserError):
                preferences.Options(google_client_file=invalid).validate()
        with self.assertRaises(UserError):
            preferences.Options(google_auth="other").validate()

    def test_reject_web_clients_nonlocal_paths_malformed_or_unsafe_input(self):
        for bad in ("{", "null", "{}", " " * 65537, self.json.replace("installed", "web"),
                    self.json.replace("googleusercontent.com", "googleusercontent.com.evil"),
                    self.json.replace("mock-secret", "bad key")):
            self.path.write_text(bad)
            with self.assertRaises(UserError) as error:
                google.read_client(self.path)
            self.assertNotIn("mock-secret", str(error.exception))
        link = self.root / "alias"
        link.symlink_to(self.path)
        fifo = self.root / "pipe"
        os.mkfifo(fifo)
        self.path.write_text(self.json)
        for invalid in (link, fifo, self.root / "missing", "/run/user/1000/gvfs/test", "relative"):
            with self.assertRaises(UserError):
                google.read_client(invalid)
        self.web.assert_not_called()

    def test_expiry_without_refresh_never_reopens_the_browser(self):
        token = dict(TOKEN)
        del token["refresh_token"]
        with (
            patch.object(loopback, "receive_code", side_effect=self.redirect),
            patch.object(network, "request", return_value=reply(token)) as request,
        ):
            api = self.login.open(Mock(), self.cancel)
            self.addCleanup(api.close)
            self.login._expiry = 0
            with self.assertRaisesRegex(drive.DriveError, "Reconnect"):
                self.login()
            request.assert_called_once()
            self.web.assert_called_once()

    def test_expired_token_refreshes_only_when_used(self):
        with (
            patch.object(loopback, "receive_code", side_effect=self.redirect),
            patch.object(network, "request", side_effect=[
                reply(TOKEN), reply(dict(TOKEN, access_token="fresh", refresh_token="rotated")),
            ]) as request,
        ):
            api = self.login.open(Mock(), self.cancel)
            self.addCleanup(api.close)
            self.login._expiry = 0
            request.assert_called_once()
            self.assertEqual(self.login(), "fresh")
            self.assertEqual(self.login._refresh, "rotated")
            self.assertEqual(request.call_count, 2)

    def test_repeated_lazy_refresh_after_sleep_without_refresh_token_rotation(self):
        renewed = dict(TOKEN)
        del renewed["refresh_token"]
        with (
            patch.object(token_clock, "now", return_value=100) as now,
            patch.object(loopback, "receive_code", side_effect=self.redirect) as receive,
            patch.object(network, "request", side_effect=[
                reply(TOKEN), reply(dict(renewed, access_token="next")),
                reply(dict(renewed, access_token="later")),
            ]) as request,
        ):
            api = self.login.open(Mock(), self.cancel)
            self.addCleanup(api.close)
            now.return_value += 3600 - 61
            self.assertEqual(self.login(), "mock-access")
            now.return_value += 1
            request.assert_called_once()
            self.assertEqual(self.login(), "next")
            now.return_value += 7200
            self.assertEqual(request.call_count, 2)
            self.assertEqual(self.login(), "later")
            self.assertEqual(self.login(), "later")
            self.assertEqual(request.call_count, 3)
            for call in request.call_args_list[1:]:
                fields = call.kwargs["data"]
                self.assertEqual(fields["grant_type"], "refresh_token")
                self.assertEqual(fields["refresh_token"], "mock-refresh")
            receive.assert_called_once()
            self.web.assert_called_once()

    def test_failed_forced_refresh_retries_without_sending_rejected_token_or_reopening_browser(self):
        with (
            patch.object(loopback, "receive_code", side_effect=self.redirect),
            patch.object(network, "request", side_effect=[
                reply(TOKEN), reply({"error": "mock-secret"}, 503),
                google.requests.Timeout("mock-secret"), reply({"error": "mock-secret"}, 429),
                reply(dict(TOKEN, access_token="recovered")),
            ]) as request,
        ):
            api = self.login.open(Mock(), self.cancel)
            self.addCleanup(api.close)
            for force in (True, False, False):
                with self.assertRaisesRegex(drive.DriveError, "retry") as error:
                    self.login(force=force)
                self.assertNotRegex(str(error.exception), "mock-|reconnect")
            self.assertEqual(self.login(), "recovered")
            self.assertEqual(request.call_count, 5)
            self.web.assert_called_once()

    def test_bad_token_responses_are_safe_and_create_no_profiles(self):
        for body, status in [
            (TOKEN, 302), ({"error": "mock-secret"}, 400), ([], 200),
            (dict(TOKEN, scope="email"), 200), (dict(TOKEN, expires_in=0), 200),
            (dict(TOKEN, access_token="mistake\n"), 200), (dict(TOKEN, token_type="other"), 200),
        ]:
            login = google.BrowserLogin(google.read_client(self.path), self.web)
            with (
                patch.object(loopback, "receive_code", side_effect=self.redirect),
                patch.object(network, "request", return_value=reply(body, status)) as request,
                self.assertRaises(drive.DriveError) as error,
            ):
                self.client.connect(login)
            request.assert_called_once()
            self.assertNotIn("mock-", str(error.exception))
            self.assertFalse(self.client.account or self.client.api or login._client)
            self.assertFalse(self.client.base.exists())

    def test_cancellation_before_exchange_sends_no_request(self):
        def cancel_after_response(*args):
            self.cancel.set()
            return "mock-code", REDIRECT

        with (
            patch.object(loopback, "receive_code", side_effect=cancel_after_response),
            patch.object(network, "request") as request,
            self.assertRaises(drive.Cancelled),
        ):
            self.client.connect(self.login)
        request.assert_not_called()
        self.assertFalse(self.client.base.exists())
        self.assertFalse(self.login._client)
