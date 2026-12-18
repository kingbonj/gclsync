# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise Gclsync with GTK and a fake Drive. Use an isolated graphical D-Bus session."""

from pathlib import Path
import os, time, traceback, tempfile
from unittest.mock import patch
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib, Gio
from gclsync_app.app import Gclsync
from gclsync_app import drive, goa, legacy
from gclsync_app.client import Client
from test_offline import FakeDrive


class DemoDrive(FakeDrive):
    def __init__(self):
        super().__init__()
        self.releases = 0
        self.closed = False
        r = self.create("Camera uploads", mime=drive.FOLDER)
        self.create("Volmar", mime=drive.FOLDER)
        self.create("Battery measurements", mime=drive.GOOGLE + "spreadsheet")
        self.create("Debian setup notes", mime=drive.GOOGLE + "document")
        self.create("Hardware manual.pdf", mime="application/pdf")
        self.create("Highlands.jpg", mime="image/jpeg")
        self.create("Project overview", mime=drive.GOOGLE + "presentation")
        self.text = self.create("Release notes.txt")
        self.create("Photo.jpg", parent=r["id"], mime="image/jpeg")
        for index, item in enumerate(self.objects.values()):
            item.update(modifiedTime=f"2026-12-{18 - index:02}T12:03:00Z")
            if index in (1, 4):
                item["starred"] = True
            if index in (4, 5, 7):
                item["size"] = str({4: 1245532, 5: 3521378, 7: 5}[index])

    def release_connections(self):
        self.releases += 1

    def close(self):
        self.closed = True

    def about(self):
        return {
            "user": {"emailAddress": "demo@example.org"},
            "storageQuota": {"usage": "4100000000", "limit": "15000000000"},
        }


def run(snapshot=lambda *a: None, actual_nemo=False):
    failure = []
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp) / "local"
        runtime = Path(tmp) / "runtime"
        runtime.mkdir(mode=0o700)
        fake = DemoDrive()
        account = goa.Account("test", "demo@example.org", "Demo account")
        opened = []

        def make_client(progress, cancel):
            return Client(progress, cancel, base=base)

        config = str(Path(tmp) / "configuration")
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": config}):
            a = Gclsync(tray_only=True, client_factory=make_client)

        def launch(path):
            opened.append(path)
            if actual_nemo:
                original(path)

        original = goa.open_path

        def click(label):
            control = next(row for row in a.tray_menu.get_children() if row.get_label() == label)
            assert control.get_sensitive()
            control.activate()

        def steps():
            yield 450
            assert a.tray and a.use_xapp and not a.win
            assert not a.connected and not a._monitors and not a._timeout and not a._rotation_source
            assert "Disconnected" in a._last_tooltip
            assert not discover.called and not token.called and not backend.called and not base.exists()
            assert not previous.called
            before = time.process_time()
            yield 2500
            print(
                "Tray process CPU over 2.5 seconds after settling: %.3f s"
                % (time.process_time() - before)
            )
            assert not discover.called and not token.called and not backend.called and not base.exists()
            assert not previous.called
            print("PASS disconnected startup, no account discovery, API, watcher or index")
            click("Open Gclsync")
            yield 450
            assert a.win and not discover.called and not token.called
            snapshot(a, "disconnected")
            click("Enable Drive")
            yield 520
            assert a.connected and a.client.api is fake and len(a.items) == 8, (a.status, a.error)
            assert "Idle" in a._last_tooltip and "Google Drive" in a._last_tooltip
            previous.assert_called_once()
            assert fake.calls == [("list", "root")] and not a._monitors and fake.releases
            print("PASS manual enable and metadata-only listing")
            for f in a.items:
                assert a.file_actions(f)
            folder = next(f for f in a.items if f["mimeType"] == drive.FOLDER)
            with patch.object(a, "_dialog", return_value=False) as confirm:
                a.pin(folder)
                assert confirm.call_args.kwargs["accept"] == "Keep entire folder offline"
                assert "subfolders" in confirm.call_args.args[1]
                a.recover(folder)
                assert confirm.call_args.kwargs["accept"] == "Recover entire folder"
                assert "subfolders" in confirm.call_args.args[1]
                a.pin(fake.text)
                assert confirm.call_args.kwargs["accept"] == "Keep offline"
            assert not a.busy and not a.pins and fake.calls == [("list", "root")]
            print("PASS declining folder and file transfers did not fetch any contents")
            a.local_work("pin", fake.text)
            yield 400
            assert len(a.pins) == 1 and a._monitors and not a.error, a.error
            snapshot(a, "drive")
            assert len([x for x in fake.calls if x[0] == "download"]) == 1
            a.open_nemo()
            yield 850
            assert len(opened) == 1, a.error
            path = opened[0]
            links = list(path.iterdir())
            assert len(links) == 8 and not path.is_symlink()
            ref = next(p for p in links if "Camera" in p.name)
            assert not any(q.name.endswith(".desktop") for q in path.iterdir())
            if actual_nemo:
                import subprocess

                snapshot(a, "nemo")
                kind = (
                    Gio.File.new_for_path(str(ref))
                    .query_info("standard::content-type", 0, None)
                    .get_content_type()
                )
                assert kind == "application/x-volmar-gclsync-folder", kind
                default = Gio.AppInfo.get_default_for_type(kind, False)
                assert default and default.get_id() == "org.volmar.gclsync.desktop", default
                if callable(actual_nemo):
                    actual_nemo(ref)
                else:
                    subprocess.Popen(["gio", "open", str(ref)])
            else:
                a.do_open([Gio.File.new_for_path(str(ref))], 1, "")
            yield 1300
            assert len(opened) == 2 and len(list(opened[1].iterdir())) == 2, (opened, a.error)
            assert not any(x[0] == "download" and x[1] != fake.text["id"] for x in fake.calls)
            print("PASS mount-free Nemo links and folder activation")
            a.present_window()
            yield 300
            p = Path(a.pins[fake.text["id"]]["path"])
            p.write_bytes(b"updated")
            yield 3300
            assert fake.contents[fake.text["id"]] == b"updated", (fake.calls, a.status, a.error)
            assert len([c for c in fake.calls if c[0] == "upload"]) == 1
            assert not a._timeout and not a._changes, (a._timeout, a._changes)
            before = list(fake.calls)
            yield 700
            assert before == fake.calls
            print("PASS one local edit, one upload, no echo or idle polling")

            import socket, requests
            from urllib3.connection import HTTPConnection
            from gclsync_app import network, providers

            attempts = []

            def job():
                attempts.append(1)
                if len(attempts) == 2:
                    raise drive.Stalled("The server stopped responding.")
                if len(attempts) > 2:
                    return 1
                a.client.progress("Downloading Hardware manual.pdf", 632000, 1245532)
                sock, peer = socket.socketpair()
                with (
                    sock,
                    peer,
                    requests.Session() as session,
                    patch.object(HTTPConnection, "_new_conn", return_value=sock),
                ):
                    session.trust_env = False
                    network.request(session, "GET", "http://stall.invalid/", a.cancel)

            a.submit("Download Hardware manual.pdf", job, retry="download")
            # A busy worker may still be running while this generator checks progress.
            yield -400
            assert a.busy and a.total and a.win.progress.get_visible()
            assert "Downloading Hardware manual.pdf" in a._last_tooltip and "51%" in a._last_tooltip
            if Gtk.Settings.get_default().get_property("gtk-enable-animations"):
                assert a._rotation_source and a._rotation_index > 0
            snapshot(a, "transfer")
            yield -12900
            assert a.waiting and a.win.cancel.get_visible() and a.win.cancel.get_sensitive()
            assert "Waiting" in a._last_tooltip and "Hardware manual.pdf" in a._last_tooltip
            assert not a._rotation_source
            snapshot(a, "waiting")
            click("Cancel task")
            yield 450
            assert not a.busy and not a.error and a.connected, (a.error, a.status)
            assert not a._rotation_source
            assert a.retries and a.win.retry.get_visible()
            assert "Idle" in a._last_tooltip and "Retry available" in a._last_tooltip
            click("Retry transfer…")
            yield 430
            assert (
                len(attempts) == 2
                and a.retries
                and a.win.retry.get_visible()
                and "server stopped" in a.error
            ), a.error
            assert any("failed" in text and kind == "error" for _, kind, text in a.events)
            snapshot(a, "failure")
            assert "Needs attention" in a._last_tooltip and "server stopped" in a._last_tooltip, a._last_tooltip
            assert not a._rotation_source
            a.win.retry.clicked()
            yield 340
            assert len(attempts) == 3 and not a.error and not a.retries and not a._stall_source
            assert "Idle" in a._last_tooltip and "Retry" not in a._last_tooltip
            assert not a._rotation_source
            print("PASS progress, cancellation, failure reporting and successful manual retry")

            def disconnect_during_dialog():
                popup = next(w for w in Gtk.Window.list_toplevels() if isinstance(w, Gtk.MessageDialog))
                click("Disable Drive")
                popup.response(Gtk.ResponseType.OK)
                return False

            GLib.timeout_add(90, disconnect_during_dialog)
            assert a.prompt("Session check", "must not submit") is None
            print("PASS disconnect invalidates modal actions")
            yield 450
            assert not a.connected and not a._monitors and not a._timeout
            assert fake.closed and not a.client.token and not path.exists() and p.exists()
            calls = list(fake.calls)
            p.write_bytes(b"offline changes")
            click("Offline files")
            yield 450
            assert a.view == "offline" and a.pins and a.file_actions(a.pins[fake.text["id"]])
            assert (
                not a.error
                and calls == fake.calls
                and discover.call_count == 1
                and token.call_count == 1
            )
            print("PASS disconnect, link revocation and offline access")
            a.do_open([Gio.File.new_for_path(str(ref))], 1, "")
            assert a.error and not a.connected and discover.call_count == 1 and token.call_count == 1
            print("PASS stale references cannot reconnect Drive")
            a.message("")
            a.goto("folder")
            from gclsync_app.settings import Settings
            from gclsync_app import preferences

            overlay = Settings(a)
            overlay.services["nextcloud"].clicked()
            overlay.server.set_text("https://cloud.example.org")
            overlay.user.set_text("alex")
            overlay.tiles["gruvbox", False].clicked()
            yield 420
            assert not a.connected and a.theme == "gruvbox" and not a.dark
            snapshot(overlay, "settings")
            GLib.timeout_add(50, lambda: overlay.response(Gtk.ResponseType.OK))
            overlay.run_settings()
            yield 300
            assert preferences.load().provider == "nextcloud"
            assert a.options.provider == "nextcloud" and not a.win.nav["trash"].get_visible()
            assert "Nextcloud" in a.win.welcome.get_text()
            snapshot(a, "nextcloud")

            def check_remote(name):
                label = a.options.label
                assert label == name
                fake2 = DemoDrive()
                fake2.features = getattr(providers, name).features
                fake2.server = "https://cloud.example.org"
                fake2.about = lambda: {
                    "user": {
                        "permissionId": "123",
                        "displayName": "Alex",
                        "emailAddress": "alex@example.org",
                    }
                }
                with (
                    patch.object(providers, name, return_value=fake2),
                    patch.object(a, "_dialog", return_value="test-secret"),
                ):
                    click("Enable " + label)
                    yield 370
                    assert a.connected and a.profile["provider"] == a.options.provider, (
                        a.error,
                        a.status,
                    )
                    assert not a.win.nav["drives"].get_visible()
                    choices = [row[0] for row in a.file_actions(a.items[-1]) if row]
                    assert "Share…" not in choices and "Save a copy…" in choices, choices
                    assert a.win.nav["starred"].get_visible() == (name == "Nextcloud")
                    click("Disable " + label)
                    yield 300
                    assert not a.connected and not a.client.token and not a.retries
                print("PASS provider-specific account and controls · " + label)

            yield from check_remote("Nextcloud")
            overlay = Settings(a)
            overlay.services["dropbox"].clicked()
            overlay.tiles["srcery", True].clicked()
            GLib.timeout_add(60, lambda: overlay.response(Gtk.ResponseType.OK))
            overlay.run_settings()
            yield 380
            snapshot(a, "dropbox")
            yield from check_remote("Dropbox")
            assert a.options.provider == "dropbox" and not a.win.nav["starred"].get_visible()
            assert not a.connected and discover.call_count == 1 and token.call_count == 1
            overlay = Settings(a)
            overlay.tiles["chromeos", True].clicked()
            GLib.timeout_add(50, lambda: overlay.response(Gtk.ResponseType.CANCEL))
            overlay.run_settings()
            assert a.theme == "srcery" and a.dark and preferences.load() == a.options
            print("PASS saved preferences, theme preview, cancel and provider isolation")
            a.shutdown()

        gen = steps()

        def next_step(allow_busy=False):
            if a.busy and not allow_busy:
                GLib.timeout_add(35, next_step)
                return False
            try:
                delay = next(gen)
                GLib.timeout_add(abs(delay), next_step, delay < 0)
            except StopIteration:
                pass
            except BaseException:
                failure.append(traceback.format_exc())
                a.quit()
            return False

        def timeout():
            failure.append("Scenario timed out: " + a.status + " " + a.error)
            a.quit()
            return False

        with (
            patch.object(legacy, "inspect", return_value=[]) as previous,
            patch.object(goa, "accounts", return_value=[account]) as discover,
            patch.object(goa, "token_provider", return_value=lambda *args: "test") as token,
            patch.object(drive, "Drive", return_value=fake) as backend,
            patch.object(goa, "open_path", side_effect=launch),
            patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(runtime), "XDG_CONFIG_HOME": config, "XDG_STATE_HOME": tmp}),
        ):
            GLib.timeout_add(100, next_step)
            GLib.timeout_add_seconds(49, timeout)
            a.run(["gclsync"])
        if failure:
            raise AssertionError("\n".join(failure))
        assert fake.closed and not a.connected and not a._rotation_source
        print("PASS GTK desktop scenario")


if __name__ == "__main__":
    run()
