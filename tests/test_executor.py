import errno
import os
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from filesort.core import executor
from filesort.core.journal import open_journal
from filesort.core.planner import Fingerprint, FolderMode, Status, build_plan
from filesort.core.rules import Rule


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dst = self.root / "out"
        self.dst.mkdir()
        self.file = self.root / "файл 1"
        self.file.write_text("data")
        self.target = self.dst / self.file.name
        self.rules = (Rule("all", "All", str(self.dst), match_all=True),)
        self.plan = build_plan([self.file], self.rules)
        self.journal = self.enterContext(open_journal(self.root / "state"))

    def execute(self):
        return executor._execute(self.journal, "batch", self.plan, self.rules)

    def test_partial_batch_and_skip(self):
        folder = self.root / "folder"
        folder.mkdir()
        (folder / "child").write_text("inside")
        other = self.root / "other"
        other.write_text("ok")
        self.plan = build_plan([self.file, folder, other], self.rules, FolderMode.WHOLE)
        self.assertEqual(self.plan[1].status, Status.PLANNED)
        self.plan += (replace(self.plan[0], status=Status.UNMATCHED),)
        self.file.write_text("changed")
        (folder / "child").write_text("updated")
        self.assertEqual(len(self.execute()), 3)
        done, denied, failed = self.journal.history()
        self.assertEqual((done.state, failed.state), ("completed", "failed"))
        self.assertEqual(self.file.read_text(), "changed")
        self.assertEqual(denied.state, "failed")
        self.assertIn("folder contents", denied.error)
        self.assertEqual((folder / "child").read_text(), "updated")
        self.assertFalse((self.dst / "folder").exists())
        self.assertEqual((self.dst / "other").read_text(), "ok")

    def test_source_swapped_at_rename_stops_batch_without_recovery(self):
        other = self.root / "other"
        other.write_text("untouched")
        self.plan = build_plan([self.file, other], self.rules)
        saved = self.root / "saved"
        rename = executor._rename

        def race(*args):
            self.file.rename(saved)
            self.file.write_text("substitute")
            rename(*args)

        with patch.object(executor, "_rename", race):
            with self.assertRaisesRegex(ValueError, "unexpected object"):
                self.execute()
        with open_journal(self.root / "state") as reader:
            record, = reader.history()
            self.assertEqual(record.state, "intent")
        self.assertEqual(saved.read_text(), "data")
        self.assertEqual(self.target.read_text(), "substitute")
        self.assertFalse(self.file.exists())
        self.assertEqual(other.read_text(), "untouched")

    def test_committed_intent_then_result(self):
        rename = executor._rename

        def observe(*args):
            with open_journal(self.root / "state") as reader:
                self.assertEqual(reader.history()[0].state, "intent")
            rename(*args)

        with patch.object(executor, "_rename", observe):
            self.execute()
        self.assertFalse(self.file.exists())
        self.assertEqual(self.journal.history()[0].result, Fingerprint.from_stat(self.target.stat()))

    def test_atomic_collision(self):
        rename = executor._rename

        def race(*args):
            self.target.write_text("other")
            rename(*args)

        with patch.object(executor, "_rename", race):
            self.execute()
        self.assertEqual(self.target.read_text(), "other")
        self.assertEqual(self.file.read_text(), "data")
        self.assertEqual(self.journal.history()[0].state, "failed")

    def test_symlink_parent_and_leaf(self):
        real = self.dst.rename(self.root / "real")
        self.dst.symlink_to(real)
        self.execute()
        self.dst.unlink()
        real.rename(self.dst)
        self.file.unlink()
        self.file.symlink_to(real)
        self.execute()
        self.assertEqual([r.state for r in self.journal.history()], ["failed"] * 2)
        self.assertTrue(self.file.is_symlink())

    def test_forged_target_and_disabled_rule(self):
        original = self.plan
        self.plan = (replace(original[0], target=str(self.dst / "other")),)
        self.execute()
        self.plan = original
        self.rules = (replace(self.rules[0], enabled=False),)
        self.execute()
        self.assertEqual([r.state for r in self.journal.history()], ["failed"] * 2)
        self.assertTrue(self.file.exists())

    def test_special_file(self):
        self.file.unlink()
        os.mkfifo(self.file)
        self.plan = (replace(self.plan[0], fingerprint=Fingerprint.from_stat(self.file.stat())),)
        self.execute()
        self.assertTrue(self.file.is_fifo())
        self.assertEqual(self.journal.history()[0].state, "failed")

    def test_exdev(self):
        with patch.object(executor, "_rename", side_effect=OSError(errno.EXDEV, "device")):
            self.execute()
        self.assertIn("EXDEV", self.journal.history()[0].error)
        self.assertTrue(self.file.exists())
        self.assertFalse(self.target.exists())

    def test_unknown_result_stops_batch(self):
        self.plan *= 2
        with patch.object(executor, "_rename", side_effect=OSError(errno.EIO, "unknown")):
            with self.assertRaises(OSError):
                self.execute()
        self.assertEqual([r.state for r in self.journal.history()], ["intent"])

    def test_journal_errors(self):
        for method in ("intent", "complete"):
            with patch.object(type(self.journal), method, side_effect=OSError("disk")):
                with self.assertRaises(OSError):
                    self.execute()
            self.assertEqual(self.file.exists(), method == "intent")
        self.assertEqual(self.target.read_text(), "data")
        self.assertEqual(self.journal.history()[0].state, "intent")

    def test_journal_parent_protected(self):
        state = self.root / "state"
        self.plan = build_plan([state], self.rules, FolderMode.WHOLE)
        self.execute()
        self.assertTrue(state.is_dir())
        self.assertEqual(self.journal.history()[0].state, "failed")

    def test_sync_failure_after_move_stays_pending(self):
        with patch.object(os, "fsync", side_effect=OSError("sync")):
            with self.assertRaises(OSError):
                self.execute()
        self.assertTrue(self.target.exists())
        self.assertEqual(self.journal.history()[0].state, "intent")
