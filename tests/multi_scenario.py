# SPDX-License-Identifier: GPL-3.0-or-later
"""Run in a disposable graphical session with its own bus. No live clouds."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import traceback
from unittest.mock import patch

from desktop_scenario import DemoDrive, Gclsync, Gio, GLib, Gtk, goa, drive, legacy
from gclsync_app import preferences, providers
from gclsync_app.microsoft_login import MicrosoftLogin
from gclsync_app.onedrive import OneDrive
from gclsync_app.settings import Settings

CLIENT = "11111111-2222-4333-8444-555555555555"


def run(snapshot=lambda *_: None):
    with TemporaryDirectory() as tmp, patch.dict(
        os.environ, XDG_CONFIG_HOME=tmp, XDG_DATA_HOME=tmp, XDG_STATE_HOME=tmp, XDG_RUNTIME_DIR=tmp
    ):
        google, microsoft = DemoDrive(), DemoDrive()
        microsoft.features = OneDrive.features
        microsoft.about = lambda: {
            "user": {"permissionId": "drive-01", "emailAddress": "demo@example.org"},
            "storageQuota": {"usage": "1120000000", "limit": "5000000000"},
        }
        # Same email, item ID and file name. Only the owning service may see its bytes.
        key = microsoft.text["id"]
        microsoft.edit(key, b"one")
        for item in microsoft.objects.values():
            if item["mimeType"].startswith(drive.GOOGLE) and item["mimeType"] != drive.FOLDER:
                item["mimeType"] = "application/pdf"
                item["name"] += ".pdf"
            item.pop("starred", None)
            item["capabilities"] = {"canCopy": False}
        account = goa.Account("test", "demo@example.org", "Demo account")
        errors = []
        app = Gclsync(tray_only=True)

        def save(dialog):
            GLib.timeout_add(30, lambda: dialog.response(Gtk.ResponseType.OK))
            dialog.run_settings()

        def steps():
            yield 300
            app.present_window()
            assert not app.connected and len(app.sessions) == 1
            assert not sign_in.called and not discover.called
            app.log("Google-only activity")
            dialog = Settings(app)
            dialog.services["onedrive"].clicked()
            assert dialog.microsoft.get_parent().get_visible()
            dialog.microsoft.set_text(CLIENT)
            save(dialog)
            assert app.options.provider == preferences.load().provider == "onedrive"
            assert not app.events
            assert not app.connected and not sign_in.called and not discover.called
            app.win.start.clicked()
            yield 350
            assert app.connected and not app.error and not discover.called, app.error
            assert app.client.api is microsoft and microsoft.calls == [("list", "root")]
            assert len(app.sessions) == 1 and sign_in.call_count == 1
            assert not app.win.nav["trash"].get_visible()
            assert "Make a copy…" not in dict(row for row in app.file_actions(app.items[0]) if row)
            print("PASS OneDrive alone, no Google discovery or content fetch")
            snapshot(app, "onedrive")
            other = dict(app.service_entries())["Google Drive"]()
            assert app.open_service("google") is other and other.host.get_application() is app
            host = app.host
            assert other.host is host and host.current is other.win
            assert host.notebook.get_n_pages() == 2
            assert len(app.sessions) == 2 and not other.connected and not discover.called
            assert other.client is not app.client and other.cancel is not app.cancel
            dialog = Settings(other)
            dialog.default.set_active(True)
            dialog.tiles["gruvbox", True].clicked()
            save(dialog)
            assert preferences.load().provider == "google" and app.options.provider == "onedrive"
            assert preferences.load().onedrive_client_id == CLIENT
            assert app.theme == other.theme == "gruvbox"
            other.win.power.set_active(True)
            yield 400
            assert other.connected and other.client.api is google and google.calls == [("list", "root")]
            assert "Google Drive · Idle" in app._tray_tooltip() and "OneDrive · Idle" in app._tray_tooltip()
            assert len(app.client.local_accounts()) == 2 and app.folder != other.folder
            assert host.current is other.win and host.get_visible()
            assert other.win.controls.get_toplevel() is host and app.win.controls.get_parent() is None
            snapshot(app, "tabs")
            print("PASS two connected tabs, one tray, independent login and saved first service")
            page = other.win
            rows = page.rows.get_children()
            token = other.client.token
            page.query.set_text("Unsubmitted search")
            host.move_page(page)
            yield 250
            detached = other.host
            assert detached is not host and detached.current is page and host.current is app.win
            assert all(s.win.controls.get_toplevel() is s.host for s in (other, app))
            dialog = Settings(other)
            assert dialog.get_transient_for() is detached
            dialog.destroy()
            snapshot(app, "together")
            yield 350
            detached.move_page(page, host)
            yield 120
            assert detached not in app.get_windows() and host.current is page
            assert page.query.get_text() == "Unsubmitted search" and page.rows.get_children() == rows
            assert other.client.token is token and google.calls == [("list", "root")]
            assert discover.call_count == sign_in.call_count == 1
            page.query.set_text("")
            print("PASS detach and rejoin preserve the page, folder, search, login and controls")
            app.local_work("pin", microsoft.text)
            other.local_work("pin", google.text)
            yield 200
            first, second = [Path(s.pins[key]["path"]) for s in (app, other)]
            assert first.read_bytes() == b"one" and second.read_bytes() == b"first" and first != second
            assert app._monitors and other._monitors
            first.write_bytes(b"OneDrive edit")
            second.write_bytes(b"Google edit")
            yield 3000
            assert microsoft.contents[key] == b"OneDrive edit" and google.contents[key] == b"Google edit"
            assert all(api.calls.count(("upload", key)) == 1 for api in (google, microsoft))
            print("PASS same-name offline copies, concurrent transfers and edits remain separate")
            app.open_nemo()
            other.open_nemo()
            yield 200
            roots = [s.client.explorer.root for s in (app, other)]
            refs = [next(path.glob("*/*Release notes*")) for path in roots]
            with patch.object(other, "from_nemo") as from_google, patch.object(app, "from_nemo") as from_ms:
                app.do_open([Gio.File.new_for_path(str(refs[1]))], 1, "")
                from_google.assert_called_once()
                from_ms.assert_not_called()
                app.do_open([Gio.File.new_for_path(str(refs[0]))], 1, "")
                from_ms.assert_called_once()
            print("PASS each file manager reference reaches only its owning service")
            gate = threading.Event()
            other.submit("Uploading test", lambda: other.cancel.wait(5), retry="upload")
            app.submit("Downloading test", lambda: gate.wait(5))
            yield -120
            assert app.busy and other.busy and "Uploading test" in app._tray_tooltip()
            app.open_service("google", separate=True)
            assert other.host is not host and host.current is app.win
            other.host.move_page(other.win, host)
            other.win.close_button.clicked()
            assert other.host is None and other.busy and not other.cancel.is_set()
            assert host.current is app.win and app.connected
            assert app.open_service("google", target=host) is other and other.win is page
            assert host.current is page and other.busy and other.client.token is token
            print("PASS moving, hiding and restoring a busy tab leaves both jobs running")
            if app.tray:
                row = next(w for w in app.tray_menu.get_children() if (w.get_label() or "").startswith("Google Drive"))
                cancel = next(w for w in row.get_submenu().get_children() if w.get_label() == "Cancel task")
                cancel.activate()
            else:
                other.cancel_task()
            yield -240
            assert other.cancel.is_set() or other.retries
            assert app.busy and not app.cancel.is_set() and not app.retries
            gate.set()
            yield 150
            assert other.retries and not app.retries
            other.disable()
            yield 150
            assert not other.connected and not other._monitors and google.closed
            assert app.connected and app._monitors and not microsoft.closed and not app._rotation_source
            assert refs[0].exists() and not refs[1].exists()
            other.goto("offline")
            yield 100
            assert Path(other.pins[key]["path"]) == second and not other.connected
            print("PASS cancellation, retry, disconnect and offline access remain independent")
            other.enable()
            yield 250
            assert other.connected and not other.error
            third, fourth = app.open_service("dropbox"), app.open_service("nextcloud")
            assert not third.connected and not fourth.connected
            dialog = Settings(fourth)
            dialog.server.set_text("https://cloud.example.org")
            dialog.user.set_text("demo")
            save(dialog)
            assert not third.busy and not fourth.busy and len(app.sessions) == 4
            assert preferences.load().provider == "google" and app.connected and other.connected
            assert all(s.host is host for s in app.sessions) and host.notebook.get_n_pages() == 4
            extra = [DemoDrive(), DemoDrive()]
            for remote, cls in zip(extra, (providers.Dropbox, providers.Nextcloud)):
                remote.features = cls.features
                remote.server = "https://cloud.example.org"
                remote.about = microsoft.about
            with (
                patch.object(providers, "Dropbox", return_value=extra[0]),
                patch.object(providers, "Nextcloud", return_value=extra[1]),
                patch.object(third, "_dialog", return_value="temporary-test-value"),
                patch.object(fourth, "_dialog", return_value="temporary-test-value"),
            ):
                third.enable()
                fourth.enable()
                yield 200
            assert all(s.connected and not s.error for s in app.sessions), [s.error for s in app.sessions]
            assert len({s.folder for s in app.sessions}) == len(app.client.local_accounts()) == 4
            assert all(remote.calls == [("list", "root")] for remote in extra)
            print("PASS all four providers active with four separate profiles and metadata-only listing")
            snapshot(app, "four-tabs")
            other.shutdown()

        iterator = steps()

        def advance(allow_busy=False):
            try:
                if not allow_busy and any(s.busy for s in app.sessions):
                    GLib.timeout_add(30, advance)
                else:
                    delay = next(iterator)
                    GLib.timeout_add(abs(delay), advance, delay < 0)
            except StopIteration:
                pass
            except BaseException:
                errors.append(traceback.format_exc())
                app.quit()
            return False

        def timeout():
            errors.append("Timed out " + repr([(s.status, s.error) for s in app.sessions]))
            app.quit()
            return False

        with (
            patch.object(legacy, "inspect", return_value=[]),
            patch.object(goa, "accounts", return_value=[account]) as discover,
            patch.object(goa, "token_provider", return_value=lambda *_: "test"),
            patch.object(drive, "Drive", return_value=google),
            patch.object(MicrosoftLogin, "open", return_value=microsoft) as sign_in,
            patch.object(goa, "open_path"),
        ):
            GLib.timeout_add(60, advance)
            GLib.timeout_add_seconds(28, timeout)
            app.run(["gclsync"])
        if errors:
            raise AssertionError("\n".join(errors))
        assert microsoft.closed and google.closed and not app._rotation_source
        assert all(not (s.client.token or s.connected or s._monitors or s.busy) for s in app.sessions)
        print("PASS shutdown from a secondary tab releases all services")


if __name__ == "__main__":
    run()
