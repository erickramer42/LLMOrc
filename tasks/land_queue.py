"""The land queue (ADR-0144): ordered hand checks in one JSON file under a lock; standard library and tasks.dispatch_state only."""

import contextlib
import json
import os
from pathlib import Path
from typing import Iterator, List

from tasks import dispatch_state
from tasks.board import Board

TRUNK = "dev"
CI, DEV = "ci", "dev"
LOCK_WAIT_S = 120.0


def folder(board: Board, project: str) -> Path:
    return board.dir.parent / "pr_watch" / f"{project}.land"


def read(where: Path) -> dict:
    """{"queue": rows, "lanes": lane name to inbox file}; empty when the file is missing or unreadable."""
    try:
        got = json.loads((where / "queue.json").read_text(encoding="utf-8"))
        rows, lanes = got["queue"], got["lanes"]
    except (OSError, ValueError, KeyError, TypeError):
        return {"queue": [], "lanes": {}}
    rows = [r for r in rows if isinstance(r, dict) and {"branch", "sha", "want", "stage"} <= set(r)]
    return {"queue": rows, "lanes": lanes if isinstance(lanes, dict) else {}}


def write(where: Path, state: dict) -> None:
    where.mkdir(parents=True, exist_ok=True)
    part = where / f"queue.{os.getpid()}.tmp"
    part.write_text(json.dumps(state, indent=1), encoding="utf-8")
    os.replace(part, where / "queue.json")


@contextlib.contextmanager
def locked(where: Path) -> Iterator[None]:
    with dispatch_state.start_lock(where, wait_s=LOCK_WAIT_S):
        yield


def entry(branch: str, sha: str, lane: str, checked: str) -> dict:
    return {"branch": branch, "sha": sha, "want": sha, "stage": CI, "lane": lane, "checked": checked}


def record(rows: List[dict], new: dict) -> List[dict]:
    """The rows with the branch's old entry dropped and the new one last: the order of the checks."""
    return [r for r in rows if r["branch"] != new["branch"]] + [new]


def waits_for(head: dict, branch: str, sha: str) -> bool:
    """Whether a CI line for the branch and sha is the one the head waits on."""
    on = head["branch"] if head["stage"] == CI else TRUNK
    return branch == on and sha == head["want"]


def waiting(board: Board, project: str) -> bool:
    return bool(read(folder(board, project))["queue"])


def log_path(board: Board, project: str) -> Path:
    return folder(board, project) / "land.log"
