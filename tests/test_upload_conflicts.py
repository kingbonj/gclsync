# SPDX-License-Identifier: GPL-3.0-or-later
"""Manual transfers never imply permission to overwrite a cloud item."""

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from gclsync_app.batch_upload import BatchUpload
from gclsync_app.client import Client, FOLDER, GOOGLE, SHORTCUT, UserError
from gclsync_app.conflict_names import numbered
from gclsync_app.drive import Cancelled, Stalled

if __package__:
    from .test_offline import FakeDrive
else:
    from test_offline import FakeDrive


class ManualUploadTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / "Report.pdf"
        self.file.write_bytes(b"local")
        self.client = Client(Mock(), Event(), self.root / "state")
        self.api = self.client.api = FakeDrive()
        self.original = self.api.create(self.file.name, "docs", b"online")

    def batch(self, *paths):
        return BatchUpload(paths or [self.file], "docs").scan(self.client)

    def test_never_assume_consent_when_no_dialog_or_closed(self):
        with self.assertRaisesRegex(UserError, "already exists"):
            self.batch().run(self.client)
        for choice in ("cancel", None, "unexpected"):
            with self.assertRaises(Cancelled):
                self.batch().run(self.client, Mock(return_value=choice))
        self.assertEqual(self.api.contents, {"1": b"online"})
        self.assertFalse(any(c[0] == "upload" for c in self.api.calls))

    def test_keep_both_compares_files_and_folders_and_preserves_extension(self):
        self.api.create("Report (1).pdf", "docs", mime=FOLDER)
        self.api.create("Report (2).pdf", "other")
        decide = Mock(return_value="keep")
        self.assertEqual(self.batch().run(self.client, decide), (1, 0))
        self.assertEqual(decide.call_args.args[0].duplicate, "Report (2).pdf")
        self.assertEqual(self.api.objects["4"]["name"], "Report (2).pdf")
        self.assertEqual(self.api.contents["1"], b"online")
        self.assertEqual(self.api.contents["4"], b"local")

    def test_dotfiles_dotted_folders_and_utf8_limits(self):
        self.assertEqual(numbered(".notes", 11), ".notes (11)")
        self.assertEqual(numbered("Folder.v1", 2, folder=True), "Folder.v1 (2)")
        long = numbered("書" * 83 + ".pdf", 113)
        self.assertLessEqual(len(long.encode()), 255)
        self.assertTrue(long.endswith(" (113).pdf"))
        self.assertTrue(numbered("x." + "x" * 252, 1).endswith(" (1)"))

    def test_replacement_requires_the_reviewed_id_and_version_and_never_renames(self):
        with patch.object(self.api, "upload", wraps=self.api.upload) as send:
            self.assertEqual(self.batch().run(self.client, lambda _: "replace"), (1, 0))
        self.assertEqual(send.call_args.kwargs, {"file_id": "1", "etag": self.original["etag"]})
        self.assertEqual(self.api.contents, {"1": b"local"})

    def test_duplicate_online_names_never_offer_or_accept_replacement(self):
        self.api.create(self.file.name, "docs", b"also online")
        choice = Mock(return_value="replace")
        with self.assertRaises(Cancelled):
            self.batch().run(self.client, choice)
        info = choice.call_args.args[0]
        self.assertEqual(info.matches, 2)
        self.assertFalse(info.replaceable)
        self.assertEqual(self.api.calls, [("list", "docs")])
        self.assertEqual(self.api.contents, {"1": b"online", "2": b"also online"})

    def test_no_replace_for_nonfiles_readonly_or_unversioned_items(self):
        for change in (
            {"mimeType": FOLDER}, {"mimeType": GOOGLE + "document"}, {"mimeType": SHORTCUT},
            {"capabilities": {"canModifyContent": False}}, {"capabilities": {"canEdit": False}},
            {"etag": None}, {"etag": 'W/"1"'},
        ):
            with self.subTest(change=change):
                self.api.objects["1"] = dict(self.original, **change)
                choice = Mock(return_value="skip")
                self.assertEqual(self.batch().run(self.client, choice), (0, 0))
                self.assertFalse(choice.call_args.args[0].replaceable)
        self.assertEqual(self.api.contents, {"1": b"online"})

    def test_local_and_remote_edits_during_consent_block_the_transfer(self):
        def edit_online(_):
            self.api.edit("1", b"new revision")
            return "replace"

        def edit_local(_):
            self.file.write_bytes(b"other bytes")
            return "replace"

        for edit in (edit_online, edit_local):
            with self.assertRaisesRegex(UserError, "changed"):
                self.batch().run(self.client, edit)
        self.assertEqual(self.api.contents, {"1": b"new revision"})

    def test_new_conflicts_during_dialog_require_a_fresh_decision(self):
        def claim_copy(conflict):
            self.api.create(conflict.duplicate, "docs", b"claimed")
            return "keep"

        def ambiguous(_):
            self.api.create(self.file.name, "docs", b"different")
            return "replace"

        for decision in (claim_copy, ambiguous):
            with self.assertRaisesRegex(UserError, "destination changed"):
                self.batch().run(self.client, decision)
        self.assertFalse(any(c[0] == "upload" for c in self.api.calls))
        self.assertEqual(self.api.contents["1"], b"online")

    def test_one_batch_handles_the_same_basename_from_different_local_directories(self):
        other = self.root / "sub" / self.file.name
        other.parent.mkdir()
        other.write_text("another")
        decide = Mock(return_value="keep")
        self.assertEqual(self.batch(self.file, other).run(self.client, decide), (2, 0))
        self.assertEqual([c.args[0].duplicate for c in decide.call_args_list],
                         ["Report (1).pdf", "Report (2).pdf"])
        self.assertEqual(self.api.contents, {"1": b"online", "2": b"local", "3": b"another"})

    def test_case_policy_and_normalization_follow_the_provider(self):
        self.api.objects["1"]["name"] = "REPORT.PDF"
        decide = Mock(return_value="skip")
        with patch.object(FakeDrive, "case_insensitive_names", True, create=True):
            self.assertEqual(self.batch().run(self.client, decide), (0, 0))
        self.assertEqual(self.batch().run(self.client, decide), (1, 0))
        decide.assert_called_once()
        self.assertEqual(self.api.objects["2"]["name"], "Report.pdf")

    def test_skipping_folder_omits_subtree_and_continues_with_sibling(self):
        folder = self.root / "Files"
        (folder / "Inner").mkdir(parents=True)
        (folder / "Inner" / "child").touch()
        self.api.create("Files", "docs", mime=FOLDER)
        extra = self.root / "other"
        extra.write_bytes(b"extra")
        job = self.batch(folder, extra)
        resolve = Mock(return_value="skip")
        self.assertEqual(job.run(self.client, resolve), (1, 0))
        self.assertEqual(job.skipped, 3)
        resolve.assert_called_once()
        self.assertEqual(self.api.calls, [("list", "docs"), ("list", "docs"), ("upload", None)])
        self.assertEqual(self.api.contents["3"], b"extra")

    def test_retry_rechecks_inside_the_original_numbered_folder(self):
        folder = self.root / "Album"
        folder.mkdir()
        (folder / "cover.jpg").touch()
        self.api.create(folder.name, "docs", mime=FOLDER)
        job = self.batch(folder)
        with patch.object(self.api, "upload", side_effect=Stalled("no reply")):
            with self.assertRaises(UserError):
                job.run(self.client, lambda _: "keep")
        self.api.create("cover.jpg", "3", b"other device")
        decide = Mock(return_value="skip")
        self.assertEqual(job.run(self.client, decide), (0, 1))
        self.assertEqual(decide.call_args.args[0].relative_parent, "Album (1)/")
        self.assertEqual(self.api.contents["4"], b"other device")
        self.assertEqual(job.skipped, 1)

    def test_incomplete_listing_aborts_without_guessing(self):
        for listing in (None, [{}], [{"id": "1", "name": "file", "parents": ["other"]}]):
            with patch.object(self.api, "list_files", return_value=listing):
                with self.assertRaises(UserError):
                    self.batch().run(self.client, lambda _: "keep")
        self.assertFalse(self.api.calls)

    def test_new_names_seen_during_confirmation_are_used_for_later_siblings(self):
        extra = self.root / "other"
        extra.touch()
        prompts = []

        def resolve(info):
            prompts.append(info.path.name)
            if len(prompts) == 1:
                self.api.create(extra.name, "docs")
                return "keep"
            return "skip"

        self.assertEqual(self.batch(self.file, extra).run(self.client, resolve), (1, 0))
        self.assertEqual(prompts, ["Report.pdf", "other"])
        self.assertEqual(self.api.contents["2"], b"first")

    def test_check_after_a_long_file_transfer_catches_another_clients_create(self):
        other = self.root / "other"
        other.touch()
        first = self.root / "first"
        first.touch()
        self.api.before_upload = lambda: self.api.create("other", "docs", b"concurrent")
        choice = Mock(return_value="skip")
        with patch("gclsync_app.upload_conflicts.monotonic", side_effect=[1, 1, 91, 92]):
            self.assertEqual(self.batch(first, other).run(self.client, choice), (1, 0))
        self.assertEqual(choice.call_args.args[0].path, other)
        self.assertEqual(self.api.contents["2"], b"concurrent")
