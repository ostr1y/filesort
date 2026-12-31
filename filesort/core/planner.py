"""Read-only preview planner. Not an authorization to mutate the filesystem."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Iterable

from .config import directory as open_directory
from .tree import tree_digest
from .rules import FileInfo, Rule, validate_rules


class FolderMode(StrEnum):
    CONTENTS = "contents"
    WHOLE = "whole"


class Status(StrEnum):
    PLANNED = "planned"
    UNMATCHED = "unmatched"
    UNCHANGED = "unchanged"
    CONFLICT = "conflict"
    SKIPPED = "skipped"
    ERROR = "error"
    NEEDS_CHOICE = "needs-choice"


@dataclass(frozen=True, slots=True)
class Fingerprint:
    device: int
    inode: int
    mode: int
    size: int
    mtime_ns: int
    ctime_ns: int

    @classmethod
    def from_stat(cls, info: os.stat_result) -> Fingerprint:
        return cls(info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@dataclass(frozen=True, slots=True)
class PlanEntry:
    source: str
    status: Status
    reason: str
    target: str | None = None
    rule_id: str | None = None
    fingerprint: Fingerprint | None = None
    parents: tuple[int, int, int, int] | None = None
    tree: str | None = None


def _path(value: str | Path) -> Path:
    raw = os.fspath(value)
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise ValueError("expected a non-empty local path")
    raw.encode("utf-8", errors="strict")
    path = Path(raw).expanduser()
    if ".." in path.parts:
        raise ValueError("parent traversal is not supported")
    return path.absolute()


def _safe_stat(path: Path) -> os.stat_result:
    """Check every component using lstat. Executor still needs dirfd protection."""
    if not path.is_absolute():
        raise ValueError("absolute path required")
    current = Path(path.anchor)
    info = current.lstat()
    for piece in path.parts[1:]:
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("parent is not a directory")
        current = current / piece
        info = current.lstat()
        if stat.S_ISLNK(info.st_mode):
            raise ValueError("symbolic links are not supported")
    return info


def _entry(path: str | Path, status: Status, reason: str, **kwargs: object) -> PlanEntry:
    return PlanEntry(str(path), status, reason, **kwargs)


def _plan_item(
    path: Path,
    info: os.stat_result,
    rules: tuple[Rule, ...],
    reserved: set[Path],
    selected_dirs: tuple[Path, ...],
) -> PlanEntry:
    directory = stat.S_ISDIR(info.st_mode)
    fingerprint = Fingerprint.from_stat(info)
    metadata = FileInfo(path.name, directory, info.st_size, date.fromtimestamp(info.st_mtime))
    rule = next((rule for rule in rules if rule.matches(metadata)), None)
    if rule is None:
        return _entry(path, Status.UNMATCHED, "no matching rule", fingerprint=fingerprint)

    common = {"rule_id": rule.id, "fingerprint": fingerprint}
    try:
        raw_destination = Path(rule.destination).expanduser()
        if not raw_destination.is_absolute():
            raise ValueError("destination must be absolute (or start with ~)")
        destination = _path(raw_destination)
        if destination == Path(destination.anchor):
            raise ValueError("filesystem root is not a supported destination")
        target = destination / path.name
        common["target"] = str(target)
        dest_info = _safe_stat(destination)
        if not stat.S_ISDIR(dest_info.st_mode):
            raise ValueError("destination must be an existing directory")
        if target == path:
            return _entry(path, Status.UNCHANGED, "already in destination", **common)
        if any(destination == selected or destination.is_relative_to(selected) for selected in selected_dirs):
            return _entry(path, Status.CONFLICT, "destination is inside a selected whole folder", **common)
        if info.st_dev != dest_info.st_dev:
            return _entry(path, Status.SKIPPED, "cross-device move is not supported in this MVP", **common)
        if target in reserved:
            return _entry(path, Status.CONFLICT, "another planned item has the same target", **common)
        try:
            target.lstat()
        except FileNotFoundError:
            pass
        else:
            return _entry(path, Status.CONFLICT, "destination already exists", **common)
    except (OSError, ValueError, RuntimeError, UnicodeError) as exc:
        return _entry(path, Status.ERROR, f"invalid destination: {exc}", **common)

    if directory:
        if path.parent == Path("/"):
            raise ValueError("Нельзя перемещать папки из корня файловой системы.")
        with open_directory(path.parent) as fd:
            common["tree"] = tree_digest(fd, path.name, fingerprint)
    reserved.add(target)
    parent = _safe_stat(path.parent)
    parents = (parent.st_dev, parent.st_ino, dest_info.st_dev, dest_info.st_ino)
    return _entry(path, Status.PLANNED, "matched rule", parents=parents, **common)


def build_plan(
    sources: Iterable[str | Path],
    rules: Iterable[Rule],
    folder_mode: FolderMode | None = None,
) -> tuple[PlanEntry, ...]:
    """Read source metadata and verify selected whole trees and return a deterministic preview.

    Folder mode must be explicit. No data, directories, or journal entries are
    created. Directory contents are enumerated without following symlinks.
    """
    ordered = validate_rules(tuple(rules))
    if folder_mode is not None:
        folder_mode = FolderMode(folder_mode)
    result: list[PlanEntry] = []
    inputs: dict[Path, os.stat_result] = {}
    for source in sources:
        try:
            path = _path(source)
            if path == Path(path.anchor):
                raise ValueError("filesystem root is not a supported source")
            if path not in inputs:
                inputs[path] = _safe_stat(path)
        except (OSError, ValueError, RuntimeError, UnicodeError) as exc:
            result.append(_entry(source, Status.ERROR, str(exc)))

    whole_dirs = tuple(
        path for path, info in inputs.items()
        if folder_mode == FolderMode.WHOLE and stat.S_ISDIR(info.st_mode)
    )
    visited: set[Path] = set()
    reserved: set[Path] = set()
    for initial in inputs:
        # If a whole selected folder contains another selected item,
        # that item is handled only as part of the folder.
        if any(initial != parent and initial.is_relative_to(parent) for parent in whole_dirs):
            continue
        pending = [initial]
        while pending:
            path = pending.pop()
            if path in visited:
                continue
            visited.add(path)
            try:
                path = _path(path)
                info = _safe_stat(path)
                if stat.S_ISDIR(info.st_mode):
                    if folder_mode is None:
                        result.append(_entry(path, Status.NEEDS_CHOICE, "choose contents or whole folder"))
                        continue
                    if folder_mode == FolderMode.CONTENTS:
                        with os.scandir(path) as iterator:
                            children = sorted((Path(ent.path) for ent in iterator), key=os.fspath)
                        pending.extend(reversed(children))
                        continue
                elif not stat.S_ISREG(info.st_mode):
                    result.append(_entry(path, Status.SKIPPED, "not a regular file or directory"))
                    continue
                result.append(_plan_item(path, info, ordered, reserved, whole_dirs))
            except (OSError, ValueError, RuntimeError, OverflowError, UnicodeError) as exc:
                result.append(_entry(path, Status.ERROR, str(exc)))

    return tuple(result)
