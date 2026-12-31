"""Session-only, non-recursive monitoring policy. No GTK or file mutations."""

import os
import stat
from pathlib import Path

from .config import directory, rules_path
from .planner import Fingerprint

TEMP_SUFFIXES = (".tmp", ".temp", ".part", ".partial", ".crdownload", ".download",
                 ".filepart", ".swp", ".swx", ".bak", "~")


def identity(path):
    with directory(path) as fd:
        info = os.fstat(fd)
        return info.st_dev, info.st_ino


def validate_roots(paths, rules, config):
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "filesort"
    excluded = [state, rules_path().parent, Path(config).expanduser().absolute()]
    excluded.extend(Path(rule.destination).expanduser() for rule in rules if rule.enabled)
    destinations = set()
    for rule in rules:
        if rule.enabled:
            target = Path(rule.destination).expanduser()
            if target.anchor != "/" or ".." in target.parts:
                raise ValueError("Проверьте пути назначений.")
            try:
                destinations.add(identity(target))
            except FileNotFoundError:
                pass  # Preview reports missing destinations. Auto requires all of them.
    roots = {}
    for raw in paths:
        path = Path(raw)
        if path == Path("/") or path == Path.home() or path.anchor != "/":
            raise ValueError("Выберите отдельную локальную папку.")
        if any(path.is_relative_to(p) or p.is_relative_to(path) for p in (*roots, *excluded)):
            raise ValueError("Папки пересекаются между собой, с назначением, правилами или журналом.")
        key = identity(path)
        if key in roots.values() or key in destinations:
            raise ValueError("Повтор каталога или совпадение с назначением.")
        roots[path] = key
    if not roots:
        raise ValueError("Не выбраны папки.")
    return roots


def sample(path, roots):
    with directory(path.parent) as fd:
        parent = os.fstat(fd)
        if (parent.st_dev, parent.st_ino) != roots[path.parent]:
            raise ValueError("Наблюдаемая папка изменилась.")
        try:
            info = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
        return Fingerprint.from_stat(info) if stat.S_ISREG(info.st_mode) else None


class Queue:
    """Access on the GLib thread. Only arrivals after opt-in qualify for auto."""

    def __init__(self, roots):
        self.roots = roots
        self.pending = {}
        self.ready = {}
        self.automatic = set()
        self.own = {}

    def remove(self, path):
        self.pending.pop(path, None)
        self.ready.pop(path, None)
        self.automatic.discard(path)

    def changed(self, path, now, *, arrival=False, auto=False):
        if (path.parent not in self.roots or path.name.startswith((".", "~"))
                or path.name.lower().endswith(TEMP_SUFFIXES)):
            return
        path.name.encode("utf-8")
        self.ready.pop(path, None)
        self.pending[path] = (now + 1, None, 0)
        if arrival:
            self.automatic.discard(path)
            if auto:
                self.automatic.add(path)

    def remember(self, records):
        for row in reversed(records):
            if row.result and Path(row.target).parent in self.roots:
                path = Path(row.target)
                self.own[path] = (row.result.device, row.result.inode)
                fp = self.ready.get(path)
                if fp and (fp.device, fp.inode) == self.own[path]:
                    self.remove(path)

    def poll(self, now):
        for path, (due, previous, count) in list(self.pending.items()):
            if now < due:
                continue
            current = sample(path, self.roots)
            if current is None or self.own.get(path) == (current.device, current.inode):
                self.remove(path)
                continue
            count = count + 1 if current == previous else 1
            if count < 3:
                self.pending[path] = (now + .5, current, count)
            else:
                del self.pending[path]
                self.ready[path] = current
