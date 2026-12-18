# SPDX-License-Identifier: GPL-3.0-or-later
"""A single small GTK settings dialog, constructed only on demand."""

from gi.repository import Gtk
from . import themes, preferences
from .ui import add, box, label, style, selected
from .client import UserError


def note(text):
    widget = label(text, "muted")
    widget.set_line_wrap(True)
    widget.set_max_width_chars(56)
    return widget


class Settings(Gtk.Dialog):
    def __init__(self, a):
        super().__init__(
            title="Gclsync settings", transient_for=a.win, modal=True, destroy_with_parent=True
        )
        self.a = a
        self.current = a.options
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
        self.hint = add(body, note(""))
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
        self.fields.set_visible(key != "google")
        self.hint.set_text(
            {
                "google": "Use your Google login from GNOME Online Accounts. Files can stay switched off there.",
                "nextcloud": "Use the installation URL and username. Enter an app password only when you connect.",
                "dropbox": "Enter a public app key for browser sign-in, or leave it blank to use a short-lived access token when you connect.",
            }[key]
            + " The tray starts disconnected."
        )
        self.error.hide()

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
                    self.provider, self.theme, self.dark, server, username, app_key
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
                    self.error.set_text(
                        str(exc)
                        if isinstance(exc, UserError)
                        else "Could not save settings. Check your configuration directory."
                    )
                    self.error.show()
                    continue
                saved = True
                self.a.options = options
                if old.provider != options.provider:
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
