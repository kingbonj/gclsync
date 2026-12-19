# SPDX-License-Identifier: GPL-3.0-or-later
"""User-initiated actions. Online items are never passed to a file manager as URIs."""

from pathlib import Path
import os
from urllib.parse import urlencode, urlsplit
from gi.repository import Gtk, Gdk, GLib, Gio
from .batch_actions import SelectionActions
from .batch_change import can_move
from .client import FOLDER, SHORTCUT, GOOGLE, EDITORS, bytes_text
from . import diagnostics, themes


def web_link(f):
    params = {"id": f["id"]}
    if f.get("resourceKey"):
        params["resourcekey"] = f["resourceKey"]
    return "https://drive.google.com/open?" + urlencode(params)


class Actions(SelectionActions):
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
            Gtk.ResponseType.CANCEL
            if cancel and (widget is None or isinstance(widget, Gtk.ScrolledWindow))
            else Gtk.ResponseType.OK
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
        rows = [
            ("New folder…", lambda: self.create("folder")),
            ("Upload files…", self.upload),
            ("Upload folders…", lambda: self.upload(folders=True)),
            None,
        ]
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

    def upload(self, *, folders=False):
        if not self._available() or self.view != "folder":
            return
        parent, title = self.parent_id, self.title
        chooser = Gtk.FileChooserNative.new(
            ("Choose folders for " if folders else "Upload to ") + title,
            self.host,
            Gtk.FileChooserAction.SELECT_FOLDER if folders else Gtk.FileChooserAction.OPEN,
            "Review" if folders else "Upload", "Cancel",
        )
        chooser.set_local_only(True)
        chooser.set_select_multiple(True)
        try:
            if self._run_modal(chooser) != Gtk.ResponseType.ACCEPT:
                return
            paths = [Path(p) for p in chooser.get_filenames()]
        finally:
            chooser.destroy()
        self.upload_paths(paths, parent, review=folders, destination=title)

    def _review_upload(self, batch, destination, *, queued=False):
        from .batch_change import item_name

        roots = [
            {"name": str(p), "mimeType": FOLDER if p in batch.root_folders else ""}
            for p in batch.paths
        ]
        account = (self.profile or {}).get("email")
        service = self.options.label + (" · " + account if account else "")
        target = item_name({"name": destination})
        detail = f"{service}\nDestination · {target}\n\n"
        detail += f"{batch.files:,} file{'s' if batch.files != 1 else ''}"
        if batch.folders:
            detail += f" · {batch.folders:,} folder{'s' if batch.folders != 1 else ''}"
        detail += " · " + bytes_text(batch.size)
        if batch.folders:
            detail += "\nIncludes subfolders and empty folders. Local originals stay in place."
        if batch.skipped:
            detail += (
                f"\nSkipped {batch.skipped:,} hidden, linked or unsupported "
                f"entr{'y' if batch.skipped == 1 else 'ies'}."
            )
        if queued:
            detail += "\nThe current transfer will continue. This selection will follow in order."
        accept = "Add to queue" if queued else "Upload"
        return self._review(roots, "Upload to " + target + "?", detail, accept)

    def upload_paths(self, paths, parent, *, review=True, destination=None):
        self.uploads.add(paths, parent, destination or self.title, review)

    def _resolve_upload(self, conflict, destination):
        from datetime import datetime
        from .batch_change import item_name

        def plain(value):
            return item_name({"name": str(value)})

        self.present_window()
        account = (self.profile or {}).get("email")
        service = self.options.label + (" · " + plain(account) if account else "")
        where = plain(destination) + "/" + plain(conflict.relative_parent)
        online_name = plain(conflict.existing_name)
        title = f"“{online_name}” already exists"
        lines = [service, "Destination · " + where, "", "From this computer · " + plain(conflict.path)]
        if len(online_name) > 60:
            title = "This name already exists"
            lines.insert(2, "Online · " + online_name)
        if conflict.matches > 1:
            lines.append(f"{conflict.matches} online items have this name. Choose a separate copy or skip it.")
        elif conflict.folder:
            lines.append("Keep both creates a separate folder. Skip leaves out this folder and its contents.")
        elif conflict.replaceable:
            sizes = f"Local · {bytes_text(conflict.size)}     Online · {bytes_text(conflict.existing_size)}"
            lines.append(sizes)
            if conflict.modified:
                try:
                    modified = datetime.fromisoformat(conflict.modified.replace("Z", "+00:00"))
                    lines.append("Last changed online · " + modified.astimezone().strftime("%d %b %Y, %H:%M"))
                except (ValueError, AttributeError, OverflowError, OSError):
                    pass
            lines.append("Replace updates the contents of the existing online file.")
        else:
            lines.append("This online item cannot be safely replaced.")
        lines.extend(("", f"Keep both uploads “{plain(conflict.duplicate)}”."))
        dialog = Gtk.MessageDialog(
            transient_for=self.host, modal=True, destroy_with_parent=True, text=title
        )
        self.uploads.dialog = dialog
        try:
            if max(map(len, lines)) > 90:
                scroll = Gtk.ScrolledWindow()
                scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
                scroll.set_size_request(420, 220)
                review = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR)
                review.get_buffer().set_text("\n".join(lines))
                scroll.add(review)
                dialog.get_message_area().pack_start(scroll, True, True, 4)
            else:
                dialog.format_secondary_text("\n".join(lines))
            dialog.add_button("Cancel upload", Gtk.ResponseType.CANCEL)
            dialog.add_button("Skip", Gtk.ResponseType.NO)
            if conflict.replaceable:
                button = dialog.add_button("Replace", Gtk.ResponseType.YES)
                button.get_style_context().add_class("destructive-action")
            keep = dialog.add_button("Keep both", Gtk.ResponseType.ACCEPT)
            keep.get_style_context().add_class("suggested-action")
            dialog.set_default_response(Gtk.ResponseType.ACCEPT)
            themes.style_dialog(self, dialog)
            dialog.show_all()
            return {
                Gtk.ResponseType.ACCEPT: "keep", Gtk.ResponseType.NO: "skip",
                Gtk.ResponseType.YES: "replace",
            }.get(self._run_modal(dialog), "cancel")
        finally:
            self.uploads.dialog = None
            dialog.destroy()

    def save(self, f):
        from .drops import suggested_name

        chooser = Gtk.FileChooserNative.new(
            "Save a copy", self.host, Gtk.FileChooserAction.SAVE, "Save", "Cancel"
        )
        chooser.set_local_only(True)
        chooser.set_do_overwrite_confirmation(False)
        chooser.set_current_name(suggested_name(f))
        try:
            if self._run_modal(chooser) != Gtk.ResponseType.ACCEPT:
                return
            dest = chooser.get_filename()
        finally:
            chooser.destroy()
        if dest and self.connected:
            self.download_copy(f, Path(dest))

    def download_copy(self, f, dest):
        from .batch_download import SingleDownload

        copy = SingleDownload(f, dest)

        def saved(path):
            self.status = "Saved " + path.name
            self.log(self.status)

        self.submit("Downloading " + dest.name, lambda: copy.run(self.client), saved, retry="download")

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

    def file_actions(self, f):
        online = self.connected and self.view != "offline"
        folder = f["mimeType"] == FOLDER
        pin = self.pins.get(f["id"])
        caps = f.get("capabilities", {})
        rows = []
        if online:
            if f.get("trashed") or self.view == "trash":
                if self.options.provider == "google" and caps.get("canUntrash", True):
                    return [("Restore…", lambda: self.trash_selection((f,), True))]
                return []
            if folder:
                rows.append(("Open folder", lambda: self.inside(f)))
                if not f.get("_team"):
                    rows.append(("Download folder…", lambda: self.download_selection((f,))))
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
        if not self.pending_move and self.supports("move") and can_move((f,)):
            rows.append(("Move to…", lambda: self.start_move((f,))))
        if self.supports("permissions"):
            rows += [None, ("View access…", lambda: self.permissions(f))]
        if self.supports("share") and caps.get("canShare", True):
            rows.append(("Share…", lambda: self.share(f)))
        if self.supports("trash_item") and caps.get("canTrash", True):
            rows += [None, (self._trash_label(False) + "…", lambda: self.trash_selection((f,)))]
        return rows
