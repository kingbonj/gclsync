# SPDX-License-Identifier: GPL-3.0-or-later
"""A single small GTK settings dialog, constructed only on demand."""

from gi.repository import Gtk
from . import diagnostics, themes, preferences
from .ui import add, box, label, style, selected
from .client import UserError


def note(text):
    widget = label(text, "muted")
    widget.set_line_wrap(True)
    widget.set_max_width_chars(56)
    return widget


class Settings(Gtk.Dialog):
    def __init__(self, a, browser_setup=False):
        super().__init__(
            title="Gclsync settings", transient_for=a.win, modal=True, destroy_with_parent=True
        )
        self.a = a
        self.current = a.options
        self.browser_setup = browser_setup
        self.client_path = self.current.google_client_file
        self.provider = self.current.provider
        self.theme = a.theme
        self.dark = a.dark
        themes.style_dialog(a, self)
        self.set_resizable(False)
        self.set_default_size(518, -1)
        header = style(Gtk.HeaderBar(show_close_button=False, title="Settings"), "gs-bar")
        self.set_titlebar(header)
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda *_: self.response(Gtk.ResponseType.CANCEL))
        header.pack_start(cancel)
        save = style(Gtk.Button(label="Save"), "primary")
        save.connect("clicked", lambda *_: self.response(Gtk.ResponseType.OK))
        header.pack_end(save)
        body = add(self.get_content_area(), box(True, 11), True)
        body.set_border_width(22)
        add(body, label("Cloud service", "heading"))
        group = add(body, box(gap=6))
        group.set_homogeneous(True)
        self.services = {}
        for key, name in preferences.PROVIDERS.items():
            btn = add(group, Gtk.Button(label=name), True)
            btn.connect("clicked", lambda _, k=key: self.select(k))
            self.services[key] = btn
        self.fields = add(body, box(True, 7))
        self.server = self.entry("Nextcloud URL", "https://cloud.example.org", self.current.server)
        self.user = self.entry("Username", "Nextcloud username", self.current.username)
        self.key = self.entry("App key", "Dropbox public app key (optional)", self.current.app_key)
        self.sign_in_row = add(self.fields, box(gap=8))
        add(self.sign_in_row, label("Google sign-in"))
        self.sign_in = add(self.sign_in_row, Gtk.ComboBoxText(), True)
        for key, title in (
            ("auto", "Automatic"), ("browser", "Web browser"), ("goa", "GNOME Online Accounts")
        ):
            self.sign_in.append(key, title)
        self.sign_in.set_active_id("browser" if browser_setup else self.current.google_auth)
        self.sign_in.get_accessible().set_name("Google sign-in")
        self.client_row = add(self.fields, box(gap=8))
        add(self.client_row, label("Desktop client"))
        self.client_button = add(self.client_row, Gtk.Button(), True)
        self.client_button.connect("clicked", self.choose_client)
        self.clear_client = add(self.client_row, Gtk.Button(label="Reset"))
        self.clear_client.connect("clicked", lambda *_: self.set_client(""))
        help_button = add(self.sign_in_row, Gtk.Button(label="Setup help"))
        help_button.connect("clicked", self.client_help)
        self.hint = add(body, note(""))
        self.sign_in.connect("changed", lambda *_: self.select(self.provider))
        if a.connected:
            group.set_sensitive(False)
            self.fields.set_sensitive(False)
            add(body, note("Disconnect before changing the service or account."))
        add(body, Gtk.Separator(), False, 3)
        add(body, label("Appearance", "heading"))
        add(body, note("Choose a palette for the window and panel icon."))
        self.tiles = {}
        grid = add(body, Gtk.Grid(column_homogeneous=True, column_spacing=8, row_spacing=8))
        for column, (key, name) in enumerate(themes.NAMES.items()):
            for row, dark in enumerate((False, True)):
                tile = style(Gtk.Button(), "palette", key + ("-dark" if dark else "-light"))
                cell = box(True, 4)
                tile.add(cell)
                logo = themes.tray_icon(key, dark, "ready")
                themes.set_icon(add(cell, Gtk.Image()), logo, 36)
                text = name + (" Dark" if dark else " Light")
                if key == "srcery" and not dark:
                    text += " (adapted)"
                    tile.set_tooltip_text("Gclsync’s light adaptation of the Srcery dark palette.")
                add(cell, label(text, align=0.5))
                tile.get_accessible().set_name(text)
                tile.connect("clicked", lambda _, k=key, d=dark: self.preview(k, d))
                self.tiles[key, dark] = tile
                grid.attach(tile, column, row, 1, 1)
        self.error = add(body, note(""))
        style(self.error, "danger")
        self.show_all()
        self.error.hide()
        self.select(self.provider)
        self.mark()

    def set_client(self, filename):
        self.client_path = filename
        self.client_button.set_label("Change JSON…" if filename else "Choose JSON…")
        self.client_button.set_tooltip_text(filename or "Use a client file installed by you or your administrator")
        self.clear_client.set_visible(bool(filename))
        if self.browser_setup and self.provider == "google" and self.sign_in.get_active_id() == "browser":
            self.hint.set_text(
                "Client selected. Save, then connect again to sign in with your browser."
                if filename else
                "No OAuth client found. Choose your own Desktop app JSON or switch to "
                "GNOME Online Accounts. Setup help explains both options."
            )
        self.error.hide()

    def choose_client(self, *_):
        chooser = Gtk.FileChooserNative.new(
            "Choose a Google Desktop app client", self, Gtk.FileChooserAction.OPEN, "Choose", "Cancel"
        )
        chooser.set_local_only(True)
        files = Gtk.FileFilter()
        files.set_name("Google Desktop app JSON")
        files.add_pattern("*.json")
        chooser.add_filter(files)
        try:
            if self.a._run_modal(chooser) == Gtk.ResponseType.ACCEPT:
                path = chooser.get_filename()
                if path:
                    self.set_client(path)
        finally:
            chooser.destroy()

    def client_help(self, *_):
        dialog = Gtk.MessageDialog(
            transient_for=self, modal=True, destroy_with_parent=True, text="Set up Google Drive"
        )
        dialog.format_secondary_text(
            "GNOME Online Accounts\n"
            "Add Google in GNOME Settings → Online Accounts. On Cinnamon, KDE Plasma or Xfce, "
            "you can use gnome-online-accounts-gtk. The Files switch can stay off. "
            "You don’t need your own Google Cloud project.\n\n"
            "Browser sign-in for sync\n"
            "Choose a Google Desktop app OAuth JSON file from you or your administrator. "
            "Gclsync supplies no credentials and creates no Google Cloud project. "
            "It requests full Drive access directly from Google. Keep the file private.\n\n"
            "Website only\n"
            "Choose Open Drive website on the welcome screen to use your normal browser login "
            "without connecting Gclsync."
        )
        dialog.add_button("Close", Gtk.ResponseType.CLOSE)
        dialog.add_button("Google OAuth guide", Gtk.ResponseType.OK)
        themes.style_dialog(self.a, dialog)
        try:
            if self.a._run_modal(dialog) == Gtk.ResponseType.OK:
                self.a._launch("https://developers.google.com/workspace/drive/api/quickstart/python")
        finally:
            dialog.destroy()

    def entry(self, title, placeholder, text):
        row = add(self.fields, box(gap=8))
        caption = add(row, label(title))
        caption.set_size_request(112, -1)
        field = add(row, Gtk.Entry(), True)
        field.set_placeholder_text(placeholder)
        field.set_text(text)
        field.get_accessible().set_name(title)
        return field

    def select(self, key):
        self.provider = key
        for k, btn in self.services.items():
            selected(btn, "primary", key == k)
        self.server.get_parent().set_visible(key == "nextcloud")
        self.user.get_parent().set_visible(key == "nextcloud")
        self.key.get_parent().set_visible(key == "dropbox")
        mode = self.sign_in.get_active_id()
        self.sign_in_row.set_visible(key == "google")
        self.client_row.set_visible(key == "google" and mode != "goa")
        self.hint.set_text(
            {
                "google": {
                    "auto": "Connect checks GNOME Online Accounts first, then looks for an OAuth "
                            "client supplied by you or your administrator.",
                    "browser": "Browser sync needs your own Google Desktop app OAuth JSON. "
                               "Gclsync does not provide a client or create one for you.",
                    "goa": "Add Google in GNOME Online Accounts. You can leave Files off. "
                           "No personal Google Cloud project is needed.",
                }[mode],
                "nextcloud": "Use the installation URL and username. Enter an app password only when you connect.",
                "dropbox": "Enter a public app key for browser sign-in, or leave it blank to use a short-lived access token when you connect.",
            }[key]
            + " Gclsync starts disconnected."
        )
        self.set_client(self.client_path)

    def mark(self):
        for pair, w in self.tiles.items():
            selected(w, "primary", pair == (self.theme, self.dark))

    def preview(self, key, dark):
        self.theme, self.dark = key, dark
        themes.apply(self.a, key, dark)
        self.mark()
        self.a.update()

    def run_settings(self):
        saved = False
        try:
            while self.a._run_modal(self) == Gtk.ResponseType.OK:
                old = self.current
                server = (
                    self.server.get_text().strip().rstrip("/")
                    if self.provider == "nextcloud"
                    else old.server
                )
                username = self.user.get_text().strip() if self.provider == "nextcloud" else old.username
                app_key = self.key.get_text().strip() if self.provider == "dropbox" else old.app_key
                options = preferences.Options(
                    self.provider, self.theme, self.dark, server, username, app_key,
                    self.sign_in.get_active_id(), self.client_path,
                )
                try:
                    if self.provider == "nextcloud":
                        from .providers import validate_server
                        from .drive import DriveError

                        try:
                            validate_server(server)
                        except DriveError as err:
                            raise UserError(str(err)) from None
                    preferences.save(options)
                except (UserError, OSError) as exc:
                    if isinstance(exc, OSError):
                        diagnostics.record("save-settings", exc)
                    self.error.set_text(
                        str(exc)
                        if isinstance(exc, UserError)
                        else "Could not save settings. Check your configuration directory."
                    )
                    self.error.show()
                    continue
                saved = True
                self.a.options = options
                if (
                    old.provider != options.provider or old.google_auth != options.google_auth
                    or old.google_client_file != options.google_client_file
                ):
                    self.a.profile = None
                    self.a.folder = self.a.recovery = None
                    self.a.pins = {}
                    self.a.view = "home"
                    self.a.error = ""
                    self.a.status = "Disconnected · No cloud connection"
                    self.a.legacy_warning = False
                if self.a.invalid_settings:
                    self.a.invalid_settings = False
                    self.a.error = ""
                break
        finally:
            if not saved:
                themes.apply(self.a, self.current.theme, self.current.dark)
            self.destroy()
            self.a.render()
