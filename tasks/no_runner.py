"""A finished job no runner took (it ran no step), and the rule the rerun workflow reads to rerun a run that failed on such jobs alone; stdlib imports only, so that workflow runs it from a bare checkout with no install."""

import json
import os
import subprocess
import sys
from typing import Callable, Iterable, List, Optional
from urllib.parse import quote

from tasks import stop_writes

PASSED = frozenset({"success", "neutral", "skipped"})
STUCK = frozenset({"cancelled", "failure"})
GATES = ("ci-ok",)
MOST = 5
GH_TIMEOUT_S = 120


def ran_a_step(job: dict) -> bool:
    """True when a step of the job started: it is in progress, or it ended with a conclusion other than skipped."""
    return any(isinstance(s, dict) and (s.get("status") == "in_progress"
                                        or s.get("conclusion") not in (None, "", "skipped"))
               for s in job.get("steps") or [])


def no_runner(job: dict) -> bool:
    """A finished job that did not pass and ran no step: GitHub canceled or failed it before a runner took it."""
    return job.get("status") == "completed" and job.get("conclusion") in STUCK and not ran_a_step(job)


def red(jobs: Iterable[dict]) -> List[dict]:
    return [j for j in jobs if j.get("status") == "completed" and j.get("conclusion") not in PASSED]


def why_not(jobs: List[dict], attempt: int, newer: Iterable[dict] = (), gates: Iterable[str] = GATES,
            most: int = MOST) -> str:
    """Why the run is not rerun, or "" to rerun its failed jobs: it is rerun when a job that did not pass ran no
    step and every other job that did not pass is a gate (ci-ok, which fails when a job it needs failed), at most
    most times (attempt counts from 1), and not when newer, the jobs of a newer run of the same workflow on the
    same branch and event, holds a job of the same name that was not skipped (that run covers it, and a rerun
    of this one would take its concurrency group). A job that ran a step and failed is never rerun."""
    if attempt > most:
        return f"attempt {attempt}: {most} reruns made"
    bad = red(jobs)
    stuck = [j.get("name") or "?" for j in bad if no_runner(j)]
    if not stuck:
        return "no job ended without a step run"
    gates = set(gates)
    ran = [j.get("name") or "?" for j in bad if not no_runner(j) and j.get("name") not in gates]
    if ran:
        return f"{', '.join(ran)} ran a step and did not pass"
    covered = sorted({j.get("name") for j in newer if j.get("name") in stuck and j.get("conclusion") != "skipped"})
    if covered:
        return f"a newer run holds {', '.join(covered)}"
    return ""


Run = Callable[[List[str]], subprocess.CompletedProcess]


def _gh(args: List[str]) -> subprocess.CompletedProcess:
    return subprocess.run(["gh", *args], capture_output=True, text=True, timeout=GH_TIMEOUT_S)


def _get(run: Run, path: str) -> dict:
    out = run(["api", "-X", "GET", path])
    if out.returncode != 0:
        raise RuntimeError(f"gh api {path} failed: {(out.stderr or '').strip()[:300]}")
    return json.loads(out.stdout or "{}")


def _jobs(run: Run, repo: str, run_id: int) -> List[dict]:
    data = _get(run, f"repos/{repo}/actions/runs/{run_id}/jobs?filter=latest&per_page=100")
    return [{"name": j.get("name"), "status": j.get("status"), "conclusion": j.get("conclusion"),
             "steps": [{"status": s.get("status"), "conclusion": s.get("conclusion")} for s in j.get("steps") or []]}
            for j in data.get("jobs") or []]


def main(env: Optional[dict] = None, run: Run = _gh) -> int:
    """Reads the finished run named by RUN_ID, ATTEMPT, REPO, WORKFLOW_ID, BRANCH and EVENT, and asks GitHub to
    rerun its failed jobs when why_not finds no reason against it; prints what it did."""
    env = os.environ if env is None else env
    repo, run_id, attempt = env["REPO"], int(env["RUN_ID"]), int(env.get("ATTEMPT") or 1)
    jobs = _jobs(run, repo, run_id)
    listed = _get(run, f"repos/{repo}/actions/workflows/{int(env['WORKFLOW_ID'])}/runs?branch="
                       f"{quote(env.get('BRANCH') or '', safe='')}&event={quote(env.get('EVENT') or '', safe='')}"
                       "&per_page=1").get("workflow_runs") or []
    newest = listed[0].get("id") if listed else None
    newer = _jobs(run, repo, newest) if isinstance(newest, int) and newest > run_id else []
    reason = why_not(jobs, attempt, newer)
    if reason:
        print(f"run {run_id} attempt {attempt} not rerun: {reason}")
        return 0
    stop_writes.check("rerun-no-runner rerun", repo=repo)
    out = run(["api", "-X", "POST", f"repos/{repo}/actions/runs/{run_id}/rerun-failed-jobs"])
    if out.returncode != 0:
        print(f"::warning::run {run_id} rerun refused: {(out.stderr or '').strip()[:300]}")
        return 0
    names = ", ".join(j.get("name") or "?" for j in red(jobs) if no_runner(j))
    print(f"run {run_id} attempt {attempt}: failed jobs rerun, no runner took {names}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
