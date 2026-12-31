import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from filesort.core.journal import open_journal
from filesort.core.planner import Fingerprint, PlanEntry, Status


class JournalTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.home = root / "state"
        self.source = root / "тест 1"
        self.source.write_text("data")
        self.target = root / "dest"
        self.fp = Fingerprint.from_stat(self.source.stat())
        self.entry = PlanEntry(str(self.source), Status.PLANNED, "", str(self.target),
                               "rule", self.fp)

    def test_transitions_and_history(self):
        result = replace(self.fp, ctime_ns=self.fp.ctime_ns + 1)
        with open_journal(self.home) as journal:
            first = journal.intent("a", self.entry)
            journal.fail(first, "EXDEV")
            second = journal.intent("b", self.entry)
            journal.complete(second, result)
            with self.assertRaises(ValueError):
                journal.complete(first, result)
            with self.assertRaises(ValueError):
                journal.fail(second, "late")
            with self.assertRaises(ValueError):
                journal.fail(999, "missing")
        with open_journal(self.home) as journal:
            self.assertEqual(journal.history(pending_only=True), [])
            done, failed = journal.history()
            self.assertEqual((done.state, done.batch, done.result), ("completed", "b", result))
            self.assertEqual((failed.state, failed.error), ("failed", "EXDEV"))
            self.assertEqual((done.original, done.rule_id), (self.fp, "rule"))
        self.assertEqual((self.home / "filesort/journal.sqlite3").stat().st_mode & 0o777, 0o600)

    def test_crash_never_infers_outcome_from_paths(self):
        script = """
import os, sys
from filesort.core.journal import open_journal
from filesort.core.planner import Fingerprint, PlanEntry, Status
source, target = sys.argv[1:]
with open_journal() as journal:
    journal.intent("batch", PlanEntry(source, Status.PLANNED, "", target,
                                      "rule", Fingerprint.from_stat(os.stat(source))))
    os._exit(42)
"""
        child = subprocess.run([sys.executable, "-c", script, self.source, self.target],
                               env=dict(os.environ, XDG_STATE_HOME=str(self.home)))
        self.assertEqual(child.returncode, 42)
        for source_exists, target_exists in [(True, False), (True, True),
                                             (False, True), (False, False)]:
            if not source_exists:
                self.source.unlink(missing_ok=True)
            if target_exists:
                self.target.write_text("other")
            else:
                self.target.unlink(missing_ok=True)
            with open_journal(self.home) as journal:
                record, = journal.history(pending_only=True)
                self.assertEqual(record.state, "intent")
                self.assertEqual((record.source, record.target),
                                 (str(self.source), str(self.target)))
                self.assertEqual(journal.history(), [record])
            self.assertEqual(self.source.exists(), source_exists)
            self.assertEqual(self.target.exists(), target_exists)

    def test_busy_commit_rolls_back_intent_and_completion(self):
        path = self.home / "filesort/journal.sqlite3"
        with open_journal(self.home) as journal, closing(sqlite3.connect(path)) as reader:
            move_id = journal.intent("saved", self.entry)
            journal._db.execute("PRAGMA busy_timeout=0")
            # A shared lock permits writes but prevents the exclusive commit.
            reader.execute("BEGIN")
            reader.execute("SELECT * FROM moves").fetchall()
            with self.assertRaises(sqlite3.OperationalError) as insert:
                journal.intent("unsaved", self.entry)
            self.assertEqual(insert.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
            with self.assertRaises(sqlite3.OperationalError) as update:
                journal.complete(move_id, self.fp)
            self.assertEqual(update.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
            reader.rollback()
            self.assertFalse(journal._db.in_transaction)

        with open_journal(self.home) as journal:
            record, = journal.history()
            self.assertEqual((record.id, record.batch, record.state, record.result),
                             (move_id, "saved", "intent", None))

    def test_invalid_intents(self):
        with open_journal(self.home) as journal:
            for change in (dict(status=Status.CONFLICT), dict(target=None),
                           dict(fingerprint=None), dict(source="../bad")):
                with self.assertRaises(ValueError):
                    journal.intent("batch", replace(self.entry, **change))
            self.assertEqual(journal.history(), [])

    def test_unsafe_storage(self):
        self.home.symlink_to(self.home.parent)
        with self.assertRaises(OSError), open_journal(self.home):
            pass
        self.home.unlink()
        root = self.home / "filesort"
        root.mkdir(mode=0o700, parents=True)
        for suffix in ("", "-journal", "-wal", "-shm"):
            link = root / ("journal.sqlite3" + suffix)
            link.symlink_to(self.source)
            with self.assertRaises(PermissionError), open_journal(self.home):
                pass
            link.unlink()
        self.assertEqual(self.source.read_text(), "data")
