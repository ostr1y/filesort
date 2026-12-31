import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from filesort.core.rules import Rule
from filesort.core.watch import Queue, validate_roots


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.folder = self.root / "incoming"
        self.folder.mkdir()
        self.file = self.folder / "a.txt"
        self.dest = self.root / "out"
        self.dest.mkdir()
        self.rules = (Rule("all", "All", str(self.dest), match_all=True),)
        self.config = self.root / "rules.json"
        self.q = Queue(validate_roots([self.folder], self.rules, self.config))

    def test_overlap(self):
        child = self.folder / "nested"
        child.mkdir()
        for paths in ([self.folder, child], [child, self.folder], [self.dest], [self.root]):
            with self.assertRaises(ValueError):
                validate_roots(paths, self.rules, self.config)

    def test_burst_and_unstable(self):
        self.file.write_text("1")
        self.q.changed(self.file, 0, arrival=True, auto=True)
        for n in range(20):
            self.q.changed(self.file, n / 10)
        self.q.poll(2)
        self.q.poll(3)
        self.q.poll(3.5)
        self.file.write_text("longer")
        self.q.poll(4)
        self.q.poll(4.5)
        self.assertFalse(self.q.ready)
        self.q.poll(5)
        self.assertEqual(list(self.q.ready), [self.file])
        self.assertIn(self.file, self.q.automatic)
        self.q.changed(self.file, 6)
        self.assertFalse(self.q.ready)

    def test_special_temp_and_link(self):
        self.file.touch()
        (self.folder / "link").symlink_to(self.file)
        os.mkfifo(self.folder / "pipe")
        for name in ("x.tmp", ".hidden", "x.PART", "x.crdownload", "x~"):
            (self.folder / name).touch()
        for item in self.folder.iterdir():
            if item != self.file:
                self.q.changed(item, 0)
        for t in range(1, 5):
            self.q.poll(t)
        self.assertFalse(self.q.ready)
        self.assertFalse(self.q.pending)

    def test_own_restore_and_preexisting_events(self):
        self.file.touch()
        self.q.changed(self.file, 0, arrival=True)
        self.q.changed(self.file, 1, auto=True)
        self.assertFalse(self.q.automatic)
        for t in range(2, 5):
            self.q.poll(t)
        row = SimpleNamespace(target=str(self.file), result=self.q.ready[self.file])
        self.q.remember([row])
        self.q.changed(self.file, 6, arrival=True, auto=True)
        self.q.poll(7)
        self.assertFalse(self.q.ready)
        self.assertFalse(self.q.automatic)

    def test_replaced_root(self):
        self.q.changed(self.file, 0)
        self.folder.rename(self.root / "old")
        self.folder.mkdir()
        self.file.touch()
        with self.assertRaises(ValueError):
            self.q.poll(1)
