from datetime import date
from pathlib import Path
import json
import tempfile
import unittest

from filesort.core.rules import FileInfo, Rule, load_rules


class RulesTest(unittest.TestCase):
    def test_combined_filters_inclusive_and_case(self):
        rule = Rule("r", "Images", "/tmp", extensions=("PNG", ".jpg"), name_glob="IMG_*",
                    min_bytes=10, max_bytes=20, modified_from=date(2026, 1, 1), modified_to=date(2026, 1, 3))
        self.assertTrue(rule.matches(FileInfo("IMG_a.PNG", False, 10, date(2026, 1, 1))))
        self.assertTrue(rule.matches(FileInfo("IMG_b.JPG", False, 20, date(2026, 1, 3))))
        for info in (
            FileInfo("img_a.PNG", False, 10, date(2026, 1, 1)),
            FileInfo("IMG_a.gif", False, 10, date(2026, 1, 1)),
            FileInfo("IMG_a.PNG", False, 9, date(2026, 1, 1)),
            FileInfo("IMG_a.PNG", False, 21, date(2026, 1, 1)),
            FileInfo("IMG_a.PNG", False, 10, date(2025, 12, 31)),
            FileInfo("IMG_a.PNG", False, 10, date(2026, 1, 4)),
            FileInfo("IMG_a.PNG", True, 10, date(2026, 1, 1)),
        ):
            with self.subTest(info=info):
                self.assertFalse(rule.matches(info))

    def test_disabled_and_explicit_catch_all(self):
        item = FileInfo("x", False, 0, date(2026, 1, 1))
        self.assertTrue(Rule("r", "all", "/tmp", match_all=True).matches(item))
        self.assertFalse(Rule("r", "off", "/tmp", enabled=False, match_all=True).matches(item))

    def test_directory_matches_only_meaningful_filters(self):
        info = FileInfo("Reports", True, 4096, date(2026, 1, 1))
        self.assertTrue(Rule("r", "name", "/tmp", name_glob="Rep*").matches(info))
        self.assertFalse(Rule("r", "size", "/tmp", min_bytes=0).matches(info))

    def test_reject_invalid_rules(self):
        for kwargs in (
            {},
            {"match_all": True, "extensions": ["png"]},
            {"extensions": "png"},
            {"extensions": ["tar.gz"]},
            {"name_glob": "a/b"},
            {"min_bytes": -1},
            {"min_bytes": True},
            {"min_bytes": 4, "max_bytes": 3},
            {"modified_from": date(2026, 1, 2), "modified_to": date(2026, 1, 1)},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                Rule("r", "rule", "/tmp", **kwargs)

    def test_json_load_and_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "rules.json"
            rule = {"id": "x", "name": "Docs", "destination": "/tmp",
                    "extensions": ["PDF"], "modified_from": "2026-01-01"}
            config.write_text(json.dumps({"version": 1, "rules": [rule]}))
            loaded = load_rules(config)
            self.assertEqual(loaded[0].extensions, ("pdf",))
            self.assertEqual(loaded[0].modified_from, date(2026, 1, 1))
            for bad in (
                {"version": 2, "rules": [rule]},
                {"version": True, "rules": [rule]},
                {"version": 1, "rules": [rule, rule]},
                {"version": 1, "rules": [{**rule, "modified_from": "20260101"}]},
                {"version": 1, "rules": [{**rule, "unknown": 1}]},
            ):
                config.write_text(json.dumps(bad))
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    load_rules(config)


if __name__ == "__main__":
    unittest.main()
