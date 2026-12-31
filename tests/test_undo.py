import sqlite3
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from filesort.core import executor
from filesort.core.journal import open_journal
from filesort.core.planner import Fingerprint, FolderMode, build_plan
from filesort.core.rules import Rule
from filesort.core.undo import undo


class UndoTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.state = self.root / "state"
        self.dst = self.root / "out"
        self.dst.mkdir()
        self.rules = (Rule("all", "All", str(self.dst), match_all=True),)
        self.j = self.enterContext(open_journal(self.state))
        self.a = self.root / "a"
        self.b = self.root / "b"
        self.a.write_text("first")
        self.b.write_text("second")

    def move(self, *paths):
        plan = build_plan(paths, self.rules, FolderMode.WHOLE)
        return executor._execute(self.j, "batch", plan, self.rules)

    def test_reverse_durable_and_repeat(self):
        ids = self.move(self.a, self.b)
        rename = executor._rename
        seen = []

        def observe(src, dst, name):
            with open_journal(self.state) as other:
                pending, = other.history(pending_only=True)
                seen.append(pending.undo_of)
                with self.assertRaises(RuntimeError):
                    undo(other, "batch")
            rename(src, dst, name)

        with patch.object(executor, "_rename", observe):
            self.assertEqual(len(undo(self.j, "batch")), 2)
        self.assertEqual(seen, ids[::-1])
        self.assertEqual(self.a.read_text(), "first")
        self.assertEqual(self.b.read_text(), "second")
        with open_journal(self.state) as reopened:
            self.assertEqual(undo(reopened, "batch"), [])
            self.assertEqual(len(reopened.history()), 4)

    def test_partial_conflict_and_retry(self):
        self.move(self.a, self.b)
        self.b.write_text("occupied")
        undo(self.j, "batch")
        self.assertEqual(self.a.read_text(), "first")
        self.assertEqual(self.b.read_text(), "occupied")
        self.assertEqual((self.dst / "b").read_text(), "second")
        self.assertEqual(self.j.history()[1].state, "failed")
        self.b.rename(self.root / "saved")
        self.assertEqual(len(undo(self.j, "batch")), 1)
        self.assertEqual(self.b.read_text(), "second")

    def test_changed_file(self):
        self.move(self.a)
        (self.dst / "a").write_text("changed")
        undo(self.j, "batch")
        self.assertFalse(self.a.exists())
        self.assertIn("changed", self.j.history()[0].error)

    def test_symlink_parent(self):
        parent = self.root / "in"
        parent.mkdir()
        self.a.rename(parent / "a")
        self.move(parent / "a")
        parent.rename(self.root / "old")
        parent.symlink_to(self.root / "old")
        undo(self.j, "batch")
        self.assertEqual(self.j.history()[0].state, "failed")
        self.assertFalse((parent / "a").exists())

    def test_folder_refused(self):
        folder = self.root / "folder"
        folder.mkdir()
        self.a.rename(folder / "a")
        # Simulate an existing F-009 record from before the directory guard.
        entry, = build_plan([folder], self.rules, FolderMode.WHOLE)
        move_id = self.j.intent("batch", replace(entry, tree=None))
        moved = folder.rename(self.dst / "folder")
        self.j.complete(move_id, Fingerprint.from_stat(moved.stat()))
        (self.dst / "folder/a").write_text("changed")
        undo(self.j, "batch")
        self.assertIn("folder contents", self.j.history()[0].error)
        self.assertFalse(folder.exists())

    def test_late_conflict(self):
        self.move(self.a)
        rename = executor._rename

        def race(*args):
            self.a.write_text("late")
            rename(*args)

        with patch.object(executor, "_rename", race):
            undo(self.j, "batch")
        self.assertEqual(self.a.read_text(), "late")
        self.assertEqual((self.dst / "a").read_text(), "first")
        self.assertEqual(self.j.history()[0].state, "failed")

    def test_commit_failure_before_rename(self):
        self.move(self.a)
        self.j._db.execute("PRAGMA busy_timeout=0")
        with open_journal(self.state) as reader:
            reader._db.execute("BEGIN")
            reader.history()
            with self.assertRaises(sqlite3.OperationalError):
                undo(self.j, "batch")
        self.assertFalse(self.a.exists())
        self.assertEqual(len(self.j.history()), 1)

    def test_sync_failure_blocks_retry_and_remaining_moves(self):
        self.move(self.a, self.b)
        with patch("os.fsync", side_effect=OSError("sync")):
            with self.assertRaises(OSError):
                undo(self.j, "batch")
        self.assertTrue(self.b.exists())
        self.assertFalse(self.a.exists())
        with open_journal(self.state) as other:
            self.assertEqual(len(other.history(pending_only=True)), 1)
            with self.assertRaises(RuntimeError):
                undo(other, "batch")
        self.assertFalse(self.a.exists())

    def test_upgrade_existing_history(self):
        move_id, = self.move(self.a)
        with self.j._db:
            self.j._db.execute("DROP INDEX active_undo")
            self.j._db.execute("ALTER TABLE moves DROP COLUMN undo_of")
        with open_journal(self.state) as upgraded:
            undo(upgraded, "batch")
            attempt, original = upgraded.history()
            self.assertEqual(attempt.undo_of, move_id)
            self.assertIsNone(original.undo_of)
        self.assertEqual(self.a.read_text(), "first")
