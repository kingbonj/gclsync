# SPDX-License-Identifier: GPL-3.0-or-later
"""Check credential scope, persisted public settings and retry invariants."""

from pathlib import Path
import hashlib
import base64
import os
import tempfile
import threading
import unittest
from types import SimpleNamespace
from urllib.parse import urlsplit, parse_qs
from unittest.mock import Mock, patch
from gclsync_app import preferences, network, providers
from gclsync_app.client import Client, UserError
from gclsync_app.login import Login, authorize


class PrefTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        fake = patch.dict(os.environ, {"XDG_CONFIG_HOME": folder.name})
        fake.start()
        self.addCleanup(fake.stop)
        self.client = Client(Mock(), threading.Event(), self.home / "data")
        self.addCleanup(self.client.disconnect)

    def test_view_preferences_isolated_from_credentials_and_other_services(self):
        self.assertEqual(preferences.load_view("google"), ("list", None))
        self.assertFalse(preferences.path().parent.exists())
        preferences.save_view("google", "grid", (178, 120, 52))
        self.assertEqual(preferences.load_view("google"), ("grid", (178, 120, 52)))
        self.assertEqual(preferences.load_view("dropbox"), ("list", None))
        saved = preferences.path().with_name("view-google.json")
        self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
        self.assertFalse(preferences.path().exists())
        with self.assertRaises(ValueError):
            preferences.save_view("../untrusted", "grid", (123, 98, 75))
        for value in ('{', '[]', '{"layout":"grid","widths":[1,true,3]}',
                      '{"layout":"grid","widths":[32000,120,52]}', 'a' * 1025):
            saved.write_text(value)
            self.assertEqual(preferences.load_view("google"), ("list", None))

    def test_defaults_and_six_variants(self):
        self.assertEqual(preferences.load().provider, "google")
        self.assertFalse(preferences.path().exists())
        for name in ("srcery", "gruvbox", "chromeos"):
            for dark in (True, False):
                expected = preferences.Options(
                    "nextcloud", name, dark, "https://nc.example.org/cloud", "alex"
                )
                preferences.save(expected)
                self.assertEqual(preferences.load(), expected)
                self.assertEqual(preferences.path().stat().st_mode & 0o777, 0o600)

    def test_old_settings_and_multiple_service_configuration(self):
        preferences.save(preferences.Options())
        preferences.path().write_text('{"provider":"dropbox","app_key":"examplekey"}')
        self.assertEqual(preferences.load().onedrive_client_id, "")
        options = preferences.Options(
            provider="onedrive", onedrive_client_id="11111111-2222-4333-8444-555555555555",
            google_auth="browser", google_client_file="/home/demo/client.json",
            app_key="examplekey", server="https://nextcloud.example.org", username="demo",
        )
        preferences.save(options)
        self.assertEqual(preferences.load(), options)
        with self.assertRaises(UserError):
            preferences.save(preferences.Options(provider="onedrive", onedrive_client_id="a secret"))
        self.assertEqual(preferences.load(), options)

    def test_rejects_unsafe_settings(self):
        for url in [
            "file:///tmp/nc",
            "http://example.org",
            "https://bob:pass@example.org",
            "https://example.org/../folder",
            "https://example.org?secret",
            "https://x/a%2fb",
        ]:
            with self.assertRaises(UserError):
                preferences.save(preferences.Options(provider="nextcloud", server=url, username="alex"))
        self.assertFalse(preferences.path().exists())
        preferences.save(preferences.Options())
        preferences.path().write_text('{"provider":"invalid","password":"do not keep"}')
        with self.assertRaises(UserError):
            preferences.load()

    def test_distinct_cloud_accounts_no_disk_credentials(self):
        locations = set()
        for key, cls in [("nextcloud", "Nextcloud"), ("dropbox", "Dropbox")]:
            api = Mock()
            api.about.return_value = {
                "user": {"permissionId": "123", "emailAddress": "alex@example.org"}
            }
            opt = preferences.Options(provider=key, server="https://example.org", username="alex")
            login = Login(opt, "secret-123")
            with patch.object(providers, cls, return_value=api):
                profile, _ = self.client.connect(login)
                self.assertEqual(profile["provider"], key)
                locations.add(self.client.local()[3])
            self.assertNotIn("secret-123", repr(login))
            self.client.disconnect()
            self.assertFalse(login.secret)
            self.assertNotIn("secret-123", (self.home / "data/accounts.json").read_text())
        self.assertEqual(len(locations), 2)

    def test_dropbox_code_proof_and_refresh(self):
        url, verifier = authorize("examplekey")
        parts = urlsplit(url)
        self.assertEqual(parts.netloc, "www.dropbox.com")
        query = parse_qs(parts.query)
        expected = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        )
        self.assertEqual(query["code_challenge"], [expected])
        self.assertNotIn(verifier, url)
        user = Login(preferences.Options(provider="dropbox", app_key="examplekey"), "code", verifier)
        reply = Mock()
        reply.status_code = 200
        reply.json.side_effect = [
            dict(access_token="short", refresh_token="refresh"),
            dict(access_token="longer"),
        ]
        from contextlib import nullcontext

        with patch.object(network, "request", side_effect=lambda *args, **kw: nullcontext(reply)) as req:
            self.assertEqual(user(), "short")
            self.assertEqual(user(), "short")
            self.assertEqual(req.call_count, 1)
            self.assertEqual(req.call_args.kwargs["data"]["code_verifier"], verifier)
            self.assertEqual(user(True), "longer")
            self.assertEqual(req.call_args.kwargs["data"]["refresh_token"], "refresh")
        user.close()
        self.assertFalse(user._refresh)
        self.assertFalse(user.verifier)
        with self.assertRaises(UserError):
            user()

    def test_retry_skips_confirmed_uploads(self):
        files = [self.home / "one", self.home / "two"]
        for p in files:
            p.write_text("example")
        send = Mock(side_effect=[{}, UserError("failed"), {}])
        self.client.api = SimpleNamespace(upload=send, list_files=Mock(return_value=[]), close=lambda: None)
        from gclsync_app.batch_upload import BatchUpload

        batch = BatchUpload(files, "root").scan(self.client)
        with self.assertRaises(UserError):
            batch.run(self.client)
        self.assertEqual(batch.uploaded, 1)
        batch.run(self.client)
        self.assertEqual([call.kwargs["name"] for call in send.call_args_list], ["one", "two", "two"])
        self.assertEqual(self.client.api.list_files.call_count, 2)
