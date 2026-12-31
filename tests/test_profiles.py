import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from filesort.core.operations import Preview, apply_confirmed, history, undo_confirmed
from filesort.core.planner import build_plan
from filesort.core.profiles import MAIN, load_profiles
from filesort.core.rules import parse_rules


class ProfileTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"XDG_CONFIG_HOME": str(root)}))
        self.config = root / "filesort"
        self.config.mkdir()
        self.main = self.config / "rules.json"
        self.legacy = b'{ "version": 1, "rules": [] }\n'
        self.main.write_bytes(self.legacy)
        self.index = self.config / "profiles.json"

    def test_migration_crud_and_restart(self):
        base = load_profiles()
        self.assertEqual((base.active, base.path, base.document), (MAIN, self.main, self.legacy))
        self.assertFalse(self.index.exists())
        custom = base.change("create", "Работа")
        self.assertEqual(json.loads(custom.document), {"version": 1, "rules": []})
        self.assertEqual(custom.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(load_profiles(), custom)
        renamed = custom.change("rename", "Проект")
        self.assertEqual(renamed.path, custom.path)
        self.assertEqual(dict(load_profiles().names)[custom.active], "Проект")
        back = renamed.change("select", MAIN)
        self.assertEqual(back.document, self.legacy)
        selected = back.change("select", custom.active)
        deleted = selected.change("delete", document=selected.document)
        self.assertEqual(load_profiles(), deleted)
        self.assertEqual(deleted.active, MAIN)
        self.assertFalse(custom.path.exists())
        self.assertEqual(self.main.read_bytes(), self.legacy)

    def test_refuses_main_duplicate_stale_and_changed_delete(self):
        base = load_profiles()
        for action in ("delete", "rename"):
            with self.assertRaises(ValueError):
                base.change(action, "Другой")
        custom = base.change("create", "Работа")
        for snapshot, value in ((base, "Офис"), (custom, "работа"), (custom, "основной")):
            with self.assertRaises(ValueError):
                snapshot.change("create", value)
        custom.path.write_bytes(self.legacy)
        with self.assertRaises(ValueError):
            custom.change("delete", document=custom.document)
        self.assertEqual(custom.path.read_bytes(), self.legacy)
        self.assertEqual(load_profiles().active, custom.active)

    def test_corrupt_or_linked_index_and_missing_rules_fail_closed(self):
        original = load_profiles().change("create", "Работа")
        manifest = self.index.read_bytes()
        for broken in (b'{', b'{"version":1,"active":"../escape","profiles":{}}',
                       b'{"version":1,"active":"main","active":"main","profiles":{}}'):
            self.index.write_bytes(broken)
            with self.assertRaises(ValueError):
                load_profiles()
            self.assertEqual(self.index.read_bytes(), broken)
        self.index.write_bytes(manifest)
        original.path.unlink()
        with self.assertRaises(FileNotFoundError):
            load_profiles()
        original.path.symlink_to(self.main)
        with self.assertRaises(ValueError):
            load_profiles()
        self.index.unlink()
        self.index.symlink_to(self.main)
        with self.assertRaises(ValueError):
            load_profiles()
        self.assertEqual(self.main.read_bytes(), self.legacy)

    def test_journal_undo_stays_available_after_switch(self):
        root = self.config.parent
        with patch.dict(os.environ, XDG_STATE_HOME=str(root / "state")):
            target = root / "target"
            target.mkdir()
            source = root / "sample"
            source.write_text("original")
            document = json.dumps({"version": 1, "rules": [
                {"id": "all", "name": "All", "destination": str(target), "match_all": True},
            ]}).encode()
            self.main.write_bytes(document)
            rules = parse_rules(document)
            paths = (str(source),)
            apply_confirmed(Preview(paths, None, rules, build_plan(paths, rules)),
                            self.main, document, "profile-test")
            custom = load_profiles().change("create", "Другой")
            self.assertFalse(source.exists())
            self.assertEqual(parse_rules(custom.document), ())
            undo_confirmed(tuple(history()), custom.path)
            self.assertEqual(source.read_text(), "original")
            self.assertFalse((target / source.name).exists())

    def test_explicit_cli_rules_ignore_corrupt_index(self):
        self.index.write_bytes(b"broken")
        path = self.config.parent / "fixture"
        path.touch()
        result = subprocess.run([sys.executable, "-m", "filesort", "preview",
                                 "--rules", str(self.main), str(path)],
                                capture_output=True, check=True)
        self.assertEqual(json.loads(result.stdout)[0]["status"], "unmatched")
