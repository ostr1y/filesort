"""Validated rule models with explicit, deterministic matching."""

from __future__ import annotations

import fnmatch
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from .config import read_config


@dataclass(frozen=True, slots=True)
class FileInfo:
    name: str
    is_directory: bool
    size: int
    modified: date


@dataclass(frozen=True, slots=True)
class Rule:
    id: str
    name: str
    destination: str
    enabled: bool = True
    extensions: tuple[str, ...] = ()
    name_glob: str | None = None
    min_bytes: int | None = None
    max_bytes: int | None = None
    modified_from: date | None = None
    modified_to: date | None = None
    match_all: bool = False

    def __post_init__(self) -> None:
        for label in ("id", "name", "destination"):
            value = getattr(self, label)
            if not isinstance(value, str) or not value.strip() or "\x00" in value:
                raise ValueError(f"{label} must be a non-empty string")
        if type(self.enabled) is not bool or type(self.match_all) is not bool:
            raise ValueError("enabled/match_all must be boolean")
        if not isinstance(self.extensions, (tuple, list)):
            raise ValueError("extensions must be a list of suffixes")
        normalized = []
        for ext in self.extensions:
            if not isinstance(ext, str):
                raise ValueError("extension must be a string")
            ext = ext.removeprefix(".").casefold()
            if not ext or any(char in ext for char in "/\\.*?[]\x00") or ext.strip() != ext:
                raise ValueError("extension must be a final suffix, e.g. pdf")
            if ext not in normalized:
                normalized.append(ext)
        object.__setattr__(self, "extensions", tuple(normalized))
        if self.name_glob is not None and (
            not isinstance(self.name_glob, str) or not self.name_glob
            or "/" in self.name_glob or "\x00" in self.name_glob
        ):
            raise ValueError("name_glob must match a basename, not a path")
        for label in ("min_bytes", "max_bytes"):
            value = getattr(self, label)
            if value is not None and (type(value) is not int or value < 0):
                raise ValueError(f"{label} must be a non-negative integer")
        for label in ("modified_from", "modified_to"):
            value = getattr(self, label)
            if value is not None and type(value) is not date:
                raise ValueError(f"{label} must be a calendar date")
        if self.min_bytes is not None and self.max_bytes is not None and self.min_bytes > self.max_bytes:
            raise ValueError("size range is reversed")
        if self.modified_from and self.modified_to and self.modified_from > self.modified_to:
            raise ValueError("date range is reversed")
        criteria = bool(self.extensions) or any(
            item is not None
            for item in (self.name_glob, self.min_bytes, self.max_bytes, self.modified_from, self.modified_to)
        )
        if self.match_all == criteria:
            raise ValueError("use conditions OR explicit match_all, not both/neither")

    def matches(self, info: FileInfo) -> bool:
        if not self.enabled:
            return False
        if self.match_all:
            return True
        if self.extensions:
            extension = Path(info.name).suffix.removeprefix(".").casefold()
            if info.is_directory or extension not in self.extensions:
                return False
        if self.name_glob is not None and not fnmatch.fnmatchcase(info.name, self.name_glob):
            return False
        if self.min_bytes is not None or self.max_bytes is not None:
            if info.is_directory:
                return False
            if self.min_bytes is not None and info.size < self.min_bytes:
                return False
            if self.max_bytes is not None and info.size > self.max_bytes:
                return False
        if self.modified_from is not None and info.modified < self.modified_from:
            return False
        if self.modified_to is not None and info.modified > self.modified_to:
            return False
        return True


def validate_rules(rules: tuple[Rule, ...]) -> tuple[Rule, ...]:
    if len({rule.id for rule in rules}) != len(rules):
        raise ValueError("rule IDs must be unique")
    return rules


def load_rules(path: Path | str) -> tuple[Rule, ...]:
    """Load a versioned JSON rule document; malformed fields fail closed."""

    return parse_rules(read_config(path))


def parse_rules(document: bytes) -> tuple[Rule, ...]:
    data = json.loads(document.decode("utf-8"))
    if not isinstance(data, dict) or set(data) != {"version", "rules"} or type(data["version"]) is not int or data["version"] != 1 or not isinstance(data["rules"], list):
        raise ValueError("expected a version 1 rules document")
    rules = []
    allowed = set(Rule.__dataclass_fields__)
    for index, raw in enumerate(data["rules"], 1):
        if not isinstance(raw, dict) or not set(raw).issubset(allowed) or not {"id", "name", "destination"}.issubset(raw):
            raise ValueError(f"rule {index}: invalid or missing fields")
        fields: dict[str, Any] = dict(raw)
        for key in ("modified_from", "modified_to"):
            if fields.get(key) is not None:
                value = fields[key]
                if not isinstance(value, str):
                    raise ValueError(f"rule {index}: {key} must be YYYY-MM-DD")
                try:
                    parsed = date.fromisoformat(value)
                    if parsed.isoformat() != value:
                        raise ValueError
                except ValueError as exc:
                    raise ValueError(f"rule {index}: {key} must be YYYY-MM-DD") from exc
                fields[key] = parsed
        rules.append(Rule(**fields))
    return validate_rules(tuple(rules))
