"""Local names and active selection for independent rules documents."""

import fcntl
import json
import os
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .config import (
    EMPTY_RULES, check_destination, default_rules_path, directory, encode_rules, read_at,
    rules_path, write_at,
)
from .rules import parse_rules

MAIN = "main"
MAIN_NAME = "Основной"
INDEX = "profiles.json"


def valid_name(name):
    if not isinstance(name, str) or not name.strip() or len(name) > 80:
        raise ValueError("Название профиля должно содержать от 1 до 80 символов.")
    if name != name.strip() or any(unicodedata.category(char).startswith("C") for char in name):
        raise ValueError("Уберите пробелы по краям и управляющие символы.")
    return name


def name_key(name):
    return unicodedata.normalize("NFKC", name).casefold()


def filename(profile):
    return "rules.json" if profile == MAIN else f"rules-{profile}.json"


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Повторяющийся ключ в списке профилей.")
        result[key] = value
    return result


def index_at(fd):
    try:
        return read_at(fd, INDEX)
    except FileNotFoundError:
        return None


@dataclass(frozen=True)
class Profiles:
    root: Path
    active: str
    names: tuple[tuple[str, str], ...]
    original: bytes | None
    document: bytes
    warning: str = ""

    @property
    def path(self):
        return self.root / filename(self.active)

    def change(self, action, value="", *, document=None, rules=None):
        """Serialize index edits and reject stale dialogs or other writers."""
        names = dict(self.names)
        active = self.active
        removed = None
        with directory(self.root) as fd:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if index_at(fd) != self.original:
                raise ValueError("Список профилей изменился. Откройте приложение заново.")
            if action == "select":
                if value not in names:
                    raise ValueError("Профиль отсутствует.")
                active = value
            elif action in ("create", "rename"):
                name = valid_name(value.strip())
                if action == "rename" and active == MAIN:
                    raise ValueError("Основной профиль защищён.")
                if any(name_key(existing) == name_key(name)
                       for key, existing in names.items() if action == "create" or key != active):
                    raise ValueError("Профиль с таким названием уже существует.")
                if action == "create":
                    data = EMPTY_RULES
                    if rules is not None:
                        data = encode_rules(rules)
                        for rule in parse_rules(data):
                            check_destination(rule.destination)
                    active = uuid4().hex
                    write_at(fd, filename(active), data, create=True)
                names[active] = name
            elif action == "delete":
                if active == MAIN:
                    raise ValueError("Основной профиль защищён.")
                removed = filename(active)
                if document is None or read_at(fd, removed) != document:
                    raise ValueError("Правила профиля изменились. Откройте приложение заново.")
                del names[active]
                active = MAIN
            else:
                raise ValueError("Неизвестная операция с профилем.")
            rules = read_at(fd, filename(active))
            parse_rules(rules)
            encoded = (json.dumps({"version": 1, "active": active,
                                   "profiles": {k: v for k, v in names.items() if k != MAIN}},
                                  ensure_ascii=False, indent=2) + "\n").encode()
            write_at(fd, INDEX, encoded, create=self.original is None)
            warning = ""
            if removed:
                try:
                    os.unlink(removed, dir_fd=fd)
                    os.fsync(fd)
                except OSError:
                    warning = f"Профиль удалён из списка. Проверьте оставшийся файл {removed}."
        return Profiles(self.root, active, tuple(names.items()), encoded, rules, warning)


def load_profiles():
    root = rules_path().parent
    try:
        with directory(root) as fd:
            original = index_at(fd)
    except FileNotFoundError:
        original = None
    if original is None:
        default_rules_path()
    with directory(root) as fd:
        original = index_at(fd)
        names = {MAIN: MAIN_NAME}
        active = MAIN
        if original is not None:
            data = json.loads(original, object_pairs_hook=unique_keys)
            if (not isinstance(data, dict) or set(data) != {"version", "active", "profiles"}
                    or type(data["version"]) is not int
                    or data["version"] != 1 or not isinstance(data.get("profiles"), dict)
                    or not isinstance(data.get("active"), str)):
                raise ValueError("Некорректный список профилей.")
            keys = {name_key(MAIN_NAME)}
            for key, name in data["profiles"].items():
                if not re.fullmatch(r"[0-9a-f]{32}", key) or name_key(valid_name(name)) in keys:
                    raise ValueError("Некорректный или повторяющийся профиль.")
                keys.add(name_key(name))
                names[key] = name
            active = data["active"]
            if active not in names:
                raise ValueError("Активный профиль отсутствует в списке.")
        document = read_at(fd, filename(active))
        parse_rules(document)
    return Profiles(root, active, tuple(names.items()), original, document)
