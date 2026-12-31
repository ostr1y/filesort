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
        for preview in (self.plan(folder), self.plan(folder, folder / "child", mode=FolderMode.WHOLE),
                        self.plan(self.path), self.plan(self.a, self.root / "missing")):
            with self.assertRaises(ValueError):
                self.apply(preview)
        self.assertEqual(self.path.read_bytes(), self.document)
        self.assertTrue(folder.exists())

    def folder_plan(self):
        self.folder = self.root / "папка"
        self.child = self.folder / "nested" / "data"
        self.child.parent.mkdir(parents=True)
        self.child.write_bytes(b"content")
        self.moved = self.dest / self.child.relative_to(self.root)
        return self.plan(self.folder, mode=FolderMode.WHOLE)

    def test_directory_reopen_undo_and_repeat(self):
        preview = self.folder_plan()
        self.apply(preview)
        rows = tuple(ops.history())
        self.assertTrue(rows[0].tree)
        self.assertEqual(self.moved.read_bytes(), b"content")
        ops.undo_confirmed(rows, self.path)
        self.assertEqual(self.child.read_bytes(), b"content")
        with self.assertRaises(ValueError):
            ops.undo_confirmed(tuple(ops.history()), self.path)
        self.assertEqual(len(ops.history()), 2)

    def test_directory_occupied_return_and_replaced_child(self):
        self.apply(self.folder_plan())
        self.folder.mkdir()
        ops.undo_confirmed(tuple(ops.history()), self.path)
        self.assertEqual(ops.history()[0].state, "failed")
        self.folder.rmdir()
        replacement = self.root / "replacement"
        replacement.write_bytes(self.moved.read_bytes())
        replacement.replace(self.moved)
        ops.undo_confirmed(tuple(ops.history()), self.path)
        self.assertEqual(ops.history()[0].state, "failed")
        self.assertTrue(self.moved.exists())
        self.assertFalse(self.folder.exists())

    def test_directory_reject_changes_before_apply_and_undo(self):
        preview = self.folder_plan()
        self.child.write_text("changed")
        with self.assertRaises(ValueError):
            self.apply(preview)
        self.apply(self.plan(self.folder, mode=FolderMode.WHOLE))
        self.moved.write_text("altered")
        ops.undo_confirmed(tuple(ops.history()), self.path)
        self.assertEqual(ops.history()[0].state, "failed")
        self.assertEqual(self.moved.read_text(), "altered")

    def test_directory_reject_auto_overlap_config_links_and_fifo(self):
        preview = self.folder_plan()
        with self.assertRaises(ValueError):
            ops.apply_confirmed(preview, self.path, self.document, "auto", monitored=True)
        with self.assertRaises(ValueError):
            self.apply(self.plan(self.folder, self.child, mode=FolderMode.WHOLE))
        with self.assertRaises(ValueError):
            ops.protect_config(self.child, preview.moves)
        extra = self.folder / "extra"
        for create in (lambda: extra.symlink_to(self.a), lambda: os.mkfifo(extra),
                       lambda: os.link(self.a, extra)):
            create()
            self.assertTrue(self.plan(self.folder, mode=FolderMode.WHOLE).blocked())
            extra.unlink()

    def test_directory_empty_and_late_forward_conflict(self):
        from filesort.core import executor

        folder = self.root / "empty"
        folder.mkdir()
        target = self.dest / folder.name
        original = executor._rename

        def conflict(*args):
            target.mkdir()
            original(*args)

        with patch.object(executor, "_rename", conflict):
            self.apply(self.plan(folder, mode=FolderMode.WHOLE))
        self.assertTrue(folder.is_dir())
        self.assertEqual(ops.history()[0].state, "failed")
        target.rmdir()
        self.apply(self.plan(folder, mode=FolderMode.WHOLE))
        rows = tuple(ops.history())
        ops.undo_confirmed(rows[:1], self.path)
        self.assertTrue(folder.is_dir())
        self.assertFalse(target.exists())

    def test_directory_size_limit_and_nested_mount(self):
        self.folder_plan()
        with patch("filesort.core.tree.mount_id", side_effect=[1, 1, 2]):
            self.assertTrue(self.plan(self.folder, mode=FolderMode.WHOLE).blocked())
        with self.child.open("wb") as stream:
            stream.truncate(257 * 1024 * 1024)
        self.assertTrue(self.plan(self.folder, mode=FolderMode.WHOLE).blocked())

    def test_directory_race_leaves_durable_intent(self):
        from filesort.core import executor

        self.folder_plan()
        original = executor._rename

        def race(*args):
            self.assertTrue(ops.history()[0].tree)
            original(*args)
            self.moved.write_text("race")

        with patch.object(executor, "_rename", race), self.assertRaises(ValueError):
            self.apply(self.plan(self.folder, self.a, mode=FolderMode.WHOLE))
        self.assertEqual(ops.history()[0].state, "intent")
        self.assertEqual(self.moved.read_text(), "race")
        self.assertTrue(self.a.exists())
        with self.assertRaises(ValueError):
            self.apply(self.preview)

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

    def test_replaced_destination_invalidates_confirmation(self):
        self.dest.rename(self.root / "old")
        self.dest.mkdir()
        with self.assertRaisesRegex(ValueError, "План изменился"):
            self.apply(self.preview)
        self.assertEqual(self.a.read_text(), "a")
        self.assertFalse(ops.history())

    def test_undo_refuses_replaced_original_directory(self):
        src = self.root / "in"
        src.mkdir()
        self.a.rename(src / "a")
        self.apply(self.plan(src / "a"))
        src.rename(self.root / "old")
        src.mkdir()
        ops.undo_confirmed(tuple(ops.history()), self.path)
        self.assertEqual(ops.history()[0].state, "failed")
        self.assertFalse((src / "a").exists())
        self.assertEqual((self.dest / "a").read_text(), "a")

    def test_batch_id_cannot_be_reused_for_different_files(self):
        ops.apply_confirmed(self.plan(self.a), self.path, self.document, "same")
        with self.assertRaisesRegex(ValueError, "уже записана"):
            ops.apply_confirmed(self.plan(self.b), self.path, self.document, "same")
        self.assertEqual(len(ops.history()), 1)
        self.assertTrue(self.b.exists())

    def test_legacy_completed_row_has_no_automatic_undo(self):
        self.apply(self.plan(self.a))
        with open_journal() as journal, journal._db:
            journal._db.execute("ALTER TABLE moves DROP COLUMN parents")
        rows = tuple(ops.history())
        self.assertFalse(ops.reversible(rows))
        with self.assertRaises(ValueError):
            ops.undo_confirmed(rows, self.path)
        self.assertTrue((self.dest / "a").exists())

    def test_parallel_apply_and_undo_blocked_and_recovery_after_crash(self):
        from concurrent.futures import ThreadPoolExecutor
        self.apply(self.plan(self.a))
        rows = tuple(ops.history())
        preview = self.plan(self.b)
        with ops.locked_journal(), ThreadPoolExecutor(2) as pool:
            jobs = (pool.submit(ops.undo_confirmed, rows, self.path),
                    pool.submit(self.apply, preview))
            for job in jobs:
                with self.assertRaises(BlockingIOError):
                    job.result(timeout=6)
        with patch("filesort.core.journal.Journal.complete", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                self.apply(preview)
        self.assertEqual(ops.history()[0].state, "intent")
        with self.assertRaisesRegex(ValueError, "незавершённые"):
            ops.undo_confirmed(rows, self.path)
        self.assertEqual((self.dest / "a").read_text(), "a")
        self.assertEqual((self.dest / "b").read_text(), "b")
