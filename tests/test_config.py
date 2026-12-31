import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from filesort.core.config import check_destination, read_config, save_rules
from filesort.core.rules import Rule, load_rules


class ConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "rules.json"
        self.original = b'{"version":1,"rules":[]}'
        self.path.write_bytes(self.original)
        self.rule = Rule("id", "Фото", tmp.name, extensions=("jpg",), modified_from=date.today())

    def test_round_trip_and_stale_document(self):
        data = save_rules(self.path, [self.rule], self.original)
        self.assertEqual(load_rules(self.path), (self.rule,))
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(ValueError):
            save_rules(self.path, [], self.original)
        self.assertEqual(data, self.path.read_bytes())

    def test_replacement_failure(self):
        with patch("filesort.core.config.os.replace", side_effect=OSError):
            with self.assertRaises(OSError):
                save_rules(self.path, [self.rule], self.original)
        self.assertEqual(list(self.root.iterdir()), [self.path])
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_no_links(self):
        link = self.root / "link"
        link.symlink_to(self.path)
        parent = self.root / "alias"
        parent.symlink_to(self.root)
        for path in (link, parent / self.path.name):
            with self.assertRaises((ValueError, OSError)):
                read_config(path)
            with self.assertRaises((ValueError, OSError)):
                save_rules(path, [], self.original)
        for path in (parent, self.path, "/", "relative", self.root / "missing"):
            with self.assertRaises((ValueError, OSError)):
                check_destination(path)
        self.assertEqual(self.path.read_bytes(), self.original)
