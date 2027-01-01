"""No pool read of a pull request until its head is final: not while a person or a sweep's hold stands, a dispatcher job or fix round runs on it, a confirmed blocker is open, or the head's checks are red or running. The read waits for the push or the hold's end and goes once, so a head that is about to change costs no read."""

from pathlib import Path
from typing import List

from tasks import dispatch_config, dispatch_state, pr_hand_check, pr_head_checks, pr_sweep_hold
from tasks.board import Board
from tasks.pr_github import GitHub
from tasks.projects import Project

PREFIX = "skipped: no pool read"


class PoolHeld(Exception):
    """A pool read of the pull request waits; the text is the pass's one reason line."""


def jobs(board: Board, proj: Project, pull: dict) -> List[dict]:
    """The dispatcher jobs still running on the pull request: by its number, or by its branch before the job has
    recorded the number."""
    try:
        cfg = dispatch_config.load(proj.name, Path(board.projects_file) if board.projects_file else None)
        records = dispatch_state.read_all(cfg.state_dir)
    except (dispatch_config.DispatchError, OSError, ValueError, KeyError):
        return []
    branch = pull.get("branch") or ""
    return [r for r in records if dispatch_state.live(r)
            and (r.get("pr") == pull["number"] or (branch and not r.get("pr") and r.get("branch") == branch))]


def confirmed(board: Board, proj: Project, number: int, head: str) -> int:
    """The blockers the head's hand check confirmed and left standing."""
    try:
        check = pr_hand_check.read(board, proj.github, number, head)
    except (OSError, ValueError):
        return 0
    rows = pr_hand_check.rows(check)
    return sum(1 for r in rows.values() if r.get("verdict") == pr_hand_check.CONFIRMED)


def reason(board: Board, proj: Project, gh: GitHub, pull: dict) -> str:
    """Why a pool read of the pull request waits, or "" when it may go. Files are read before GitHub is asked; a head with
    no check at all (none ran) is not held, a head with a failed or a pending one is, one the project's advisory_checks
    excuses apart (pr_head_checks)."""
    number, head = pull["number"], pull["head"]
    held = pr_sweep_hold.why(board.dir.parent, proj.github, proj.name, pull)
    if held:
        return f"{PREFIX}: {held}; the read goes when the hold lifts"
    running = jobs(board, proj, pull)
    if running:
        job = next((r for r in running if r.get("kind") == "fix"), running[0])
        what = f"fix round {job['round']}" if job.get("kind") == "fix" else f"dispatcher job {job['item']}"
        return f"{PREFIX}: {what} runs; the read waits for its push"
    count = confirmed(board, proj, number, head)
    if count:
        return f"{PREFIX}: {count} confirmed blocker(s) open at {head[:12]}; the read waits for the push that fixes them"
    checks = pr_head_checks.read(gh, proj, head, pull.get("base_ref"))
    if checks.failed:
        return f"{PREFIX}: checks failed at {head[:12]} ({', '.join(checks.failed)}); the read waits for the push that fixes them"
    if checks.pending:
        return f"{PREFIX}: checks running at {head[:12]} ({checks.waiting()}); the read waits for them to finish green"
    return ""


def check(board: Board, proj: Project, gh: GitHub, pull: dict) -> None:
    """Raises PoolHeld with the reason line when a pool read waits."""
    why = reason(board, proj, gh, pull)
    if why:
        raise PoolHeld(why)
