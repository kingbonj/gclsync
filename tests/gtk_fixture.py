# SPDX-License-Identifier: GPL-3.0-or-later
"""Share one isolated GTK registration across the graphical unit tests.

GTK also exports a profiler object on the session bus, even when the
applications have distinct IDs. Use one registration per test process.
"""
from functools import lru_cache


@lru_cache(maxsize=1)
def gtk_application():
    from gi.repository import Gio, Gtk

    app = Gtk.Application.new("org.volmar.gclsync.test.Shell", Gio.ApplicationFlags.NON_UNIQUE)
    if not app.register(None):
        raise RuntimeError("Could not register the isolated GTK test application")
    return app
