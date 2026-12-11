"""A hand check's record at a pull request head, its review body and open blockers: pr-hand-check writes it, approve_at_green reads it (ADR-0063)."""

import json
import re
from pathlib import Path
from typing import List, Optional

from tasks.board import Board, TaskError, _now

FULL_SHA = re.compile(r"[0-9a-f]{40}")


def path(board: Board, repo: str, number: int, head: str) -> Path:
    name = f"{repo.replace('/', '__')}_pr{number}_{head[:12]}.hand_check.json"
    return board.dir.parent / "pr_reviews" / name


def record(board: Board, repo: str, number: int, head: str, body: str,
           blockers: List[str]) -> dict:
    """Writes the hand check of the full commit id head, replacing one there."""
    if not FULL_SHA.fullmatch(head):
        raise TaskError("--head takes a full 40-character commit id")
    if not body.strip():
        raise TaskError("the hand check's body is empty")
    if not all(b.strip() for b in blockers):
        raise TaskError("--blocker takes the blocker's text")
    out = {"repo": repo, "pr": number, "head": head, "body": body.strip(),
           "blockers": [b.strip() for b in blockers], "recorded_utc": _now()}
    where = path(board, repo, number, head)
    where.parent.mkdir(parents=True, exist_ok=True)
    where.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    return out


def read(board: Board, repo: str, number: int, head: str) -> Optional[dict]:
    """The hand check recorded at exactly head, or None."""
    where = path(board, repo, number, head)
    if not where.is_file():
        return None
    out = json.loads(where.read_text(encoding="utf-8"))
    return out if isinstance(out, dict) and out.get("head") == head else None
