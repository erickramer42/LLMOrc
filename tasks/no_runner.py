"""A finished job no runner took, and the rule the rerun workflow reads to rerun a run that failed on such jobs alone; it imports the standard library and this checkout's own modules only, the stop switch among them, so that workflow runs it from a bare checkout with no package installed."""

import json
import os
import re
import subprocess
import sys
from typing import Callable, Dict, Iterable, List, Optional
from urllib.parse import quote

from tasks import github_host, stop_writes

PASSED = frozenset({"success", "neutral", "skipped"})
STUCK = frozenset({"cancelled", "failure"})
GATES = ("ci-ok",)
MOST = 5
GH_TIMEOUT_S = 120
NOT_ACQUIRED = re.compile(r"(?i)\bnot acquired by runner\b")
CANCELED_BY = re.compile(r"(?i)\bcancell?ed by @?[\w-]")
Notes = Dict[object, Optional[List[str]]]


def ran_a_step(job: dict) -> bool:
    """True when a step of the job started: it is in progress, or it ended with a conclusion other than skipped."""
    return any(isinstance(s, dict) and (s.get("status") == "in_progress"
                                        or s.get("conclusion") not in (None, "", "skipped"))
               for s in job.get("steps") or [])


def unstarted(job: dict) -> bool:
    """A finished job that did not pass and ran no step: it ended before a runner ran it, for whatever reason."""
    return job.get("status") == "completed" and job.get("conclusion") in STUCK and not ran_a_step(job)


def untold(job: dict, notes: Optional[List[str]]) -> str:
    """Why the unstarted job is not known to be one no runner took, or "" when it is: no runner id, and its
    annotations (notes, None when they could not be read) hold GitHub's NOT_ACQUIRED text ("The job was not
    acquired by Runner of type hosted even after multiple attempts", on every core-macos job that got no runner
    on 2026-12-27 and 12-28) and no CANCELED_BY text ("The run was canceled by @name.", a person's cancel). A
    concurrency cancel ("Canceling since a higher priority waiting request ... exists") holds neither."""
    name = job.get("name") or "?"
    if job.get("runner_id"):
        return f"a runner took {name}"
    if notes is None:
        return f"the annotations of {name} could not be read"
    if any(CANCELED_BY.search(n) for n in notes):
        return f"a person canceled {name}"
    if not any(NOT_ACQUIRED.search(n) for n in notes):
        return f"no annotation of {name} says no runner took it"
    return ""


def red(jobs: Iterable[dict]) -> List[dict]:
    return [j for j in jobs if j.get("status") == "completed" and j.get("conclusion") not in PASSED]


def not_judged(jobs: Iterable[dict], gates: Iterable[str] = GATES) -> List[str]:
    """The names of the jobs no runner is known to have run, when they are the run's failure and nothing else is:
    every job that did not pass is unstarted or a gate (ci-ok, which fails when a job it needs failed) and at
    least one is unstarted; else []. The one rule the watchers read on any attempt (pr_ci's waiters, ci_line,
    main_ci): such a run is not judged, a job that ran a step and failed keeps it red, also beside one with no
    runner."""
    gates = set(gates)
    bad = red(jobs)
    if any(not unstarted(j) and j.get("name") not in gates for j in bad):
        return []
    return [j.get("name") or "?" for j in bad if unstarted(j)]


def why_not(jobs: List[dict], attempt: int, newer: Iterable[dict] = (), gates: Iterable[str] = GATES,
            most: int = MOST, notes: Optional[Notes] = None) -> str:
    """Why the run is not rerun, or "" to rerun its failed jobs: it is rerun when a job that did not pass ran no
    step, every such job is one no runner took by its annotations (notes, by job id; one missing is unread), and
    every other job that did not pass is a gate (ci-ok, which fails when a job it needs failed), at most most
    times (attempt counts from 1), and not when newer, the jobs of a newer run of the same workflow on the same
    branch and event, holds a job of the same name that was not skipped (that run covers it, and a rerun of
    this one would take its concurrency group). A job that ran a step and failed is never rerun."""
    if attempt > most:
        return f"attempt {attempt}: {most} reruns made"
    bad = red(jobs)
    stuck = [j.get("name") or "?" for j in bad if unstarted(j)]
    if not stuck:
        return "no job ended without a step run"
    gates = set(gates)
    ran = [j.get("name") or "?" for j in bad if not unstarted(j) and j.get("name") not in gates]
    if ran:
        return f"{', '.join(ran)} ran a step and did not pass"
    for j in bad:
        why = untold(j, (notes or {}).get(j.get("id"))) if unstarted(j) else ""
        if why:
            return why
    covered = sorted({j.get("name") for j in newer if j.get("name") in stuck and j.get("conclusion") != "skipped"})
    if covered:
        return f"a newer run holds {', '.join(covered)}"
    return ""


Run = Callable[[List[str]], subprocess.CompletedProcess]


def _gh(args: List[str]) -> subprocess.CompletedProcess:
    """gh against the server the workflow runs on (GITHUB_SERVER_URL), with that run's own token for it."""
    host = github_host.server_host(os.environ.get("GITHUB_SERVER_URL"))
    extra = {} if host == github_host.DEFAULT_HOST else {"env": github_host.gh_env(host, secret=os.environ.get("GH_TOKEN"))}
    return subprocess.run(["gh", *args], capture_output=True, text=True, timeout=GH_TIMEOUT_S, **extra)


def _get(run: Run, path: str):
    out = run(["api", "-X", "GET", path])
    if out.returncode != 0:
        raise RuntimeError(f"gh api {path} failed: {(out.stderr or '').strip()[:300]}")
    return json.loads(out.stdout or "{}")


def _jobs(run: Run, repo: str, run_id: int) -> List[dict]:
    data = _get(run, f"repos/{repo}/actions/runs/{run_id}/jobs?filter=latest&per_page=100")
    return [{"id": j.get("id"), "name": j.get("name"), "status": j.get("status"), "conclusion": j.get("conclusion"),
             "runner_id": j.get("runner_id"),
             "steps": [{"status": s.get("status"), "conclusion": s.get("conclusion")} for s in j.get("steps") or []]}
            for j in data.get("jobs") or []]


def _notes(run: Run, repo: str, job_id: object) -> Optional[List[str]]:
    """The messages of the job's check run annotations (an Actions job's id is its check run's), or None when
    they cannot be read."""
    if not isinstance(job_id, int):
        return None
    try:
        data = _get(run, f"repos/{repo}/check-runs/{job_id}/annotations?per_page=100")
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        return None
    if not isinstance(data, list):
        return None
    return [str(a.get("message") or "") for a in data if isinstance(a, dict)]


def main(env: Optional[dict] = None, run: Run = _gh) -> int:
    """Reads the finished run named by RUN_ID, ATTEMPT, REPO, WORKFLOW_ID, BRANCH and EVENT, and asks GitHub to
    rerun its failed jobs when why_not finds no reason against it; prints what it did. A read that fails, gh
    missing among them, leaves the run as it is."""
    env = os.environ if env is None else env
    repo, run_id, attempt = env["REPO"], int(env["RUN_ID"]), int(env.get("ATTEMPT") or 1)
    try:
        jobs = _jobs(run, repo, run_id)
        listed = _get(run, f"repos/{repo}/actions/workflows/{int(env['WORKFLOW_ID'])}/runs?branch="
                           f"{quote(env.get('BRANCH') or '', safe='')}&event={quote(env.get('EVENT') or '', safe='')}"
                           "&per_page=1").get("workflow_runs") or []
        newest = listed[0].get("id") if listed else None
        newer = _jobs(run, repo, newest) if isinstance(newest, int) and newest > run_id else []
    except (OSError, RuntimeError, ValueError, AttributeError, subprocess.SubprocessError) as exc:
        print(f"::warning::run {run_id} attempt {attempt} not rerun: it could not be read: {exc}")
        return 0
    notes = {j.get("id"): _notes(run, repo, j.get("id")) for j in red(jobs) if unstarted(j)}
    reason = why_not(jobs, attempt, newer, notes=notes)
    if reason:
        print(f"run {run_id} attempt {attempt} not rerun: {reason}")
        return 0
    stop_writes.check("rerun-no-runner rerun", repo=repo)
    out = run(["api", "-X", "POST", f"repos/{repo}/actions/runs/{run_id}/rerun-failed-jobs"])
    if out.returncode != 0:
        print(f"::warning::run {run_id} rerun refused: {(out.stderr or '').strip()[:300]}")
        return 0
    names = ", ".join(j.get("name") or "?" for j in red(jobs) if unstarted(j))
    print(f"run {run_id} attempt {attempt}: failed jobs rerun, no runner took {names}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
