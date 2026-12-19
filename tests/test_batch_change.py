# SPDX-License-Identifier: GPL-3.0-or-later
"""Checks against a recording provider. No live IDs or account access."""

from types import SimpleNamespace
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, call, patch

from gclsync_app.batch_change import can_move, change_items, invalid_destination, item_name
from gclsync_app.client import FOLDER
from gclsync_app.drive import Cancelled, DriveError


class ChangeTests(TestCase):
    def setUp(self):
        self.client = SimpleNamespace(api=Mock(), cancel=Event(), progress=Mock())
        self.folder = dict(id="a", name="Folder", parents=["src"], mimeType=FOLDER)
        self.file = dict(id="b", name="Same", parents=["src"], mimeType="text/plain")
        self.items = (self.folder, self.file, dict(self.file, id="c", parents=["other"]))

    def test_moves_use_individual_source_parent_and_id_even_for_identical_names(self):
        self.assertTrue(can_move(self.items))
        result = change_items(self.client, self.items, "move", "dest")
        self.assertEqual((result.completed, result.total, result.problem), (3, 3, ""))
        self.assertEqual(self.client.api.move.call_args_list, [
            call("a", "src", "dest"), call("b", "src", "dest"), call("c", "other", "dest"),
        ])
        self.assertIn("3 of 3", self.client.progress.call_args.args[0])
        self.client.api.update.assert_not_called()

    def test_reject_ambiguous_parent_and_parent_with_its_child(self):
        for parents in (None, [], [""], ["one", "two"], ["a"], "s", [0]):
            self.assertFalse(can_move((self.folder, dict(self.file, parents=parents))))
        locked = dict(self.file, capabilities={"canMoveItemWithinDrive": False})
        self.assertFalse(can_move((self.folder, locked)))

    def test_self_descendant_origin_and_different_source_parent(self):
        for dest in ("a", "root", "src", "other"):
            self.assertTrue(invalid_destination(self.items, "root", dest, []))
        history = [("folder", "a", None, "", "Folder")]
        self.assertTrue(invalid_destination(self.items, "root", "below", history))
        self.assertFalse(invalid_destination(self.items, "root", "elsewhere", []))
        history.append(("search", "root", None, "query", "Search results"))
        self.assertFalse(invalid_destination(self.items, "root", "elsewhere", history))
        history.append(("folder", "a", None, "", "Folder"))
        self.assertTrue(invalid_destination(self.items, "root", "below", history))

    def test_restore_and_removal_use_provider_metadata_methods(self):
        for operation, flag in (("trash", True), ("delete", True), ("restore", False)):
            self.client.api.reset_mock()
            result = change_items(self.client, self.items, operation)
            self.assertEqual(result.completed, 3)
            self.assertEqual(self.client.api.mock_calls, [
                call.update(k, trashed=flag) for k in ("a", "b", "c")
            ])

    def test_cancel_before_request_and_after_one_acknowledgement(self):
        self.client.cancel.set()
        result = change_items(self.client, self.items, "trash")
        self.assertEqual(result.completed, 0)
        self.client.api.update.assert_not_called()
        self.client.cancel.clear()
        self.client.api.update.side_effect = lambda *a, **kw: self.client.cancel.set()
        result = change_items(self.client, self.items, "trash")
        self.assertIn("1 of 3 confirmed", result.summary("Trash"))
        self.client.api.update.assert_called_once_with("a", trashed=True)

    def test_cancel_in_flight_never_replays_a_request(self):
        self.client.api.move.side_effect = [None, Cancelled("Interrupted")]
        result = change_items(self.client, self.items, "move", "dest")
        self.assertEqual(result.completed, 1)
        self.assertIn("Check the cloud", result.problem)
        self.assertEqual(self.client.api.move.call_count, 2)

    def test_first_failure_stops_and_only_provider_errors_reach_the_ui(self):
        for error in (DriveError("Permission denied."), RuntimeError("secret data")):
            self.client.api.reset_mock()
            self.client.api.update.side_effect = [None, error]
            with patch("gclsync_app.batch_change.diagnostics.record") as log:
                result = change_items(self.client, self.items, "trash")
            log.assert_called_once_with("batch-trash", error)
            self.assertEqual(self.client.api.update.call_count, 2)
            self.assertEqual(result.completed, 1)
            self.assertIn("Same", result.problem)
            self.assertNotIn("secret data", result.problem)
            if isinstance(error, DriveError):
                self.assertIn("Permission denied", result.problem)

    def test_names_cannot_inject_extra_rows_in_review(self):
        self.assertEqual(item_name({"name": "first\nother\u202efile"}), "first�other�file")
