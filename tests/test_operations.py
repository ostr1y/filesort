import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from filesort.core import operations as ops
from filesort.core.journal import open_journal
from filesort.core.planner import FolderMode, build_plan
from filesort.core.rules import parse_rules


class OperationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, XDG_STATE_HOME=str(self.root / "state")))
        self.dest = self.root / "dest"
        self.dest.mkdir()
        self.path = self.root / "rules.json"
        self.document = json.dumps({"version": 1, "rules": [
            {"id": "all", "name": "All", "destination": str(self.dest), "match_all": True}
        ]}).encode()
        self.path.write_bytes(self.document)
        self.rules = parse_rules(self.document)
        self.a, self.b = self.root / "a", self.root / "b"
        self.a.write_text("a")
        self.b.write_text("b")
        self.preview = self.plan(self.a, self.b)

    def plan(self, *paths, mode=None):
        return ops.Preview(tuple(map(str, paths)), mode, self.rules,
                           build_plan(paths, self.rules, mode))

    def apply(self, preview):
        ops.apply_confirmed(preview, self.path, self.document, uuid4().hex)

    def test_conflict_blocks_entire_batch(self):
        (self.dest / "b").write_text("occupied")
        for preview in (self.preview, self.plan(self.a, self.b)):
            with self.assertRaises(ValueError):
                self.apply(preview)
        self.assertEqual(self.a.read_text(), "a")
        self.assertEqual((self.dest / "b").read_text(), "occupied")
        self.assertFalse(ops.history())

    def test_changed_source_and_rules(self):
        self.b.write_text("different")
        with self.assertRaises(ValueError):
            self.apply(self.preview)
        current = self.plan(self.a, self.b)
        self.path.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            self.apply(current)
        self.assertTrue(self.a.exists())
        self.assertFalse(ops.history())

    def test_refuse_uncertain_whole_and_config(self):
        folder = self.root / "folder"
        folder.mkdir()
        for preview in (self.plan(folder), self.plan(folder, mode=FolderMode.WHOLE),
                        self.plan(self.path), self.plan(self.a, self.root / "missing")):
            with self.assertRaises(ValueError):
                self.apply(preview)
        self.assertEqual(self.path.read_bytes(), self.document)
        self.assertTrue(folder.exists())

    def test_lock_and_pending(self):
        with ops.locked_journal():
            with self.assertRaises(BlockingIOError):
                self.apply(self.preview)
        with open_journal() as journal:
            journal.intent("pending", self.preview.moves[0])
        with self.assertRaises(ValueError):
            self.apply(self.preview)
        self.assertTrue(self.a.exists())

    def test_undo_only_selected_batch_and_reject_stale_snapshot(self):
        self.apply(self.plan(self.a))
        rows = tuple(ops.history())
        self.apply(self.plan(self.b))
        ops.undo_confirmed(rows, self.path)
        with self.assertRaises(ValueError):
            ops.undo_confirmed(rows, self.path)
        self.assertTrue(self.a.exists())
        self.assertFalse(self.b.exists())

    def test_background_rejects_restore_from_another_session(self):
        self.apply(self.plan(self.a))
        ops.undo_confirmed(tuple(ops.history()), self.path)
        with self.assertRaisesRegex(ValueError, "журнал"):
            ops.apply_confirmed(self.plan(self.a), self.path, self.document,
                                uuid4().hex, monitored=True)
        self.assertTrue(self.a.exists())
        self.assertEqual(len(ops.history()), 2)
