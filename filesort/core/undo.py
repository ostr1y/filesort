"""Internal batch undo. Never infer success from the current filesystem."""

from .executor import _perform
from .journal import Journal
from .planner import PlanEntry, Status


def undo(journal: Journal, batch: str) -> list[int]:
    """Return attempt IDs in reverse move order. Stop on uncertainty."""
    moves = [row for row in journal.history() if row.batch == batch]
    if any(row.state == "intent" for row in moves):
        raise RuntimeError("Unresolved batch intent requires review")
    attempts = []
    for move in moves:
        if move.undo_of is not None or move.state != "completed":
            continue
        attempt = journal.undo_intent(move)
        if attempt is None:
            continue
        entry = PlanEntry(move.target, Status.PLANNED, "undo", move.source,
                          move.rule_id, move.result,
                          move.parents[2:] + move.parents[:2] if move.parents else None, move.tree)
        attempts.append(_perform(journal, attempt, entry, None))
    return attempts
