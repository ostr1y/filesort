import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from filesort.core.config import default_rules_path


class DefaultConfigTests(unittest.TestCase):
    def test_first_run_creates_private_empty_rules_and_keeps_existing_rules(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder) / "nested/config"
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(base)}):
                path = default_rules_path()
                self.assertEqual(path, base / "filesort/rules.json")
                self.assertEqual(json.loads(path.read_bytes()), {"version": 1, "rules": []})
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                original = b'{"version":1,"rules":[]}\n'
                path.write_bytes(original)
                self.assertEqual(default_rules_path().read_bytes(), original)

    def test_first_run_refuses_symlink_in_configuration_path(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            target = base / "target"
            target.mkdir()
            config = base / "config"
            config.symlink_to(target)
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(config)}):
                with self.assertRaises(OSError):
                    default_rules_path()
            self.assertEqual(list(target.iterdir()), [])
