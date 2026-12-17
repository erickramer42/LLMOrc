"""One inbox line for each finished workflow run of a project's repository, from the webhook event and one jobs read when red (ADR-0134); no model."""

from typing import Callable, List, Optional, Tuple

from tasks import pr_notify
from tasks.board import Board, TaskError
from tasks.pr_ci import SHA
from tasks.pr_github import PASSED_CHECKS, GitHub

SKIPPED = {"cancelled", "stale"}
Run = Tuple[int, str, str, str, int]


def run_of(payload: dict) -> Optional[Run]:
    """(run id, branch, sha, conclusion, attempt) of a completed run worth a line, else None."""
    run = payload.get("workflow_run") or {}
    number, sha = run.get("id"), str(run.get("head_sha") or "")
    conclusion = str(run.get("conclusion") or "")
    if payload.get("action") != "completed" or not isinstance(number, int) or not SHA.match(sha):
        return None
    if not conclusion or conclusion in SKIPPED:
        return None
    attempt = run.get("run_attempt")
    return number, str(run.get("head_branch") or "?"), sha, conclusion, attempt if isinstance(attempt, int) else 1


def key(run: Run) -> str:
    return f"ci-line run {run[0]} attempt {run[4]}"


def culprit(github: Callable[[], GitHub], run_id: int) -> str:
    """The first job that failed and its first failed step, or why they are unknown."""
    try:
        jobs = github().red_jobs(run_id)
    except (TaskError, OSError):
        return "jobs unread"
    if not jobs:
        return "no failed job listed"
    job = next((j for j in jobs if j.get("conclusion") == "failure"), jobs[0])
    step = next((s.get("name") for s in job.get("steps") or [] if s.get("conclusion") == "failure"), None)
    return f"{job.get('name')}" + (f", step {step}" if step else "")


def text(github: Callable[[], GitHub], run: Run) -> str:
    number, branch, sha, conclusion, _ = run
    head = f"CI {number} {branch}@{sha[:12]}: "
    if conclusion in PASSED_CHECKS:
        return head + "green"
    return f"{head}red ({conclusion}): {culprit(github, number)}"


def announce(board: Board, project: str, github: Callable[[], GitHub], run: Run) -> List[str]:
    """Tells the project's inbox the run's line once per run id and attempt; the pass's line, or none."""
    if pr_notify.told(board, project, key(run)):
        return []
    got = pr_notify.note(board, project, key(run), text(github, run))
    return [got] if got else []
