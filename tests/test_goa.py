# SPDX-License-Identifier: GPL-3.0-or-later
"""Private GOA and local-only launcher tests. No live account or network."""

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from gclsync_app import goa


EMAIL = "alex+work@example.invalid"
ACCOUNT = goa.Account("acct_1", EMAIL, "Alex")


def entry(key="acct_1", email=EMAIL):
    return f"/org/gnome/OnlineAccounts/Accounts/{key}", {
        "org.gnome.OnlineAccounts.Account": {
            "Id": key,
            "Identity": email,
            "PresentationIdentity": "Alex",
            "ProviderType": "google",
            "FilesDisabled": True,
            "AttentionNeeded": False,
        },
        "org.gnome.OnlineAccounts.OAuth2Based": {},
    }


class AccountTests(unittest.TestCase):
    def test_no_desktop_activity_while_disabled(self):
        with patch.object(goa, "_gio") as gio:
            token = goa.token_provider(ACCOUNT)
            token.close()
            with self.assertRaises(goa.GoaError):
                token()
            gio.assert_not_called()

    def test_only_google_oauth_accounts_and_no_token_lookup(self):
        entries = dict([entry()] + [entry(f"a{i}") for i in range(4)])
        _, local, missing, invalid, unsafe = entries.values()
        local[goa._BASE]["ProviderType"] = "owncloud"
        missing.pop(goa._OAUTH)
        invalid[goa._BASE]["Identity"] = "not-an-email"
        unsafe[goa._BASE]["Id"] = "../../unsafe"
        with patch.object(goa, "_call", return_value=(entries,)) as dbus:
            self.assertEqual(goa.accounts(), [ACCOUNT])
            dbus.assert_called_once_with(
                "/org/gnome/OnlineAccounts",
                "org.freedesktop.DBus.ObjectManager",
                "GetManagedObjects",
                "(a{oa{sa{sv}}})",
            )

    def test_files_setting_is_advisory_and_remote_location_is_never_read(self):
        path, props = entry()
        props[goa._FILES] = Mock()
        props[goa._BASE]["FilesDisabled"] = False
        with (
            patch.object(goa, "_call", return_value=({path: props},)),
            patch.object(goa, "_launch") as launch,
        ):
            (account,) = goa.accounts()
            self.assertTrue(account.files_enabled)
            self.assertFalse(hasattr(account, "uri"))
            self.assertEqual(props[goa._FILES].mock_calls, [])
            launch.assert_not_called()
            props[goa._BASE]["FilesDisabled"] = True
            self.assertEqual(goa.accounts(), [ACCOUNT])
            props.pop(goa._FILES)
            self.assertEqual(goa.accounts(), [ACCOUNT])

    def test_token_with_files_disabled_and_no_file_service(self):
        with patch.object(goa, "_call", side_effect=[(dict([entry()]),), ("fixture", 0)]) as calls:
            token = goa.token_provider(ACCOUNT)
            self.assertEqual(token(), "fixture")
            self.assertIsNone(token._token)
            self.assertEqual(
                [c.args[2] for c in calls.call_args_list], ["GetManagedObjects", "GetAccessToken"]
            )
            self.assertNotIn("fixture", repr(token))

    def test_token_cached_only_in_memory_rotated_and_revoked(self):
        records = (dict([entry()]),)
        with patch.object(
            goa,
            "_call",
            side_effect=[
                records,
                ("first", 3600),
                records,
                (10,),
                ("second", 0),
                records,
                ("next", 3600),
            ],
        ) as dbus:
            token = goa.token_provider(ACCOUNT)
            self.assertEqual(token(), "first")
            self.assertEqual(token(), "first")
            self.assertEqual(dbus.call_count, 2)
            self.assertEqual(token(force=True), "second")
            self.assertEqual(token(), "next")
            token.close()
            self.assertIsNone(token._token)
            with self.assertRaises(goa.GoaError):
                token()
            self.assertEqual(
                [c.args[2] for c in dbus.call_args_list],
                [
                    "GetManagedObjects",
                    "GetAccessToken",
                    "GetManagedObjects",
                    "EnsureCredentials",
                    "GetAccessToken",
                    "GetManagedObjects",
                    "GetAccessToken",
                ],
            )
            self.assertEqual(
                dbus.call_args_list[-1].args[:2],
                ("/org/gnome/OnlineAccounts/Accounts/acct_1", "org.gnome.OnlineAccounts.OAuth2Based"),
            )

    def test_changed_or_disconnected_account_is_rejected(self):
        bad = entry()
        bad[1][goa._BASE]["AttentionNeeded"] = True
        for rows in [[], [bad], [entry(email="other@example.invalid")], [entry("acct_2")]]:
            with patch.object(goa, "_call", return_value=(dict(rows),)) as dbus:
                with self.assertRaises(goa.GoaError):
                    goa.token_provider(ACCOUNT)()
                self.assertEqual(dbus.call_count, 1)

    def test_no_dbus_error_text_in_user_message(self):
        mock = Mock()
        mock.bus_get_sync.side_effect = RuntimeError("private test text")
        with patch.object(goa, "_gio", return_value=(mock, SimpleNamespace(Error=RuntimeError))):
            with self.assertRaises(goa.GoaError) as error:
                goa._call("any", goa._OAUTH, "GetAccessToken", "(si)")
            self.assertNotIn("private test text", str(error.exception))

    def test_nemo_is_invoked_only_for_local_folders(self):
        with (
            tempfile.TemporaryDirectory(prefix="gclsync--") as path,
            patch.object(goa, "_launch") as launch,
        ):
            directory = Path(path) / "space #;$(example)"
            directory.mkdir()
            goa.open_path(directory)
            launch.assert_called_once_with("nemo", str(directory))
            with self.assertRaises(goa.GoaError):
                goa.open_path(directory / "missing")
        with (
            patch.object(goa.shutil, "which", return_value="/usr/bin/stub"),
            patch.object(goa, "_launch") as launch,
        ):
            goa.open_accounts()
            launch.assert_called_once_with("gnome-online-accounts-gtk")

    def test_never_pass_network_locations_or_aliases_to_nemo(self):
        with patch.object(goa, "_launch") as launch, tempfile.TemporaryDirectory() as path:
            alias = Path(path) / "link"
            alias.symlink_to(path, target_is_directory=True)
            for location in (
                "google-drive://person@example.invalid/",
                "smb://server/share",
                "file:///home/user",
                "//server/share",
                "/run/user/1000/gvfs",
                "/run/user/1000/gvfs/anything",
                str(alias),
                alias / "child",
                Path(path) / "..",
                "relative",
            ):
                with self.subTest(path=str(location)), self.assertRaises(goa.GoaError):
                    goa.open_path(location)
            launch.assert_not_called()

    def test_no_implicit_backend_or_bus_when_opening_local_folder(self):
        with patch.object(goa, "_call") as call, patch.object(goa, "_launch") as launch:
            with tempfile.TemporaryDirectory() as path:
                goa.open_path(Path(path))
                launch.assert_called_once_with("nemo", path)
            call.assert_not_called()

    def test_missing_nemo_is_safe_and_no_other_app_opens(self):
        with patch.object(goa.shutil, "which", return_value=None), patch.object(goa, "_gio") as gio:
            with tempfile.TemporaryDirectory() as path, self.assertRaisesRegex(goa.GoaError, "nemo"):
                goa.open_path(Path(path))
            gio.assert_not_called()


if __name__ == "__main__":
    unittest.main()
