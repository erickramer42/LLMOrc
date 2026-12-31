"""One inbox line for each finished workflow run of a project's repository, from the webhook event and one jobs read when red (ADR-0134); no model."""

import re
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from tasks import ci_green, ci_read, dispatch_event, flake_rerun, infra_rerun, lane_route, no_runner, pr_ci, pr_notify
from tasks.board import Board, TaskError
from tasks.pr_ci import SHA
from tasks.pr_github import PASSED_CHECKS, GitHub
from tasks.projects import ProjectError

SKIPPED = {"cancelled", "stale"}
TRUNKS = {"main", "dev"}
Run = Tuple
TEST_WORKFLOW = "CI"
NO_REF = re.compile(r"HTTP 404|named no commit")


def _pulls(run: dict) -> Tuple[int, ...]:
    return tuple(p["number"] for p in run.get("pull_requests") or []
                 if isinstance(p, dict) and isinstance(p.get("number"), int))


def run_of(payload: dict) -> Optional[Run]:
    """(run id, branch, sha, conclusion, attempt, workflow name, pull request numbers, workflow file
    path) of a completed run worth a line, else None; a Run built elsewhere may stop after the
    workflow name."""
    run = payload.get("workflow_run") or {}
    number, sha = run.get("id"), str(run.get("head_sha") or "")
    conclusion = str(run.get("conclusion") or "")
    if payload.get("action") != "completed" or not isinstance(number, int) or not SHA.match(sha):
        return None
    if not conclusion or conclusion in SKIPPED:
        return None
    attempt = run.get("run_attempt")
    return (number, str(run.get("head_branch") or "?"), sha, conclusion, attempt if isinstance(attempt, int) else 1,
            str(run.get("name") or ""), _pulls(run), str(run.get("path") or ""))


def key(run: Run) -> str:
    return f"ci-line run {run[0]} attempt {run[4]}"


def _jobs(github: Callable[[], GitHub], run_id: int) -> Optional[List[dict]]:
    try:
        return github().red_jobs(run_id)
    except (TaskError, OSError):
        return None


def culprit(jobs: Optional[List[dict]]) -> str:
    """The first job that failed and its first failed step, or why they are unknown (None: the jobs were unread)."""
    if jobs is None:
        return "jobs unread"
    if not jobs:
        return "no job ran"
    ran = [j for j in jobs if no_runner.ran_a_step(j)]
    ran = [j for j in ran if j.get("name") not in no_runner.GATES] or ran or jobs
    job = next((j for j in ran if j.get("conclusion") == "failure"), ran[0])
    step = next((s.get("name") for s in job.get("steps") or [] if s.get("conclusion") == "failure"), None)
    return f"{job.get('name')}" + (f", step {step}" if step else "")


def superseded(github: Callable[[], GitHub], run: Run) -> bool:
    """True when GitHub names a head for the run's branch that is not the run's commit, or names no ref for the branch
    (deleted after its merge); a head that failed to read (a timeout, a 5xx, a rate limit) is not."""
    try:
        return github().branch_head(run[1]) != run[2]
    except TaskError as exc:
        return NO_REF.search(str(exc)) is not None
    except OSError:
        return False


def line(github: Callable[[], GitHub], run: Run, again: bool = False, quiet_stale: bool = False) -> Tuple[str, bool]:
    """The run's line and whether it says the run is not judged (no runner took its failed jobs). A red run whose jobs
    read lists none says no job ran; with quiet_stale and its commit no longer its branch's head, the line is empty."""
    number, branch, sha, conclusion = run[:4]
    head = f"CI {number} {branch}@{sha[:12]}: "
    if conclusion in PASSED_CHECKS:
        return head + "green", False
    jobs = _jobs(github, number)
    ci_read.keep(sha, jobs)
    if jobs == []:
        return ("" if quiet_stale and superseded(github, run) else f"{head}no job ran ({conclusion})"), False
    stuck = no_runner.not_judged(jobs or [])
    if stuck:
        return f"{head}not judged, no runner took {', '.join(stuck)}: gh run rerun {number} --failed", True
    note = f", {infra_rerun.NOTE}" if again else ""
    return f"{head}red ({conclusion}{note}): {culprit(jobs)}", False


def text(github: Callable[[], GitHub], run: Run, again: bool = False) -> str:
    return line(github, run, again)[0]


def _reran(board: Board, project: str) -> infra_rerun.Reran:
    return infra_rerun.Reran(pr_ci._file(board, project, "reran.json"))


def _runs(run: Run) -> List[dict]:
    """The run as the rerun policies read it: with its commit, branch and pull requests, so the
    flaky-case rerun can list the files it changed (ADR-0082)."""
    pulls = run[6] if len(run) > 6 else ()
    return [{"id": run[0], "conclusion": run[3], "run_attempt": run[4], "head_sha": run[2],
             "head_branch": run[1], "pull_requests": [{"number": n} for n in pulls]}]


def held(board: Board, project: str, run: Run) -> bool:
    """True when the run is a red attempt whose infra rerun started (ADR-0082), so nothing is told of it."""
    return run[3] not in PASSED_CHECKS and infra_rerun.waiting(_reran(board, project), _runs(run))


def rerun(board: Board, project: str, github: Callable[[], GitHub], run: Run) -> bool:
    """Reruns the failed jobs of a red run once when they failed on infrastructure alone (ADR-0082);
    True when its rerun started now or earlier, so the red attempt is not told. A run of a commit its branch
    has moved past, or of a branch GitHub cannot name a head for, is not rerun: its rerun would hold the
    branch's concurrency group and queue the newest push."""
    if run[3] in PASSED_CHECKS:
        return False
    reran, runs = _reran(board, project), _runs(run)
    if infra_rerun.waiting(reran, runs):
        return True
    try:
        gh = infra_rerun.Cached(github())
        got = infra_rerun.try_rerun(gh, reran, runs, flake=flake_rerun.for_project(
            board, project, lambda: gh, pr_ci.send_texts), head=lambda: gh.branch_head(run[1]))
    except (TaskError, OSError):
        return False
    return got == infra_rerun.STARTED


def attempt_after_rerun(board: Board, project: str, run: Run) -> bool:
    return run[4] > 1 and str(run[0]) in _reran(board, project)


def _lane_of(board: Board, project: str, branch: str) -> Optional[Path]:
    try:
        return lane_route.inbox_of(board, project)(branch)
    except (ProjectError, OSError, TypeError, ValueError):
        return None


def to_lane(board: Board, project: str, run: Run, said: str, where: str = "") -> str:
    """Sends the line to the inbox of the lane holding the run's branch; to the project's inbox, headed
    "for <lane> (its inbox is gone): ", when that inbox is missing or closed; to the project's inbox
    alone for trunk or a branch no lane holds."""
    where = where or key(run)
    lane = None if run[1] in TRUNKS else _lane_of(board, project, run[1])
    if lane is None:
        return pr_notify.note(board, project, where, said)
    got = pr_notify.note(board, project, where, said, to=lambda _b, _p: lane)
    if got == "" or got.startswith(("noted:", pr_notify.KEPT, pr_notify.HELD)):
        return got
    return pr_notify.note(board, project, where, f"for {lane.stem} (its inbox is gone): {said}")


def test_workflow(board: Board, project: str) -> str:
    entry = pr_notify._entry(board, project)
    name = entry.get("ci_workflow") if isinstance(entry, dict) else None
    return name if isinstance(name, str) and name.strip() else TEST_WORKFLOW


def sha_key(run: Run) -> str:
    return f"ci-line sha {run[2]} branch {run[1]}"


def settled_green(github: Callable[[], GitHub], run: Run) -> bool:
    """True when every run of the run's workflow for its sha has finished and passed."""
    try:
        runs = [r for r in github().sha_runs(run[2]) if r.get("name") == run[5]]
    except (TaskError, OSError):
        return False
    return bool(runs) and all(r.get("status") == "completed" and r.get("conclusion") in PASSED_CHECKS
                              for r in runs)


def announce(board: Board, project: str, github: Callable[[], GitHub], run: Run) -> List[str]:
    """Tells the project's inbox the run's line once per run id and attempt; the pass's line, or none. At the low notify
    level a green line is sent only when its pull request needs a hand check now, saying so, else kept (ci_green)."""
    green = run[3] in PASSED_CHECKS
    mine = run[5] == test_workflow(board, project)
    if green and not mine:
        return []
    where = f"{sha_key(run)} {'green' if green else 'red'}" if mine else key(run)
    if pr_notify.told(board, project, where):
        return []
    if rerun(board, project, github, run):
        return []
    if green and not settled_green(github, run):
        return []
    said, unjudged = line(github, run, attempt_after_rerun(board, project, run), quiet_stale=True)
    if not said:
        return []
    if unjudged:
        where = key(run)
        if pr_notify.told(board, project, where):
            return []
    if green and ci_green.low(board, project):
        text, kept = ci_green.judge(board, project, github, run, where, said)
        if text is None:
            return [kept] if kept else []
        said = text
    got = dispatch_event.report_line(board, project, run[1], where, said)
    if got is None:
        got = to_lane(board, project, run, said, where)
    return [got] if got else []
