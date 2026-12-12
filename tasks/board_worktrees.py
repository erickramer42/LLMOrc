"""The worktree a claim made, removed when its task is over and no task is open at its commit (ADR-0075)."""

import contextlib
import json
from pathlib import Path
from typing import List, Optional

from tasks.board_records import CLAIM_WORKTREE, FINISHED, POSTED_BY_PR, TaskError
from tasks.projects import ProjectError


def made_by_claim(task: dict) -> Optional[str]:
    """The worktree a claim of the task made for its commit, or None."""
    claims = [task["claim"], *(c for h in ("claims", "superseded_claims", "withdrawn_claims")
                               for c in task.get(h) or [])]
    return next((c["worktree"] for c in claims if c and c.get("worktree")), None)


def _claim_tree(board, task: dict) -> Optional[Path]:
    """Where a claim makes the worktree for the task's commit, when the project
    names a worktrees folder."""
    try:
        proj = board._project(task["project"])
    except (ProjectError, TaskError):
        return None
    if proj.worktrees is None:
        return None
    return proj.root / proj.worktrees / CLAIM_WORKTREE.format(head=task["commit"][:12])


def _tasks(board):
    for path in board.dir.glob("*.json"):
        with contextlib.suppress(OSError, ValueError):
            other = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(other, dict):
                yield other


def prune(board, task: dict) -> List[str]:
    """After the task finished: removes the worktrees claims of finished tasks
    at its commit made, unless an unfinished task is at the commit. No task
    file is read unless a claim worktree for the commit exists. Pull request reads are left to pr_review.prune_worktrees, and a worktree
    with changes or moved off the commit stays. Returns the paths removed."""
    made = _claim_tree(board, task)
    if made is None or not made.exists():
        return []
    trees = {}
    for other in _tasks(board):
        try:
            if other["commit"] != task["commit"] or other["project"] != task["project"]:
                continue
            if other["state"] not in FINISHED:
                return []
            tree = made_by_claim(other)
            if tree and not POSTED_BY_PR.fullmatch(other["caller"]) and Path(tree).exists():
                trees[tree] = None
        except (KeyError, TypeError, AttributeError):
            continue
    out = []
    for tree in trees:
        with contextlib.suppress(ProjectError, TaskError):
            if board._project(task["project"]).remove_worktree(Path(tree), task["commit"]):
                out.append(tree)
    return out
