# SPDX-License-Identifier: GPL-3.0-or-later
"""User-initiated actions. Online items are never passed to a file manager as URIs."""

from pathlib import Path
import os
from urllib.parse import urlencode, urlsplit
from gi.repository import Gtk, Gdk, GLib, Gio
from .client import FOLDER, SHORTCUT, GOOGLE, EDITORS
from . import diagnostics, themes


def web_link(f):
    params = {"id": f["id"]}
    if f.get("resourceKey"):
        params["resourcekey"] = f["resourceKey"]
    return "https://drive.google.com/open?" + urlencode(params)


class Actions:
    pending_move = None

    def _run_modal(self, dialog):
        # File pickers and GTK dialogs run nested event loops. A tray
        # disconnect invalidates their result even if login starts again.
        generation = self.generation
        self._modal += 1
        try:
            result = dialog.run()
            if generation == self.generation and not self.stopping and not self.exiting:
                return result
            return Gtk.ResponseType.CANCEL
        finally:
            self._modal -= 1
            self._plan()

    def _dialog(self, title, details="", widget=None, accept="Continue", cancel=True):
        dialog = Gtk.MessageDialog(
            transient_for=self.host, modal=True, destroy_with_parent=True, text=title
        )
        if details:
            dialog.format_secondary_text(details)
        if widget is not None:
            dialog.get_message_area().pack_start(widget, True, True, 4)
        if cancel:
            dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button(accept, Gtk.ResponseType.OK)
        dialog.set_default_response(
            Gtk.ResponseType.CANCEL if cancel and widget is None else Gtk.ResponseType.OK
        )
        themes.style_dialog(self, dialog)
        dialog.show_all()
        try:
            response = self._run_modal(dialog)
            if response == Gtk.ResponseType.OK and not self.stopping and not self.exiting:
                if isinstance(widget, Gtk.Entry):
                    return widget.get_text().strip()
                if isinstance(widget, Gtk.ComboBox):
                    return widget.get_active()
                return True
        finally:
            dialog.destroy()

    def prompt(self, title, initial="", accept="Save", details=""):
        entry = Gtk.Entry()
        entry.set_width_chars(38)
        entry.set_activates_default(True)
        entry.set_text(initial)
        return self._dialog(title, details, entry, accept)

    def choice(self, title, options):
        select = Gtk.ComboBoxText()
        for text, _ in options:
            select.append_text(text)
        select.set_active(0)
        pos = self._dialog(title, widget=select)
        if pos is not None and pos >= 0:
            return options[pos][1]

    def enable_remote(self):
        from .login import Login, authorize

        self.present_window()
        opt = self.options
        verifier = ""
        if opt.provider == "dropbox" and opt.app_key:
            url, verifier = authorize(opt.app_key)
            self._launch(url)
            hint = "Approve access in Dropbox, then paste the authorization code here."
            title = "Dropbox authorization code"
        elif opt.provider == "dropbox":
            title = "Dropbox access token"
            hint = (
                "Paste a short-lived Dropbox API token for this session. To sign in through "
                "your browser instead, enter a public Dropbox app key in Settings."
            )
        else:
            title = "Nextcloud app password"
            hint = "Sign in as " + opt.username + " on " + opt.server + ". Use a dedicated app password."
        entry = Gtk.Entry()
        entry.set_visibility(False)
        entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
        entry.set_activates_default(True)
        secret = self._dialog(
            title,
            hint + " Gclsync keeps credentials in memory for this connection only.",
            entry,
            "Connect",
        )
        if secret:
            self._connect(Login(opt, secret, verifier))
        else:
            self.update()

    def open_drive_website(self):
        """Use the browser's own Google session without connecting the sync client."""
        self._launch("https://drive.google.com/")

    def open_accounts(self):
        from . import goa

        try:
            goa.open_accounts()
        except goa.GoaError as exc:
            self.message(str(exc))

    def legacy_status(self):
        from . import legacy

        def show(findings):
            self._dialog(
                "Previous Drive integration", legacy.report(findings), accept="Close", cancel=False
            )

        self.submit("Checking local Drive services", legacy.inspect, show)

    @staticmethod
    def _profile_label(profile):
        if profile.get("provider", "google") != "google":
            return profile["email"]
        source = "Browser" if profile["id"].startswith("google-browser:") else "Online Accounts"
        return profile["email"] + " · " + source

    def account_actions(self):
        rows = [
            ("GNOME Online Accounts…", self.open_accounts),
            ("Check previous Drive setup…", self.legacy_status),
        ]
        if self.options.provider != "google":
            rows = []
        elif not self.connected:
            rows.insert(0, ("Sign in with browser…", lambda: self.enable(browser=True)))
            rows.append(("Open Drive website (no sync)", self.open_drive_website))
        rows.insert(0, ("Settings…", self.settings))
        if self.connected:
            rows.append(("Disconnect to switch account", self.disable))
        else:
            rows.extend(
                ("Offline · " + self._profile_label(p), lambda p=p: self.offline_view(p))
                for p in self.profiles
                if p.get("provider", "google") == self.options.provider
            )
        if self.recovery and self.recovery.is_dir():
            rows.append(("Recovered files", lambda: self._folder(self.recovery)))
        rows += [
            None,
            ("Check for updates…", self.check_updates),
            ("Error log…", self.error_log),
            ("About Gclsync", self.about),
            ("Quit Gclsync", self.shutdown),
        ]
        return rows

    def check_updates(self):
        """Explicit only. This works even before a cloud account is configured."""
        if self.busy or self._modal or self.stopping or self.exiting:
            return
        from . import __version__, updates

        self.present_window()
        self.retries = [r for r in self.retries if r[3] != "update"]

        def checked(release):
            if release is None:
                self.status = "No newer stable package available"
                self.log(self.status)
                self._dialog(
                    "Gclsync " + __version__,
                    self.status + " on GitHub Releases.",
                    accept="Close",
                    cancel=False,
                )
                return
            from .client import bytes_text

            if self._dialog(
                "Gclsync " + release.version + " is available",
                f"Installed version  {__version__}\nGitHub Releases · kingbonj/gclsync\n\n"
                + release.filename
                + " · "
                + bytes_text(release.size)
                + "\n\nChoose a folder to save the verified package. You decide when to install it.",
                accept="Download .deb",
            ):
                self.choose_update_folder(release)

        self.submit(
            "Checking GitHub Releases", lambda: updates.check(self.cancel), checked, retry="update"
        )

    def choose_update_folder(self, release):
        from . import updates

        chooser = Gtk.FileChooserNative.new(
            "Save " + release.filename,
            self.host,
            Gtk.FileChooserAction.SELECT_FOLDER,
            "Download",
            "Cancel",
        )
        chooser.set_local_only(True)
        folder = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
        if folder:
            chooser.set_current_folder(folder)
        try:
            if self._run_modal(chooser) != Gtk.ResponseType.ACCEPT:
                return
            selected = chooser.get_filename()
            if not selected:
                return
            dest = Path(selected) / release.filename
        finally:
            chooser.destroy()

        def finished(path):
            self.status = "Verified " + path.name
            self.log(self.status)
            if self._dialog(
                "Download verified",
                f"{path}\n\nThe package matches GitHub’s SHA-256 checksum. "
                "Quit Gclsync before installing it with your Debian package manager.",
                accept="Open folder",
            ):
                self._folder(path.parent)

        self.submit(
            "Downloading " + release.filename,
            lambda: updates.download(release, dest, self._progress, self.cancel),
            finished,
            retry="update",
        )

    def error_log(self):
        path = diagnostics.log_path()
        found = path.is_file() or path.with_name("errors.log.1").is_file()
        detail = "Errors are recorded locally." if found else "No error log was found."
        if self._dialog(
            "Gclsync error log",
            f"{detail}\n\n{path}\n\n"
            "Logs include versions, error types and code locations. Nothing is sent automatically.",
            accept="Open folder" if found else "Close",
            cancel=found,
        ) and found:
            self._folder(path.parent)

    def about(self):
        from . import __version__

        self._dialog(
            "Gclsync  " + __version__,
            "A cloud file companion for Linux. Free software under the GNU GPL, version 3 or later.\n\n"
            "Connect when you need it. Sync now checks for remote changes. "
            "Only pinned files and folders are watched for edits while connected.\n\n"
            "If Google Drive appears as a device in your file manager, turn off Files for Google "
            "in Online Accounts. Keep the account itself signed in.",
            accept="Close",
            cancel=False,
        )

    def _folder(self, path):
        from . import goa

        try:
            goa.open_path(path)
        except goa.GoaError as exc:
            diagnostics.record("open-folder", exc)
            self.message(str(exc))

    def _launch(self, uri):
        try:
            Gtk.show_uri_on_window(self.host, uri, Gtk.get_current_event_time())
        except GLib.Error:
            self.message("No application could open this item.")

    def item_link(self, f):
        if self.options.provider == "google":
            return web_link(f)
        if self.options.provider == "onedrive" and self.connected:
            from .onedrive import web_link as onedrive_link

            return onedrive_link(f)
        if self.options.provider == "dropbox" and self.connected:
            link = f.get("webViewLink", "")
            try:
                u = urlsplit(link)
            except ValueError:
                return None
            if (
                u.scheme == "https"
                and u.netloc in {"www.dropbox.com", "dropbox.com"}
                and not any(c.isspace() for c in link)
            ):
                return link
        if self.options.provider == "nextcloud" and self.connected:
            link = f.get("webViewLink", "")
            base = self.client.api.server + "/index.php/f/"
            if link.startswith(base) and link[len(base) :].isdigit():
                return link
        return None

    def web(self, f):
        link = self.item_link(f)
        if link:
            self._launch(link)
        else:
            self.reference_actions(f)

    def copy_link(self, f):
        clip = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        link = self.item_link(f)
        if not link:
            return
        clip.set_text(link, -1)
        self.status = "Link copied · Sharing permissions unchanged"
        self.update()

    def open_local(self, pin, show=False):
        try:
            path = Path(pin["path"])
            if self.folder not in path.parents or ".." in path.parts:
                raise ValueError
            if any(p.is_symlink() for p in (*reversed(path.parents), path)):
                raise ValueError
            if show or path.is_dir():
                self._folder(path.parent if show else path)
                return
            if not path.is_file():
                raise ValueError
            typ, _ = Gio.content_type_guess(path.name, None)
            if (
                path.suffix.lower()
                in {
                    ".desktop",
                    ".gclsync",
                    ".gclsync-folder",
                    ".gsync",
                    ".gfolder",
                    ".clysync",
                    ".clysync-folder",
                    ".lnk",
                    ".url",
                }
                or os.access(path, os.X_OK)
                or Gio.content_type_can_be_executable(typ)
            ):
                self._folder(path.parent)
                return
            self._launch(path.as_uri())
        except (ValueError, OSError):
            self.message("This local copy is unavailable. Check Offline files and sync again.")

    def open_item(self, f):
        if self.busy:
            return
        if self.view == "offline":
            self.open_local(f)
        elif self.connected:
            if f.get("mimeType") == SHORTCUT:
                self.submit("Following shortcut", lambda: self.client.target(f), self.open_item)
            elif f.get("mimeType") == FOLDER and not f.get("trashed"):
                self.inside(f)
            else:
                self.web(f)

    def open_nemo(self, root=False):
        if self.view == "offline" and not root:
            if self.folder:
                self._folder(self.folder)
            return
        if not self.connected:
            return
        if root:
            args = ("root", self.root_title)
        else:
            page = self.parent_id if self.view == "folder" else ":view-" + self.view
            args = (page, self.title, self.items)
        self.submit("Preparing local file links", lambda: self.client.open_nemo(*args))

    def from_nemo(self, f):
        if f.get("mimeType") == SHORTCUT:
            self.submit("Following shortcut", lambda: self.client.target(f), self.from_nemo)
        elif f.get("mimeType") == FOLDER:
            self.submit("Opening " + f["name"], lambda: self.client.open_nemo(f["id"], f["name"]))
        else:
            self.reference_actions(f)

    def reference_actions(self, f):
        self.present_window()
        choices = [("Open in browser", lambda: self.web(f))] if self.item_link(f) else []
        if f["id"] in self.pins:
            choices.append(("Open offline copy", lambda: self.open_local(self.pins[f["id"]])))
        elif self._downloadable(f):
            choices.append(("Available offline", lambda: self.pin(f)))
        if self._downloadable(f):
            choices.append(("Save a copy…", lambda: self.save(f)))
        if self.item_link(f):
            choices.append(("Copy link", lambda: self.copy_link(f)))
        if not choices:
            self.message("No download is available for this file.")
            return
        action = self.choice(f["name"], choices)
        if action and self.connected and not self.busy:
            action()

    def change(self, title, job, retry=None):
        if not self.connected:
            return

        def done(_):
            self.log(title + " · Complete")
            self.refresh(sync=False)

        self.submit(title, job, done, retry=retry)

    def new_actions(self):
        rows = [("New folder…", lambda: self.create("folder")), ("Upload files…", self.upload), None]
        for kind in ("document", "spreadsheet", "presentation") if self.supports("native") else ():
            rows.append((EDITORS[kind] + "…", lambda k=kind: self.create(k)))
        if self.pending_move:
            rows += [None, ("Move here…", self.paste), ("Cancel move", self.clear_move)]
        return rows

    def create(self, kind):
        name = self.prompt(
            "New folder" if kind == "folder" else "Create in " + EDITORS[kind], accept="Create"
        )
        if not name:
            return
        parent = self.parent_id

        def create_item():
            api = self.client.api
            if kind == "folder":
                return api.create_folder(name, parent)
            return api.create_native(name, parent, GOOGLE + kind)

        self.change("Creating " + name, create_item)

    def upload(self):
        parent = self.parent_id
        chooser = Gtk.FileChooserNative.new(
            "Upload to " + self.title, self.host, Gtk.FileChooserAction.OPEN, "Upload", "Cancel"
        )
        chooser.set_local_only(True)
        chooser.set_select_multiple(True)
        try:
            if self._run_modal(chooser) != Gtk.ResponseType.ACCEPT:
                return
            paths = [Path(p) for p in chooser.get_filenames()]
        finally:
            chooser.destroy()
        self.upload_paths(paths, parent)

    def upload_paths(self, paths, parent, *, dropped=False):
        if not paths or not self.connected or self.busy:
            return
        completed = set()
        title = "Upload " + paths[0].name + (f" and {len(paths) - 1} more" if len(paths) > 1 else "")

        def work():
            if dropped:
                from .drops import validate_files

                validate_files([p for i, p in enumerate(paths, 1) if i not in completed])
            return self.client.upload(paths, parent, completed)

        self.change(title, work, retry="upload")

    def save(self, f):
        from .drive import export_name

        chooser = Gtk.FileChooserNative.new(
            "Save a copy", self.host, Gtk.FileChooserAction.SAVE, "Save", "Cancel"
        )
        chooser.set_local_only(True)
        chooser.set_do_overwrite_confirmation(True)
        name = export_name(f).replace("/", "_").strip(". ") or "Download"
        chooser.set_current_name(name)
        try:
            if self._run_modal(chooser) != Gtk.ResponseType.ACCEPT:
                return
            dest = Path(chooser.get_filename())
            try:
                before = dest.lstat()
            except FileNotFoundError:
                before = None
            except OSError:
                self.message("Cannot inspect that destination. Choose a different filename.")
                return
        finally:
            chooser.destroy()
        if self.connected:
            self.download_copy(f, dest, replace=before or False)

    def download_copy(self, f, dest, *, replace=False, dropped=False):
        def work():
            if dropped and any(p.is_symlink() for p in dest.parents):
                from .client import UserError

                raise UserError("Choose a local folder without symbolic links.")
            return self.client.save_copy(f, dest, replace=replace)

        def saved(path):
            self.status = "Saved " + path.name
            self.log(self.status)

        self.submit("Downloading " + dest.name, work, saved, retry="download")

    @staticmethod
    def _downloadable(f):
        from .drive import is_native, can_export

        return (not is_native(f) or can_export(f)) and f.get("capabilities", {}).get("canDownload", True)

    def pin(self, f):
        if f["mimeType"] == SHORTCUT:
            self.submit("Checking shortcut target", lambda: self.client.target(f), self.pin)
            return
        if f["mimeType"] == FOLDER:
            info = (
                "This downloads all supported files in this folder and its subfolders. "
                "For just a few files, cancel and select them individually.\n\n"
                "Sync and reconnect also download new files and resume pending downloads. "
                "Local edits and new files upload while connected. Google editor exports are read-only."
            )
        elif f["mimeType"].startswith(GOOGLE):
            info = "A read-only export will be kept on this device. Edit the original in Google Drive."
        else:
            info = "Edits to this copy upload when connected. Local deletions never trash the original."
        accept = "Keep entire folder offline" if f["mimeType"] == FOLDER else "Keep offline"
        if self._dialog("Keep “" + f["name"] + "” offline?", info, accept=accept):
            self.local_work("pin", f)

    def unpin(self, f):
        if self._dialog(
            "Make “" + f["name"] + "” online only?",
            "Gclsync will verify the online version before removing the local copy. The original stays online.",
            accept="Remove local copy",
        ):
            self.local_work("unpin", f["id"])

    def recover(self, f):
        folder = f["mimeType"] == FOLDER
        detail = (
            "This moves the local folder to Recovered files and downloads the entire online "
            "folder again, including supported files in subfolders, if available."
            if folder else
            "Move your local version to Recovered files and fetch the current online version if available."
        )
        if self._dialog(
            "Keep both versions?",
            detail + " You can open Recovered files from the account menu.",
            accept="Recover entire folder" if folder else "Recover",
        ):
            self.local_work("recover", f["id"])

    def rename(self, f, copy=False):
        title = "Make a copy" if copy else "Rename"
        name = self.prompt(title, ("Copy of " if copy else "") + f["name"])
        if not name or (not copy and name == f["name"]):
            return
        api = self.client.api
        if copy:
            parent = self.parent_id if self.view == "folder" else "root"
            self.change("Copying file", lambda: api.copy(f["id"], name, parent))
        else:
            self.change("Renaming item", lambda: api.update(f["id"], name=name))

    def start_move(self, f):
        self.pending_move = f
        self.status = "Open a destination folder, then choose New → Move here"
        self.update()

    def clear_move(self):
        self.pending_move = None
        self.status = "Ready"
        self.update()

    def paste(self):
        f = self.pending_move
        if not f:
            return
        dest = self.parent_id
        if dest in (f["id"], f["parents"][0]):
            self.message("Choose a different destination.")
            return
        if self._dialog(
            "Move “" + f["name"] + "” to “" + self.title + "”?",
            "Access may change when you move an item between shared folders.",
            accept="Move",
        ):
            self.pending_move = None
            self.change("Moving item", lambda: self.client.api.move(f["id"], f["parents"][0], dest))

    def permissions(self, f):
        def show(items):
            lines = [
                "{}   ·   {}".format(
                    p.get("emailAddress") or p.get("displayName") or p.get("domain") or p["type"],
                    p["role"],
                )
                for p in items
            ]
            scroll = Gtk.ScrolledWindow()
            scroll.set_size_request(410, 230)
            text = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR)
            text.get_buffer().set_text("\n".join(lines) or "No visible permissions.")
            scroll.add(text)
            self._dialog("Access to " + f["name"], widget=scroll, accept="Close", cancel=False)

        self.submit("Checking access", lambda: self.client.api.permissions(f["id"]), show)

    def share(self, f):
        email = self.prompt(
            "Share “" + f["name"] + "”", accept="Next", details="Enter one email address."
        )
        if not email:
            return
        roles = [("Viewer", "reader"), ("Editor", "writer")]
        if f["mimeType"] != FOLDER:
            roles.insert(1, ("Commenter", "commenter"))
        role = self.choice("Choose access for " + email, roles)
        if not role:
            return
        access = next(k for k, v in roles if v == role)
        if self._dialog(
            "Invite " + email + " as " + access + "?",
            "Google will email them a link to “" + f["name"] + "”.",
            accept="Share and notify",
        ):
            self.change("Sharing item", lambda: self.client.api.share(f["id"], email, role))

    def trash(self, f):
        restore = f.get("trashed", False)
        action = "Restore" if restore else "Move to Trash"
        detail = (
            "Return this item to Drive."
            if restore
            else "This will move the original in Google Drive to Trash."
        )
        if self.options.provider == "dropbox":
            action = "Delete from Dropbox"
            detail = "This removes the original from Dropbox. Recovery depends on the account retention period."
        elif self.options.provider == "onedrive":
            action = "Move to recycle bin"
            detail = "This moves the original to the OneDrive recycle bin."
        if self._dialog(action + " · " + f["name"] + "?", detail, accept=action):
            self.change(action, lambda: self.client.api.update(f["id"], trashed=not restore))

    def file_actions(self, f):
        online = self.connected and self.view != "offline"
        folder = f["mimeType"] == FOLDER
        pin = self.pins.get(f["id"])
        caps = f.get("capabilities", {})
        rows = []
        if online:
            if f.get("trashed") or self.view == "trash":
                return [("Restore…", lambda: self.trash(dict(f, trashed=True)))]
            if folder:
                rows.append(("Open folder", lambda: self.inside(f)))
            if self.item_link(f):
                rows += [
                    ("Open in browser", lambda: self.web(f)),
                    ("Copy link", lambda: self.copy_link(f)),
                ]
            if not folder and self._downloadable(f):
                rows.append(("Save a copy…", lambda: self.save(f)))
            if not pin and (folder or self._downloadable(f)):
                rows.append(("Available offline…", lambda: self.pin(f)))
        if pin:
            rows += [
                ("Open offline copy", lambda: self.open_local(pin)),
                ("Show in file manager", lambda: self.open_local(pin, True)),
            ]
            if self.connected:
                if pin["status"].startswith(("Conflict", "Error")):
                    rows.append(("Recover versions…", lambda: self.recover(pin)))
                if pin["root"]:
                    rows.append(("Make online only…", lambda: self.unpin(pin)))
                else:
                    rows.append(("Included in an offline folder", None))
        if not online or f.get("_team"):
            return rows
        if self.supports("star"):
            rows += [
                None,
                (
                    "Remove star" if f.get("starred") else "Add star",
                    lambda: self.change(
                        "Updating star",
                        lambda: self.client.api.update(f["id"], starred=not f.get("starred")),
                    ),
                ),
            ]
        if caps.get("canRename", True):
            rows.append(("Rename…", lambda: self.rename(f)))
        if not folder and caps.get("canCopy", True):
            rows.append(("Make a copy…", lambda: self.rename(f, True)))
        if f.get("parents") and caps.get("canMoveItemWithinDrive", True):
            rows.append(("Move to…", lambda: self.start_move(f)))
        if self.supports("permissions"):
            rows += [None, ("View access…", lambda: self.permissions(f))]
        if self.supports("share") and caps.get("canShare", True):
            rows.append(("Share…", lambda: self.share(f)))
        if self.supports("trash_item") and caps.get("canTrash", True):
            rows += [
                None,
                (
                    {"dropbox": "Delete from Dropbox…", "onedrive": "Move to recycle bin…"}.get(
                        self.options.provider, "Move to Trash…"
                    ),
                    lambda: self.trash(f),
                ),
            ]
        return rows
