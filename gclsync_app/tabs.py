# SPDX-License-Identifier: GPL-3.0-or-later
"""GTK owns tab drag and drop. Sessions and their jobs outlive a tab strip."""

from gi.repository import Gdk, GLib, Gtk
from .ui import add, box, button, style


class Window(Gtk.ApplicationWindow):
    def __init__(self, owner):
        super().__init__(application=owner, title="Gclsync")
        self.owner = owner
        self.set_default_size(990, 675)
        self.set_size_request(850, 510)
        self.set_position(Gtk.WindowPosition.CENTER)
        style(self, "gs-window", "gs-workspace")
        header = style(Gtk.HeaderBar(show_close_button=True), "gs-bar")
        # Each page brings its own brand, settings and connect controls.
        # Keep the native title available to the desktop's window switcher.
        header.set_custom_title(box())
        self.left, self.right = box(), box()
        header.pack_start(self.left)
        header.pack_end(self.right)
        self.set_titlebar(header)
        book = self.notebook = style(Gtk.Notebook(), "service-tabs")
        book.set_group_name("org.volmar.gclsync.services")
        book.set_show_border(False)
        book.set_scrollable(True)
        book.set_show_tabs(True)
        self.add(book)
        tools = box(gap=3)
        self.new_tab = add(tools, button(
            "", None, "list-add-symbolic", "flat", "Open a service tab (Ctrl+T)"
        ))
        self.new_tab.connect("clicked", lambda w: self.services_menu(w, only_services=True))
        self.move_tab = add(tools, button(
            "", None, "window-new-symbolic", "flat", "Move tab to another window"
        ))
        self.move_tab.connect("clicked", self.move_menu)
        book.set_action_widget(tools, Gtk.PackType.END)
        tools.show_all()
        book.connect("create-window", self._tear_off)
        book.connect("page-added", self._added)
        book.connect("page-removed", self._removed)
        book.connect("switch-page", self._switch)
        self.connect("delete-event", self._close)
        self.connect("key-press-event", self._keys)
        header.show_all()
        book.show()

    @property
    def current(self):
        return self.notebook.get_nth_page(self.notebook.get_current_page())

    def has_dialog(self):
        return any(page.a._modal for page in self.notebook.get_children())

    def _close(self, *_):
        if self.current:
            return self.current.a.close_window()
        return False

    def _switch(self, book, page, index):
        # switch-page runs before the current-page property is updated.
        for slot, widget in ((self.left, page.heading), (self.right, page.controls)):
            for old in slot.get_children():
                slot.remove(old)
            if widget.get_parent() is not None:
                widget.get_parent().remove(widget)
            add(slot, widget)
        self.set_title(page.a.options.label + " · Gclsync")

    def _added(self, book, page, index):
        page.host = self
        book.set_tab_detachable(page, True)
        book.set_tab_reorderable(page, True)
        book.set_tab_label(page, page.tab)
        book.set_current_page(index)

    def _removed(self, book, page, index):
        if page.host is self:
            page.host = None
        if not book.get_n_pages():
            for slot in (self.left, self.right):
                for widget in slot.get_children():
                    slot.remove(widget)
            # GTK still owns the DnD context until the drop completes.
            GLib.idle_add(self._retire_if_empty)

    def _retire_if_empty(self):
        if not self.notebook.get_n_pages():
            self.destroy()
        return GLib.SOURCE_REMOVE

    def _state(self):
        native = self.get_window()
        return native.get_state() if native else 0

    def is_minimised(self):
        return bool(self._state() & Gdk.WindowState.ICONIFIED)

    def reveal(self):
        if self.is_minimised():
            self.deiconify()
        self.present_with_time(Gtk.get_current_event_time())

    def _new_host(self, position=None):
        host = Window(self.owner)
        # A maximised or tiled allocation belongs to the window manager.
        # Copying it into a new normal window breaks its restore geometry.
        managed = Gdk.WindowState.MAXIMIZED | Gdk.WindowState.FULLSCREEN | Gdk.WindowState.TILED
        if not self._state() & managed:
            host.set_default_size(*self.get_size())
        if position is not None:
            host.set_position(Gtk.WindowPosition.NONE)
            host.move(*position)
        return host

    def _tear_off(self, book, page, x, y):
        if self.has_dialog() or self.owner.exiting:
            return None
        if book.get_n_pages() == 1:
            if self.is_maximized():
                self.unmaximize()
            self.move(x, y)
            return None
        host = self._new_host((x, y))
        host.show()
        return host.notebook

    def attach(self, page):
        self.notebook.append_page(page, page.tab)

    def focus_page(self, page):
        if page.host is self:
            self.notebook.set_current_page(self.notebook.page_num(page))
            self.reveal()

    def move_page(self, page, target=None):
        """Menu and keyboard alternative for desktops that intercept drops."""
        if page.host is not self or self.has_dialog() or self.owner.exiting:
            return
        if target is self or (target and (not target.current or target.has_dialog())):
            return
        if target is None and self.notebook.get_n_pages() == 1:
            return
        target = target or self._new_host()
        self.notebook.detach_tab(page)
        target.attach(page)
        target.focus_page(page)

    def close_tab(self, page):
        if page.host is not self or self.has_dialog() or self.owner.exiting:
            return
        if self.notebook.get_n_pages() == 1:
            page.a.close_window()
        else:
            # Keep the page alive for Services, including any pending transfer.
            self.notebook.remove_page(self.notebook.page_num(page))

    def _destinations(self, page):
        rows = [("Move tab to new window", (lambda: self.move_page(page))
                 if self.notebook.get_n_pages() > 1 else None)]
        for target in self.owner.get_windows():
            if not isinstance(target, Window) or target is self or not target.current:
                continue
            names = ", ".join(p.a.options.label for p in target.notebook.get_children())
            rows.append(("Move tab to " + names, lambda w=target: self.move_page(page, w)))
        return rows

    def move_menu(self, anchor):
        page = self.current
        if page:
            page.show_menu(anchor, self._destinations(page))

    def services_menu(self, anchor, only_services=False):
        page = self.current
        if not page:
            return
        rows = page.a.service_entries(target=self)
        if not only_services:
            rows += [None, ("Open in new window", page.a.service_entries(separate=True))]
            rows += self._destinations(page)
            rows += [None, ("Hide tab", page.close_tab)]
        page.show_menu(anchor, rows)

    def _keys(self, widget, event):
        page = self.current
        if not page or self.has_dialog():
            return False
        mods = event.state & Gtk.accelerator_get_default_mod_mask()
        ctrl, shift = Gdk.ModifierType.CONTROL_MASK, Gdk.ModifierType.SHIFT_MASK
        key = Gdk.keyval_to_lower(event.keyval)
        if mods in (ctrl, ctrl | shift) and key in (Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab):
            step = -1 if mods & shift else 1
            book = self.notebook
            book.set_current_page((book.get_current_page() + step) % book.get_n_pages())
        elif mods == ctrl and key == Gdk.KEY_t:
            self.services_menu(self.new_tab, only_services=True)
        elif mods == ctrl and key == Gdk.KEY_w:
            self.close_tab(page)
        elif mods == ctrl | shift and key == Gdk.KEY_n:
            self.move_page(page)
        elif mods == ctrl and Gdk.KEY_1 <= key <= Gdk.KEY_4:
            self.notebook.set_current_page(key - Gdk.KEY_1)
        else:
            return page.selection.handle_key(widget, event)
        return True
