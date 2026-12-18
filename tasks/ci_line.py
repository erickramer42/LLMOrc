"""One inbox line for each finished workflow run of a project's repository, from the webhook event and one jobs read when red (ADR-0134); no model."""

import json
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from tasks import infra_rerun, pr_ci, pr_notify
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


def text(github: Callable[[], GitHub], run: Run, again: bool = False) -> str:
    number, branch, sha, conclusion, _ = run
    head = f"CI {number} {branch}@{sha[:12]}: "
    if conclusion in PASSED_CHECKS:
        return head + "green"
    note = f", {infra_rerun.NOTE}" if again else ""
    return f"{head}red ({conclusion}{note}): {culprit(github, number)}"


def _state(board: Board, project: str) -> Path:
    return pr_ci._file(board, project, "ci_line.json")


def _reran(board: Board, project: str) -> Dict[str, int]:
    return {str(k): int(v) for k, v in (pr_ci.read_json(_state(board, project)).get("reran") or {}).items()}


def rerun(board: Board, project: str, github: Callable[[], GitHub], run: Run) -> bool:
    """Reruns the failed jobs of a red run once when they failed on infrastructure alone (ADR-0082);
    True when its rerun started now or earlier, so the red attempt is not told."""
    number, _, _, conclusion, attempt = run
    if conclusion in PASSED_CHECKS:
        return False
    reran, runs = _reran(board, project), [{"id": number, "conclusion": conclusion, "run_attempt": attempt}]
    if infra_rerun.waiting(reran, runs):
        return True
    where = _state(board, project)

    def save() -> None:
        where.parent.mkdir(parents=True, exist_ok=True)
        pr_ci.write_file(where, json.dumps({"reran": reran}, indent=2))

    try:
        got = infra_rerun.try_rerun(infra_rerun.Cached(github()), reran, runs, save)
    except (TaskError, OSError):
        return False
    return got == infra_rerun.STARTED


def attempt_after_rerun(board: Board, project: str, run: Run) -> bool:
    return run[4] > 1 and str(run[0]) in _reran(board, project)


def announce(board: Board, project: str, github: Callable[[], GitHub], run: Run) -> List[str]:
    """Tells the project's inbox the run's line once per run id and attempt; the pass's line, or none."""
    if pr_notify.told(board, project, key(run)):
        return []
    if rerun(board, project, github, run):
        return []
    again = attempt_after_rerun(board, project, run)
    got = pr_notify.note(board, project, key(run), text(github, run, again))
    return [got] if got else []
