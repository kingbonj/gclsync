# SPDX-License-Identifier: GPL-3.0-or-later
"""Resizable file headers, shared with the visible list rows."""

from gi.repository import Gdk, Gtk, Pango


class FileColumns:
    """Save only metadata widths. Name absorbs changes in the window width."""

    DEFAULT = (148, 106, 76)
    MINIMUM = (80, 64, 46)
    MAXIMUM = (420, 300, 240)
    NAME_MIN = 112
    GAP = 14

    def __init__(self):
        self.bar = Gtk.Box()
        self.bar.get_style_context().add_class("tablehead")
        self.labels, self.handles = [], []
        # Group each column with its header. GTK recalculates all matching
        # rows when the header changes, without recreating any drag sources.
        self._groups = [Gtk.SizeGroup.new(Gtk.SizeGroupMode.HORIZONTAL) for _ in range(5)]
        self._drag = None
        self.on_change = lambda widths: None
        names = ("Name", "Availability", "Modified", "Size")
        for index, name in enumerate(names):
            if index:
                handle = self._handle(index - 1, names[index - 1], name)
                self.handles.append(handle)
                self.bar.pack_start(handle, False, False, 0)
            cell = Gtk.Label(label=name, xalign=0)
            cell.set_ellipsize(Pango.EllipsizeMode.END)
            cell.set_max_width_chars(1)
            cell.set_tooltip_text(name)
            self.labels.append(cell)
            self._groups[index].add_widget(cell)
            self.bar.pack_start(cell, not index, not index, 0)
        self.labels[0].set_size_request(self.NAME_MIN, -1)
        self.reset_button = Gtk.Button.new_from_icon_name("edit-undo-symbolic", Gtk.IconSize.MENU)
        gap = Gtk.Box()
        gap.set_size_request(self.GAP, -1)
        self.bar.pack_start(gap, False, False, 0)
        self.reset_button.get_style_context().add_class("column-reset")
        self.reset_button.set_size_request(32, -1)
        self.reset_button.set_tooltip_text("Reset column widths")
        self.reset_button.get_accessible().set_name("Reset column widths")
        self.reset_button.connect("clicked", lambda *_: self.reset())
        self._groups[-1].add_widget(self.reset_button)
        self.bar.pack_start(self.reset_button, False, False, 0)
        self.set_widths(self.DEFAULT)

    def bind_row(self, cells, actions):
        for group, cell in zip(self._groups, cells):
            group.add_widget(cell)
        self._groups[-1].add_widget(actions)

    def set_offline(self, offline):
        for widget in self.handles[1:] + self.labels[2:]:
            widget.set_visible(not offline)

    def set_widths(self, widths):
        self.widths = tuple(
            max(low, min(high, width))
            for width, low, high in zip(widths, self.MINIMUM, self.MAXIMUM)
        )
        for cell, width in zip(self.labels[1:], self.widths):
            cell.set_size_request(width, -1)
        self.reset_button.set_sensitive(self.widths != self.DEFAULT)

    def reset(self):
        self._drag = None
        self.set_widths(self.DEFAULT)
        self.on_change(self.widths)

    def _handle(self, index, left, right):
        handle = Gtk.EventBox()
        handle.set_size_request(self.GAP, 32)
        handle.set_can_focus(True)
        handle.get_style_context().add_class("column-handle")
        handle.get_accessible().set_name(f"Resize {left} and {right}")
        hint = "Drag or press Left or Right to resize. Double-click or press Home to reset."
        handle.get_accessible().set_description(hint)
        handle.set_tooltip_text(hint)
        grip = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        grip.set_halign(Gtk.Align.CENTER)
        grip.set_valign(Gtk.Align.CENTER)
        handle.add(grip)
        handle.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.BUTTON1_MOTION_MASK
        )
        handle.connect("realize", self._cursor)
        handle.connect("key-press-event", self._key, index)
        handle.connect("button-press-event", self._press, index)
        handle.connect("motion-notify-event", self._move, index)
        handle.connect("button-release-event", self._release, index)
        handle.connect("grab-broken-event", self._cancel)
        return handle

    @staticmethod
    def _cursor(handle):
        display = handle.get_display()
        cursor = Gdk.Cursor.new_from_name(display, "col-resize")
        if cursor is None:
            cursor = Gdk.Cursor.new_for_display(display, Gdk.CursorType.SB_H_DOUBLE_ARROW)
        handle.get_window().set_cursor(cursor)

    def _key(self, widget, event, index):
        if event.keyval in (Gdk.KEY_Home, Gdk.KEY_KP_Home):
            self.reset()
        elif event.keyval in (Gdk.KEY_Left, Gdk.KEY_KP_Left, Gdk.KEY_Right, Gdk.KEY_KP_Right):
            step = 1 if event.state & Gdk.ModifierType.SHIFT_MASK else 8
            self.resize(index, -step if event.keyval in (Gdk.KEY_Left, Gdk.KEY_KP_Left) else step)
        else:
            return False
        return True

    def _press(self, widget, event, index):
        if event.button != 1:
            return False
        widget.grab_focus()
        if event.type == Gdk.EventType.DOUBLE_BUTTON_PRESS:
            self.reset()
        else:
            self._drag = index, event.x_root, self._sizes()
        return True

    def _move(self, widget, event, index):
        if not self._drag or self._drag[0] != index:
            return False
        _, start, sizes = self._drag
        self._adjust(index, round(event.x_root - start), sizes)
        return True

    def _release(self, widget, event, index):
        if event.button != 1 or not self._move(widget, event, index):
            return False
        before = self._drag[2][1:]
        self._drag = None
        if self.widths != before:
            self.on_change(self.widths)
        return True

    def _cancel(self, *_):
        if self._drag:
            self.set_widths(self._drag[2][1:])
            self._drag = None
        return False

    def _sizes(self):
        return (max(self.NAME_MIN, self.labels[0].get_allocated_width()), *self.widths)

    def resize(self, index, delta):
        before = self.widths
        self._adjust(index, delta, self._sizes())
        if self.widths != before:
            self.on_change(self.widths)

    def _adjust(self, index, delta, sizes):
        # Moving a divider trades space only between its two neighbours.
        # Always use the press geometry so crossing a limit and dragging
        # back over the same pixels gives exactly the initial widths.
        if self.bar.get_direction() == Gtk.TextDirection.RTL:
            delta = -delta
        left, right = sizes[index:index + 2]
        left_min = self.MINIMUM[index - 1] if index else self.NAME_MIN
        left_max = self.MAXIMUM[index - 1] if index else left + right
        low = max(left_min - left, right - self.MAXIMUM[index])
        high = min(left_max - left, right - self.MINIMUM[index])
        delta = max(low, min(high, delta))
        widths = list(sizes[1:])
        if index:
            widths[index - 1] += delta
        widths[index] -= delta
        self.set_widths(widths)
