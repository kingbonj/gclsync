# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional desktop trays. The application window works without a panel host."""

from importlib import import_module
import os

import gi
from gi.repository import Gdk, Gio, GLib, Gtk

from . import diagnostics, themes


def _indicator_module():
    for name in ("AyatanaAppIndicator3", "AppIndicator3"):
        try:
            gi.require_version(name, "0.1")
            return import_module("gi.repository." + name)
        except (ValueError, ImportError, AttributeError):
            pass
    return None


class Indicator:
    """Reuse a system StatusNotifierItem implementation and its GTK menu bridge."""

    def __init__(self, module, app, changed):
        self.module = module
        self.status = None
        self.text = ""
        self.connected = False
        self.icon = module.Indicator.new(
            "gclsync", str(themes.tray_icon(app.theme, app.dark, "off")),
            module.IndicatorCategory.APPLICATION_STATUS,
        )

        def connection_changed(_, connected):
            self.connected = connected
            changed()

        self.icon.connect("connection-changed", connection_changed)

    def set_visible(self, visible):
        state = self.module.IndicatorStatus
        self.icon.set_status(state.ACTIVE if visible else state.PASSIVE)

    def set_icon_name(self, path):
        # Xfce can parse the previous description as markup whenever the
        # title changes. Publish user text through the plain title only.
        self.icon.set_icon_full(path, "")

    def set_tooltip_text(self, text):
        self.text = text
        # Older AppIndicator libraries only expose a title. Some shells
        # suppress hover text altogether, so keep a live menu row as well.
        self.icon.set_title(self.text)
        title, _, body = text.partition("\n")
        if hasattr(self.icon, "set_tooltip_title") and hasattr(self.icon, "set_tooltip_body"):
            self.icon.set_tooltip_title(title)
            self.icon.set_tooltip_body(GLib.markup_escape_text(body))
        if self.status is not None:
            self.status.set_label(text)

    def set_secondary_menu(self, menu):
        self.status = Gtk.MenuItem.new_with_label(self.text)
        self.status.set_sensitive(False)
        self.status.show()
        menu.prepend(self.status)
        self.icon.set_menu(menu)


class Panel:
    """Watch for host registration, including late login and panel restarts."""

    def __init__(self, app):
        self.app = app
        self.grace = 0
        self.proxy = None
        self.host = False
        self.available = False
        self.closed = False

    def start(self):
        desktops = os.environ.get("XDG_CURRENT_DESKTOP", "").lower().split(":")
        if {"cinnamon", "x-cinnamon"}.intersection(desktops) and hasattr(
            Gdk.Display.get_default(), "get_xdisplay"
        ):
            try:
                gi.require_version("XApp", "1.0")
                from gi.repository import XApp

                tray = XApp.StatusIcon()
                tray.set_name("Gclsync")
                tray.connect("activate", lambda *_: self.app.toggle_windows())
                tray.connect("state-changed", self._changed)
                self._attach(tray, xapp=True)
                return
            except (ImportError, ValueError, AttributeError):
                pass
        # Avoid creating an XEmbed fallback on Wayland. Only load the
        # indicator bindings when a watcher actually owns the bus name.
        bus = self.app.get_dbus_connection()
        if bus:
            name = "org.kde.StatusNotifierWatcher"
            Gio.DBusProxy.new(
                bus, Gio.DBusProxyFlags.DO_NOT_AUTO_START, None, name,
                "/StatusNotifierWatcher", name, None, self._proxy_ready,
            )
        else:
            self._legacy()
        self._changed()

    def _proxy_ready(self, source, result):
        try:
            proxy = Gio.DBusProxy.new_finish(result)
        except GLib.Error as exc:
            diagnostics.record("tray-watcher", exc)
            self._legacy()
            return
        if self.closed:
            return
        self.proxy = proxy
        proxy.connect("notify::g-name-owner", self._watcher)
        proxy.connect("g-properties-changed", self._properties)
        proxy.connect("g-signal", self._signal)
        self._watcher()

    def _properties(self, proxy, changed, invalidated):
        if changed.lookup_value("IsStatusNotifierHostRegistered", None) is not None:
            self._watcher()

    def _signal(self, proxy, sender, signal, parameters):
        # Some hosts emit only the registration signal, without changing
        # their D-Bus property cache. Other tray items need no attention.
        if signal in ("StatusNotifierHostRegistered", "StatusNotifierHostUnregistered"):
            self._set_host(signal == "StatusNotifierHostRegistered")

    def _watcher(self, *_):
        value = self.proxy.get_cached_property("IsStatusNotifierHostRegistered")
        self._set_host(bool(self.proxy.get_name_owner()) and (value is None or value.unpack()))

    def _set_host(self, available):
        if self.closed:
            return
        # KDE can start its watcher before a panel is displaying icons.
        self.host = available
        if isinstance(self.app.tray, Indicator):
            self._changed()
            return
        if not available:
            self._legacy()
            return
        module = _indicator_module()
        if module is not None:
            try:
                self._attach(Indicator(module, self.app, self._changed))
                return
            except (GLib.Error, ValueError, TypeError, AttributeError) as exc:
                diagnostics.record("indicator", exc)
        self._legacy()

    def _legacy(self, *_):
        if self.closed or self.app.tray or not hasattr(Gdk.Display.get_default(), "get_xdisplay"):
            return
        tray = Gtk.StatusIcon()
        tray.connect("activate", lambda *_: self.app.toggle_windows())
        tray.connect(
            "popup-menu",
            lambda icon, button, ts: self.app.tray_menu.popup(
                None, None, Gtk.StatusIcon.position_menu, icon, button, ts
            ),
        )
        tray.connect("notify::embedded", self._changed)
        self._attach(tray)

    def _attach(self, tray, xapp=False):
        a = self.app
        if a.tray:
            a.tray.set_visible(False)
        a.tray, a.use_xapp = tray, xapp
        a._tray_key = a._last_tooltip = None
        a.update()
        tray.set_visible(True)
        self._changed()

    def _changed(self, *_):
        if self.closed:
            return
        a, tray = self.app, self.app.tray
        if a.use_xapp:
            from gi.repository import XApp

            attached = tray.get_state() != XApp.StatusIconState.NO_SUPPORT
        elif isinstance(tray, Indicator):
            attached = self.host and tray.connected
        else:
            attached = bool(tray and tray.is_embedded())
        if attached != self.available:
            self.available = attached
            a._tray_key = None
            a.update()
        if attached and self.grace:
            GLib.source_remove(self.grace)
            self.grace = 0
        elif not attached and not self.grace:
            # One grace period for delayed hosts, never an idle polling loop.
            self.grace = GLib.timeout_add_seconds(8, self._no_host)

    def _no_host(self):
        self.grace = 0
        a = self.app
        if not self.closed and not self.available and not a.exiting:
            if any(s.host and s.host.get_visible() for s in a.sessions):
                return GLib.SOURCE_REMOVE
            for session in a.sessions:
                if session.busy or session.connected or session._modal or session.error:
                    session.present_window()
                    break
            else:
                a.quit()
        return GLib.SOURCE_REMOVE

    def close(self):
        self.closed = True
        if self.proxy:
            for callback in (self._watcher, self._properties, self._signal):
                self.proxy.disconnect_by_func(callback)
            self.proxy = None
        if self.grace:
            GLib.source_remove(self.grace)
            self.grace = 0
        if self.app.tray:
            self.app.tray.set_visible(False)
