# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-page file selection, including metadata beyond the last displayed row."""

from gi.repository import Gdk, GLib, Gtk


_CTRL = Gdk.ModifierType.CONTROL_MASK
_SHIFT = Gdk.ModifierType.SHIFT_MASK
_POINTER = (Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.BUTTON1_MOTION_MASK)


class FileSelection:
    """Keep one set of stable file IDs across the two lazy GTK views."""

    def __init__(self, page, overlay):
        self.page = page
        self.ids = set()
        self.rows = {}
        self.anchor = None
        self._updating = False
        self._press = None
        self._scroll_id = 0
        self._band = Gtk.Box()
        self._band.get_style_context().add_class("selection-band")
        self._band.set_no_show_all(True)
        self._band.set_halign(Gtk.Align.START)
        self._band.set_valign(Gtk.Align.START)
        overlay.add_overlay(self._band)
        overlay.set_overlay_pass_through(self._band, True)
        for container, scroller in ((page.rows, page.scroll), (page.grid, page.grid_scroll)):
            container.set_selection_mode(Gtk.SelectionMode.MULTIPLE)
            signal = "selected-rows-changed" if container is page.rows else "selected-children-changed"
            container.connect(signal, self._native_changed)
            container.connect("key-press-event", self.handle_key)
            # A short grid leaves an empty area in the viewport below the last tile.
            for widget in (container, scroller.get_child()):
                self._connect_pointer(widget)
        # GtkFlowBox also tries to start its own drag during capture, before
        # ordinary button events. Claim file gestures on its viewport first.
        grid_press = Gtk.GestureMultiPress.new(page.grid_scroll.get_child())
        grid_press.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        grid_press.set_button(1)
        grid_press.connect("pressed", self._grid_press)
        grid_press.connect("update", self._grid_motion)
        grid_press.connect("released", self._grid_release)
        grid_press.connect("cancel", self._cancel)
        self._gesture = grid_press
        for check in (page.select_all, page.grid_select_all):
            check.connect("toggled", self._all_changed)
        page.connect("unmap", self._cancel)
        page.connect("destroy", self._cancel)

    @property
    def container(self):
        return self.page.grid if self.page.layout == "grid" else self.page.rows

    def items(self):
        if self.ids and self.page.a.view not in ("home", "activity"):
            return [item for item in self.page._data() if item["id"] in self.ids]
        return []

    def _connect_pointer(self, widget, row=None):
        widget.add_events(_POINTER)
        widget.connect("button-press-event", self._down, row)
        widget.connect("motion-notify-event", self._motion)
        widget.connect("button-release-event", self._up)
        widget.connect("grab-broken-event", self._cancel)

    def _grid_press(self, gesture, count, *_):
        # Leave touch sequences to the scroller. A mouse gesture uses the
        # null event sequence and returns a Gdk.Event union, not EventButton.
        event = gesture.get_last_event(None)
        if not event or event.type != Gdk.EventType.BUTTON_PRESS:
            return
        widget = Gtk.get_event_widget(event)
        if not widget or widget.get_ancestor(Gtk.Button):
            return
        point = self._coords(event)
        row = self.page.drop_row(*point) if point else None
        if row is not None and not getattr(row, "item", None):
            return
        if self._down(self.container, event.button, row, count == 2):
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def _grid_motion(self, gesture, sequence):
        if sequence is None:
            self._motion(self.container, gesture.get_last_event(sequence))

    def _grid_release(self, gesture, *_):
        event = gesture.get_last_event(None)
        if event and event.type == Gdk.EventType.BUTTON_RELEASE:
            self._up(self.container, event.button)

    def bind(self, row, source, glyph, title):
        self.rows[row.item["id"]] = row
        row.check.connect("toggled", self._toggle, row)
        row.drag_handles = (glyph, title)
        self._connect_pointer(source, row)

    def begin(self, keep):
        self._cancel()
        self._updating = True
        self.rows.clear()
        if not keep:
            self.anchor = None
            self.ids.clear()

    def finish(self):
        self._updating = False
        if self.ids:
            self.ids.intersection_update(item["id"] for item in self.page._data())
        self._set(self.ids, refresh=True)

    def clear(self):
        self._cancel()
        self.anchor = None
        self._set(set())

    def select_all(self):
        if self.page.a.view not in ("activity", "home"):
            self._set({item["id"] for item in self.page._data()})

    def _all_changed(self, check):
        if not self._updating:
            self.select_all() if check.get_active() else self.clear()

    def _toggle(self, check, row):
        if not self._updating:
            self.click(row, _CTRL)

    def click(self, row, state=0):
        key = row.item["id"]
        if state & _SHIFT and self.anchor in self.rows:
            a, b = sorted((self.rows[self.anchor].get_index(), row.get_index()))
            span = {k for k, r in self.rows.items() if a <= r.get_index() <= b}
            self._set(self.ids | span if state & _CTRL else span)
        else:
            self.anchor = key
            self._set(self.ids ^ {key} if state & _CTRL else {key})

    def _set(self, keys, *, refresh=False):
        if not refresh and keys == self.ids:
            return
        diff = self.rows.keys() if refresh else self.ids ^ keys
        self.ids = keys
        self._updating = True
        try:
            page = self.page
            if page.layout == "grid":
                select, unselect = page.grid.select_child, page.grid.unselect_child
            else:
                select, unselect = page.rows.select_row, page.rows.unselect_row
            for key in diff:
                row = self.rows.get(key)
                if row is None:
                    continue
                active = key in keys
                if row.is_selected() != active:
                    (select if active else unselect)(row)
                row.check.set_active(active)
            total = len(page._data()) if self.rows else 0
            for check in (page.select_all, page.grid_select_all):
                check.set_inconsistent(0 < len(keys) < total)
                check.set_active(bool(total) and len(keys) == total)
                check.set_sensitive(bool(total) and not page.a.busy)
        finally:
            self._updating = False
        page._selection_changed()

    def _native_changed(self, container):
        # GTK keyboard navigation and accessibility actions can change the selection.
        if self._updating or container is not self.container or not self.rows:
            return
        children = (container.get_selected_rows() if container is self.page.rows
                    else container.get_selected_children())
        keys = {child.item["id"] for child in children if getattr(child, "item", None)}
        if len(keys) == 1:
            self.anchor = next(iter(keys))
        self._set(keys)

    def handle_key(self, container, event):
        if self.page.a.view in ("activity", "home") or self.page.a.busy:
            return False
        window = self.page.get_toplevel()
        if isinstance(window, Gtk.Window) and isinstance(window.get_focus(), Gtk.Editable):
            return False
        key = Gdk.keyval_to_lower(event.keyval)
        mods = event.state & Gtk.accelerator_get_default_mod_mask()
        if key == Gdk.KEY_a and mods == _CTRL:
            self.select_all()
        elif key == Gdk.KEY_Escape and (self.ids or self._press):
            self.clear()
        elif key in (Gdk.KEY_Delete, Gdk.KEY_KP_Delete) and not mods and self.ids:
            # Restoring from Trash is always explicit, never bound to Delete.
            if self.page.a.view == "trash":
                return False
            self.page._perform_selection(2)
        elif container is self.page.grid and mods in (_SHIFT, _CTRL | _SHIFT):
            return self._extend_grid(key, mods)
        elif key == Gdk.KEY_space and not mods and container is self.container:
            child = container.get_focus_child()
            if not getattr(child, "item", None):
                return False
            self.click(child, _CTRL)
        else:
            return False
        return True

    def _extend_grid(self, key, mods):
        # GtkFlowBox binds unmodified arrows but lacks Shift+arrow range
        # selection. Use the rendered row length after any window resize.
        grid = self.page.grid
        focused = grid.get_focus_child()
        if not getattr(focused, "item", None):
            return False
        if key in (Gdk.KEY_Left, Gdk.KEY_Right):
            step = 1 if key == Gdk.KEY_Right else -1
            if grid.get_direction() == Gtk.TextDirection.RTL:
                step = -step
        elif key in (Gdk.KEY_Up, Gdk.KEY_Down):
            top = grid.get_child_at_index(0).get_allocation().y
            width = next((r.get_index() for r in self.rows.values()
                          if r.get_allocation().y != top), len(self.rows))
            step = width if key == Gdk.KEY_Down else -width
        else:
            return False
        dest = focused.get_index() + step
        if 0 <= dest < len(self.rows):
            if self.anchor not in self.rows:
                self.anchor = focused.item["id"]
            target = grid.get_child_at_index(dest)
            target.grab_focus()
            self.click(target, mods)
        return True

    def rectangle(self, start, end, base=()):
        """Rectangle corners are in content coordinates, including scrolled rows."""
        x1, x2 = sorted((start[0], end[0]))
        y1, y2 = sorted((start[1], end[1]))
        selected = set(base)
        for key, row in self.rows.items():
            rect = row.get_allocation()
            if (rect.x <= x2 and rect.x + rect.width > x1
                    and rect.y <= y2 and rect.y + rect.height > y1):
                selected.add(key)
        self._set(selected)

    def _coords(self, event):
        window = self.page.get_toplevel()
        x, y = window.get_window().get_origin()[-2:]
        return window.translate_coordinates(self.page.listpane, round(event.x_root - x),
                                             round(event.y_root - y))

    def _is_drag_handle(self, row, x, y):
        """Only the visible icon/name starts a native single-file export."""
        if not row.get_child().drag_source_get_target_list():
            return False
        for widget in row.drag_handles:
            pos = self.page.listpane.translate_coordinates(widget, x, y)
            if not pos or not 0 <= pos[1] < widget.get_allocated_height():
                continue
            if isinstance(widget, Gtk.Label):
                # A label can fill several hundred pixels beyond the painted text.
                width = widget.get_layout().get_pixel_size()[0]
                align = widget.get_xalign()
                if widget.get_direction() == Gtk.TextDirection.RTL:
                    align = 1 - align
                left = max(0, (widget.get_allocated_width() - width) * align)
            else:
                left, width = 0, widget.get_allocated_width()
            if left <= pos[0] < left + width:
                return True
        return False

    def _down(self, widget, event, row, double=False):
        if event.button != 1 or self.page.a.busy or self.page.a.view in ("home", "activity"):
            return False
        if row is None and widget not in (self.container, self.container.get_parent()):
            return False
        # Grid presses are already counted by GtkGestureMultiPress. GTK also
        # sends a separate double-click event through the widget afterwards.
        if double or (
            self.container is self.page.rows and event.type == Gdk.EventType.DOUBLE_BUTTON_PRESS
        ):
            self._cancel()
            if row is not None and not event.state & (_CTRL | _SHIFT):
                self.page._activate(self.container, row)
            return True
        if event.type != Gdk.EventType.BUTTON_PRESS:
            return True
        self._cancel()
        point = self._coords(event)
        if not point:
            return False
        if row is None:
            row = self.page.drop_row(*point)
            if row is not None and not getattr(row, "item", None):
                return False
        start = self.page.listpane.translate_coordinates(self.container, *point)
        if not start:
            return False
        export = (row is not None and not event.state & (_CTRL | _SHIFT)
                  and self._is_drag_handle(row, *point))
        self._press = (row, point, start, event.state, self.ids.copy(), export)
        return True

    def _motion(self, widget, event):
        if not self._press:
            return False
        row, origin, _, _, original, export = self._press
        point = self._coords(event)
        if not point:
            return False
        if not self._band.get_visible():
            if not widget.drag_check_threshold(*origin, *point):
                return True
            if export:
                source = row.get_child()
                self._cancel()
                if len(original) > 1 and row.item["id"] in original:
                    self.page.a.status = "Use Download to save all selected items to a folder"
                    self.page.a.update()
                    return True
                self.click(row)
                source.drag_begin_with_coordinates(source.drag_source_get_target_list(),
                                                   Gdk.DragAction.COPY, 1, event, -1, -1)
                return True
            self._band.show()
        self._pointer = point
        self._paint()
        return True

    def _paint(self):
        page = self.page
        pane = page.listpane
        view = self.container
        scroll = page.grid_scroll if view is page.grid else page.scroll
        x, y = self._pointer
        _, _, start, state, original, _ = self._press
        top = scroll.translate_coordinates(pane, 0, 0)[1]
        bottom = top + scroll.get_allocated_height()
        width = pane.get_allocated_width()
        x = min(width - 1, max(x, 0))
        self._step = -18 if y < top + 22 else 18 if y > bottom - 22 else 0
        y = min(bottom - 1, max(top, y))
        if self._step and not self._scroll_id:
            self._scroll_id = GLib.timeout_add(40, self._scroll)
        end = pane.translate_coordinates(view, x, y)
        self.rectangle(start, end, original if state & (_CTRL | _SHIFT) else ())
        sx, sy = view.translate_coordinates(pane, *start)
        sx, sy = min(width - 1, max(0, sx)), min(bottom - 1, max(top, sy))
        self._band.set_margin_start(min(x, sx))
        self._band.set_margin_top(min(y, sy))
        self._band.set_size_request(max(2, abs(x - sx)), max(2, abs(y - sy)))

    def _scroll(self):
        if self._press and self._step:
            page = self.page
            scroll = page.grid_scroll if self.container is page.grid else page.scroll
            adj = scroll.get_vadjustment()
            old = adj.get_value()
            adj.set_value(old + self._step)
            if adj.get_value() != old:
                self._paint()
                return GLib.SOURCE_CONTINUE
        self._scroll_id = 0
        return GLib.SOURCE_REMOVE

    def _up(self, widget, event):
        if not self._press or event.button != 1:
            return False
        row, _, _, state, _, _ = self._press
        dragging = self._band.get_visible()
        self._cancel()
        if not dragging:
            if row is not None:
                row.grab_focus()
                self.click(row, state)
            elif not state & (_CTRL | _SHIFT):
                self.clear()
        return True

    def _cancel(self, *_):
        self._press = None
        self._band.hide()
        if self._scroll_id:
            GLib.source_remove(self._scroll_id)
            self._scroll_id = 0
        return False
