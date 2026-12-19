# SPDX-License-Identifier: GPL-3.0-or-later
"""Review selections on the GTK thread and submit one job per user action."""

from gi.repository import Gtk

from .batch_change import can_move, change_items, invalid_destination, item_name
from .batch_download import BatchDownload
from .client import FOLDER


def count_text(items):
    return "1 item" if len(items) == 1 else f"{len(items)} items"


class SelectionActions:
    pending_move = None
    move_origin = None

    def _available(self):
        return self.connected and not (self.busy or self.stopping or self.exiting or self._modal)

    def _same_selection(self, generation, items):
        if generation != self.generation or not self._available() or not self.win:
            return False
        current = self.win.selected_items()
        return len(items) == len(current) and all(a is b for a, b in zip(items, current))

    def _can_trash(self, items, restore):
        providers = ("google",) if restore else ("google", "dropbox", "onedrive")
        permission = "canUntrash" if restore else "canTrash"
        return (
            self.options.provider in providers
            and self.supports("trash_item")
            and all(f.get("capabilities", {}).get(permission, True) for f in items)
        )

    def selection_actions(self, items):
        items = tuple(items)
        generation = self.generation
        restore = self.view == "trash"
        label = self._trash_label(restore)

        def action(allowed, callback):
            if not allowed:
                return None

            def run():
                if self._same_selection(generation, items):
                    callback(items)

            return run

        valid = (
            items and self._available() and self.view not in ("offline", "activity", "home", "drives")
            and all(
                f.get("id") and f["id"] != "root" and not f.get("_team")
                and f.get("mimeType") and (restore or not f.get("trashed"))
                for f in items
            )
            and len({f["id"] for f in items}) == len(items)
        )
        download = valid and not restore and all(
            f["mimeType"] == FOLDER or self._downloadable(f) for f in items
        )
        move = (
            valid and not restore and not self.pending_move
            and self.supports("move") and can_move(items)
        )
        remove = valid and self._can_trash(items, restore)
        return [
            ("Download…", action(download, self.download_selection)),
            ("Move to…", action(move, self.start_move)),
            (label + "…", action(remove, lambda chosen: self.trash_selection(chosen, restore))),
        ]

    def _review(self, items, title, details, accept):
        names = "\n".join(
            ("Folder · " if f["mimeType"] == FOLDER else "File · ") + item_name(f) for f in items
        )
        if len(items) <= 5 and max(map(len, names.splitlines())) <= 50:
            return self._dialog(title, names + "\n\n" + details, accept=accept)
        # Every item is reviewable, including off-screen rows selected with Ctrl+A.
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_size_request(340, 155)
        review = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        review.get_buffer().set_text(names)
        scroll.add(review)
        return self._dialog(title, details, scroll, accept)

    def download_selection(self, items):
        if not self._available():
            return
        generation = self.generation
        chooser = Gtk.FileChooserNative.new(
            "Download " + count_text(items) + " to…", self.host,
            Gtk.FileChooserAction.SELECT_FOLDER, "Download here", "Cancel",
        )
        chooser.set_local_only(True)
        try:
            if self._run_modal(chooser) != Gtk.ResponseType.ACCEPT:
                return
            directory = chooser.get_filename()
        finally:
            chooser.destroy()
        if not directory or not self._available() or generation != self.generation:
            return
        if any(f["mimeType"] == FOLDER for f in items) and not self._review(
            items, "Download " + count_text(items) + " including folder contents?",
            "Supported files in all subfolders will be copied to " + directory + ". "
            "Nested shortcuts and unsupported files are skipped. Existing names get a number. "
            "These copies will not sync.", "Download",
        ):
            return
        if not self._available() or generation != self.generation:
            return
        batch = BatchDownload(items, directory)

        def saved(counts):
            files, folders = counts
            text = f"Downloaded {files} file{'s' if files != 1 else ''}"
            if folders:
                text += f" · {folders} folder{'s' if folders != 1 else ''}"
            self.status = text
            if batch.skipped:
                noun = "item" if batch.skipped == 1 else "items"
                self.message(text + f" · Skipped {batch.skipped} unsupported or restricted {noun}.")
            else:
                self.log(text)

        self.submit(
            "Downloading " + count_text(items), lambda: batch.run(self.client), saved, retry="download"
        )

    def start_move(self, items):
        if not self._available() or self.pending_move or not can_move(items):
            return
        self.pending_move = tuple(items)
        self.move_origin = self.parent_id if self.view == "folder" else None
        if self.win:
            self.win.clear_selection()
        self.status = "Open a destination folder, then choose Move here"
        self.update()

    def clear_move(self):
        self.pending_move = self.move_origin = None
        self.status = "Ready"
        self.update()

    def paste(self):
        items = self.pending_move
        if not items or not self._available() or self.view != "folder":
            return
        dest = self.parent_id
        problem = invalid_destination(items, self.move_origin, dest, self.history)
        if problem:
            self.message(problem)
            return
        if self._review(
            items, f"Move {count_text(items)} to “{self.title}”?",
            "Folders move with their contents. Access may change between shared folders.", "Move",
        ) and self.pending_move is items and self._available() and dest == self.parent_id:
            self.pending_move = self.move_origin = None
            self._change_selection("Move", items, "move", dest)

    def _trash_label(self, restore):
        if restore:
            return "Restore"
        return {"dropbox": "Delete from Dropbox", "onedrive": "Move to recycle bin"}.get(
            self.options.provider, "Move to Trash"
        )

    def trash_selection(self, items, restore=False):
        provider = self.options.provider
        if not self._available() or not self._can_trash(items, restore):
            return
        action = self._trash_label(restore)
        detail = {
            "google": (
                "Return the originals to Google Drive." if restore
                else "The originals will move to Google Drive Trash."
            ),
            "dropbox": "Dropbox will delete the originals. Recovery depends on account retention.",
            "onedrive": "The originals will move to the OneDrive recycle bin.",
        }[provider]
        if any(f["mimeType"] == FOLDER for f in items):
            detail += " This includes folder contents."
        generation = self.generation
        if self._review(items, f"{action} · {count_text(items)}?", detail, action):
            if generation != self.generation or not self._available():
                return
            operation = "restore" if restore else "delete" if provider == "dropbox" else "trash"
            self._change_selection(action, items, operation)

    def _change_selection(self, title, items, operation, destination=None):
        def done(report):
            text = report.summary(title)
            if self.win:
                self.win.clear_selection()
            self.refresh(sync=False)
            if report.problem:
                self.message(text)
            else:
                self.log(text)

        self.submit(
            title + " · " + count_text(items),
            lambda: change_items(self.client, items, operation, destination),
            done,
        )
