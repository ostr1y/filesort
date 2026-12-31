from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from filesort.core.planner import FolderMode, Status, build_plan
from filesort.core.rules import Rule


class PlannerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.inbox = self.root / "inbox"
        self.dest = self.root / "dest"
        self.other = self.root / "other"
        for directory in (self.inbox, self.dest, self.other):
            directory.mkdir()
        self.rules = (Rule("first", "PDF", str(self.dest), extensions=("pdf",)),)

    def make(self, name, directory=None):
        path = (directory or self.inbox) / name
        path.write_bytes(b"abc")
        return path

    def test_first_match_and_no_mutation(self):
        source = self.make("a.PDF")
        rule2 = Rule("second", "All", str(self.other), match_all=True)
        before = source.stat()
        plan = build_plan([source], (*self.rules, rule2))
        self.assertEqual(plan[0].status, Status.PLANNED)
        self.assertEqual(plan[0].rule_id, "first")
        self.assertEqual(plan[0].target, str(self.dest / source.name))
        self.assertEqual(plan[0].fingerprint.inode, before.st_ino)
        self.assertEqual(source.read_bytes(), b"abc")
        self.assertEqual(source.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_unmatched_and_already_sorted(self):
        self.assertEqual(build_plan([self.make("a.jpg")], self.rules)[0].status, Status.UNMATCHED)
        self.assertEqual(build_plan([self.make("a.pdf", self.dest)], self.rules)[0].status, Status.UNCHANGED)

    def test_existing_and_planned_collision(self):
        file1 = self.make("a.pdf")
        file2 = self.make("a.pdf", self.other)
        plan = build_plan([file1, file2], self.rules)
        self.assertEqual([p.status for p in plan], [Status.PLANNED, Status.CONFLICT])
        existing = self.dest / file1.name
        existing.write_bytes(b"preserve me")
        self.assertEqual(build_plan([file1], self.rules)[0].status, Status.CONFLICT)
        self.assertEqual(existing.read_bytes(), b"preserve me")

    def test_folder_requires_choice_then_recursive_deduplication(self):
        nested = self.inbox / "nested"
        nested.mkdir()
        file1 = self.make("a.pdf")
        file2 = self.make("b.pdf", nested)
        self.assertEqual(build_plan([self.inbox], self.rules)[0].status, Status.NEEDS_CHOICE)
        plan = build_plan([file1, self.inbox, nested], self.rules, FolderMode.CONTENTS)
        self.assertEqual({p.source for p in plan}, {str(file1), str(file2)})
        self.assertEqual(len(plan), 2)
        self.assertTrue(all(p.status == Status.PLANNED for p in plan))

    def test_whole_folder_and_descendant_selection(self):
        inner = self.make("a.pdf")
        rules = (Rule("folder", "Inbox", str(self.dest), name_glob="inbox"), *self.rules)
        plan = build_plan([inner, self.inbox], rules, FolderMode.WHOLE)
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0].source, str(self.inbox))
        self.assertEqual(plan[0].target, str(self.dest / "inbox"))

    def test_whole_folder_destination_inside_selected_folder(self):
        inner = self.inbox / "subdir"
        inner.mkdir()
        rules = (Rule("all", "all", str(inner), match_all=True),)
        result = build_plan([self.inbox], rules, FolderMode.WHOLE)
        self.assertEqual(result[0].status, Status.CONFLICT)

    def test_symlink_source_and_parent_and_destination(self):
        source = self.make("a.pdf")
        link = self.inbox / "link.pdf"
        link.symlink_to(source)
        alias = self.root / "alias"
        alias.symlink_to(self.inbox, target_is_directory=True)
        for candidate in (link, alias / source.name):
            with self.subTest(candidate=candidate):
                self.assertEqual(build_plan([candidate], self.rules)[0].status, Status.ERROR)
        rules = (Rule("alias", "alias", str(alias), match_all=True),)
        self.assertEqual(build_plan([source], rules)[0].status, Status.ERROR)
        # The recursive walker must not visit the aliased directory contents.
        directory_link = self.inbox / "dirlink"
        directory_link.symlink_to(self.other, target_is_directory=True)
        outside = self.make("outside.pdf", self.other)
        recursive = build_plan([self.inbox], self.rules, FolderMode.CONTENTS)
        self.assertNotIn(str(outside), {item.source for item in recursive})
        self.assertIn(str(directory_link), {item.source for item in recursive if item.status == Status.ERROR})

    def test_dangling_target_symlink_conflicts(self):
        file = self.make("a.pdf")
        (self.dest / file.name).symlink_to(self.dest / "nonexistent")
        self.assertEqual(build_plan([file], self.rules)[0].status, Status.CONFLICT)

    def test_special_missing_root_and_unsafe_paths(self):
        fifo = self.inbox / "fifo.pdf"
        os.mkfifo(fifo)
        items = build_plan([fifo, self.inbox / "absent.pdf", "/", self.inbox / ".." / "dest"], self.rules)
        self.assertEqual([item.status for item in items], [Status.ERROR, Status.ERROR, Status.ERROR, Status.SKIPPED])
        self.assertEqual(items[-1].source, str(fifo))

    def test_invalid_destination_not_created(self):
        file = self.make("file.pdf")
        missing = self.root / "missing"
        rules = (Rule("r", "r", str(missing), match_all=True),)
        entry = build_plan([file], rules)[0]
        self.assertEqual(entry.status, Status.ERROR)
        self.assertFalse(missing.exists())

    def test_cross_device_rejected(self):
        source = self.make("file.pdf")
        from filesort.core import planner
        original = planner._safe_stat

        def different_device(path):
            info = original(path)
            if path == self.dest:
                return SimpleNamespace(st_mode=info.st_mode, st_dev=info.st_dev + 1)
            return info

        with patch.object(planner, "_safe_stat", side_effect=different_device):
            entry = build_plan([source], self.rules)[0]
        self.assertEqual(entry.status, Status.SKIPPED)
        self.assertIn("cross-device", entry.reason)

    def test_relative_and_root_destination_rejected(self):
        source = self.make("file.pdf")
        for destination in ("relative", "/"):
            rule = Rule("r", "r", destination, match_all=True)
            self.assertEqual(build_plan([source], [rule])[0].status, Status.ERROR)

    def test_cli_preview_and_no_writes(self):
        source = self.make("файл с пробелом.pdf")
        config = self.root / "rules.json"
        config.write_text(json.dumps({"version": 1, "rules": [{
            "id": "r", "name": "r", "destination": str(self.dest), "extensions": ["pdf"]
        }]}))
        completed = subprocess.run(
            [sys.executable, "-m", "filesort", "preview", "--rules", str(config), "--", str(source)],
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(json.loads(completed.stdout)[0]["status"], "planned")
        self.assertTrue(source.exists())
        self.assertEqual(list(self.dest.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
