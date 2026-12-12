"""The worktree a claim made, removed when its task is over and no task is open at its commit (ADR-0075)."""

import contextlib
import json
from pathlib import Path
from typing import List, Optional

from tasks.board_records import FINISHED, POSTED_BY_PR, TaskError
from tasks.projects import ProjectError


def made_by_claim(task: dict) -> Optional[str]:
    """The worktree a claim of the task made for its commit, or None."""
    claims = [task["claim"], *(c for h in ("claims", "superseded_claims", "withdrawn_claims")
                               for c in task.get(h) or [])]
    return next((c["worktree"] for c in claims if c and c.get("worktree")), None)


def prune(board, task: dict) -> List[str]:
    """After the task finished: removes the worktrees claims of finished tasks
    at its commit made, unless an unfinished task is at the commit. Pull
    request reads are left to pr_review.prune_worktrees, and a worktree with
    changes or moved off the commit stays. Returns the paths removed."""
    trees = {}
    for path in board.dir.glob("*.json"):
        with contextlib.suppress(OSError, ValueError):
            other = json.loads(path.read_text(encoding="utf-8"))
            if other["commit"] != task["commit"] or other["project"] != task["project"]:
                continue
            if other["state"] not in FINISHED:
                return []
            tree = made_by_claim(other)
            if tree and not POSTED_BY_PR.fullmatch(other["caller"]) and Path(tree).exists():
                trees[tree] = None
    out = []
    for tree in trees:
        with contextlib.suppress(ProjectError, TaskError):
            if board._project(task["project"]).remove_worktree(Path(tree), task["commit"]):
                out.append(tree)
    return out
