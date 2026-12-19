# SPDX-License-Identifier: GPL-3.0-or-later
"""Desktop coordinator. No worker, monitor, timeout or Drive requests at login."""

from collections import deque
from dataclasses import replace
from datetime import datetime
import os
from pathlib import Path
import sys
import stat
import signal
import threading
import time
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk, Gio, GLib
from .client import Client, UserError, bytes_text
from .ui import Page, VIEWS, menu
from .tabs import Window
from . import diagnostics, preferences, themes
from .panel import Indicator, Panel
from .actions import Actions
from .batch_actions import count_text
from .batch_change import ChangeReport
from .upload_queue import UploadQueue


class Session(Actions):
    """One provider's files, login, worker, monitors and transfer controls."""

    def _init_session(self, owner, options):
        self.owner = owner
        self.options = options
        self.win = self.tray = self.panel = None
        self.use_xapp = False
        self.connected = self.connecting = self.stopping = self.exiting = self.busy = False
        self.cancel = threading.Event()
        self.client = owner.client_factory(self._progress, self.cancel)
        self.profile = None
        self.quota = {}
        self.profiles = []
        self.events = deque(maxlen=150)
        self.error = ""
        self.status = "Disconnected · No cloud connection"
        self.done = self.total = self.serial = 0
        self.view = "home"
        self.title = self.root_title
        self.parent_id = "root"
        self.drive_id = None
        self.query = ""
        self.items = []
        self.history = []
        self.pins = {}
        self.folder = self.recovery = None
        self._monitors = {}
        self._identities = {}
        self._changes = set()
        self._timeout = 0
        self.generation = 0
        self._modal = 0
        self.legacy_warning = False
        self._tray_key = None
        self._last_tooltip = None
        self._operation = ""
        self._rotation_source = 0
        self._disconnect_icon_source = 0
        self._last_progress = 0
        self._stall_source = 0
        self.waiting = False
        self.retries = []
        self._task_kind = None
        self.uploads = UploadQueue(self)
        self.invalid_settings = owner.invalid_settings
        self.theme, self.dark = self.options.theme, self.options.dark

    @property
    def root_title(self):
        return "My Drive" if self.options.provider == "google" else self.options.label

    def supports(self, feature):
        if self.options.provider == "google":
            return True
        if self.client.api is not None:
            return feature in getattr(self.client.api, "features", ())
        return feature in {"folder", "search"} or (
            self.options.provider == "nextcloud" and feature == "starred"
        )

    def settings(self, *, browser_setup=False):
        if self.busy or self._modal or self.owner.editing or self.exiting:
            return
        from .settings import Settings

        self.owner.editing = True
        try:
            Settings(self, browser_setup=browser_setup).run_settings()
        finally:
            self.owner.editing = False

    def service_entries(self, *, target=None, separate=False):
        rows = []
        for key, label in preferences.PROVIDERS.items():
            active = self.owner.find_session(key)
            if active:
                label += " · " + active.state_text
            rows.append((label, lambda k=key: self.owner.open_service(k, target=target, separate=separate)))
        return rows

    def _remember_retry(self, title, callback, kind):
        if (not self.connected and kind != "update") or self.stopping:
            return
        if kind == "sync":
            self.retries = [r for r in self.retries if r[3] != "sync"]
        self.retries.insert(0, (self.generation, title, callback, kind))
        del self.retries[8:]

    def retry_transfer(self):
        if self.busy or self._modal or not self.retries:
            return
        pending = self.retries[0]
        if len(self.retries) > 1:
            self.present_window()
            pending = self.choice(
                "Which transfer should Gclsync retry?", [(row[1], row) for row in self.retries]
            )
        if pending is None or pending[0] != self.generation or pending not in self.retries:
            return
        if pending[3] == "upload":
            self.present_window()
            if not self._dialog(
                "Retry the unfinished uploads?",
                "Completed files and folders are skipped. If the server did not reply, check the destination before retrying.",
                accept="Retry",
            ):
                return
        if pending[0] != self.generation or self.busy:
            return
        self.retries.remove(pending)
        self.log("Retry · " + pending[1])
        pending[2]()

    def _watch_stall(self):
        self._stall_source = 0
        if not self.busy or self.stopping or self.cancel.is_set():
            return False
        elapsed = time.monotonic() - self._last_activity
        if elapsed < 12:
            self._stall_source = GLib.timeout_add(
                max(100, int(1000 * (12 - elapsed))), self._watch_stall
            )
        else:
            self.waiting = True
            self.status = "No recent progress · You can cancel and retry"
            self.update()
        return False

    @property
    def host(self):
        return self.win.host if self.win else None

    def _load_view(self):
        page = self.win
        layout, widths = preferences.load_view(self.options.provider)
        # Restoring a layout or fitting it to the window must not rewrite it.
        page.on_layout_change = page.columns.on_change = lambda *_: None
        page.columns.set_widths(widths or page.columns.DEFAULT)
        page.set_layout(layout)
        page.on_layout_change = page.columns.on_change = self._save_view

    def _save_view(self, *_):
        try:
            preferences.save_view(self.options.provider, self.win.layout, self.win.columns.widths)
        except OSError as exc:
            diagnostics.record("save-view", exc)

    def present_window(self, target=None, separate=False):
        if self.exiting:
            return
        if not self.win:
            self.win = Page(self)
            self._load_view()
        host = self.host
        if host is None:
            if not separate:
                host = target or self.owner.preferred_window()
            host = host or Window(self.owner)
            host.attach(self.win)
        elif separate and host.notebook.get_n_pages() > 1:
            host.move_page(self.win)
            return
        host.focus_page(self.win)

    def close_window(self):
        host = self.host
        if not host or host.has_dialog():
            return True
        if (self.owner.panel and self.owner.panel.available) or any(
            other.host and other.host is not host and other.host.get_visible()
            for other in self.owner.sessions
        ):
            host.hide()
        elif not self._modal and not self.exiting:
            active = [other for other in self.owner.sessions if other.busy or other.connected]
            if not active or all(other.stopping for other in active):
                self.shutdown()
            elif self._dialog(
                "Quit Gclsync?",
                "There is no panel icon. Quitting cancels tasks and disconnects all services."
                if any(other.busy for other in active)
                else "There is no panel icon. Quitting stops watching offline files on all services.",
                accept="Quit Gclsync",
            ):
                self.shutdown()
        return True

    @property
    def state_text(self):
        if self.stopping:
            return "Disconnecting"
        if self.busy and self.cancel.is_set():
            return "Cancelling"
        if self.connecting:
            return "Connecting"
        if self.busy:
            return "Waiting" if self.waiting else "Working"
        if self.error:
            return "Needs attention"
        return "Connected" if self.connected else "Disconnected"

    def _set_tray_icon(self, path):
        if self.use_xapp or isinstance(self.tray, Indicator):
            self.tray.set_icon_name(str(path))
        else:
            self.tray.set_from_gicon(Gio.FileIcon.new(Gio.File.new_for_path(str(path))))

    def _tray_tooltip(self):
        if len(self.owner.sessions) == 1:
            return self._service_tooltip()
        lines = ["Gclsync"]
        for session in self.owner.sessions:
            state, *details = session._service_tooltip().splitlines()
            lines.append(session.options.label + " · " + state.removeprefix("Gclsync · "))
            if session.busy or session.error:
                lines.extend("  " + value for value in details if value != session.options.label)
        return "\n".join(lines)

    def _service_tooltip(self):
        # The window footer can describe a previous result long after a job ends.
        # Keep the current file visible even when waiting or cancelling.
        state = self.state_text
        provider = self.options.label
        if self.stopping:
            lines = [provider]
        elif self.busy:
            operation = self._operation or self.status
            lines = [operation]
            if not self.waiting and not self.cancel.is_set() and not operation.startswith(self.status):
                lines.append(self.status)
            if self.total > 0:
                done = min(self.total, max(0, self.done))
                lines.append(f"{done / self.total:.0%} · {bytes_text(done)} of {bytes_text(self.total)}")
            elif self.done > 0:
                lines.append(bytes_text(self.done))
        elif self.error:
            # Preserve both the failed operation and the reason for retry.
            lines = self.error.rsplit(" · ", 1)
        elif self.connected:
            state = "Idle"
            lines = ["Connected to " + provider]
        else:
            lines = [provider]
        if self.uploads:
            lines.append(f"{len(self.uploads)} queued")
        if self.retries and not self.busy and not self.stopping:
            lines.append("Retry available")

        def compact(text):
            text = " ".join(text.split())
            if not text.isprintable():
                text = "".join(c if c.isprintable() else "�" for c in text)
            return text if len(text) <= 64 else text[:46] + "…" + text[-17:]

        return "\n".join([f"Gclsync · {state}", *(compact(line) for line in lines if line)])

    def _update_tooltip(self):
        text = self._tray_tooltip()
        if text != self._last_tooltip:
            # Cinnamon interprets XApp tooltips as Pango markup. GTK takes plain text.
            self.tray.set_tooltip_text(GLib.markup_escape_text(text) if self.use_xapp else text)
            self._last_tooltip = text

    def _stop_tray_timers(self):
        if self._rotation_source:
            GLib.source_remove(self._rotation_source)
            self._rotation_source = 0
        if self._disconnect_icon_source:
            GLib.source_remove(self._disconnect_icon_source)
            self._disconnect_icon_source = 0

    def _show_disconnect_icon(self):
        self._disconnect_icon_source = 0
        self._set_tray_icon(themes.tray_icon(self.theme, self.dark, "waiting"))
        return GLib.SOURCE_REMOVE

    def _rotate_tray(self, frames):
        # A completed job can open a modal dialog with a nested GTK loop
        # before _finish reaches its usual update().
        if not any(s.busy for s in self.owner.sessions):
            self._rotation_source = 0
            self.update()
            return GLib.SOURCE_REMOVE
        self._rotation_index = (self._rotation_index + 1) % len(frames)
        self._set_tray_icon(frames[self._rotation_index])
        return GLib.SOURCE_CONTINUE

    def update(self):
        if self.win:
            self.win.set_state()
        self.owner._update_panel()

    def _update_panel(self):
        if not self.tray:
            return
        sessions = self.sessions
        active = any(s.busy and not (s.waiting or s.stopping or s.cancel.is_set()) for s in sessions)
        state = (
            "busy" if active
            else "waiting" if any(s.stopping or s.waiting or s.busy for s in sessions)
            else "error" if any(s.error for s in sessions)
            else "ready" if any(s.connected for s in sessions)
            else "off"
        )
        self._update_tooltip()
        key = (
            state, self.theme, self.dark,
            tuple((s.options.provider, s.state_text, s.connected, s.connecting, s.busy, len(s.retries))
                  for s in sessions),
        )
        if self._tray_key == key:
            return
        self._tray_key = key
        self._stop_tray_timers()
        if self.use_xapp and self.stopping and state == "waiting":
            # Cinnamon loads icons asynchronously. Skip a flash of the waiting
            # badge on fast disconnects, while updating the tooltip immediately.
            self._disconnect_icon_source = GLib.timeout_add(80, self._show_disconnect_icon)
        else:
            self._set_tray_icon(themes.tray_icon(self.theme, self.dark, state))
        if (
            state == "busy"
            and (self.panel is None or self.panel.available)
            and Gtk.Settings.get_default().get_property("gtk-enable-animations")
        ):
            # Only the panel icon changes on a frame tick. Leave the menu,
            # tooltip, transfer and window alone, even during long jobs.
            self._rotation_index = 0
            self._rotation_source = GLib.timeout_add(
                100, self._rotate_tray, themes.busy_frames(self.theme, self.dark),
                priority=GLib.PRIORITY_LOW,
            )
        entries = [("Open Gclsync", self.show_workspace)]
        # Some indicators reserve primary activation for their menu.
        if isinstance(self.tray, Indicator):
            entries.append(("Minimise or maximise all windows", self.toggle_windows))
        entries += [("Services", self.service_entries()), None]
        if len(sessions) == 1:
            entries += self._service_actions()
        else:
            for session in sessions:
                actions = [("Open " + session.options.label, session.present_window)]
                actions += session._service_actions()
                actions.append(("Settings…", None if session.busy else session.settings))
                entries.append((session.options.label + " · " + session.state_text, actions))
        entries += [
            None,
            ("Settings…", None if self.busy else self.settings),
            ("Check for updates…", None if self.busy else self.check_updates),
            ("Quit Gclsync", self.shutdown),
        ]
        self.tray_menu = menu(entries)
        if self.use_xapp or isinstance(self.tray, Indicator):
            self.tray.set_secondary_menu(self.tray_menu)

    def _service_actions(self):
        service = "Drive" if self.options.provider == "google" else self.options.label
        entries = [
            (
                "Disable " + service if self.connected or self.connecting else "Enable " + service,
                None
                if self.stopping or (self.busy and not (self.connecting or self.connected))
                else self.toggle,
            ),
        ]
        if self.connected:
            entries += [
                (
                    "Browse " + self.root_title + " in file manager",
                    None if self.busy else lambda: self.open_nemo(root=True),
                ),
                ("Sync now", None if self.busy else self.refresh),
            ]
        entries.append(("Offline files", None if self.busy else lambda: self.goto("offline")))
        if self.busy and not self.stopping:
            entries.append(("Cancel task", self.cancel_task))
        if self.retries:
            entries.append(("Retry transfer…", None if self.busy else self.retry_transfer))
        return entries

    def render(self):
        if self.win:
            self.win.render()
        self.update()

    def log(self, text, error=False):
        self.events.appendleft(
            (datetime.now().strftime("%H:%M:%S"), "error" if error else "ok", str(text))
        )

    def message(self, text):
        self.error = text
        if text:
            self.log(text, True)
        self.update()

    def _progress(self, msg, done=0, total=0):
        # A batch or offline sync names each file once, then provider callbacks
        # report generic byte progress. Never throttle away a new filename.
        msg = str(msg)
        new_file = not (done or total) and msg.startswith(("Uploading ", "Downloading "))
        now = time.monotonic()
        if not new_file and now - self._last_progress < 0.14 and (not total or done != total):
            return
        self._last_progress = 0 if new_file else now
        GLib.idle_add(self._tick, self.serial, msg, int(done or 0), int(total or 0))

    def _tick(self, serial, msg, done, total):
        if self.busy and self.serial == serial and not self.stopping and not self.cancel.is_set():
            self._last_activity = time.monotonic()
            if self.waiting:
                self.waiting = False
                self._stall_source = GLib.timeout_add_seconds(12, self._watch_stall)
            if msg.startswith(("Uploading ", "Downloading ")) or (
                not (done or total)
                and msg.startswith((
                    "Checking ", "Creating ", "Loading ", "Moving ", "Trashing ",
                    "Restoring ", "Deleting ",
                ))
            ):
                self._operation = msg
            self.status = msg
            self.done, self.total = done, total
            self.update()
        return False

    def submit(self, title, job, then=None, *, quiet=False, cleanup=False, retry=None, kind=None):
        if (self._modal and not cleanup) or self.busy or (self.stopping and not cleanup):
            return
        self.busy = True
        self._task_kind = kind or retry
        self.serial += 1
        self._last_activity = time.monotonic()
        if retry:
            self._stall_source = GLib.timeout_add_seconds(12, self._watch_stall)
        self.cancel.clear()
        self._last_progress = 0
        self._operation = title
        self.status = title
        if not quiet:
            self.error = ""
        self.total = self.done = 0
        self.update()

        def work():
            result = None
            error = None
            try:
                result = job()
            except Exception as exc:
                error = exc
            finally:
                if retry != "update" and self.client.api is not None:
                    try:
                        self.client.api.release_connections()
                    except Exception as exc:
                        if error is None:
                            error = exc
            GLib.idle_add(self._finish, title, result, error, then, quiet, cleanup, job, retry)

        threading.Thread(target=work, name="gclsync-task", daemon=True).start()

    def _finish(self, title, result, exc, then, quiet, cleanup, job, retry):
        if self._stall_source:
            GLib.source_remove(self._stall_source)
        self._stall_source = 0
        self.waiting = False
        self.busy = False
        self._task_kind = None
        self._operation = ""
        self.total = self.done = 0
        if cleanup:
            self._offline_state(result, exc)
            return False
        if self.stopping:
            self._release()
            return False
        # A cancelled mutation still has an exact count of provider acknowledgements.
        # Deliver its report and reload metadata instead of offering a destructive replay.
        if isinstance(result, ChangeReport) and exc is None:
            self.cancel.clear()
        if retry == "upload":
            # One metadata reload after the queue drains, including partial
            # transfers. The next approved upload keeps its original target.
            self.uploads.dirty = True
        if retry and (exc or self.cancel.is_set()):
            callback = (
                self.refresh
                if retry == "sync"
                else lambda: self.submit(title, job, then, quiet=False, retry=retry)
            )
            self._remember_retry(title, callback, retry)
        if self.cancel.is_set() or (exc and type(exc).__name__ == "Cancelled"):
            self.log("Cancelled · " + title)
            self.status = "Transfer cancelled · Retry available" if retry else "Task cancelled"
            if self.connecting:
                self.disable()
                return False
            if self.connected and retry not in ("update", "upload"):
                self.inspect_after_cancel()
                return False
        elif exc:
            stage = retry or ("connect" if self.connecting else "task")
            diagnostics.record(stage, exc)
            self.connecting = False
            name = type(exc).__name__
            self.status = "Task stopped · " + title
            safe = type(exc).__module__.startswith("gclsync_app.") or isinstance(exc, UserError)
            reason = (
                str(exc)
                if safe
                else "Local operation failed. Check file permissions and free space."
                if isinstance(exc, OSError)
                else f"Could not finish this request ({name})."
            )
            self.message((title + " failed · " if retry else "") + reason)
            if self.connected and retry not in ("update", "upload") and (not quiet or retry):
                self.inspect_after_cancel()
                return False
        else:
            self.status = "Ready" if self.connected else "Disconnected"
            if then:
                # The completion handler can open a blocking file chooser.
                if self.owner.tray:
                    self.owner._update_tooltip()
                try:
                    then(result)
                except Exception as err:
                    diagnostics.record("display-result", err)
                    self.message("Could not display the result (" + type(err).__name__ + ").")
        if not self.busy:
            self.update()
            self._plan()
        return False

    def inspect_after_cancel(self):
        prev = self.status

        def inspected(local):
            self.set_local(local)
            self.status = prev
            self.render()

        self.submit("Checking local files", lambda: self.client.local(), inspected, quiet=True)

    def toggle(self):
        if self.connected or self.connecting:
            self.disable()
        else:
            self.enable()

    def enable(self, *, browser=False):
        if self.busy or self._modal or self.connected or self.connecting:
            return
        if self.invalid_settings:
            self.settings()
            return
        self.retries.clear()
        self.generation += 1
        if self.options.provider == "onedrive":
            self.present_window()
            if not self.options.onedrive_client_id:
                self.settings()
                return
            from .microsoft_login import MicrosoftLogin

            self._connect(MicrosoftLogin(self.options.onedrive_client_id, self._launch_sign_in))
            return
        if self.options.provider == "nextcloud" and not self.options.server:
            self.present_window()
            self.settings()
            return
        if self.options.provider != "google":
            self.enable_remote()
            return
        self.connecting = True
        if browser or self.options.google_auth == "browser":
            self._browser_login()
            return

        def discover():
            from .goa import GoaError

            try:
                accounts = self.client.discover()
            except GoaError:
                if self.options.google_auth != "auto":
                    raise
                return []
            if not accounts and self.options.google_auth == "goa":
                raise UserError("Add Google in GNOME Online Accounts or choose Web browser in Settings.")
            return accounts

        def choose(accounts):
            if not accounts:
                self._browser_login()
            elif len(accounts) == 1:
                self._connect(accounts[0])
            else:
                self.present_window()
                account = self.choice("Choose a Google account", [(a.identity, a) for a in accounts])
                if account:
                    self._connect(account)
                else:
                    self.connecting = False
                    self.status = "Disconnected"

        self.submit("Finding Google accounts", discover, choose)

    def _browser_login(self):
        from .google_login import BrowserLogin, read_client

        self.present_window()
        path = self.options.google_client_file

        def ready(client):
            if client is None:
                self.connecting = False
                self.status = "Set up Google sign-in in Settings, then connect again."
                self.update()
                self.settings(browser_setup=True)
                return
            self._connect(BrowserLogin(client, self._launch_sign_in))

        self.submit("Preparing Google sign-in", lambda: read_client(path), ready)

    def _launch_sign_in(self, url):
        # The worker owns the one-use redirect socket. Only the GTK thread
        # opens the browser, and only for the original live connection attempt.
        from .drive import Cancelled

        generation = self.generation
        finished = threading.Event()
        launched = False

        def launch():
            nonlocal launched
            try:
                if (
                    not finished.is_set() and self.generation == generation and self.connecting
                    and not self.cancel.is_set() and not self.stopping
                ):
                    launched = Gtk.show_uri_on_window(self.host, url, Gtk.get_current_event_time())
            except GLib.Error:
                pass
            finally:
                finished.set()
            return GLib.SOURCE_REMOVE

        GLib.idle_add(launch)
        deadline = time.monotonic() + 12
        while not finished.wait(0.1):
            if self.cancel.is_set() or time.monotonic() >= deadline:
                finished.set()
                break
        if self.cancel.is_set() or generation != self.generation:
            raise Cancelled("Sign-in cancelled.")
        if not launched:
            raise UserError("Could not open your default browser. Check desktop settings and retry.")

    def _connect(self, account):
        self.connecting = True

        def ready(payload):
            self.profile, info, findings = payload
            self.legacy_warning = any(
                item.startswith(("google-drive-nemo", "An rclone")) for item in findings
            )
            for detail in findings:
                self.log(detail, self.legacy_warning)
            self.pins = {}
            self.folder = self.recovery = None
            self.profiles = self.client.local_accounts()
            self.quota = info.get("storageQuota", {})
            self.connected = True
            self.connecting = False
            self.log(self.options.label + " connected")
            if getattr(account, "files_enabled", False):
                self.log(
                    "GNOME Files is enabled for this account. It may publish a separate device. Gclsync does not need it."
                )
            self.history.clear()
            self.view = "folder"
            self.parent_id = "root"
            self.drive_id = None
            self.query = ""
            self.title = self.root_title
            self.items = []
            self.refresh(initial=True)

        def connect():
            from .legacy import inspect

            findings = inspect() if self.options.provider == "google" else []
            if self.cancel.is_set():
                return None
            return (*self.client.connect(account), findings)

        self.submit("Connecting to " + self.options.label, connect, ready)

    def cancel_task(self):
        if self.stopping:
            return
        self.cancel.set()
        self.uploads.cancel_question()
        self.status = "Cancelling…"
        self.update()

    def disable(self):
        if self.stopping:
            return
        self.generation += 1
        self.stopping = True
        self.uploads.clear()
        self.cancel.set()
        self.drop_monitors()
        self.status = "Disconnecting safely…"
        if self.busy:
            self.update()
        else:
            self._release()

    def _release(self):
        self.submit("Disconnecting", self.client.disconnect, cleanup=True)

    def _offline_state(self, leftovers, exc):
        self.connecting = self.connected = self.stopping = False
        self.items = []
        self.history = []
        self.quota = {}
        self.pending_move = self.move_origin = None
        self.retries.clear()
        self.parent_id = "root"
        self.drive_id = None
        self.query = ""
        self.title = self.root_title
        self.pins = {}
        self.error = ""
        self.view = "home"
        self.status = "Disconnected · No cloud connection"
        if self.win:
            self.win.query.set_text("")
        self.log("Disconnected")
        if leftovers:
            warning = (
                " Copy them somewhere permanent before logging out."
                if str(leftovers).startswith("/run/")
                else ""
            )
            self.message("Extra files from the file manager view were preserved in " + str(leftovers) + warning)
        if exc:
            diagnostics.record("disconnect", exc)
            self.message("Disconnected. The local browsing folder could not be fully cleaned up.")
        if self.exiting:
            self.owner.session_closed(self)
        else:
            self.render()

    def shutdown(self):
        self.owner.shutdown_all()

    def _watch(self, folders):
        if not self.connected:
            return
        wanted = {}
        for f in folders if self.pins else []:
            try:
                st = os.lstat(f)
                if not stat.S_ISDIR(st.st_mode):
                    continue
                wanted[str(f)] = (st.st_dev, st.st_ino)
            except OSError:
                continue
        for p in list(self._monitors):
            if wanted.get(p) != self._identities.get(p):
                self._monitors.pop(p).cancel()
                self._identities.pop(p, None)
        for p in set(wanted) - set(self._monitors):
            try:
                m = Gio.File.new_for_path(p).monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
                m.connect("changed", self._local_change)
                self._monitors[p] = m
                self._identities[p] = wanted[p]
            except GLib.Error as exc:
                diagnostics.record("watch-directory", exc)
                self.message("Unable to watch a pinned directory. Use Sync now to include its edits.")
                break

    def _local_change(self, monitor, f, other, event):
        if not self.connected or self.stopping:
            return
        if event == Gio.FileMonitorEvent.CHANGED:
            return
        for obj in [f, other]:
            if obj and obj.get_path():
                self._changes.add(obj.get_path())
        self._plan()

    def _plan(self):
        self.uploads.pump()
        if self._modal or self.busy or self.stopping or not self._changes or not self.connected:
            return
        if self._timeout:
            GLib.source_remove(self._timeout)
        self._timeout = GLib.timeout_add(2200, self._changed)

    def _changed(self):
        self._timeout = 0
        if self.connected and not self.stopping and not self.busy and not self._modal and self._changes:
            paths, self._changes = self._changes, set()
            self.local_work("sync_local", list(paths), quiet=True)
        return False

    def drop_monitors(self):
        if self._timeout:
            GLib.source_remove(self._timeout)
        self._timeout = 0
        self._changes.clear()
        for m in self._monitors.values():
            m.cancel()
        self._monitors.clear()
        self._identities.clear()

    def set_local(self, local):
        result, entries, dirs, self.folder, self.recovery = local
        self.pins = {x["id"]: x for x in entries}
        self._watch(dirs)
        if isinstance(result, dict):
            down = result.get("downloaded", 0)
            up = result.get("uploaded", 0)
            issues = result.get("conflicts", 0) + result.get("errors", 0)
            if result.get("errors", 0):
                self._remember_retry("Sync offline files", self.refresh, "sync")

            if down or up or issues:
                self.status = f"{down} downloaded · {up} uploaded · {issues} need attention"
                self.log(self.status, bool(issues))
                for detail in result.get("messages", []):
                    self.log(detail, True)
                if issues:
                    self.message(
                        "Some files need attention. See Offline files and Activity for details."
                    )
        return result

    def local_work(self, operation, *args, quiet=False):
        names = {
            "pin": "Making available offline",
            "unpin": "Removing local copy",
            "recover": "Recovering versions",
            "sync_local": "Checking local edits",
            "sync": "Syncing files",
        }

        def finish(local):
            r = self.set_local(local)
            if operation not in ("sync", "sync_local"):
                self.status = {
                    "pin": "Available offline",
                    "unpin": "Local copy removed",
                    "recover": "Recovery complete",
                }[operation]
                self.log(self.status)
            if not quiet or any(
                (r or {}).get(k) for k in ("uploaded", "downloaded", "conflicts", "errors")
            ):
                self.render()

        title = names[operation]
        if operation == "pin":
            title += " · " + args[0]["name"]
        retry = {"pin": "pin", "sync": "sync", "sync_local": "sync"}.get(operation)
        self.submit(title, lambda: self.client.local(operation, *args), finish, quiet=quiet, retry=retry)

    def offline_view(self, profile=None):
        self.present_window()

        def load():
            saved = self.client.local_accounts()
            local_profiles = [p for p in saved if p.get("provider", "google") == self.options.provider]
            selected = profile or self.profile
            if selected and selected.get("provider", "google") != self.options.provider:
                raise UserError("Open this offline account from its own cloud service.")
            selected = selected or (local_profiles[0] if local_profiles else None)
            return saved, selected, self.client.local(profile=selected)

        def finish(out):
            self.profiles, self.profile, local = out
            self.set_local(local)
            self.view = "offline"
            self.title = "Offline files"
            self.history = []
            self.status = "Available on this device" if self.pins else "No offline copies yet"
            self.render()

        self.submit("Opening local files", load, finish)

    def location(self):
        return self.view, self.parent_id, self.drive_id, self.query, self.title

    def _browse(self, loc, history):
        view, parent, team, query, title = loc

        def ready(items):
            self.view, self.parent_id, self.drive_id, self.query, self.title = loc
            self.history = history
            self.items = items
            self.status = count_text(items) + " · Online"
            self.render()

        self.submit("Loading " + title, lambda: self.client.browse(view, parent, query, team), ready)

    def goto(self, view):
        if self.busy:
            return
        if view == "offline":
            self.offline_view()
            return
        if view == "activity":
            self.view = view
            self.title = "Activity"
            self.history = []
            self.render()
            return
        if not self.connected:
            self.view = "home"
            self.render()
            return
        if self.supports(view):
            self._browse(
                (view, "root", None, "", self.root_title if view == "folder" else VIEWS[view][0]), []
            )

    def inside(self, item):
        self._browse(
            ("folder", item["id"], item.get("driveId"), "", item["name"]),
            self.history + [self.location()],
        )

    def back(self):
        if self.history and not self.busy:
            self._browse(self.history[-1], self.history[:-1])

    def search(self, query):
        if query and self.connected and not self.busy:
            self._browse(("search", "root", None, query, "Search results"), [self.location()])

    def refresh(self, initial=False, sync=True, *, after_upload=False):
        if self.busy or not self.connected:
            return
        v, p, t, q, _ = self.location()

        def work():
            local = self.client.local("sync" if sync else "inspect")
            if v in ("offline", "activity"):
                return local, None
            return local, self.client.browse(v, p, q, t)

        def ready(result):
            local, items = result
            if sync and isinstance(local[0], dict) and not local[0].get("errors"):
                self.retries = [r for r in self.retries if r[3] != "sync"]
            if items is not None:
                self.items = items
                self.status = count_text(items) + " · Online"
            elif sync:
                self.status = "Sync complete"
            self.set_local(local)
            self.render()

        self.submit(
            "Syncing offline files" if sync else "Refreshing files",
            work,
            ready,
            retry="sync" if sync else None,
            quiet=after_upload,
            kind="upload-refresh" if after_upload else None,
        )
        if initial:
            self.render()


class Gclsync(Gtk.Application, Session):
    """One GTK application and panel icon. Other services start only on demand."""

    def __init__(self, tray_only=False, client_factory=Client):
        super().__init__(application_id="org.volmar.gclsync", flags=Gio.ApplicationFlags.HANDLES_OPEN)
        self.tray_only = tray_only
        self.client_factory = client_factory
        self.sessions = [self]
        self.editing = False
        self.invalid_settings = False
        try:
            options = preferences.load()
        except UserError as exc:
            options = preferences.Options()
            diagnostics.record("load-settings", exc)
            self.invalid_settings = True
        self.default_provider = options.provider
        self._init_session(self, options)
        if self.invalid_settings:
            self.error = "Could not read settings. Review and save Settings before connecting."

    def find_session(self, key):
        return next((s for s in self.sessions if s.options.provider == key), None)

    def preferred_window(self):
        windows = [w for w in self.get_windows() if isinstance(w, Window) and w.current]
        visible = [w for w in windows if w.get_visible()]
        if not visible:
            return windows[0] if windows else None
        return next((w for w in visible if not w.is_minimised()), visible[0])

    def show_workspace(self):
        host = self.preferred_window()
        if host:
            host.reveal()
        else:
            self.present_window()

    def toggle_windows(self):
        """Toggle top-level workspaces only, without changing tabs or connection state."""
        if self.exiting:
            return
        hosts = [w for w in self.get_windows() if isinstance(w, Window) and w.current]
        if self.editing or any(w.has_dialog() for w in hosts):
            # Do not bury a modal prompt behind a maximised parent.
            for dialog in Gtk.Window.list_toplevels():
                if dialog.get_visible() and dialog.get_modal():
                    dialog.present_with_time(Gtk.get_current_event_time())
                    return
            self.show_workspace()
            return
        if not hosts:
            self.present_window()
            if self.host:
                self.host.maximize()
            return
        if any(w.get_visible() and not w.is_minimised() for w in hosts):
            for host in hosts:
                if host.get_visible() and not host.is_minimised():
                    host.iconify()
        else:
            # Gtk.Application returns the most recently focused window first.
            for host in reversed(hosts):
                host.maximize()
                host.reveal()

    def open_service(self, key, *, target=None, separate=False):
        if self.exiting or self.editing or key not in preferences.PROVIDERS:
            return
        session = self.find_session(key)
        if session is None:
            session = Session()
            session._init_session(self, replace(self.options, provider=key))
            self.sessions.append(session)
            self.update()
        session.present_window(target=target, separate=separate)
        return session

    def save_options(self, source, options, make_default):
        # Server and credential references are shared configuration. Each
        # tab retains its own provider, including during a live transfer.
        default = options.provider if make_default else self.default_provider
        options.validate()
        preferences.save(replace(options, provider=default))
        self.default_provider = default
        for session in self.sessions:
            key = options.provider if session is source else session.options.provider
            changed = key != session.options.provider
            session.options = replace(options, provider=key)
            if changed and session.win:
                session._load_view()
            if session.invalid_settings:
                session.invalid_settings = False
                session.error = ""
            if session is not source:
                session.update()

    def shutdown_all(self):
        if self.exiting:
            return
        self._closing = set(self.sessions)
        for session in self.sessions:
            session.exiting = True
        for session in self.sessions:
            session.disable()

    def session_closed(self, session):
        self._closing.discard(session)
        if not self._closing:
            self.release()
            self.quit()

    def do_startup(self):
        Gtk.Application.do_startup(self)
        # Python's module launcher can otherwise identify every X11 window
        # as "__main__.py", defeating the desktop's launcher/icon match.
        if hasattr(Gdk.Display.get_default(), "get_xdisplay"):
            Gdk.set_program_class(self.get_application_id())
        self.hold()
        self._signal_handlers = [
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signum, self._on_terminate)
            for signum in (signal.SIGTERM, signal.SIGINT)
        ]
        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda *_: self.shutdown())
        self.add_action(quit_action)
        self.panel = Panel(self)
        self.panel.start()

    def _on_terminate(self):
        self.shutdown()
        return True

    def do_shutdown(self):
        if self.panel:
            self.panel.close()
        self._stop_tray_timers()
        for source in self._signal_handlers:
            GLib.source_remove(source)
        Gtk.Application.do_shutdown(self)

    def do_activate(self):
        if self.tray_only:
            self.tray_only = False
            return
        self.show_workspace()

    def do_open(self, files, n_files, hint):
        self.tray_only = False
        if len(files) != 1:
            self.present_window()
            self.message("Open one file reference at a time after the current task finishes.")
            return
        raw = files[0].get_path()
        path = Path(raw) if raw else None
        for session in self.sessions:
            explorer = session.client.explorer
            if not session.connected or not explorer or not path or path.parent.parent != explorer.root:
                continue
            if session.busy or session._modal or session.stopping:
                session.present_window()
                session.message("Open one file reference at a time after the current task finishes.")
                return
            try:
                item = explorer.resolve(path)
            except (OSError, ValueError, RuntimeError):
                item = None
            if item:
                session.from_nemo(item)
                return
            break
        self.present_window()
        self.message("This file reference is not active. Connect and reopen the folder from Gclsync.")


def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    GLib.set_application_name("Gclsync")
    GLib.set_prgname("gclsync")
    os.umask(0o077)
    tray = "--tray" in argv
    if tray:
        argv.remove("--tray")
    app = Gclsync(tray)
    if tray and len(argv) == 1:
        # Login must not pop up a window if a manual launch won the race.
        def register_tray(instance, options):
            instance.register(None)
            return 0 if instance.get_is_remote() else -1

        app.connect("handle-local-options", register_tray)
    return app.run(argv)
