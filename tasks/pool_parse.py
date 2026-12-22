"""The pool's unparsable replies: kept per read and head, counted to stop re-reading a read the model keeps answering wrongly; reads and writes worker_pool/<project>.replies/ only, no model."""

import re
from pathlib import Path

from tasks import pool_budget
from tasks.board import Board

LIMIT = 2
MAX_SAVED = 20000


def folder(board: Board, project: str) -> Path:
    return pool_budget.folder(board) / f"{project}.replies"


def _stem(task_id: str, commit: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", f"{task_id}-{commit[:12]}")


def failures(board: Board, project: str, task_id: str, commit: str) -> int:
    """The unparsable replies kept for the read at the commit."""
    where = folder(board, project)
    return len(list(where.glob(_stem(task_id, commit) + "-*.txt"))) if where.is_dir() else 0


def stopped(board: Board, project: str, task_id: str, commit: str) -> bool:
    return failures(board, project, task_id, commit) >= LIMIT


def save(board: Board, project: str, task_id: str, commit: str, reply: str, why: str) -> int:
    """Keeps the reply (cut at MAX_SAVED) under the reason it failed to parse; the read's failures so far."""
    where = folder(board, project)
    where.mkdir(parents=True, exist_ok=True)
    n = failures(board, project, task_id, commit) + 1
    cut = reply if len(reply) <= MAX_SAVED else reply[:MAX_SAVED] + f"\n[cut: {len(reply)} characters in all]"
    (where / f"{_stem(task_id, commit)}-{n}.txt").write_text(f"{why}\n\n{cut}", encoding="utf-8")
    return n
