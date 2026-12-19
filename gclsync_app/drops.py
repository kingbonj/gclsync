# SPDX-License-Identifier: GPL-3.0-or-later
"""Local copy-only GTK drops. X11 direct save needs no cloud mount or staging daemon."""

from pathlib import Path
import re
import stat
from urllib.parse import urlsplit, unquote_to_bytes

from .client import FOLDER, SHORTCUT, UserError

XDS = "XdndDirectSave0"
_REFERENCES = {".gclsync", ".gclsync-folder", ".gsync", ".gfolder", ".clysync", ".clysync-folder"}


def local_uri(uri):
    """Accept only an absolute local file URI, never an arbitrary URL or a GVfs location."""
    try:
        if (
            not isinstance(uri, str)
            or len(uri) > 16384
            or re.search(r"[\x00-\x1f\x7f]|%(?![0-9a-fA-F]{2})", uri)
        ):
            raise ValueError
        u = urlsplit(uri)
        if u.scheme != "file" or u.netloc.lower() not in ("", "localhost") or u.query or u.fragment:
            raise ValueError
        raw = unquote_to_bytes(u.path).decode("utf-8")
        if (
            not raw.startswith("/")
            or raw.startswith("//")
            or ".." in raw.split("/")
            or re.search(r"[\x00-\x1f\x7f]", raw)
        ):
            raise ValueError
        path = Path(raw)
        if not path.name or (path.parts[1:3] == ("run", "user") and "gvfs" in path.parts):
            raise ValueError
        return path
    except (ValueError, UnicodeError):
        raise UserError("Drop files from a local folder on this computer.") from None


def incoming(uris):
    if not uris or len(uris) > 500:
        raise UserError("Drop between 1 and 500 local files at a time.")
    paths = list(dict.fromkeys(local_uri(uri) for uri in uris))
    if any(p.suffix.casefold() in _REFERENCES for p in paths):
        raise UserError("These are temporary cloud links. Choose a local file to upload.")
    return paths


def validate_files(paths):
    """Preflight the whole batch on the worker before sending the first file."""
    for path in paths:
        if not stat.S_ISREG(path.lstat().st_mode) or any(parent.is_symlink() for parent in path.parents):
            raise UserError(
                "Drop regular files only. Remove folders and symbolic links from this selection."
            )


def suggested_name(item):
    from .drive import export_name

    name = re.sub(r"[/\\\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", "_", export_name(item)).strip(". ")
    if not name:
        name = "Download"
    if len(name.encode()) > 240:
        ext = Path(name).suffix
        ext = ext if len(ext.encode()) < 40 else ""
        name = Path(name).stem.encode()[: 240 - len(ext.encode())].decode("utf8", "ignore") + ext
    return name


def destination(uri, offered):
    path = local_uri(uri)
    if path.name != offered or any(part.startswith(".") for part in path.parts):
        raise UserError(
            "Drop into a visible local folder using the original filename, or use Save a copy."
        )
    return path


def available(app):
    return app.connected and not (app.busy or app._modal or app.stopping or app.exiting)


def enable_uploads(window):
    from gi.repository import Gdk, Gtk, GLib

    app = window.a
    pane = window.listpane
    pending = None
    hover = None
    pane.drag_dest_set(
        Gtk.DestDefaults(0),
        [Gtk.TargetEntry.new("text/uri-list", Gtk.TargetFlags.OTHER_APP, 1)],
        Gdk.DragAction.COPY,
    )

    def target(context, x, y):
        if not available(app) or app.view != "folder" or not context.get_actions() & Gdk.DragAction.COPY:
            return None
        if not pane.drag_dest_find_target(context, None):
            return None
        if pane.get_visible_child_name() in ("list", "grid"):
            row = window.drop_row(x, y)
            f = getattr(row, "item", None)
            if f and f.get("mimeType") == FOLDER:
                if f.get("trashed") or f.get("capabilities", {}).get("canAddChildren") is False:
                    return None
                return f["id"], f["name"], row
        return app.parent_id, app.title, None

    def clear(*_):
        nonlocal hover
        if hover is not None:
            hover.get_style_context().remove_class("drop-target")
            hover = None
            window.drop_hint.hide()

    def motion(_, context, x, y, time):
        nonlocal hover
        dest = target(context, x, y)
        if not dest:
            clear()
            Gdk.drag_status(context, Gdk.DragAction(0), time)
            return False
        active = dest[2] or pane
        if hover is not active:
            clear()
            hover = active
            hover.get_style_context().add_class("drop-target")
            window.drop_hint.set_text("Drop to upload to " + dest[1])
            window.drop_hint.show()
        Gdk.drag_status(context, Gdk.DragAction.COPY, time)
        return True

    def drop(_, context, x, y, time):
        nonlocal pending
        clear()
        dest = target(context, x, y)
        if not dest:
            return False
        pending = (context, app.generation, app.serial, *dest[:2])
        pane.drag_get_data(context, Gdk.Atom.intern("text/uri-list", False), time)
        return True

    def received(_, context, x, y, data, info, time):
        nonlocal pending
        request, pending = pending, None
        clear()
        ok = False
        try:
            if not request or request[:3] != (context, app.generation, app.serial) or not available(app):
                return
            if data.get_length() <= 0 or data.get_length() > 1024 * 1024:
                raise UserError("Drop a smaller group of local files.")
            paths = incoming(data.get_uris())
            GLib.idle_add(confirm, request[1:], paths)
            ok = True
        except (UserError, UnicodeError) as exc:
            app.message(str(exc) if isinstance(exc, UserError) else "Invalid file name.")
        finally:
            Gtk.drag_finish(context, ok, False, time)

    def confirm(request, paths):
        generation, serial, parent, name = request
        if (generation, serial) != (app.generation, app.serial) or not available(app):
            return False
        title = f"Upload {len(paths)} files?" if len(paths) > 1 else "Upload this file?"
        account = (app.profile or {}).get("email") or app.options.label
        detail = f"{app.options.label} · {account}\nFolder  {name}\n\n" + "\n".join(
            str(p) for p in paths[:4]
        )
        if len(paths) > 4:
            detail += f"\n… and {len(paths) - 4} more"
        if (
            app._dialog(title, detail, accept="Upload")
            and available(app)
            and generation == app.generation
        ):
            app.upload_paths(paths, parent, dropped=True)
        return False

    pane.connect("drag-motion", motion)
    pane.connect("drag-leave", clear)
    pane.connect("drag-drop", drop)
    pane.connect("drag-data-received", received)


class DirectSave:
    """A property on the drag source window, alive only during this gesture."""

    def __init__(self, source, name):
        from Xlib import display

        screen = source.get_display()
        screen.sync()
        self.connection = display.Display(screen.get_name())
        try:
            self.window = self.connection.create_resource_object("window", source.get_xid())
            self.atom = self.connection.intern_atom(XDS)
            self.mime = self.connection.intern_atom("text/plain")
            self.window.change_property(self.atom, self.mime, 8, name.encode("utf8"))
            self.connection.sync()
        except Exception:
            self.connection.close()
            raise

    def read(self):
        prop = self.window.get_property(self.atom, self.mime, 0, 4096)
        if not prop or prop.format != 8 or prop.property_type != self.mime or prop.bytes_after:
            raise UserError("Choose a local destination folder.")
        return bytes(prop.value).decode("utf8")

    def close(self):
        try:
            self.window.delete_property(self.atom)
            self.connection.flush()
        finally:
            self.connection.close()


def enable_download(window, row, f):
    from gi.repository import Gdk, Gtk

    app = window.a
    if (
        not app.connected
        or app.view in ("offline", "trash", "drives")
        or f.get("trashed")
        or f.get("mimeType") in (FOLDER, SHORTCUT)
        or not app._downloadable(f)
    ):
        return
    if not hasattr(window.get_display(), "get_xdisplay"):
        return
    generation = app.generation
    name = suggested_name(f)
    transfer = None
    requested = False

    def begin(_, context):
        nonlocal transfer, requested
        requested = False
        if available(app) and app.generation == generation:
            try:
                transfer = DirectSave(context.get_source_window(), name)
                Gtk.drag_set_icon_name(context, "folder-download-symbolic", 10, 10)
            except Exception:
                app.message("Direct save needs X11 and python3-xlib. Use Save a copy instead.")

    def send(_, context, selection, info, time):
        nonlocal requested
        status = b"E"
        try:
            if transfer and not requested and available(app) and app.generation == generation:
                requested = True
                path = destination(transfer.read(), name)
                app.download_copy(f, path, dropped=True)
                # X Direct Save needs an immediate handshake. File completion and any failure
                # are reported separately by the normal cancellable transfer worker.
                status = b"S"
        except UserError as exc:
            app.message(str(exc))
        except Exception:
            app.message("Cannot save here. Drop into a local folder or use Save a copy.")
        finally:
            selection.set(Gdk.Atom.intern("STRING", False), 8, status)

    def end(*_):
        nonlocal transfer
        if transfer:
            try:
                transfer.close()
            finally:
                transfer = None

    row.drag_source_set(
        # Only dragging a file icon or name should export a file. The file
        # selection controller starts the drag after the pointer threshold.
        Gdk.ModifierType(0),
        [Gtk.TargetEntry.new(XDS, Gtk.TargetFlags.OTHER_APP, 1)],
        Gdk.DragAction.COPY,
    )
    row.connect("drag-begin", begin)
    row.connect("drag-data-get", send)
    row.connect("drag-end", end)
    row.connect("destroy", end)
