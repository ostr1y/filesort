"""Coordinate confirmed batches. This module never runs from preview or DnD."""

import fcntl
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .config import directory, read_config, rules_path
from .executor import _execute
from .journal import open_journal
from .planner import FolderMode, PlanEntry, Status, build_plan
from .rules import Rule, parse_rules
from .undo import undo


@dataclass(frozen=True)
class Preview:
    paths: tuple[str, ...]
    mode: FolderMode | None
    rules: tuple[Rule, ...]
    entries: tuple[PlanEntry, ...]

    @property
    def moves(self):
        return tuple(e for e in self.entries if e.status == Status.PLANNED)

    def blocked(self):
        if any(e.status not in (Status.PLANNED, Status.UNCHANGED, Status.UNMATCHED)
               for e in self.entries):
            return "План содержит ошибки, пропуски или конфликты. Выберите объекты заново."
        if not self.moves:
            return "Нет объектов для перемещения."
        for entry in self.moves:
            if not entry.target or not entry.fingerprint or not entry.parents:
                return "Нужны полные снимки объектов."
            if stat.S_ISREG(entry.fingerprint.mode):
                continue
            if self.mode != FolderMode.WHOLE or not stat.S_ISDIR(entry.fingerprint.mode) or not entry.tree:
                return "Нужен снимок содержимого папки."
            root = Path(entry.source)
            if any(Path(rule.destination).expanduser().is_relative_to(root) for rule in self.rules):
                return "В папке находится каталог назначения одного из правил."
            if any(root in Path(p).expanduser().absolute().parents for p in self.paths):
                return "Папка и её содержимое выбраны одновременно."
        return ""


@contextmanager
def locked_journal():
    with open_journal() as journal, directory(journal.root) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if journal.history(pending_only=True):
            raise ValueError("В журнале есть незавершённые операции. Нужна ручная проверка.")
        yield journal


def protect_config(path, entries):
    config = Path(path).expanduser().absolute()
    root = rules_path().parent
    for row in entries:
        for raw in (row.source, row.target):
            path = Path(raw)
            if config.is_relative_to(path) or root.is_relative_to(path) or path.is_relative_to(root):
                raise ValueError("Нельзя перемещать конфигурацию приложения.")


def apply_confirmed(preview, path, document, batch, *, monitored=False):
    reason = preview.blocked()
    if reason:
        raise ValueError(reason)
    if monitored and any(e.tree for e in preview.moves):
        raise ValueError("Автосортировка папок запрещена.")
    protect_config(path, preview.moves)
    with locked_journal() as journal:
        if journal.has_batch(batch):
            raise ValueError("Подборка уже записана в журнале.")
        if read_config(path) != document or parse_rules(document) != preview.rules:
            raise ValueError("Правила изменены. Откройте их заново.")
        if build_plan(preview.paths, preview.rules, preview.mode) != preview.entries:
            raise ValueError("План изменился. Повторите предпросмотр.")
        if monitored:
            # Another instance may have just restored a watched file via undo.
            restored = {(r.target, r.result.device, r.result.inode)
                        for r in journal.history() if r.result}
            if any((e.source, e.fingerprint.device, e.fingerprint.inode) in restored
                   for e in preview.moves):
                raise ValueError("Файл уже возвращён или перемещён через журнал.")
        _execute(journal, batch, preview.entries, preview.rules)


def reversible(rows):
    completed = {row.undo_of for row in rows if row.state == "completed"}
    return tuple(row for row in rows if row.undo_of is None and row.state == "completed"
                 and row.id not in completed and row.parents is not None
                 and (stat.S_ISREG(row.result.mode) or row.tree))


def undo_confirmed(rows, path):
    if not rows or not reversible(rows):
        raise ValueError("Нет операций для отмены.")
    batch = rows[0].batch
    with locked_journal() as journal:
        if tuple(row for row in journal.history() if row.batch == batch) != rows:
            raise ValueError("История изменилась. Проверьте подборку заново.")
        protect_config(path, reversible(rows))
        undo(journal, batch)


def history():
    with open_journal() as journal:
        return journal.history()
