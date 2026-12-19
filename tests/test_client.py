# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for the boundary between the user interface, login and disk."""

import os
from pathlib import Path
import tempfile
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch
from gclsync_app import goa, drive
from gclsync_app.client import Client, identity, UserError

A = goa.Account("goa_1", "one@example.org", "First")
B = goa.Account("goa_1", "two@example.org", "Second")


class ClientTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.folder = self.root / "data"
        self.client = Client(Mock(), Event(), base=self.folder)
        self.api = Mock()
        self.auth = Mock(return_value="never-save-this")
        self.addCleanup(self.client.disconnect)

    def connect(self, account=A, returned=None):
        self.api.about.return_value = {
            "user": {"emailAddress": account.identity if returned is None else returned}
        }
        with (
            patch.object(goa, "token_provider", return_value=self.auth),
            patch.object(drive, "Drive", return_value=self.api),
        ):
            return self.client.connect(account)[0]

    def test_no_side_effects_before_login(self):
        with patch.object(goa, "accounts") as accounts:
            self.assertFalse(self.client.local_accounts())
            self.assertFalse(self.client.local()[1])
            self.client.disconnect()
            self.assertFalse(accounts.called)
            self.assertFalse(self.folder.exists())

    def test_reused_goa_id_cannot_mix_profiles(self):
        one = self.connect()
        folder = self.client.local(profile=one)[3]
        self.client.disconnect()
        two = self.connect(B)
        self.assertNotEqual(one["id"], two["id"])
        self.assertNotEqual(folder, self.client.local(profile=two)[3])
        self.assertEqual(self.client.local_accounts(), [two, one])
        with self.assertRaises(UserError):
            self.client.local("sync", profile=one)
        self.assertFalse(self.api.list_files.called)
        self.assertEqual(folder, self.client.local(profile=one)[3])

    def test_mismatch_or_missing_email_disposes_token(self):
        for actual in ("", "other@example.org"):
            with self.assertRaises(UserError):
                self.connect(returned=actual)
            self.assertIsNone(self.client.api)
            self.assertIsNone(self.client.account)
            self.assertIsNone(self.client.token)
            self.assertFalse(self.folder.exists())
        self.assertEqual(self.auth.close.call_count, 2)

    def test_no_secrets_or_tokens_saved(self):
        self.connect()
        self.client.disconnect()
        cfg = self.folder / "accounts.json"
        self.assertEqual(cfg.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.client.local_accounts(), [identity(A)])
        self.assertNotIn(self.auth.return_value, cfg.read_text())
        self.api.close.assert_called_once()
        self.auth.close.assert_called_once()

    def test_cancelled_save_never_replaces_existing_file(self):
        self.connect()
        dst = self.root / "important.txt"
        dst.write_text("my work")

        def download(item, path):
            path.write_text("partial")
            self.client.cancel.set()

        self.api.download.side_effect = download
        with self.assertRaises(drive.Cancelled):
            self.client.save_copy({}, dst)
        self.assertEqual(dst.read_text(), "my work")
        self.assertFalse((self.root / "important (1).txt").exists())
        self.assertFalse(list(self.root.glob(".gclsync-*")))

    def test_suggested_number_can_be_occupied_before_publication(self):
        self.connect()
        dst = self.root / "important.txt"
        dst.write_text("old")
        occupied = self.root / "important (1).txt"

        def download(item, path):
            path.write_text("new")
            occupied.write_text("other work")

        self.api.download.side_effect = download
        saved = self.client.save_copy({}, dst)
        self.assertEqual(saved.name, "important (2).txt")
        self.assertEqual(saved.read_text(), "new")
        self.assertEqual(dst.read_text(), "old")
        self.assertEqual(occupied.read_text(), "other work")
        self.api.download.assert_called_once()

    def test_destination_changes_while_downloading(self):
        self.connect()
        dst = self.root / "important.txt"
        dst.write_text("work")

        def download(item, path):
            path.write_text("remote")
            dst.write_text("changed locally")

        self.api.download.side_effect = download
        saved = self.client.save_copy({}, dst)
        self.assertEqual(saved.name, "important (1).txt")
        self.assertEqual(saved.read_text(), "remote")
        self.assertEqual(dst.read_text(), "changed locally")

    def test_local_symlink_not_replaced(self):
        self.connect()
        dst = self.root / "link"
        dst.symlink_to(self.root / "unrelated")
        self.api.download.side_effect = lambda item, path: path.write_text("remote")
        saved = self.client.save_copy({}, dst)
        self.assertEqual(saved.name, "link (1)")
        self.assertEqual(saved.read_text(), "remote")
        self.assertTrue(dst.is_symlink())
        self.assertFalse((self.root / "unrelated").exists())

    def test_concurrent_copies_cannot_clobber_one_another(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        self.connect()
        dest = self.root / "Budget.xlsx"
        barrier = Barrier(2)

        def download(item, path):
            path.write_text(item["id"])
            barrier.wait(timeout=10)

        self.api.download.side_effect = download
        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(self.client.save_copy, {"id": key}, dest) for key in ("a", "b")]
            copies = [job.result() for job in jobs]
        self.assertEqual({p.name for p in copies}, {"Budget.xlsx", "Budget (1).xlsx"})
        self.assertEqual([p.read_text() for p in copies], ["a", "b"])
        self.assertFalse(list(self.root.glob(".gclsync-*")))

    def test_virtual_nemo_views_never_sent_as_drive_ids(self):
        self.connect()
        with (
            patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.root)}),
            patch.object(goa, "open_path") as launch,
        ):
            row = {"id": "f1", "mimeType": drive.FOLDER, "name": "Photos"}
            self.client.open_nemo(":view-starred", "Starred", [row])
            self.client.open_nemo(":view-starred", "Starred")
            self.assertFalse(self.api.list_files.called)
            page = launch.call_args.args[0]
            self.assertTrue(page.is_dir())
            self.assertIn(".gclsync-folder", {p.suffix for p in page.iterdir()})
            self.client.disconnect()
            self.assertFalse(page.exists())
            self.assertFalse(self.client.views)
