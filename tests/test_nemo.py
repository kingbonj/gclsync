# SPDX-License-Identifier: GPL-3.0-or-later
"""Local filesystem tests. No desktop, browser, credentials or Google calls."""

import errno
import os
from pathlib import Path
import stat
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from gclsync_app.nemo import Explorer

FOLDER = "application/vnd.google-apps.folder"
FILE = {
    "name": "Notes.odt",
    "id": "remote123456",
    "mimeType": "application/octet-stream",
    "webViewLink": "https://drive.example.invalid/fake",
    "capabilities": {"canEdit": True},
}
DOCS = {"name": "Documents", "id": "docs", "mimeType": FOLDER}
SUB = {"name": "Projects", "id": "sub", "mimeType": FOLDER}


@unittest.skipUnless(os.name == "posix", "Local references require POSIX filesystem semantics")
class ExplorerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.runtime = self.base / "run"
        self.runtime.mkdir(mode=0o700)
        self.data = self.base / "persist"
        env = patch.dict(os.environ, XDG_RUNTIME_DIR=str(self.runtime), XDG_DATA_HOME=str(self.data))
        env.start()
        self.addCleanup(env.stop)
        self.ex = Explorer()
        self.addCleanup(self.ex.close)

    def test_inert_private_view_and_revocation(self):
        view = self.ex.show("root", [FILE])
        self.assertEqual(view.parent.parent, self.runtime)
        (path,) = view.iterdir()
        for entry, permission in [(view.parent, 0o700), (view, 0o500), (path, 0o400)]:
            self.assertEqual(stat.S_IMODE(entry.stat().st_mode), permission)
            self.assertFalse(entry.is_symlink())
        self.assertEqual(path.name, "Notes.odt.gclsync")
        self.assertRegex(path.read_bytes(), rb"\A[a-f0-9]{64}\Z")
        self.assertEqual(self.ex.resolve(path), FILE)
        self.ex.resolve(path)["capabilities"]["canEdit"] = False
        self.assertTrue(self.ex.resolve(path)["capabilities"]["canEdit"])
        self.assertIsNone(self.ex.close())
        self.assertFalse(view.parent.exists())
        self.assertIsNone(self.ex.resolve(path))
        self.assertIsNone(self.ex.close())
        with self.assertRaises(OSError):
            self.ex.show("root", [])

    def test_parent_navigation_and_folder_shortcut(self):
        root = self.ex.show("root", [DOCS])
        (link,) = root.iterdir()
        self.assertEqual(self.ex.resolve(link), DOCS)
        self.assertTrue(link.name.startswith("\u25b8"))
        shortcut = dict(
            name="Pinned",
            id="pin",
            mimeType="application/vnd.google-apps.shortcut",
            shortcutDetails=dict(targetMimeType=FOLDER, targetId="target"),
        )
        docs = self.ex.show("docs", [SUB, shortcut], "Documents")
        self.assertEqual({self.ex.resolve(p)["id"] for p in docs.iterdir()}, {"root", "sub", "pin"})
        for destination in ("sub", "target"):
            page = self.ex.show(destination, [], "Projects")
            (back,) = page.iterdir()
            self.assertTrue(back.name.startswith("\u2191"))
            self.assertEqual(self.ex.resolve(back), DOCS)
        jumped = self.ex.show("external", [], "From search")
        self.assertEqual(self.ex.resolve(next(jumped.iterdir()))["id"], "root")

    def test_names_are_confined_distinct_and_visible(self):
        names = [
            "../escape",
            ".hidden",
            "a/b",
            "a\\b",
            "",
            "..",
            "\x00XYZ\n",
            "\u202ereverse",
            "same",
            "same",
            "\u00e9" * 512,
            "\u00e9" * 511,
        ]
        items = [dict(FILE, id=str(i), name=n) for i, n in enumerate(names)]
        view = self.ex.show("root", items, "../../secret")
        self.assertEqual(view.parent, self.ex.root)
        self.assertEqual(
            {self.ex.resolve(p)["id"] for p in view.iterdir()}, set(map(str, range(len(items))))
        )
        for path in view.iterdir():
            self.assertLessEqual(len(os.fsencode(path.name)), 255)
            self.assertEqual(path.suffix, ".gclsync")
            self.assertFalse(path.name.startswith("."))
            self.assertFalse(set(path.name) & set("\\/\n\u202e"))
        self.assertIsNone(self.ex.close())

    def test_refresh_preserves_references_and_updates_snapshot(self):
        view = self.ex.show("root", [FILE, DOCS])
        path = view / "Notes.odt.gclsync"
        (folder,) = [p for p in view.iterdir() if p != path]
        original = path.read_bytes()
        self.assertEqual(view, self.ex.show("root", [dict(FILE, version="2")]))
        self.assertFalse(folder.exists())
        self.assertIsNone(self.ex.resolve(folder))
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.ex.resolve(path)["version"], "2")
        self.ex.show("root", [dict(FILE, name="new")])
        self.assertFalse(path.exists())
        self.assertEqual(self.ex.resolve(view / "new.gclsync")["id"], FILE["id"])
        self.assertIsNone(self.ex.close())

    def test_exact_path_only_no_cross_session_replay(self):
        page = self.ex.show("root", [FILE])
        (path,) = page.iterdir()
        copied = self.base / path.name
        copied.write_bytes(path.read_bytes())
        self.assertIsNone(self.ex.resolve(copied))
        self.assertIsNone(self.ex.resolve(page / ".." / page.name / path.name))
        self.assertIsNone(self.ex.resolve(Path(path.name)))
        second = Explorer()
        self.addCleanup(second.close)
        (another,) = second.show("root", [FILE]).iterdir()
        self.assertNotEqual(path.read_bytes(), another.read_bytes())
        self.assertIsNone(second.resolve(path))
        self.assertIsNone(self.ex.resolve(another))
        self.assertIsNone(self.ex.close())
        self.assertTrue(copied.exists())
        self.assertEqual(second.resolve(another), FILE)

    def test_user_changes_and_unrelated_copies_survive_refresh_and_close(self):
        page = self.ex.show("root", [FILE])
        (old,) = page.iterdir()
        old.chmod(0o600)
        old.write_bytes(b"important edit")
        page.chmod(0o700)
        (page / "extra.txt").write_bytes(b"keep me")
        (self.ex.root / "other").mkdir()
        self.assertIsNone(self.ex.resolve(old))
        self.ex.show("root", [FILE])
        self.assertEqual(old.read_bytes(), b"important edit")
        self.assertEqual(self.ex.resolve(page / "Notes.odt (2).gclsync"), FILE)
        saved = self.ex.close()
        self.assertTrue(saved.is_relative_to(self.data / "gclsync/Recovered"))
        self.assertEqual(self.ex.close(), saved)
        self.assertEqual((saved / page.name / old.name).read_bytes(), b"important edit")
        self.assertEqual((saved / page.name / "extra.txt").read_bytes(), b"keep me")
        self.assertTrue((saved / "other").is_dir())
        self.assertFalse((saved / page.name / "Notes.odt (2).gclsync").exists())

    def test_replaced_links_and_directories_are_never_followed(self):
        page = self.ex.show("root", [FILE])
        (link,) = page.iterdir()
        external = self.base / "outside"
        external.mkdir()
        victim = external / link.name
        victim.write_bytes(link.read_bytes())
        page.chmod(0o700)
        link.unlink()
        link.symlink_to(victim)
        self.assertIsNone(self.ex.resolve(link))
        page.rename(self.ex.root / "renamed")
        page.symlink_to(external, target_is_directory=True)
        self.assertIsNone(self.ex.resolve(link))
        with self.assertRaises(OSError):
            self.ex.show("root", [])
        saved = self.ex.close()
        self.assertEqual(stat.S_IMODE(external.stat().st_mode) & 0o700, 0o700)
        self.assertTrue(victim.exists())
        self.assertTrue((saved / page.name).is_symlink())
        self.assertTrue((saved / "renamed" / link.name).is_symlink())

    def test_hard_link_and_fifo_are_not_redeemable(self):
        page = self.ex.show("root", [FILE, DOCS])
        a, b = page.iterdir()
        os.link(a, self.base / "copy")
        self.assertIsNone(self.ex.resolve(a))
        page.chmod(0o700)
        b.unlink()
        os.mkfifo(b)
        self.assertIsNone(self.ex.resolve(b))
        saved = self.ex.close()
        self.assertTrue((saved / page.name / a.name).exists())
        self.assertTrue(stat.S_ISFIFO((saved / page.name / b.name).stat().st_mode))

    def test_cross_filesystem_recovery_preserves_original_and_symlink(self):
        page = self.ex.show("root", [FILE])
        page.chmod(0o700)
        (page / "note").write_text("draft")
        (page / "link").symlink_to("note")
        with patch.object(Path, "rename", side_effect=OSError(errno.EXDEV, "tmpfs")):
            saved = self.ex.close()
        self.assertEqual((saved / page.name / "note").read_text(), "draft")
        self.assertTrue((saved / page.name / "link").is_symlink())
        self.assertEqual((page / "note").read_text(), "draft")

    def test_recovery_failure_reports_original_location(self):
        self.data.write_bytes(b"blocked")
        (self.ex.root / "stray").write_bytes(b"draft")
        self.assertEqual(self.ex.close(), self.ex.root)
        self.assertEqual((self.ex.root / "stray").read_bytes(), b"draft")

    def test_cancellation_reports_progress_and_cleanup_still_works(self):
        from gclsync_app.drive import Cancelled

        cancel = Event()
        messages = []

        def progress(message, done, total):
            messages.append((message, done, total))
            if len(messages) == 2:
                cancel.set()

        ex = Explorer(progress, cancel)
        self.addCleanup(ex.close)
        with self.assertRaises(Cancelled):
            ex.show("root", [dict(FILE, id=str(i)) for i in range(401)])
        self.assertEqual(messages[0], ("Preparing local links (0 of 401)", 0, 0))
        self.assertEqual(messages[1], ("Preparing local links (200 of 401)", 0, 0))
        self.assertEqual(len(list(ex.root.rglob("*.gclsync"))), 200)
        self.assertIsNone(ex.close())
        self.assertFalse(ex.root.exists())

    def test_insecure_runtime_rejected(self):
        self.runtime.chmod(0o755)
        with self.assertRaises(OSError):
            Explorer()
        self.runtime.chmod(0o700)
        alias = self.base / "alias"
        alias.symlink_to(self.runtime, target_is_directory=True)
        with patch.dict(os.environ, XDG_RUNTIME_DIR=str(alias)):
            with self.assertRaises(OSError):
                Explorer()
