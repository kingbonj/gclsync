# SPDX-License-Identifier: GPL-3.0-or-later
"""Isolated tests of the file and index behaviour. No credentials or network."""

import hashlib
import os
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase

from gclsync_app.drive import FOLDER, SHORTCUT, Cancelled, Conflict, DriveError, NotFound
from gclsync_app.offline import Store

DOC = "application/vnd.google-apps.document"
BLOB = "application/octet-stream"


class FakeDrive:
    def __init__(self):
        self.objects = {}
        self.contents = {}
        self.calls = []
        self.before_upload = self.before_download = None

    def create(self, name, parent="root", data=b"first", mime=BLOB):
        key = str(len(self.objects) + 1)
        self.objects[key] = dict(id=key, parents=[parent], name=name, mimeType=mime, version="0")
        return self.edit(key, data)

    def edit(self, key, data):
        item = self.objects[key]
        self.contents[key] = data
        if item["mimeType"] == BLOB:
            item["md5Checksum"] = hashlib.md5(data, usedforsecurity=False).hexdigest()
        item["version"] = str(int(item["version"]) + 1)
        item["etag"] = '"' + item["version"] + '"'
        return item.copy()

    def get(self, key):
        self.calls.append(("get", key))
        if key not in self.objects:
            raise NotFound("Removed")
        return self.objects[key].copy()

    def resolve(self, item):
        return self.get(item["shortcutDetails"]["targetId"])

    def list_files(self, parent="root", **kwargs):
        self.calls.append(("list", parent))
        return [
            {k: v for k, v in i.items() if k != "etag"}
            for i in self.objects.values()
            if parent in i["parents"] and not i.get("trashed")
        ]

    def create_folder(self, name, parent="root"):
        self.calls.append(("mkdir", parent))
        return self.create(name, parent, mime=FOLDER)

    def download(self, item, path):
        key = item["id"]
        self.calls.append(("download", key))
        with path.open("xb") as f:
            f.write(self.contents[key])
        if self.before_download:
            callback, self.before_download = self.before_download, None
            callback()

    def upload(self, path, parent, *, name=None, file_id=None, etag=None):
        self.calls.append(("upload", file_id))
        if self.before_upload:
            callback, self.before_upload = self.before_upload, None
            callback()
        if file_id:
            if not etag or etag != self.objects[file_id]["etag"]:
                raise Conflict("Stale token")
            return self.edit(file_id, path.read_bytes())
        return self.create(name, parent, path.read_bytes())


class OfflineTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        state = patch.dict(os.environ, XDG_STATE_HOME=tmp.name)
        state.start()
        self.addCleanup(state.stop)
        self.drive = FakeDrive()
        self.cancel = Event()
        self.notices = []
        self.store = self.open()

    def test_large_sync_error_batch_logs_one_anonymous_failure(self):
        self.store._record_error(Conflict("secret"), "conflict.txt")
        for index in range(10):
            self.store._record_error(DriveError("secret"), f"private-{index}.txt")
        log = (self.base / "gclsync/errors.log").read_text()
        self.assertEqual(len(log.splitlines()), 1)
        self.assertIn("sync-file DriveError", log)
        self.assertNotRegex(log, "secret|private|conflict")

    def open(self, account="user"):
        s = Store(self.base, account, self.drive, lambda *a: self.notices.append(a), self.cancel)
        self.addCleanup(s.close)
        return s

    def test_no_implicit_network_or_cross_account(self):
        item = self.drive.create("File")
        self.assertEqual(self.store.entries(), [])
        self.assertEqual(self.store.watch_dirs(), [self.store.folder])
        self.assertFalse(self.drive.calls)
        path = self.store.pin(item)
        self.drive.calls.clear()
        other = self.open("../../../../home")
        self.assertFalse(other.entries())
        self.assertTrue(other.folder.is_relative_to(self.base))
        self.assertNotEqual(other.folder, self.store.folder)
        self.assertEqual(self.open().entries()[0]["path"], str(path))
        self.assertFalse(self.drive.calls)
        self.assertTrue(self.notices)

    def test_browsing_and_one_file_pin_never_fetch_siblings(self):
        from gclsync_app.client import Client

        top = self.drive.create_folder("Photos")
        sub = self.drive.create_folder("Archive", top["id"])
        chosen = self.drive.create("Chosen.jpg", top["id"])
        sibling = self.drive.create("Online.jpg", top["id"])
        self.drive.create("Other.jpg", sub["id"])
        client = Client(None, self.cancel, self.base)
        client.api = self.drive
        self.drive.calls.clear()
        client.browse("folder", top["id"])
        self.assertEqual(self.drive.calls, [("list", top["id"])])
        self.drive.calls.clear()
        self.store.pin(chosen)
        self.assertEqual(self.drive.calls, [("get", chosen["id"]), ("download", chosen["id"])])
        self.drive.edit(sibling["id"], b"changed")
        self.drive.calls.clear()
        self.assertEqual(self.open().sync()["downloaded"], 0)
        self.assertEqual(self.drive.calls, [("get", chosen["id"])])

    def test_file_selection_cannot_expand_into_a_folder(self):
        item = self.drive.create("File")
        self.drive.objects[item["id"]]["mimeType"] = FOLDER
        self.drive.create("Unselected", item["id"])
        for selection in (item, {"id": item["id"]}):
            with self.assertRaises(Conflict):
                self.store.pin(selection)
        self.assertFalse(self.store.entries())
        self.assertFalse(list(self.store.folder.iterdir()))
        self.assertTrue(all(op == "get" for op, _ in self.drive.calls))

    def test_recovery_does_not_replace_a_file_with_a_folder(self):
        item = self.drive.create("File")
        path = self.store.pin(item)
        path.write_bytes(b"keep my edits")
        self.drive.objects[item["id"]]["mimeType"] = FOLDER
        self.drive.create("Unselected", item["id"])
        self.drive.calls.clear()
        with self.assertRaises(Conflict):
            self.store.recover(item["id"])
        self.assertEqual(self.drive.calls, [("get", item["id"])])
        self.assertEqual(path.read_bytes(), b"keep my edits")
        self.assertFalse(list(self.store.recovery.iterdir()))
        self.assertEqual(self.store.entries()[0]["mimeType"], BLOB)

    def test_reject_wrong_identity_before_listing_pinning_or_recovering(self):
        first = self.drive.create("One")
        second = self.drive.create("Two", data=b"unrelated")
        folder = self.drive.create("Photos", mime=FOLDER)
        other = self.drive.create("Elsewhere", mime=FOLDER)
        path = self.store.pin(first)
        self.drive.calls.clear()
        with patch.object(self.drive, "get", return_value=other):
            with self.assertRaises(Conflict):
                self.store.pin(folder)
        with patch.object(self.drive, "get", return_value=second):
            with self.assertRaises(Conflict):
                self.store.pin(first)
            self.assertEqual(self.store.sync()["conflicts"], 1)
            with self.assertRaises(Conflict):
                self.store.recover(first["id"])
        self.assertEqual(path.read_bytes(), b"first")
        self.assertFalse(self.drive.calls)

    def test_local_edit_own_write_and_metadata_echo(self):
        a = self.drive.create("A")
        b = self.drive.create("B")
        path = self.store.pin(a)
        self.store.pin(b)
        self.drive.calls.clear()
        self.store.sync_local([path, path.parent, path])
        path.touch()
        self.store.sync_local([path])
        self.assertFalse(self.drive.calls)
        path.write_bytes(b"edited")
        self.assertEqual(self.store.sync_local([path, path])["uploaded"], 1)
        self.assertEqual(self.drive.calls, [("get", a["id"]), ("upload", a["id"])])
        self.assertEqual(self.drive.contents[a["id"]], b"edited")
        self.drive.calls.clear()
        self.assertFalse(self.store.sync_local([path])["uploaded"])
        self.assertFalse(self.drive.calls)

    def test_remote_update_then_safe_unpin(self):
        item = self.drive.create("File")
        path = self.store.pin(item)
        self.drive.edit(item["id"], b"new")
        self.assertEqual(self.store.sync()["downloaded"], 1)
        self.assertEqual(path.read_bytes(), b"new")
        self.drive.calls.clear()
        self.store.unpin(item["id"])
        self.assertFalse(path.exists())
        self.assertEqual(self.drive.calls, [("get", item["id"])])
        self.assertFalse(self.store.entries())

    def test_conflict_preserves_both_versions(self):
        item = self.drive.create("File")
        path = self.store.pin(item)
        path.write_bytes(b"mine")
        self.drive.edit(item["id"], b"theirs")
        self.assertEqual(self.store.sync()["conflicts"], 1)
        self.assertTrue(self.store.entries()[0]["status"].startswith("Conflict"))
        self.assertEqual(path.read_bytes(), b"mine")
        self.assertEqual(self.drive.contents[item["id"]], b"theirs")
        with self.assertRaises(Conflict):
            self.store.unpin(item["id"])
        self.assertEqual(self.store.recover(item["id"]), path)
        self.assertEqual(path.read_bytes(), b"theirs")
        self.assertEqual(next(self.store.recovery.iterdir()).read_bytes(), b"mine")

    def test_missing_etag_or_late_remote_edit_never_overwrites(self):
        item = self.drive.create("File")
        path = self.store.pin(item)
        path.write_bytes(b"mine")
        self.drive.objects[item["id"]]["etag"] = None
        self.assertEqual(self.store.sync()["conflicts"], 1)
        self.assertNotIn("upload", [x[0] for x in self.drive.calls])
        self.drive.objects[item["id"]]["etag"] = '"1"'
        self.drive.before_upload = lambda: self.drive.edit(item["id"], b"theirs")
        self.assertEqual(self.store.sync()["conflicts"], 1)
        self.assertEqual(path.read_bytes(), b"mine")
        self.assertEqual(self.drive.contents[item["id"]], b"theirs")

    def test_change_during_upload_is_still_dirty(self):
        item = self.drive.create("File")
        path = self.store.pin(item)
        path.write_bytes(b"mine")
        self.drive.before_upload = lambda: path.write_bytes(b"another edit")
        self.assertEqual(self.store.sync()["uploaded"], 1)
        self.assertEqual(self.drive.contents[item["id"]], b"mine")
        with self.assertRaises(Conflict):
            self.store.unpin(item["id"])
        self.assertEqual(self.store.sync()["uploaded"], 1)
        self.assertEqual(self.drive.contents[item["id"]], b"another edit")

    def test_change_during_download_is_retained(self):
        item = self.drive.create("A")
        path = self.store.pin(item)
        self.drive.edit(item["id"], b"remote")
        self.drive.before_download = lambda: path.write_bytes(b"local")
        self.assertEqual(self.store.sync()["conflicts"], 1)
        self.assertEqual(path.read_bytes(), b"local")

    def test_local_deletion_never_deletes_cloud_data(self):
        item = self.drive.create("File")
        path = self.store.pin(item)
        path.unlink()
        self.drive.calls.clear()
        self.assertEqual(self.store.sync_local([path])["conflicts"], 1)
        self.assertFalse(self.drive.calls)
        self.assertEqual(self.store.recover(item["id"]).read_bytes(), b"first")

    def test_cloud_removed_retains_local_data(self):
        item = self.drive.create("File")
        path = self.store.pin(item)
        del self.drive.objects[item["id"]]
        self.assertEqual(self.store.sync()["conflicts"], 1)
        self.assertEqual(path.read_bytes(), b"first")
        self.assertIsNone(self.store.recover(item["id"]))
        self.assertEqual(next(self.store.recovery.iterdir()).read_bytes(), b"first")
        self.assertEqual(self.store.entries(), [])

    def test_duplicates_control_characters_and_dotdot(self):
        items = [self.drive.create(n) for n in ["a", "a", "../unsafe", "..", "/", "A" * 700, "a\nb"]]
        paths = [self.store.pin(obj) for obj in items]
        self.assertEqual(len(set(paths)), len(items))
        for path in paths:
            self.assertEqual(path.parent, self.store.folder)
            self.assertNotIn("\n", path.name)
        self.assertEqual(self.store.sync()["downloaded"], 0)

    def test_recursive_folder_and_new_local_files(self):
        top = self.drive.create_folder("Top")
        sub = self.drive.create_folder("Sub", top["id"])
        inner = self.drive.create("Child", sub["id"])
        path = self.store.pin(top)
        self.assertEqual((path / "Sub" / "Child").read_bytes(), b"first")
        self.assertEqual(len(self.store.watch_dirs()), 3)
        self.assertEqual(sum(r["root"] for r in self.store.entries()), 1)
        new = path / "Sub" / "added"
        new.mkdir()
        (new / "inner").write_bytes(b"local")
        (new / ".cache").write_bytes(b"never")
        self.drive.calls.clear()
        self.assertEqual(self.store.sync_local([new, new / "inner"])["uploaded"], 2)
        self.assertNotIn(("get", top["id"]), self.drive.calls)
        self.assertNotIn(b"never", self.drive.contents.values())
        self.assertIn(b"local", self.drive.contents.values())
        self.assertEqual(self.store.sync()["uploaded"], 0)
        self.drive.edit(inner["id"], b"change")
        self.assertEqual(self.store.sync()["downloaded"], 1)
        with self.assertRaises(Conflict):
            self.store.unpin(top["id"])
        self.assertTrue((new / ".cache").exists())
        (new / ".cache").unlink()
        self.store.unpin(top["id"])
        self.assertFalse(self.store.entries())
        self.assertFalse(path.exists())
        self.assertEqual(len(self.drive.objects), 5)

    def test_folder_disappears_from_drive(self):
        top = self.drive.create_folder("Top")
        file = self.drive.create("Unique", top["id"])
        path = self.store.pin(top)
        self.drive.objects[file["id"]]["trashed"] = True
        self.assertEqual(self.store.sync()["conflicts"], 1)
        self.assertTrue((path / "Unique").exists())
        self.store.recover(file["id"])
        self.assertEqual(next(self.store.recovery.iterdir()).read_bytes(), b"first")
        self.assertFalse((path / "Unique").exists())

    def test_export_is_read_only_and_never_replaces_original(self):
        item = self.drive.create("Draft", mime=DOC)
        path = self.store.pin(item)
        self.assertEqual(path.name, "Draft.docx")
        self.assertEqual(path.stat().st_mode & 0o222, 0)
        path.chmod(0o600)
        path.write_bytes(b"mine")
        self.assertEqual(self.store.sync()["conflicts"], 1)
        self.assertNotIn("upload", [x[0] for x in self.drive.calls])

    def test_links_never_access_files_outside_selected_tree(self):
        top = self.drive.create_folder("Top")
        path = self.store.pin(top)
        unrelated = self.base / "private"
        unrelated.write_bytes(b"private")
        (path / "link").symlink_to(unrelated)
        self.assertEqual(self.store.sync_local([path / "link"])["conflicts"], 1)
        self.assertEqual(self.store.sync()["conflicts"], 1)
        self.assertNotIn("upload", [x[0] for x in self.drive.calls])
        with self.assertRaises(Conflict):
            self.store.unpin(top["id"])
        self.assertEqual(unrelated.read_bytes(), b"private")

    def test_shortcut_target_only_on_explicit_pin(self):
        top = self.drive.create_folder("Top")
        target = self.drive.create("Elsewhere")
        link = self.drive.create("Link", top["id"], mime=SHORTCUT)
        link["shortcutDetails"] = {"targetId": target["id"]}
        self.store.pin(top)
        self.assertEqual(len(self.store.entries()), 1)
        self.assertEqual(self.store.pin(link).read_bytes(), b"first")
        self.assertEqual(len(self.store.entries()), 2)

    def test_cancelled_download_leaves_no_partial_copy(self):
        item = self.drive.create("A")
        self.drive.before_download = self.cancel.set
        with self.assertRaises(Cancelled):
            self.store.pin(item)
        self.assertFalse(list(self.store.folder.iterdir()))
        self.assertFalse(self.store.entries())

    def test_cancelled_folder_resumes_and_stays_pending_until_complete(self):
        parent = self.drive.create_folder("Top")
        self.drive.create("File", parent["id"])
        self.drive.before_download = self.cancel.set
        with self.assertRaises(Cancelled):
            self.store.pin(parent)
        self.assertEqual(self.store.entries()[0]["status"], "Sync pending")
        self.cancel.clear()
        self.assertEqual(self.store.sync()["downloaded"], 1)
        self.assertEqual(self.store.entries()[0]["status"], "Available offline")

    def test_local_rename_never_uploads_a_second_object(self):
        parent = self.drive.create_folder("Top")
        child = self.drive.create_folder("Folder", parent["id"])
        self.drive.create("File", child["id"])
        path = self.store.pin(parent)
        old, new = path / "Folder", path / "Renamed"
        old.rename(new)
        self.drive.calls.clear()
        result = self.store.sync_local([old, new])
        self.assertGreaterEqual(result["conflicts"], 1)
        self.assertGreaterEqual(self.store.sync()["conflicts"], 1)
        self.assertFalse(any(op in ("upload", "mkdir") for op, _ in self.drive.calls))
        self.assertEqual((new / "File").read_bytes(), b"first")

    def test_moved_remote_child_no_edit_upload_into_new_parent(self):
        parent = self.drive.create_folder("Personal")
        child = self.drive.create("File", parent["id"])
        path = self.store.pin(parent) / "File"
        self.drive.objects[child["id"]]["parents"] = ["Shared"]
        path.write_bytes(b"private")
        self.assertEqual(self.store.sync_local([path])["conflicts"], 1)
        self.assertEqual(self.drive.contents[child["id"]], b"first")
        self.assertFalse(any(op == "upload" for op, _ in self.drive.calls))

    def test_monitor_suppresses_folder_echoes(self):
        top = self.drive.create_folder("Top")
        self.drive.create("File", top["id"])
        path = self.store.pin(top)
        self.drive.calls.clear()
        self.store.sync_local([path, path / "File", path / ".temporary", self.base / "elsewhere"])
        self.assertEqual(self.drive.calls, [])
        self.store.unpin(top["id"])
        self.drive.calls.clear()
        self.store.sync_local([path, path / "File"])
        self.assertEqual(self.drive.calls, [])

    def test_unpin_will_not_remove_last_copy_or_unconfirmed_version(self):
        for case in ("revoked", "trashed", "changed", "missing", "no_version"):
            with self.subTest(case=case):
                item = self.drive.create(case)
                path = self.store.pin(item)
                key = item["id"]
                remote = self.drive.objects[key]
                if case == "revoked":
                    remote["capabilities"] = {"canDownload": False}
                elif case == "trashed":
                    remote["trashed"] = True
                elif case == "changed":
                    self.drive.edit(key, b"another version")
                elif case == "missing":
                    del self.drive.objects[key]
                else:
                    del remote["version"], remote["md5Checksum"], remote["etag"]
                with self.assertRaises(Conflict):
                    self.store.unpin(key)
                self.assertEqual(path.read_bytes(), b"first")
                self.assertTrue(self.store._find(key)["status"].startswith("Conflict"))
        self.assertFalse(any(op == "upload" for op, _ in self.drive.calls))

    def test_unpin_folder_requires_complete_verified_tree(self):
        top = self.drive.create_folder("Folder")
        self.drive.create("File", top["id"])
        sub = self.drive.create_folder("Sub", top["id"])
        last = self.drive.create("Last", sub["id"])
        path = self.store.pin(top)
        remote_list = self.drive.list_files

        def fail_listing(parent, **kw):
            if parent == sub["id"]:
                raise DriveError("Unavailable")
            return remote_list(parent, **kw)

        self.drive.list_files = fail_listing
        with self.assertRaises(Conflict):
            self.store.unpin(top["id"])
        self.drive.list_files = remote_list
        del self.drive.objects[last["id"]]
        with self.assertRaises(Conflict):
            self.store.unpin(top["id"])
        self.assertEqual((path / "File").read_bytes(), b"first")
        self.assertEqual((path / "Sub" / "Last").read_bytes(), b"first")
        self.assertEqual(len(self.store.entries()), 4)

    def test_unpin_catches_edits_during_drive_checks(self):
        item = self.drive.create("File")
        path = self.store.pin(item)
        original = self.drive.get

        def delayed(key):
            path.write_bytes(b"late edit")
            return original(key)

        self.drive.get = delayed
        with self.assertRaises(Conflict):
            self.store.unpin(item["id"])
        self.assertEqual(path.read_bytes(), b"late edit")

    def test_replaced_folder_cannot_be_uploaded_watched_unpinned_or_recovered(self):
        top = self.drive.create_folder("Folder")
        sub = self.drive.create_folder("Sub", top["id"])
        item = self.drive.create("File", sub["id"])
        path = self.store.pin(top)
        path.rename(self.base / "original")
        (path / "Sub").mkdir(parents=True)
        foreign = path / "Sub" / "File"
        foreign.write_bytes(b"private")
        added = path / "extra"
        added.write_bytes(b"more private")
        self.drive.calls.clear()
        store = self.open()
        self.assertEqual(store.watch_dirs(), [store.folder])
        self.assertEqual(store.sync_local([path, foreign, added])["conflicts"], 3)
        self.assertFalse(self.drive.calls)
        self.assertEqual(store.sync()["conflicts"], 1)
        with self.assertRaises(Conflict):
            store.unpin(top["id"])
        for obj in (top, sub, item):
            with self.assertRaises(Conflict):
                store.recover(obj["id"])
        self.assertFalse(any(op in ("upload", "mkdir", "download") for op, _ in self.drive.calls))
        self.assertEqual(foreign.read_bytes(), b"private")
        self.assertEqual(added.read_bytes(), b"more private")
        self.assertEqual(self.drive.contents[item["id"]], b"first")
        path.rename(self.base / "other")
        (self.base / "original").rename(path)
        self.assertEqual(store.sync()["conflicts"], 0)
        self.assertIn(path / "Sub", store.watch_dirs())

    def test_replaced_files_root_is_detected_across_restart(self):
        item = self.drive.create("File")
        path = self.store.pin(item)
        path.parent.rename(self.base / "original")
        path.parent.mkdir()
        path.write_bytes(b"private")
        self.drive.calls.clear()
        store = self.open()
        self.assertEqual(store.watch_dirs(), [])
        self.assertEqual(store.sync_local([path])["conflicts"], 1)
        with self.assertRaises(Conflict):
            store.unpin(item["id"])
        with self.assertRaises(Conflict):
            store.recover(item["id"])
        self.assertFalse(self.drive.calls)
        self.assertEqual(path.read_bytes(), b"private")

    def test_missing_ancestor_requires_explicit_top_level_recovery(self):
        top = self.drive.create_folder("Folder")
        child = self.drive.create("File", top["id"])
        path = self.store.pin(top)
        path.parent.rename(self.base / "old")
        self.drive.calls.clear()
        store = self.open()
        self.assertFalse(store.folder.exists())
        with self.assertRaises(Conflict):
            store.recover(child["id"])
        self.assertFalse(store.folder.exists())
        self.assertFalse(self.drive.calls)
        self.assertEqual(store.recover(top["id"]), path)
        self.assertEqual((path / "File").read_bytes(), b"first")
        self.assertEqual((self.base / "old" / "Folder" / "File").read_bytes(), b"first")
        self.assertIn(path, self.open().watch_dirs())

    def test_no_ancestor_symlink_in_offline_location(self):
        alias = self.base / "alias"
        alias.symlink_to(self.base, target_is_directory=True)
        with self.assertRaises(Conflict):
            Store(alias / "untrusted", "user", self.drive)
        self.assertFalse((self.base / "untrusted").exists())

    def test_parent_swap_during_download_does_not_write_to_another_folder(self):
        top = self.drive.create_folder("Folder")
        path = self.store.pin(top)
        self.drive.create("New", top["id"])

        def replace():
            path.rename(self.base / "original")
            path.mkdir()
            (path / "unrelated").write_bytes(b"private")

        self.drive.before_download = replace
        self.assertGreater(self.store.sync()["conflicts"], 0)
        self.assertFalse((path / "New").exists())
        self.assertEqual((path / "unrelated").read_bytes(), b"private")
        self.assertFalse(any(op == "upload" for op, _ in self.drive.calls))

    def test_new_files_are_not_sent_to_a_moved_folder(self):
        top = self.drive.create_folder("Top")
        nested = self.drive.create_folder("Personal", top["id"])
        path = self.store.pin(top) / "Personal" / "notes"
        path.write_bytes(b"private")
        self.drive.objects[nested["id"]]["parents"] = ["Shared"]
        self.assertEqual(self.store.sync_local([path])["conflicts"], 1)
        self.assertFalse(any(op == "upload" for op, _ in self.drive.calls))

    def test_remote_name_collision_does_not_overwrite_new_local_file(self):
        top = self.drive.create_folder("Top")
        path = self.store.pin(top)
        local = path / "data"
        local.write_bytes(b"local")
        self.drive.create("data", top["id"], data=b"remote")
        self.assertEqual(self.store.sync_local([local])["conflicts"], 1)
        self.assertNotIn("upload", [x[0] for x in self.drive.calls])
        self.assertEqual(local.read_bytes(), b"local")
        self.assertEqual(self.store.sync()["conflicts"], 1)
        self.assertEqual((path / "data (2)").read_bytes(), b"remote")
