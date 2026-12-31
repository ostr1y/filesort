"""Internal Linux move primitive for confirmed batches and undo."""

import ctypes
import errno
import os
import stat
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Iterable

from .config import directory
from .tree import tree_digest
from .journal import Journal
from .planner import Fingerprint, PlanEntry, Status
from .rules import FileInfo, Rule, validate_rules


def _check_directory(path: Path, fd: int):
    with directory(path) as current:
        if not os.path.samestat(os.fstat(current), os.fstat(fd)):
            raise ValueError("parent directory changed")


def _rename(src: int, dst: int, name: str):
    try:
        rename = ctypes.CDLL(None, use_errno=True).renameat2
    except AttributeError:
        raise OSError(errno.ENOSYS, "renameat2 unavailable") from None
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                       ctypes.c_char_p, ctypes.c_uint)
    encoded = os.fsencode(name)
    if rename(src, encoded, dst, encoded, 1):  # RENAME_NOREPLACE
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _snapshot(fd: int, name: str) -> Fingerprint:
    return Fingerprint.from_stat(os.stat(name, dir_fd=fd, follow_symlinks=False))


def _validate(entry: PlanEntry, rules: tuple[Rule, ...], src: int, dst: int):
    source, target = Path(entry.source), Path(entry.target)
    info = os.stat(source.name, dir_fd=src, follow_symlinks=False)
    folder = stat.S_ISDIR(info.st_mode)
    if not folder and not stat.S_ISREG(info.st_mode):
        raise ValueError("unsupported source type")
    if Fingerprint.from_stat(info) != entry.fingerprint:
        raise ValueError("source changed")
    metadata = FileInfo(source.name, folder, info.st_size, date.fromtimestamp(info.st_mtime))
    rule = next((r for r in rules if r.matches(metadata)), None)
    if rule is None or rule.id != entry.rule_id:
        raise ValueError("matching rule changed")
    destination = Path(rule.destination).expanduser()
    if destination != target.parent or target.name != source.name or destination == Path("/"):
        raise ValueError("invalid target")
    if info.st_dev != os.fstat(dst).st_dev:
        raise OSError(errno.EXDEV, "cross-device move unsupported")
    try:
        _snapshot(dst, target.name)
    except FileNotFoundError:
        return
    raise FileExistsError("destination occupied")


def _move(journal: Journal, batch: str, entry: PlanEntry, rules: tuple[Rule, ...]) -> int:
    return _perform(journal, journal.intent(batch, entry), entry, rules)


def _perform(journal: Journal, move_id: int, entry: PlanEntry,
             rules: tuple[Rule, ...] | None) -> int:
    """Execute a committed intent. Only undo uses a recorded result instead of rules."""
    uncertain = False
    try:
        source, target = Path(entry.source), Path(entry.target)
        for path, raw in ((source, entry.source), (target, entry.target)):
            raw.encode("utf-8")
            if path.anchor != "/" or not path.name or str(path) != raw or ".." in path.parts or "\0" in raw:
                raise ValueError("invalid absolute path")
        if journal.root.is_relative_to(source) or any(
            path.is_relative_to(journal.root) for path in (source, target)
        ):
            raise ValueError("move overlaps journal directory")
        with directory(source.parent) as src, directory(target.parent) as dst:
            before, after = os.fstat(src), os.fstat(dst)
            if entry.parents is None:
                raise ValueError("Missing parent identities: manual review required")
            if (before.st_dev, before.st_ino, after.st_dev, after.st_ino) != entry.parents:
                raise ValueError("Parent directory replaced since preview")
            folder = stat.S_ISDIR(entry.fingerprint.mode)
            if folder:
                if not entry.tree:
                    raise ValueError("Missing folder contents snapshot")
                if source.parent == Path("/") or target.is_relative_to(source) or source.is_relative_to(target):
                    raise ValueError("Unsafe folder overlap")
                if tree_digest(src, source.name, entry.fingerprint) != entry.tree:
                    raise ValueError("Changed folder contents")
            if rules is None:
                if not folder and not stat.S_ISREG(entry.fingerprint.mode):
                    raise ValueError("Undo requires a regular file: folder contents unverified")
                if target.name != source.name or target.parent == Path("/"):
                    raise ValueError("invalid undo destination")
                if entry.fingerprint.device != os.fstat(dst).st_dev:
                    raise ValueError("EXDEV: cross-device undo unsupported")
            else:
                _validate(entry, rules, src, dst)
            _check_directory(source.parent, src)
            _check_directory(target.parent, dst)
            if _snapshot(src, source.name) != entry.fingerprint:
                raise ValueError("source changed before rename")
            if not os.access(source.name, os.R_OK, dir_fd=src, follow_symlinks=False):
                raise PermissionError("source inaccessible")
            uncertain = True
            try:
                _rename(src, dst, source.name)
            except OSError as exc:
                if exc.errno not in (errno.EEXIST, errno.EXDEV, errno.ENOSYS,
                                     errno.EINVAL, errno.EOPNOTSUPP, errno.EACCES,
                                     errno.EPERM, errno.EROFS, errno.ENOENT):
                    raise
                uncertain = False
                if exc.errno == errno.EXDEV:
                    raise ValueError("EXDEV: cross-device move unsupported") from exc
                raise
            os.fsync(dst)
            os.fsync(src)
            _check_directory(source.parent, src)
            _check_directory(target.parent, dst)
            result = _snapshot(dst, target.name)
            # A rename can update ctime even when file contents are unchanged.
            if replace(result, ctime_ns=entry.fingerprint.ctime_ns) != entry.fingerprint:
                raise ValueError("unexpected object after rename")
            if folder:
                if tree_digest(dst, target.name, result) != entry.tree or _snapshot(dst, target.name) != result:
                    raise ValueError("Unexpected folder contents after rename")
                _check_directory(source.parent, src)
                _check_directory(target.parent, dst)
    except (OSError, ValueError, OverflowError) as exc:
        if uncertain:
            raise
        journal.fail(move_id, str(exc))
    else:
        journal.complete(move_id, result)
    return move_id


def _execute(journal: Journal, batch: str, plan: Iterable[PlanEntry],
             rules: Iterable[Rule]) -> list[int]:
    """Return journal IDs in execution order. Stop on uncertainty or journal errors."""
    ordered = validate_rules(tuple(rules))
    return [_move(journal, batch, entry, ordered)
            for entry in plan if entry.status == Status.PLANNED]
