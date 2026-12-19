# SPDX-License-Identifier: GPL-3.0-or-later
"""GTK 3 window and tray surfaces. All methods here run on the desktop thread."""

from datetime import datetime
from itertools import islice
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk, GLib, Pango
from . import themes, drops
from .file_views import FileColumns
from .selection import FileSelection
from .client import FOLDER, SHORTCUT, bytes_text

VIEWS = {
    "folder": ("My Drive", "folder-symbolic"),
    "shared": ("Shared with me", "system-users-symbolic"),
    "drives": ("Shared drives", "network-server-symbolic"),
    "recent": ("Recent", "document-open-recent-symbolic"),
    "starred": ("Starred", "starred-symbolic"),
    "trash": ("Trash", "user-trash-symbolic"),
    "offline": ("Offline files", "folder-download-symbolic"),
    "activity": ("Activity", "view-list-symbolic"),
    "search": ("Search results", "edit-find-symbolic"),
}


def style(o, *classes):
    for css in classes:
        o.get_style_context().add_class(css)
    return o


def selected(widget, css, enabled):
    getattr(widget.get_style_context(), "add_class" if enabled else "remove_class")(css)


def box(vertical=False, gap=0, css=None):
    o = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL, spacing=gap
    )
    return style(o, css) if css else o


def add(parent, widget, expand=False, pad=0):
    parent.pack_start(widget, expand, expand, pad)
    return widget


def icon(name, size=16):
    i = Gtk.Image.new_from_icon_name(name, Gtk.IconSize.BUTTON)
    i.set_pixel_size(size)
    return i


def label(text="", css=None, clip=False, align=0):
    w = Gtk.Label(label=text, xalign=align)
    if clip:
        w.set_ellipsize(Pango.EllipsizeMode.END)
        w.set_max_width_chars(1)
    if css:
        style(w, css)
    return w


def button(text, callback=None, glyph=None, css=None, tip=None):
    b = Gtk.Button()
    if css:
        style(b, css)
    line = box(gap=9)
    if glyph:
        add(line, icon(glyph, 17))
    if text:
        add(line, label(text), True)
    b.add(line)
    if callback:
        b.connect("clicked", lambda w: callback())
    if tip:
        b.set_tooltip_text(tip)
    b.get_accessible().set_name(text or tip or glyph or "Action")
    return b


def file_check(name):
    check = style(Gtk.CheckButton(), "file-check")
    check.set_can_focus(False)
    check.set_valign(Gtk.Align.CENTER)
    check.set_size_request(20, -1)
    check.set_tooltip_text(name)
    check.get_accessible().set_name(name)
    return check


def menu(entries):
    result = style(Gtk.Menu(), "gs-menu")
    for it in entries:
        if it is None:
            result.append(Gtk.SeparatorMenuItem())
        else:
            title, fn = it
            item = Gtk.MenuItem.new_with_label(title)
            if isinstance(fn, list):
                item.set_submenu(menu(fn))
            elif fn is None:
                item.set_sensitive(False)
            else:
                item.connect("activate", lambda _item, func=fn: func())
            result.append(item)
    result.show_all()
    return result


def file_icon(f, size=18):
    mt = f.get("mimeType", "")
    if mt == FOLDER:
        g, c = "folder-symbolic", "folder"
    elif mt == SHORTCUT:
        g, c = "insert-link-symbolic", "note"
    elif "pdf" in mt:
        g, c = "x-office-document-symbolic", "pdf"
    elif "spreadsheet" in mt or "excel" in mt or "csv" in mt:
        g, c = "x-office-spreadsheet-symbolic", "sheet"
    elif mt.startswith("image/") or "presentation" in mt:
        g, c = "image-x-generic-symbolic", "image"
    elif mt.startswith(("video/", "audio/")):
        g, c = "media-playback-start-symbolic", "media"
    else:
        g, c = "text-x-generic-symbolic", "note"
    return style(icon(g, size), "glyph", c)


def date_text(raw):
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone().strftime("%d %b %Y")
    except (AttributeError, ValueError):
        return "—"


class Page(Gtk.Box):
    """A service view. Its widgets and session stay together across windows."""

    def __init__(self, app):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.a = app
        self.host = None
        self.nav = {}
        self._popup = None
        self._changing = False
        self.tab = box(gap=8, css="service-tab")
        self.tab_mark = add(self.tab, icon("network-offline-symbolic", 15))
        self.tab_name = add(self.tab, label(app.options.label), True)
        self.close_button = add(self.tab, button(
            "", self.close_tab, "window-close-symbolic", "flat",
            "Hide tab (Ctrl+W). Connections and transfers stay active.",
        ))
        self.tab.show_all()
        self.heading = box(gap=8)
        self.logo = add(self.heading, Gtk.Image())
        add(self.heading, label("Gclsync", "brand"))
        self.services = add(self.heading, button(
            "Services", None, "pan-down-symbolic", "flat",
            "Open a service or move this tab to another window",
        ))
        self.services.connect("clicked", lambda w: self.host.services_menu(w))
        self.heading.show_all()
        self.controls = box(gap=10)
        self.power = Gtk.Switch()
        self.power.set_valign(Gtk.Align.CENTER)
        self.power.set_tooltip_text("Enable or disconnect Google Drive")
        self.power.connect("notify::active", self._toggle)
        self.power.get_accessible().set_name("Enable Google Drive")
        self.state_label = label("Disconnected", "state")
        self.settings_button = add(
            self.controls, button("", app.settings, "preferences-system-symbolic", "flat", "Settings")
        )
        add(self.controls, self.state_label)
        add(self.controls, self.power)
        self.controls.show_all()
        body = add(self, box(), True)
        sidebar = add(body, Gtk.ScrolledWindow())
        sidebar.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sidebar.set_shadow_type(Gtk.ShadowType.NONE)
        sidebar.set_min_content_width(204)
        side = box(True, 3, "gs-side")
        side.set_size_request(204, -1)
        sidebar.add(side)
        for title, keys in [
            ("GOOGLE DRIVE", ["folder", "shared", "drives", "recent", "starred", "trash"]),
            ("ON THIS DEVICE", ["offline", "activity"]),
        ]:
            section = add(side, label(title, "section"))
            if "folder" in keys:
                self.service_section = section
            for k in keys:
                text, glyph = VIEWS[k]
                self.nav[k] = add(side, button(text, lambda key=k: app.goto(key), glyph, "nav"))
        add(side, box(), True)
        self.storage = add(side, box(True, 8), False, 10)
        self.disk_text = add(self.storage, label("", "muted", True))
        self.usage = add(self.storage, Gtk.ProgressBar())
        add(side, Gtk.Separator(), False, 6)
        account = style(Gtk.Button(), "flat", "profile")
        act = box(gap=7)
        account.add(act)
        add(act, style(icon("avatar-default-symbolic", 17), "usericon"))
        lines = add(act, box(True, 2), True)
        self.account_name = add(lines, label("Account", "strong", True))
        self.account_email = add(lines, label("Not connected", "muted", True))
        add(side, account)
        account.connect("clicked", lambda w: self.show_menu(w, app.account_actions()))
        self.account = account
        main = add(body, box(True, 0, "main"), True)
        self.warning = add(main, box(gap=10, css="warning"))
        add(self.warning, icon("dialog-warning-symbolic", 18))
        self.warning_text = add(self.warning, label(), True)
        self.warning_text.set_line_wrap(True)
        self.warning_text.set_max_width_chars(68)
        self.warning_text.set_selectable(True)
        add(
            self.warning, button("", lambda: app.message(""), "window-close-symbolic", "flat", "Dismiss")
        )
        self.device_note = add(main, box(gap=10, css="device-note"))
        add(self.device_note, style(icon("dialog-information-symbolic"), "accent"))
        note = add(
            self.device_note,
            label("GNOME also lists Drive as a device. Switch off Files in Online Accounts to hide it."),
            True,
        )
        note.set_line_wrap(True)
        note.set_max_width_chars(53)
        self.note_text = note
        add(self.device_note, button("Details", self.note_details, None, "flat"))
        add(self.device_note, button("", self.hide_note, "window-close-symbolic", "flat", "Dismiss"))
        self.dismissed = None
        self.pages = add(main, Gtk.Stack(), True)
        self._landing()
        self._files()
        footer = add(self, box(gap=10, css="bottom"))
        self.status_icon = add(footer, icon("network-offline-symbolic", 16))
        self.status = add(footer, label("", "muted", True), True)
        self.progress = add(footer, Gtk.ProgressBar())
        self.progress.set_size_request(138, -1)
        self.amount = add(footer, label("", "number"))
        self.queue_button = add(
            footer, button("Queue", lambda: self.show_menu(self.queue_button, app.uploads.menu()),
                           None, "flat", "Review or remove waiting uploads")
        )
        self.queue_count = self.queue_button.get_child().get_children()[0]
        self.retry = add(
            footer,
            button(
                "Retry",
                app.retry_transfer,
                "view-refresh-symbolic",
                "primary",
                "Retry a failed or cancelled transfer",
            ),
        )
        self.cancel = add(
            footer, button("", app.cancel_task, "process-stop-symbolic", "flat", "Cancel task")
        )
        themes.style_window(app, self)
        self.show_all()
        self.set_state()
        self.render()

    def note_details(self):
        if self.a.busy:
            return
        if self.a.legacy_warning:
            self.a.legacy_status()
        else:
            self.a.open_accounts()

    def hide_note(self):
        self.dismissed = self.a.generation
        self.device_note.hide()

    def _landing(self):
        pane = box(True, 12)
        pane.set_valign(Gtk.Align.CENTER)
        pane.set_halign(Gtk.Align.CENTER)
        self.illustration = add(pane, Gtk.Image())
        self.welcome = add(pane, label("Connect your Google Drive", "hero", align=0.5))
        detail = label("", "detail", align=0.5)
        detail.set_line_wrap(True)
        detail.set_max_width_chars(64)
        detail.set_justify(Gtk.Justification.CENTER)
        self.detail = add(pane, detail)
        actions = add(pane, box(gap=10), False, 12)
        actions.set_halign(Gtk.Align.CENTER)
        self.start = add(actions, button("Connect Drive", self.a.enable, "go-next-symbolic", "primary"))
        add(actions, button("Offline files", lambda: self.a.goto("offline"), "folder-download-symbolic"))
        links = add(pane, box(gap=12))
        links.set_halign(Gtk.Align.CENTER)
        self.accounts_link = add(links, button(
            "Sign in with browser", lambda: self.a.enable(browser=True), None, "link",
            "Connect Gclsync using a Google Desktop app OAuth client you or your administrator supply.",
        ))
        self.service_link = add(links, button("Connection settings", self.a.settings, None, "link"))
        self.website_link = add(links, button(
            "Open Drive website (no sync)", self.a.open_drive_website, None, "link",
            "Use Google Drive in your browser. Gclsync stays disconnected.",
        ))
        self.pages.add_named(pane, "home")

    def _files(self):
        pane = box(True)
        tools = add(pane, box(gap=7), False, 16)
        tools.set_margin_start(16)
        tools.set_margin_end(16)
        self.grid_select_all = add(tools, file_check("Select all items (Ctrl+A)"))
        # Reserve the same toolbar height throughout a drag. Keep the view
        # switch accessible while the contextual actions are showing.
        self.action_stack = add(tools, Gtk.Stack(), True)
        line = box(gap=7)
        self.action_stack.add_named(line, "normal")
        self.selection_bar = box(gap=7, css="selection-actions")
        self.action_stack.add_named(self.selection_bar, "selection")
        self.clear_button = add(self.selection_bar, button(
            "", self.clear_selection, "window-close-symbolic", "flat", "Clear selection (Esc)"
        ))
        self.selection_count = add(self.selection_bar, label("", "strong", True), True)
        self.selection_buttons = [
            add(self.selection_bar, button(text, lambda i=i: self._perform_selection(i), glyph))
            for i, (text, glyph) in enumerate((
                ("Download", "folder-download-symbolic"),
                ("Move", "go-jump-symbolic"),
                ("Trash", "user-trash-symbolic"),
            ))
        ]
        self.move_bar = add(pane, box(gap=8, css="move-bar"))
        self.move_count = add(self.move_bar, label("", "strong", True), True)
        self.cancel_move_button = add(
            self.move_bar, button("Cancel", lambda: self.a.clear_move(), None, "flat")
        )
        self.move_here_button = add(
            self.move_bar, button("Move here", lambda: self.a.paste(), None, "primary")
        )
        self.back = add(line, button("", self.a.back, "go-previous-symbolic", "flat", "Back to parent"))
        self.title_text = add(line, label("", "heading", True), True)
        self.search = add(
            line, button("", self.toggle_search, "edit-find-symbolic", "flat", "Search Drive")
        )
        self.refresh = add(
            line, button("", self.a.refresh, "view-refresh-symbolic", "flat", "Sync and refresh")
        )
        self.layout = "list"
        self.on_layout_change = lambda layout: None
        self.view_switch = add(tools, box(css="view-switch"))
        self.list_button = self._layout_button("list", "List view", "view-list-symbolic")
        self.grid_button = self._layout_button("grid", "Grid view", "view-grid-symbolic", self.list_button)
        self.nemo = add(line, button("Open in file manager", self.a.open_nemo, "folder-open-symbolic"))
        self.new = add(line, button("New", None, "list-add-symbolic", "primary"))
        self.new.connect("clicked", lambda w: self.show_menu(w, self.a.new_actions()))
        self.query = add(pane, Gtk.SearchEntry(), False, 6)
        self.query.set_margin_start(19)
        self.query.set_margin_end(19)
        self.query.set_placeholder_text("Search filenames in Google Drive and press Enter")
        self.query.connect("activate", lambda w: self.a.search(w.get_text().strip()))
        self.query.connect("stop-search", lambda w: self.toggle_search())
        overlay = add(pane, Gtk.Overlay(), True)
        self.listpane = Gtk.Stack()
        self.listpane.set_homogeneous(False)
        overlay.add(self.listpane)
        self.drop_hint = label("", "drop-hint", True, align=0.5)
        self.drop_hint.set_valign(Gtk.Align.END)
        self.drop_hint.set_margin_bottom(14)
        self.drop_hint.set_margin_start(20)
        self.drop_hint.set_margin_end(20)
        self.drop_hint.set_no_show_all(True)
        overlay.add_overlay(self.drop_hint)
        overlay.set_overlay_pass_through(self.drop_hint, True)
        # Keep the header and rows on the same horizontal adjustment.
        # Very wide custom columns should scroll instead of widening the window.
        table = Gtk.ScrolledWindow()
        table.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        self.listpane.add_named(table, "list")
        table_body = box(True)
        table.add(table_body)
        self.columns = FileColumns()
        self.headers = add(table_body, self.columns.bar)
        self.select_all = add(self.headers, file_check("Select all items (Ctrl+A)"))
        self.select_all.set_margin_end(FileColumns.GAP)
        self.headers.reorder_child(self.select_all, 0)
        self.scroll = scroll = add(table_body, Gtk.ScrolledWindow(), True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.rows = style(Gtk.ListBox(), "filelist")
        self.rows.set_activate_on_single_click(False)
        self.rows.connect("row-activated", self._activate)
        self.rows.connect("popup-menu", self._keyboard_menu)
        scroll.add(self.rows)
        # GTK can reserve space for non-overlay scrollbars on some desktops.
        self._header_pending = False
        self.rows.connect("size-allocate", self._align_header)
        self.grid_scroll = Gtk.ScrolledWindow()
        self.grid_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.listpane.add_named(self.grid_scroll, "grid")
        self.grid = style(Gtk.FlowBox(), "filegrid")
        self.grid.set_activate_on_single_click(False)
        self.grid.set_homogeneous(True)
        self.grid.set_min_children_per_line(1)
        self.grid.set_max_children_per_line(24)
        self.grid.set_column_spacing(10)
        self.grid.set_row_spacing(10)
        self.grid.set_valign(Gtk.Align.START)
        self.grid.connect("child-activated", self._activate)
        self.grid.connect("popup-menu", self._keyboard_menu)
        self.grid_scroll.add(self.grid)
        # GTK's own cursor and selection gestures need the viewport's
        # adjustments even when a pointer drag starts in the gap between tiles.
        self.grid.set_hadjustment(self.grid_scroll.get_hadjustment())
        self.grid.set_vadjustment(self.grid_scroll.get_vadjustment())
        self.selection = FileSelection(self, overlay)
        empty = box(True, 10)
        empty.set_valign(Gtk.Align.CENTER)
        empty.set_halign(Gtk.Align.CENTER)
        self.empty_icon = add(empty, style(icon("folder-symbolic", 40), "accent"))
        self.empty_title = add(empty, label("", "heading", align=0.5))
        self.empty_info = add(empty, label("", "detail", align=0.5))
        self.empty_info.set_justify(Gtk.Justification.CENTER)
        self.listpane.add_named(empty, "empty")
        self.pages.add_named(pane, "files")
        drops.enable_uploads(self)
        self.limit = 120

    def _align_header(self, rows, allocation):
        gap = max(0, self.scroll.get_allocated_width() - allocation.width)
        if not self._header_pending and gap != self.headers.get_margin_end():
            # Parent allocations are still in progress. GTK may discard a
            # synchronous resize, so coalesce the updates after this frame.
            self._header_pending = True
            GLib.idle_add(self._apply_header_gap)

    def _apply_header_gap(self):
        self._header_pending = False
        if self.rows.get_mapped():
            gap = self.scroll.get_allocated_width() - self.rows.get_allocated_width()
            self.headers.set_margin_end(max(0, gap))
        return GLib.SOURCE_REMOVE

    def _layout_button(self, name, tip, glyph, group=None):
        button = add(self.view_switch, style(Gtk.RadioButton.new_from_widget(group), "view-toggle"))
        button.set_mode(False)
        button.add(icon(glyph, 17))
        button.get_accessible().set_name(tip)
        button.set_tooltip_text(tip)
        button.connect("toggled", lambda w: self.set_layout(name) if w.get_active() else None)
        return button

    def set_layout(self, name):
        if name not in ("list", "grid") or name == self.layout:
            return
        self.layout = name
        (self.grid_button if name == "grid" else self.list_button).set_active(True)
        if self.a.view not in ("home", "activity"):
            self.render(keep=True)
        self.on_layout_change(name)

    def drop_row(self, x, y):
        """Hit-test the visible file, accounting for scrolling on both axes."""
        mode = self.listpane.get_visible_child_name()
        if mode not in ("list", "grid"):
            return None
        child = self.grid if mode == "grid" else self.rows
        pos = self.listpane.translate_coordinates(child, x, y)
        if not pos or min(pos) < 0:
            return None
        if mode == "grid":
            return self.grid.get_child_at_pos(*pos)
        # The fixed header may overlap a row that is scrolled out of view.
        viewport = self.listpane.translate_coordinates(self.scroll, x, y)
        if not viewport or viewport[1] < 0 or viewport[1] >= self.scroll.get_allocated_height():
            return None
        return self.rows.get_row_at_y(pos[1])

    def _toggle(self, *_):
        if not self._changing:
            self.a.toggle()

    def close_tab(self):
        if self.host:
            self.host.close_tab(self)

    def toggle_search(self):
        self.query.set_visible(not self.query.get_visible())
        if self.query.get_visible():
            self.query.grab_focus()

    def show_menu(self, anchor, items, event=None):
        if not items:
            return
        self._popup = menu(items)
        if event:
            self._popup.popup_at_pointer(event)
        else:
            self._popup.popup_at_widget(anchor, Gdk.Gravity.SOUTH_EAST, Gdk.Gravity.NORTH_EAST, None)

    def _activate(self, rows, row):
        if not self.a.busy and getattr(row, "item", None):
            self.a.open_item(row.item)

    def selected_items(self):
        return self.selection.items()

    def clear_selection(self):
        self.selection.clear()

    def _selection_changed(self):
        items = self.selected_items()
        self.action_stack.set_visible_child_name("selection" if items else "normal")
        self.selection_count.set_text(f"{len(items):,} selected")
        if not items:
            return
        for b, (name, action) in zip(self.selection_buttons, self.a.selection_actions(items)):
            b.set_sensitive(action is not None and not self.a.busy)
            b.set_tooltip_text(name)
            b.get_accessible().set_name(name)
        destructive = self.selection_buttons[-1]
        name = destructive.get_tooltip_text()
        text, glyph = (
            ("Restore", "edit-undo-symbolic") if name.startswith("Restore") else
            ("Delete", "edit-delete-symbolic") if name.startswith("Delete") else
            ("Recycle", "user-trash-symbolic") if "recycle" in name.lower() else
            ("Trash", "user-trash-symbolic")
        )
        image, title = destructive.get_child().get_children()
        image.set_from_icon_name(glyph, Gtk.IconSize.BUTTON)
        title.set_text(text)

    def _perform_selection(self, index):
        items = self.selected_items()
        if items and not self.a.busy:
            action = self.a.selection_actions(items)[index][1]
            if action is not None:
                action()

    def _move_state(self):
        a = self.a
        show = bool(a.pending_move and a.connected and a.view not in ("home", "offline", "activity"))
        self.move_bar.set_visible(show)
        if show:
            n = len(a.pending_move)
            self.move_count.set_text(f"Choose a destination for {n:,} item{'s' if n != 1 else ''}")
            self.move_here_button.set_sensitive(not a.busy and a.view == "folder")
            self.cancel_move_button.set_sensitive(not a.busy)

    def _selected(self):
        return next((row for key, row in self.selection.rows.items() if key in self.selection.ids), None)

    def _item_menu(self, row, anchor, event=None):
        if self.a.busy:
            return
        if row.item["id"] not in self.selection.ids:
            self.selection.click(row)
        if len(self.selection.ids) > 1:
            actions = self.a.selection_actions(self.selected_items())
        else:
            actions = self.a.file_actions(row.item)
        self.show_menu(anchor, actions, event)

    def _context(self, row, event):
        if event.button == 3:
            self._item_menu(row, row, event)
            return True
        return False

    def _keyboard_menu(self, *_):
        row = self._selected()
        if row:
            self._item_menu(row, row)
            return True
        return False

    def _file_row(self, f):
        grid = self.layout == "grid"
        row = Gtk.FlowBoxChild() if grid else Gtk.ListBoxRow()
        row.item = f
        row.check = file_check("Select " + f["name"])
        row.connect("button-press-event", self._context)
        # Both layouts need a real GTK input window for X11 direct save.
        source = Gtk.EventBox()
        row.add(source)
        drops.enable_download(self, source, f)
        line = box(grid, 7 if grid else FileColumns.GAP)
        source.add(line)
        title_text = label(f["name"], None, True, 0.5 if grid else 0)
        title_text.set_single_line_mode(True)
        title_text.set_tooltip_text(f.get("path") or f["name"])
        more = button("", None, "view-more-symbolic", "flat", "Actions for " + f["name"])
        more.connect("clicked", lambda w: self._item_menu(row, w))
        if grid:
            line.set_size_request(136, -1)
            top = add(line, Gtk.Overlay())
            drag_icon = file_icon(f, 35)
            drag_icon.set_halign(Gtk.Align.CENTER)
            top.add(drag_icon)
            row.check.set_halign(Gtk.Align.START)
            row.check.set_valign(Gtk.Align.START)
            top.add_overlay(row.check)
            # Keep arrow keys on the tile grid. The Menu key and Shift+F10
            # open the same actions without a second stop inside each tile.
            more.set_can_focus(False)
            more.set_halign(Gtk.Align.END)
            more.set_valign(Gtk.Align.START)
            top.add_overlay(more)
            if f.get("starred"):
                star = style(icon("starred-symbolic", 15), "accent")
                star.set_halign(Gtk.Align.START)
                star.set_valign(Gtk.Align.END)
                top.add_overlay(star)
            # Two centred lines keep ordinary filenames and their extensions
            # readable. Long names are still available in the tooltip.
            title_text.set_single_line_mode(False)
            title_text.set_text(f["name"].replace("\n", " ").replace("\r", " "))
            title_text.set_line_wrap(True)
            title_text.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
            title_text.set_justify(Gtk.Justification.CENTER)
            title_text.set_max_width_chars(12)
            title_text.set_lines(2)
            add(line, style(title_text, "strong"), True)
            details = [f.get("path") or f["name"]]
            if f.get("modifiedTime"):
                details.append(date_text(f["modifiedTime"]))
            if f.get("size") is not None:
                details.append(bytes_text(f["size"]))
            source.set_tooltip_text("\n".join(details))
        else:
            line.set_margin_start(14)
            line.set_margin_end(14)
            line.set_margin_top(8)
            line.set_margin_bottom(8)
            add(line, row.check)
            title = add(line, box(gap=10), True)
            drag_icon = add(title, file_icon(f))
            add(title, title_text, True)
            if f.get("starred"):
                add(title, icon("starred-symbolic", 15))
        pin = self.a.pins.get(f["id"])
        status = pin["status"] if pin else "Online only"
        error = status.startswith(("Conflict", "Error"))
        glyph = (
            "dialog-warning-symbolic"
            if error
            else ("object-select-symbolic" if pin else "cloud-outline-symbolic")
        )
        if not Gtk.IconTheme.get_default().has_icon(glyph):
            glyph = "network-server-symbolic"
        flag = add(line, box(gap=6))
        add(flag, style(icon(glyph, 15), "danger" if error else ("good" if pin else "accent")))
        flagtext = add(flag, label(status, "muted", True), True)
        flagtext.set_tooltip_text(status)
        if grid:
            flag.set_halign(Gtk.Align.CENTER)
            flagtext.set_max_width_chars(14)
        else:
            row.cells = [title, flag]
            if self.a.view != "offline":
                for value in (date_text(f.get("modifiedTime", "")), bytes_text(f.get("size"))):
                    cell = add(line, label(value, "number", True))
                    cell.set_tooltip_text(value)
                    row.cells.append(cell)
            more.set_size_request(32, -1)
            add(line, more)
            self.columns.bind_row(row.cells, more)
        self.selection.bind(row, source, drag_icon, title_text)
        return row

    def _clear_files(self, keep=False):
        self.selection.begin(keep)
        for container in (self.rows, self.grid):
            for child in container.get_children():
                child.destroy()

    def _activity_row(self, event):
        when, kind, text = event
        row = Gtk.ListBoxRow()
        row.item = None
        row.set_selectable(False)
        line = box(gap=12)
        line.set_border_width(14)
        row.add(line)
        add(
            line,
            style(
                icon("dialog-warning-symbolic" if kind == "error" else "object-select-symbolic"),
                "danger" if kind == "error" else "good",
            ),
        )
        body = add(line, label(text), True)
        body.set_line_wrap(True)
        body.set_max_width_chars(57)
        add(line, label(when, "muted"))
        return row

    def _data(self):
        if self.a.view == "activity":
            return self.a.events
        if self.a.view == "offline":
            return self.a.pins.values()
        return self.a.items

    def _more(self):
        container = self.listpane.get_visible_child_name()
        rows = self.grid if container == "grid" else self.rows
        rows.get_children()[-1].destroy()
        start = self.limit
        self.limit += 120
        # Retain existing widgets, drag sources and the user's scroll position.
        self._append_rows(self._data(), start=start)
        self.selection.finish()

    def _append_rows(self, data, start=0, previous=None):
        log = self.a.view == "activity"
        grid = not log and self.layout == "grid"
        container = self.grid if grid else self.rows
        restore = None
        for item in islice(data, start, self.limit):
            child = self._activity_row(item) if log else self._file_row(item)
            container.add(child)
            if previous is not None and item is previous:
                restore = child
        if len(data) > self.limit:
            extra = Gtk.FlowBoxChild() if grid else Gtk.ListBoxRow()
            extra.item = None
            extra.set_can_focus(False)
            if not grid:
                extra.set_selectable(False)
            extra.add(button("Show more", self._more))
            container.add(extra)
        container.show_all()
        self.listpane.set_visible_child_name("grid" if grid else "list")
        if restore:
            restore.grab_focus()
            self._reveal(restore, self.grid_scroll if grid else self.scroll)

    def _reveal(self, child, scroller):
        # At focus time newly created tiles don't have their final positions.
        # Clamp once after the first layout, preserving any intervening selection.
        def scroll():
            if child.get_mapped() and self._selected() is child:
                top = child.translate_coordinates(child.get_parent(), 0, 0)[1]
                scroller.get_vadjustment().clamp_page(top, top + child.get_allocated_height())
            return GLib.SOURCE_REMOVE

        def allocated(widget, allocation):
            widget.disconnect(handler)
            GLib.idle_add(scroll)

        handler = child.connect_after("size-allocate", allocated)

    def render(self, keep=False):
        a = self.a
        self.tab_name.set_text(a.options.label)
        if self.host and self.host.current is self:
            self.host.set_title(a.options.label + " · Gclsync")
        self.service_section.set_text(a.options.label.upper())
        self.power.set_tooltip_text("Connect or disconnect " + a.options.label)
        self.power.get_accessible().set_name("Enable " + a.options.label)
        self.query.set_placeholder_text("Search " + a.options.label + " by filename and press Enter")
        for v, b in self.nav.items():
            b.set_visible(v in ("activity", "offline") or a.supports(v))
            selected(b, "selected", a.view == v)
        self.nav["folder"].get_child().get_children()[-1].set_text(a.root_title)
        self.nav["folder"].get_accessible().set_name(a.root_title)
        if a.view == "home":
            google = a.options.provider == "google"
            self.welcome.set_text("Connect " + ("your " if google else "") + a.options.label)
            line = {
                "google": {
                    "auto": "Set up Google in GNOME Online Accounts or supply your own\n"
                            "OAuth client for browser sign-in.",
                    "goa": "Add Google in GNOME Online Accounts before connecting.",
                    "browser": "Browser sync requires a Google Desktop app OAuth client\n"
                               "from you or your administrator.",
                }[a.options.google_auth],
                "onedrive": "Sign in with your Microsoft account in the browser."
                if a.options.onedrive_client_id
                else "Add a Microsoft application (client) ID in Settings.",
                "nextcloud": "Sign in with a Nextcloud app password.",
                "dropbox": "Sign in through Dropbox."
                if a.options.app_key
                else "Use a Dropbox access token for this session.",
            }[a.options.provider]
            self.detail.set_text(line + "\nFiles stay online until you choose to keep a copy.")
            show_browser = google and a.options.google_auth != "browser"
            self.accounts_link.set_visible(show_browser)
            self.service_link.set_visible(not show_browser)
            self.website_link.set_visible(google)
            text = "Connect " + ("Drive" if google else a.options.label)
            self.start.get_child().get_children()[-1].set_text(text)
            self.start.get_accessible().set_name(text)
            self._clear_files()
            self.selection.finish()
            self._move_state()
            self._popup = None
            self.title_text.set_text("")
            self.pages.set_visible_child_name("home")
            self.query.hide()
            return
        self.pages.set_visible_child_name("files")
        self.title_text.set_text(a.title)
        self.title_text.set_tooltip_text(a.title)
        self.back.set_visible(bool(a.history))
        off = a.view == "offline"
        log = a.view == "activity"
        self.search.set_visible(a.connected and not log and not off and a.supports("search"))
        if a.view != "search":
            self.query.hide()
        self.refresh.set_visible(a.connected and not log)
        self.new.set_visible(a.connected and a.view == "folder")
        self.nemo.set_visible(
            (off and a.folder is not None) or (a.connected and not log and a.view != "trash")
        )
        grid = not log and self.layout == "grid"
        self.view_switch.set_visible(not log)
        self.grid_select_all.set_visible(grid)
        self.headers.set_visible(not log and not grid)
        self.columns.set_offline(off)
        if not keep:
            self.limit = 120
            for scroller in (self.scroll, self.grid_scroll):
                scroller.get_vadjustment().set_value(0)
        previous = getattr(self._selected(), "item", None) if keep else None
        self._clear_files(keep)
        data = self._data()
        if data:
            self._append_rows(data, previous=previous)
        else:
            title, detail = ("Nothing here yet", "Drop files or folders here, or use New to upload.")
            if off:
                title, detail = (
                    "No offline files",
                    "Choose “Available offline” from a file or folder menu.\nYour saved copies will appear here.",
                )
            elif log:
                title, detail = "No activity yet", "New transfers and sync results will appear here."
            elif a.busy:
                title, detail = "Loading…", ""
            elif a.view == "search":
                title, detail = "No matching files", "Try another filename."
            elif a.view != "folder":
                title, detail = "Nothing here yet", "There are no items in this view."
            self.empty_icon.set_from_icon_name(
                VIEWS.get(a.view, VIEWS["folder"])[1], Gtk.IconSize.DIALOG
            )
            self.empty_title.set_text(title)
            self.empty_info.set_text(detail)
            self.listpane.set_visible_child_name("empty")
        self.selection.finish()
        self._move_state()

    def set_state(self):
        a = self.a
        self._changing = True
        self.power.set_active(a.connected or a.connecting)
        self._move_state()
        state = bool(a.busy), bool(a.pending_move), a.connected
        if getattr(self, "_selection_state", None) != state:
            self._selection_state = state
            for check in (self.select_all, self.grid_select_all):
                check.set_sensitive(not a.busy and bool(self.selection.rows))
            self._selection_changed()
        self._changing = False
        self.power.set_sensitive(not a.stopping and (a.connected or a.connecting or not a.busy))
        self.start.set_sensitive(not a.busy)
        self.accounts_link.set_sensitive(not a.busy)
        self.service_link.set_sensitive(not a.busy)
        self.website_link.set_sensitive(not a.busy)
        self.settings_button.set_sensitive(not a.busy)
        self.queue_button.set_visible(bool(a.uploads))
        if a.uploads:
            count = f"{len(a.uploads)} queued"
            self.queue_count.set_text(count)
            self.queue_button.get_accessible().set_name(count + " · Review or remove uploads")
        self.retry.set_visible(bool(a.retries) and not a.busy)
        if a.retries:
            self.retry.set_tooltip_text(
                "Retry · "
                + a.retries[0][1]
                + (
                    " (resumes if the saved version still matches)"
                    if a.retries[0][3] != "update" and getattr(a.client.api, "can_resume", False)
                    else ""
                )
            )
        if self.state_label.get_text() != a.state_text or getattr(self, "_tab_label", "") != a.options.label:
            self._tab_label = a.options.label
            self.state_label.set_text(a.state_text)
            state_icon = (
                "view-refresh-symbolic" if a.busy else
                "dialog-warning-symbolic" if a.error else
                "object-select-symbolic" if a.connected else "network-offline-symbolic"
            )
            self.tab_mark.set_from_icon_name(state_icon, Gtk.IconSize.BUTTON)
            selected(self.tab_mark, "good", a.connected and not a.busy and not a.error)
            selected(self.tab_mark, "danger", bool(a.error and not a.busy))
            self.tab.set_tooltip_text(
                a.options.label + " · " + a.state_text
                + "\nDrag to reorder, move to another window or detach."
            )
            self.tab.get_accessible().set_name(a.options.label + " · " + a.state_text)
        selected(self.state_label, "ok", a.connected and not a.error)
        selected(self.state_label, "warn", bool(a.error))
        self.note_text.set_text(
            "An older Drive service or rclone mount is present. Check it before editing files."
            if a.legacy_warning
            else "GNOME Files can list Drive as a device. Switch off Files in Online Accounts to hide it."
        )
        self.device_note.set_visible(
            bool(
                a.connected
                and self.dismissed != a.generation
                and (a.legacy_warning or getattr(a.client.account, "files_enabled", False))
            )
        )
        self.warning.set_visible(bool(a.error))
        self.warning_text.set_text(a.error[:450])
        for obj in [
            self.new,
            self.refresh,
            self.back,
            self.nemo,
            self.search,
            self.view_switch,
            self.account,
            self.query,
            *self.nav.values(),
        ]:
            obj.set_sensitive(not a.busy)
        # With insensitive children GTK reports descendant-relative drop
        # coordinates to the pane. Keep hit testing live during uploads,
        # and guard activation / context actions at their handlers instead.
        for files in (self.rows, self.grid):
            files.set_sensitive(not a.busy or drops.accepts_uploads(a))
        self.status_icon.set_from_icon_name(
            "dialog-warning-symbolic"
            if a.error
            else "view-refresh-symbolic"
            if a.busy
            else "object-select-symbolic"
            if a.connected
            else "network-offline-symbolic",
            Gtk.IconSize.BUTTON,
        )
        self.status.set_text(a.status)
        self.status.set_tooltip_text(a.status)
        self.cancel.set_visible(a.busy and not a.stopping)
        self.amount.set_visible(bool(a.total) and a.busy)
        self.progress.set_visible(bool(a.total) and a.busy)
        if a.total and a.busy:
            self.progress.set_fraction(min(1, max(0, a.done / a.total)))
            self.amount.set_text(f"{a.done / a.total:.0%}  ·  {bytes_text(a.total)}")
        p = a.profile
        self.account_name.set_text(
            (p.get("label") if p and p.get("label") != p.get("email") else None)
            or (a.options.label if p else "Account")
        )
        self.account_email.set_text(p["email"] if p else "Not connected")
        self.account.set_tooltip_text(p["email"] if p else "Account options")
        quota = a.quota
        self.storage.set_visible(a.connected and bool(quota))
        if a.connected and quota:
            used = int(quota.get("usage") or 0)
            limit = int(quota.get("limit") or 0)
            self.disk_text.set_text(
                bytes_text(used) + " of " + bytes_text(limit) + " used"
                if limit
                else bytes_text(used) + " used"
            )
            self.usage.set_visible(bool(limit))
            if limit:
                self.usage.set_fraction(min(used / limit, 1))
