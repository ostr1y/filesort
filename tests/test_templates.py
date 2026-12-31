import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from filesort.core.planner import Status, build_plan
from filesort.core.profiles import load_profiles
from filesort.core.rules import parse_rules, validate_rules
from filesort.core.templates import TEMPLATES, suggested_destination, template_rules


class TemplateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root / "config")))
        self.dest = self.root / "Документы"
        self.dest.mkdir()

    def test_localized_suggestion_and_unusable_defaults(self):
        self.assertEqual(suggested_destination(str(self.dest), self.root), str(self.dest))
        link = self.root / "alias"
        link.symlink_to(self.dest)
        file = self.root / "file"
        file.touch()
        for candidate in (None, "", str(self.root), "/", "relative", str(file),
                          str(link), str(self.root / "missing"), str(link / "..")):
            with self.subTest(candidate=candidate):
                self.assertEqual(suggested_destination(candidate, self.root), "")

    def test_all_templates_have_nonoverlapping_extension_rules(self):
        self.assertEqual(len(TEMPLATES), 3)
        for categories in TEMPLATES.values():
            rules = template_rules(categories, {c.id: str(self.dest) for c in categories})
            self.assertEqual(tuple(rules), validate_rules(rules))
            extensions = [ext for rule in rules for ext in rule.extensions]
            self.assertTrue(extensions)
            self.assertEqual(len(set(extensions)), len(extensions))

    def test_require_valid_targets_for_all_included_categories(self):
        docs = TEMPLATES["Документы"]
        for destinations in ({}, {"pdf": ""}, {"pdf": "/"}, {"pdf": "relative"},
                             {"pdf": str(self.root / "absent")},
                             {"pdf": str(self.dest), "text": ""}):
            with self.subTest(destinations=destinations), self.assertRaises(ValueError):
                template_rules(docs, destinations)
        self.assertFalse((self.root / "absent").exists())

    def test_creation_is_atomic_and_keeps_existing_profiles_and_files(self):
        main = load_profiles()
        original = b'{ "version": 1, "rules": [] }\n'
        main.path.write_bytes(original)
        other = load_profiles().change("create", "Другой")
        rules = template_rules(TEMPLATES["Документы"], {"pdf": str(self.dest)})
        with self.assertRaises(ValueError):
            main.change("create", "Шаблон", rules=rules)
        with self.assertRaises(ValueError):
            other.change("create", "другой", rules=rules)
        self.dest.rmdir()
        with self.assertRaises(FileNotFoundError):
            other.change("create", "Шаблон", rules=rules)
        self.assertEqual(load_profiles(), other)
        self.assertEqual(len(list(main.root.glob("rules-*.json"))), 1)
        self.dest.mkdir()
        created = other.change("create", "Шаблон", rules=rules)
        self.assertEqual(load_profiles(), created)
        self.assertEqual(main.path.read_bytes(), original)
        self.assertEqual(other.path.read_bytes(), other.document)
        input_file = self.root / "отчёт.PDF"
        input_file.write_bytes(b"sample")
        plan, = build_plan([input_file], parse_rules(created.document))
        self.assertEqual((plan.status, plan.target), (Status.PLANNED, str(self.dest / input_file.name)))
        self.assertEqual(input_file.read_bytes(), b"sample")
        self.assertEqual(list(self.dest.iterdir()), [])
