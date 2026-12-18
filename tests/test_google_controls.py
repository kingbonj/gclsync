# SPDX-License-Identifier: GPL-3.0-or-later
"""Sign-in selection and cancellation on the real GTK worker/main-loop boundary."""

from dataclasses import replace
import os
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

from gclsync_app import goa, drive


@unittest.skipUnless(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"), "needs GTK")
class GoogleControls(unittest.TestCase):
    def setUp(self):
        try:
            import gi

            gi.require_version("Gtk", "3.0")
            from gi.repository import GLib, Gtk
        except (ImportError, ValueError):
            self.skipTest("requires GTK 3")
        if not Gtk.init_check()[0]:
            self.skipTest("GTK cannot open this display")
        from gclsync_app.app import Gclsync

        self.GLib, self.Gtk = GLib, Gtk
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, XDG_CONFIG_HOME=tmp.name, XDG_STATE_HOME=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.a = Gclsync(True)
        self.a.client.discover = Mock(return_value=[])
        self.a._connect = Mock()
        self.a._browser_login = Mock()

    def wait(self):
        context = self.GLib.MainContext.default()
        deadline = time.monotonic() + 4
        while self.a.busy and time.monotonic() < deadline:
            context.iteration(False)
            time.sleep(0.01)
        self.assertFalse(self.a.busy)

    def test_auto_missing_service(self):
        self.a.client.discover.side_effect = goa.GoaError("unavailable")
        self.a.enable()
        self.wait()
        self.a._browser_login.assert_called_once_with()
        self.a._connect.assert_not_called()

    def test_auto_without_google_account(self):
        self.a.enable()
        self.wait()
        self.a._browser_login.assert_called_once_with()
        self.a._connect.assert_not_called()

    def test_auto_keeps_existing_desktop_login(self):
        account = goa.Account("123", "alex@example.invalid", "Alex")
        self.a.client.discover.return_value = [account]
        self.a.enable()
        self.wait()
        self.a._connect.assert_called_once_with(account)
        self.a._browser_login.assert_not_called()

    def test_explicit_browser_skips_discovery(self):
        self.a.options = replace(self.a.options, google_auth="browser")
        self.a.enable()
        self.a._browser_login.assert_called_once_with()
        self.a.client.discover.assert_not_called()

    def test_browser_shortcut_skips_discovery(self):
        self.a.enable(browser=True)
        self.a._browser_login.assert_called_once_with()
        self.a.client.discover.assert_not_called()

    def test_explicit_online_accounts_does_not_switch(self):
        self.a.options = replace(self.a.options, google_auth="goa")
        self.a.enable()
        self.wait()
        self.a._browser_login.assert_not_called()
        self.assertFalse(self.a.connecting)
        self.assertIn("Web browser", self.a.error)

    def test_website_only_uses_plain_browser_url_without_signing_in(self):
        with patch.object(self.a, "_launch") as launch:
            rows = dict(row for row in self.a.account_actions() if row)
            rows["Open Drive website (no sync)"]()
            launch.assert_called_once_with("https://drive.google.com/")
        self.a.client.discover.assert_not_called()
        self.a._browser_login.assert_not_called()
        self.a._connect.assert_not_called()
        self.assertFalse(self.a.connected or self.a.connecting or self.a.busy)
        for provider in ("dropbox", "nextcloud"):
            self.a.options = replace(self.a.options, provider=provider)
            rows = dict(row for row in self.a.account_actions() if row)
            self.assertNotIn("Open Drive website (no sync)", rows)
            self.assertNotIn("GNOME Online Accounts…", rows)

    def test_setup_help_describes_both_methods_and_stays_local(self):
        from gclsync_app.settings import Settings

        dlg = Settings(self.a)
        self.addCleanup(dlg.destroy)
        self.assertIn("GNOME Online Accounts", dlg.hint.get_text())
        for mode in ("goa", "auto", "browser"):
            dlg.sign_in.set_active_id(mode)
            self.assertTrue(dlg.sign_in_row.get_visible())
            self.assertEqual(dlg.client_row.get_visible(), mode != "goa")
        self.assertIn("your own", dlg.hint.get_text())

        def close(dialog):
            text = dialog.get_property("secondary-text")
            self.assertIn("gnome-online-accounts-gtk", text)
            self.assertIn("no Google Cloud project", text)
            self.assertIn("Website only", text)
            return self.Gtk.ResponseType.CLOSE

        with patch.object(self.a, "_run_modal", side_effect=close) as modal, patch.object(
            self.a, "_launch"
        ) as launch:
            dlg.client_help()
            modal.assert_called_once()
            launch.assert_not_called()
        self.a.client.discover.assert_not_called()
        self.a._browser_login.assert_not_called()
        self.assertFalse(self.a.connected or self.a.connecting or self.a.busy)

    def test_superseded_request_never_launches_browser(self):
        self.a.connecting = True

        def supersede(launch):
            self.a.generation += 1
            launch()

        with (
            patch.object(self.GLib, "idle_add", side_effect=supersede),
            patch.object(self.Gtk, "show_uri_on_window") as launch,
            self.assertRaises(drive.Cancelled),
        ):
            self.a._launch_sign_in("https://example.invalid")
        launch.assert_not_called()
