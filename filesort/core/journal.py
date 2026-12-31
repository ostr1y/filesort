"""Persistent move history. Unfinished intents always require manual review."""

import json
import os
import sqlite3
import stat
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

from .config import directory
from .planner import Fingerprint, PlanEntry, Status

_NAME = "journal.sqlite3"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS moves (
    id INTEGER PRIMARY KEY,
    batch TEXT NOT NULL,
    source TEXT NOT NULL,
    target TEXT NOT NULL,
    rule_id TEXT,
    original TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'intent',
    result TEXT,
    error TEXT,
    CHECK ((state = 'intent' AND result IS NULL AND error IS NULL)
        OR (state = 'completed' AND result IS NOT NULL AND error IS NULL)
        OR (state = 'failed' AND result IS NULL AND error IS NOT NULL))
)
"""


@dataclass(frozen=True, slots=True)
class Record:
    id: int
    batch: str
    source: str
    target: str
    rule_id: str | None
    original: Fingerprint
    state: str
    result: Fingerprint | None
    error: str | None
    undo_of: int | None = None
    parents: tuple[int, int, int, int] | None = None


class Journal:
    def __init__(self, database: sqlite3.Connection, root: Path):
        self.root = root
        self._db = database

    def has_batch(self, batch: str) -> bool:
        return self._db.execute("SELECT 1 FROM moves WHERE batch = ? LIMIT 1",
                                (batch,)).fetchone() is not None

    def intent(self, batch: str, entry: PlanEntry) -> int:
        """Return only after commit. The executor must still revalidate paths."""
        if (not batch or entry.status != Status.PLANNED or not entry.target
                or entry.source == entry.target or entry.fingerprint is None):
            raise ValueError("Expected a planned move and batch ID")
        for path in (entry.source, entry.target):
            if not Path(path).is_absolute() or ".." in Path(path).parts or "\0" in path:
                raise ValueError("Invalid move path")
        with self._db:
            cursor = self._db.execute(
                """INSERT INTO moves(batch, source, target, rule_id, original, parents)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (batch, entry.source, entry.target, entry.rule_id,
                 json.dumps(asdict(entry.fingerprint)),
                 json.dumps(entry.parents) if entry.parents else None),
            )
            return cursor.lastrowid

    def undo_intent(self, move: Record) -> int | None:
        """Atomically claim a completed forward move, preserving failed attempts."""
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            if self._db.execute(
                "SELECT 1 FROM moves WHERE batch = ? AND state = 'intent'", (move.batch,)
            ).fetchone():
                raise RuntimeError("Unresolved batch intent requires review")
            cursor = self._db.execute(
                """INSERT INTO moves(batch, source, target, rule_id, original, undo_of, parents)
                   SELECT batch, target, source, rule_id, result, id, ? FROM moves
                   WHERE id = ? AND batch = ? AND undo_of IS NULL AND state = 'completed'
                     AND source = ? AND target = ? AND result = ?
                     AND NOT EXISTS (SELECT 1 FROM moves WHERE undo_of = ?
                                     AND state = 'completed')""",
                (json.dumps(move.parents[2:] + move.parents[:2]) if move.parents else None,
                 move.id, move.batch, move.source, move.target,
                 json.dumps(asdict(move.result)), move.id),
            )
            return cursor.lastrowid if cursor.rowcount else None

    def complete(self, move_id: int, result: Fingerprint):
        self._finish(move_id, "completed", json.dumps(asdict(result)), None)

    def fail(self, move_id: int, error: str):
        """Only for a known failure before the move. Leave uncertainty pending."""
        if not error.strip():
            raise ValueError("Missing failure reason")
        self._finish(move_id, "failed", None, error)

    def _finish(self, move_id, state, result, error):
        with self._db:
            cursor = self._db.execute(
                """UPDATE moves SET state = ?, result = ?, error = ?
                   WHERE id = ? AND state = 'intent'""",
                (state, result, error, move_id),
            )
            if cursor.rowcount != 1:
                raise ValueError("Unknown or already resolved move")

    def history(self, *, pending_only: bool = False) -> list[Record]:
        query = """SELECT id, batch, source, target, rule_id, original, state, result, error, undo_of, parents
                   FROM moves"""
        if pending_only:
            query += " WHERE state = 'intent'"
        records = []
        for row in self._db.execute(query + " ORDER BY id DESC"):
            original = Fingerprint(**json.loads(row[5]))
            result = Fingerprint(**json.loads(row[7])) if row[7] else None
            parents = tuple(json.loads(row[10])) if row[10] else None
            records.append(Record(*row[:5], original, row[6], result, row[8], row[9], parents))
        return records


def _ensure_directory(path: Path):
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Expected absolute state path without ..")
    for parent, name in zip(reversed(path.parents), path.parts[1:], strict=True):
        with directory(parent) as fd:
            try:
                os.mkdir(name, 0o700, dir_fd=fd)
            except FileExistsError:
                continue
            os.fsync(fd)


@contextmanager
def open_journal(state_home: Path | None = None):
    """Open a private Linux state directory, rejecting links and shared files."""
    if state_home is None:
        state_home = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    root = state_home / "filesort"
    _ensure_directory(root)
    with directory(root) as fd:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise PermissionError("Expected private filesort state directory")
        for suffix in ("", "-journal", "-wal", "-shm"):
            try:
                info = os.stat(_NAME + suffix, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.geteuid() or info.st_mode & 0o077):
                raise PermissionError("Unsafe journal file")
        try:
            new = os.open(_NAME, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                          0o600, dir_fd=fd)
        except FileExistsError:
            pass
        else:
            os.close(new)
        path = f"/proc/self/fd/{fd}/{_NAME}"
        with closing(sqlite3.connect(path)) as db:
            if db.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                raise RuntimeError("SQLite rollback journal unavailable")
            db.execute("PRAGMA synchronous=EXTRA")
            if db.execute("PRAGMA synchronous").fetchone() != (3,):
                raise RuntimeError("SQLite synchronous EXTRA unavailable")
            with db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(_SCHEMA)
                columns = {row[1] for row in db.execute("PRAGMA table_info(moves)")}
                if "parents" not in columns:
                    db.execute("ALTER TABLE moves ADD COLUMN parents TEXT")
                if "undo_of" not in columns:
                    db.execute("ALTER TABLE moves ADD COLUMN undo_of INTEGER REFERENCES moves(id)")
                db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS active_undo ON moves(undo_of)
                              WHERE undo_of IS NOT NULL AND state != 'failed'""")
            os.fsync(fd)
            yield Journal(db, root)
