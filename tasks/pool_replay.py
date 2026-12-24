"""The step journal of a pool read's model calls (ADR-0110): a call kept under a hash of every input, replayed at cost 0 after a restart; pure, no model."""

import re
from pathlib import Path
from typing import Any, Callable, Optional, Tuple

from llmorch import step_journal
from tasks import pool_budget
from tasks.board import CLAIMED, OPEN, Board, TaskError

STEP = "pool-call"


def folder(board: Board, project: str) -> Path:
    return pool_budget.folder(board) / f"{project}.journals"


def journal_of(board: Board, project: str, task_id: str) -> step_journal.Journal:
    return step_journal.Journal(folder(board, project) / (re.sub(r"[^A-Za-z0-9_.-]", "_", task_id) + ".jsonl"))


def key_of(*parts: Any) -> str:
    return step_journal.digest(*parts)


def replayed(hit: dict) -> Tuple[str, dict]:
    """The kept reply and its usage as a replay reports it: cost 0, marked, the original cost kept beside."""
    usage = {**hit["usage"], "total_cost_usd": 0.0, "replayed": True,
             "original_cost_usd": hit["usage"].get("total_cost_usd", 0.0)}
    return hit["reply"], usage


def lookup(journal: step_journal.Journal, key: str, valid: Callable[[str], Any]) -> Optional[Tuple[str, dict]]:
    """A kept call for the key whose reply `valid` still accepts (it raises or returns falsy when not), else None."""
    def usable(hit: Any) -> bool:
        if not (isinstance(hit, dict) and isinstance(hit.get("reply"), str) and isinstance(hit.get("usage"), dict)
                and not hit["usage"].get("replayed")):
            return False
        valid(hit["reply"])
        return True

    hit = journal.get(STEP, key, usable)
    return replayed(hit) if hit else None


def keep(journal: step_journal.Journal, key: str, reply: str, usage: dict) -> None:
    """Keeps a call whose reply passed the checks of a fresh one; a replayed call is already kept."""
    if not usage.get("replayed"):
        journal.put(STEP, key, {"reply": reply, "usage": usage})


def prune(board: Board, project: str) -> int:
    """Deletes the journals of tasks that are gone or no longer open or
    claimed; the count. A task that is there but cannot be read now (its lock
    busy) keeps its journal, so a restart still replays its paid calls."""
    where, gone = folder(board, project), 0
    if not where.is_dir():
        return 0
    for path in sorted(where.glob("*.jsonl")):
        try:
            state = board.peek(path.stem)["state"]
        except TaskError:
            if _stored(board, path.stem):
                continue
            state = None
        if state not in (OPEN, CLAIMED):
            step_journal.Journal(path).remove()
            gone += 1
    return gone


def _stored(board: Board, task_id: str) -> bool:
    """Whether the board has a record for the id; a name that is no task id has none."""
    try:
        return board._path(task_id).is_file()
    except TaskError:
        return False
