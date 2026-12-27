"""No pool read of a pull request while its dispatch fix round runs or a confirmed blocker stands on its head: the read waits for the round's push, so a head that is about to change costs no read."""

from pathlib import Path
from typing import List

from tasks import dispatch_config, dispatch_state, pr_hand_check
from tasks.board import Board
from tasks.projects import Project

PREFIX = "skipped: no pool read"


class PoolHeld(Exception):
    """A pool read of the pull request waits; the text is the pass's one reason line."""


def fix_rounds(board: Board, proj: Project, number: int) -> List[dict]:
    """The pull request's dispatch fix rounds still running."""
    try:
        cfg = dispatch_config.load(proj.name, Path(board.projects_file) if board.projects_file else None)
        records = dispatch_state.read_all(cfg.state_dir)
    except (dispatch_config.DispatchError, OSError, ValueError, KeyError):
        return []
    return [r for r in records if r.get("pr") == number and r.get("kind") == "fix" and dispatch_state.live(r)]


def confirmed(board: Board, proj: Project, number: int, head: str) -> int:
    """The blockers the head's hand check confirmed and left standing."""
    try:
        check = pr_hand_check.read(board, proj.github, number, head)
    except (OSError, ValueError):
        return 0
    rows = pr_hand_check.rows(check)
    return sum(1 for r in rows.values() if r.get("verdict") == pr_hand_check.CONFIRMED)


def reason(board: Board, proj: Project, number: int, head: str) -> str:
    """Why a pool read of the pull request waits, or "" when it may go."""
    rounds = fix_rounds(board, proj, number)
    if rounds:
        return f"{PREFIX}: fix round {rounds[0]['round']} runs; the read waits for its push"
    count = confirmed(board, proj, number, head)
    if count:
        return f"{PREFIX}: {count} confirmed blocker(s) open at {head[:12]}; the read waits for the push that fixes them"
    return ""


def check(board: Board, proj: Project, number: int, head: str) -> None:
    """Raises PoolHeld with the reason line when a pool read waits."""
    why = reason(board, proj, number, head)
    if why:
        raise PoolHeld(why)
