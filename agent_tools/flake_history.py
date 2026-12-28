"""A ctest case's or CI job's pass or fail on each recent commit of a branch, its first red, whether pull request CI runs it, and a drafted known-flakes line, through gh read-only (ADR-0060)."""

import datetime
import difflib
import re
from dataclasses import dataclass, field
from urllib.parse import quote

from agent_tools import ci
from tasks.pr_github import PASSED_CHECKS

DEFAULT_RUNS = 10
MAX_RUNS = 30
EXPIRY_DAYS = 7
PR_RUNS = 3
PASS, FAIL, SKIPPED, CANCELED, UNKNOWN = "pass", "fail", "skipped", "canceled", "unknown"
JOB, CASE = "job", "case"
ANY = "any"
LISTED = 15
_CANCELS = {"cancelled", "startup_failure"}


class FlakeError(Exception):
    """gh could not answer, or nothing at the branch carries the name."""


@dataclass
class Point:
    sha: str
    run: int
    created: str
    state: str
    jobs: list[str] = field(default_factory=list)


@dataclass
class PrCheck:
    job: str
    ran: int
    seen: int
    newest: int | None
    note: str

    @property
    def runs_it(self) -> bool:
        return self.ran > 0


@dataclass
class History:
    target: str
    kind: str
    branch: str
    workflow: str
    workflow_id: int
    points: list[Point]
    pr: list[PrCheck] = field(default_factory=list)
    near: list[str] = field(default_factory=list)


def base_name(name: str) -> str:
    """A matrix job's name without its leg: `win-coverage (ctest-1, 1/3)` is `win-coverage`."""
    return name.split(" (", 1)[0].strip()


def matches(name: str, target: str) -> bool:
    want = target.strip().lower()
    return want in (name.strip().lower(), base_name(name).lower())


def commits(runs: list[dict], count: int) -> dict[int, list[dict]]:
    """Each workflow's newest run per commit, newest commit first, `count` of them."""
    newest: dict[tuple, dict] = {}
    for run in runs:
        key = (run.get("workflow_id"), run.get("head_sha"))
        if run.get("status") == "completed" and (
                key not in newest or (run.get("created_at") or "") > (newest[key].get("created_at") or "")):
            newest[key] = run
    out: dict[int, list[dict]] = {}
    for (flow, _), run in newest.items():
        out.setdefault(flow, []).append(run)
    return {flow: sorted(rs, key=lambda r: r.get("created_at") or "", reverse=True)[:count]
            for flow, rs in out.items()}


def job_state(conclusions: list[str | None]) -> str:
    """One commit's state of the jobs that match: any red is a fail, then a cancel, then
    all skipped, else a pass."""
    done = [c for c in conclusions if c]
    if not done:
        return UNKNOWN
    if any(c not in PASSED_CHECKS and c not in _CANCELS for c in done):
        return FAIL
    if any(c in _CANCELS for c in done):
        return CANCELED
    return SKIPPED if all(c == "skipped" for c in done) else PASS


def _runs(gh: ci.Gh, branch: str) -> list[dict]:
    path = f"actions/runs?branch={quote(branch, safe='')}&event=push&status=completed&per_page=100"
    return (gh.json(path) or {}).get("workflow_runs") or []


def _jobs(gh: ci.Gh, run: dict, cache: dict) -> list[dict]:
    key = int(run["id"])
    if key not in cache:
        cache[key] = (gh.json(f"actions/runs/{key}/jobs?per_page=100") or {}).get("jobs") or []
    return cache[key]


def _point(run: dict, state: str, jobs: list[str]) -> Point:
    return Point(run.get("head_sha") or "", int(run["id"]), run.get("created_at") or "", state, jobs)


def job_points(gh: ci.Gh, runs: list[dict], target: str, cache: dict) -> list[Point]:
    out = []
    for run in runs:
        hit = [j for j in _jobs(gh, run, cache) if matches(j.get("name") or "", target)]
        failed = [j["name"] for j in hit if job_state([j.get("conclusion")]) == FAIL]
        out.append(_point(run, job_state([j.get("conclusion") for j in hit]), failed))
    return out


def _case_state(jobs: list[ci.Job], case: str, unread: int = 0) -> tuple[str, list[str]]:
    hit = [j.name for j in jobs if case in j.tests]
    if hit:
        return FAIL, hit
    if unread or any(j.line.startswith(ci.NO_LOGS) for j in jobs):
        return UNKNOWN, []
    return PASS, []


def case_points(gh: ci.Gh, runs: list[dict], case: str) -> list[Point]:
    out = []
    for run in runs:
        if run.get("conclusion") in PASSED_CHECKS:
            out.append(_point(run, PASS, []))
        elif run.get("conclusion") in _CANCELS:
            out.append(_point(run, CANCELED, []))
        else:
            jobs, unread = ci.run_jobs(gh, run)
            state, names = _case_state(jobs, case, unread)
            out.append(_point(run, state, names))
    return out


def pr_checks(gh: ci.Gh, workflow_id: int, names: list[str], cache: dict) -> list[PrCheck]:
    path = (f"actions/workflows/{int(workflow_id)}/runs?event=pull_request&status=completed"
            f"&per_page={PR_RUNS}")
    runs = (gh.json(path) or {}).get("workflow_runs") or []
    out = []
    for name in names:
        ran, newest = 0, None
        for run in runs:
            hit = [j for j in _jobs(gh, run, cache) if matches(j.get("name") or "", name)]
            if any(j.get("conclusion") != "skipped" for j in hit):
                ran, newest = ran + 1, newest or int(run["id"])
        out.append(PrCheck(name, ran, len(runs), newest, _pr_note(name, ran, len(runs))))
    return out


def _pr_note(name: str, ran: int, seen: int) -> str:
    if not seen:
        return f"no completed pull request run of this workflow to read {name} in"
    if ran:
        return f"pull request CI runs {name} (in {ran} of its last {seen} runs)"
    return (f"pull request CI never runs {name} (skipped or absent in its last {seen} runs): "
            "a pull request cannot show it red, only the branch can")


def find(gh: ci.Gh, target: str, branch: str, count: int, kind: str = "auto") -> History:
    flows = commits(_runs(gh, branch), count)
    if not flows:
        raise FlakeError(f"no completed push run on {branch}: name the branch with --branch")
    cache: dict = {}
    names = {int(r["workflow_id"]): r.get("name") or str(f) for f, rs in flows.items() for r in rs[:1]}
    if kind != CASE:
        for flow, runs in sorted(flows.items(), key=lambda kv: names[kv[0]]):
            if any(matches(j.get("name") or "", target) for j in _jobs(gh, runs[0], cache)):
                hist = History(target, JOB, branch, names[flow], flow, job_points(gh, runs, target, cache))
                hist.pr = pr_checks(gh, flow, [target], cache)
                return hist
    if kind == JOB:
        raise FlakeError(f"no job named {target} in the newest run of any workflow on {branch}: "
                         "pass a job's name or its name without the matrix leg")
    read = []
    for flow, runs in sorted(flows.items(), key=lambda kv: names[kv[0]]):
        points = case_points(gh, runs, target)
        failed = sorted({n for p in points for n in p.jobs})
        if failed:
            hist = History(target, CASE, branch, names[flow], flow, points)
            hist.pr = pr_checks(gh, flow, list(dict.fromkeys(base_name(n) for n in failed)), cache)
            return hist
        read.append(points)
    return History(target, CASE, branch, ANY, 0, merged(read, count), near=near_jobs(gh, flows, target, cache))


def merged(per_flow: list[list[Point]], count: int) -> list[Point]:
    """One point per commit across the workflows: unknown when any run is unread, canceled when all were, else a pass."""
    by_sha: dict[str, list[Point]] = {}
    for points in per_flow:
        for p in points:
            by_sha.setdefault(p.sha, []).append(p)
    out = []
    for sha, points in by_sha.items():
        seen = {p.state for p in points}
        state = UNKNOWN if UNKNOWN in seen else CANCELED if seen == {CANCELED} else PASS
        newest = max(points, key=lambda p: p.created)
        out.append(Point(sha, newest.run, newest.created, state))
    return sorted(out, key=lambda p: p.created, reverse=True)[:count]


def near_jobs(gh: ci.Gh, flows: dict[int, list[dict]], target: str, cache: dict) -> list[str]:
    """Up to three job names, without their matrix legs, close to the target: a misspelled job reads as a clean case."""
    jobs = {base_name(j.get("name") or "") for runs in flows.values() for j in _jobs(gh, runs[0], cache)} - {""}
    lower = {name.lower(): name for name in sorted(jobs)}
    return [lower[n] for n in difflib.get_close_matches(target.strip().lower(), list(lower), n=3, cutoff=0.6)]


@dataclass
class FailedCase:
    case: str
    commits: int
    jobs: list[str]


def failed_cases(gh: ci.Gh, branch: str, count: int) -> tuple[list[FailedCase], int, int]:
    """Every ctest case a failed job's log names in each workflow's last `count` commits, most commits first, the
    commits read, and the red runs with a failed job's log unread (past the read cap or gone), whose cases are unknown."""
    flows = commits(_runs(gh, branch), count)
    if not flows:
        raise FlakeError(f"no completed push run on {branch}: name the branch with --branch")
    hits: dict[str, tuple[set, set]] = {}
    shas = set()
    unread_runs = 0
    for runs in flows.values():
        for run in runs:
            shas.add(run.get("head_sha") or "")
            if run.get("conclusion") in PASSED_CHECKS or run.get("conclusion") in _CANCELS:
                continue
            jobs, unread = ci.run_jobs(gh, run)
            if unread or any(j.line.startswith(ci.NO_LOGS) for j in jobs):
                unread_runs += 1
            for job in jobs:
                for case in job.tests:
                    where, legs = hits.setdefault(case, (set(), set()))
                    where.add(run.get("head_sha") or "")
                    legs.add(base_name(job.name))
    rows = [FailedCase(case, len(where), sorted(legs)) for case, (where, legs) in hits.items()]
    return sorted(rows, key=lambda r: (-r.commits, r.case)), len(shas), unread_runs


def describe_failed(rows: list[FailedCase], read: int, branch: str, unread_runs: int = 0) -> list[str]:
    head = f"flake-history on {branch}: {len(rows)} ctest cases failed in a job log of the last {read} commits"
    if unread_runs:
        head += f", {unread_runs} red runs with a failed job's log unread"
    out = [head + ", most first"]
    out += [f"  {r.case}: red on {r.commits} of {read} commits ({', '.join(r.jobs[:2])})" for r in rows[:LISTED]]
    if len(rows) > LISTED:
        out.append(f"... {len(rows) - LISTED} more: --json lists all")
    if unread_runs:
        out.append(f"not a clean window: the cases of {unread_runs} red runs are unknown (a log past the read cap "
                   "or no longer kept)")
    if rows:
        out.append("pass one case for its per-commit history and a drafted flake line")
    return out


def first_red(points: list[Point]) -> Point | None:
    """The oldest red commit in the window."""
    return next((p for p in reversed(points) if p.state == FAIL), None)


def shape(points: list[Point]) -> str:
    red = first_red(points)
    if red is None:
        return "no red in the window"
    at = points.index(red)
    newer = points[:at]
    if any(p.state == PASS for p in newer):
        out = "intermittent: it passes on a later commit after the first red"
    elif any(p.state == FAIL for p in newer):
        out = "red on every decided commit since the first red"
    else:
        out = "red once, on the newest decided commit"
    unread = sum(p.state == UNKNOWN for p in points[at + 1:])
    return out + (f"; {unread} older commits unread, so it may be older" if unread else "")


def counts(points: list[Point]) -> dict[str, int]:
    out: dict[str, int] = {}
    for p in points:
        out[p.state] = out.get(p.state, 0) + 1
    return out


def draft(hist: History, today: datetime.date) -> str | None:
    """One line in the Havne file's format: case, added, expiry, root-cause note."""
    red = first_red(hist.points)
    if hist.kind != CASE or red is None:
        return None
    where = f" in {red.jobs[0]}" if red.jobs else ""
    note = f"red on {hist.branch} since {red.sha[:8]}{where}; root cause not named yet"
    expiry = today + datetime.timedelta(days=EXPIRY_DAYS)
    return f"{hist.target} {today.isoformat()} {expiry.isoformat()} {note}"


def _day(created: str) -> str:
    match = re.match(r"\d{4}-(\d\d-\d\d)T(\d\d:\d\d)", created)
    return f"{match.group(1)} {match.group(2)}Z" if match else "?"


def describe(hist: History, today: datetime.date) -> list[str]:
    n = len(hist.points)
    found = counts(hist.points)
    tally = ", ".join(f"{found[s]} {s}" for s in (FAIL, PASS, SKIPPED, CANCELED, UNKNOWN) if s in found)
    out = [f"flake-history {hist.target} ({hist.kind}) on {hist.branch}, workflow {hist.workflow}: "
           f"{tally} of the last {n} commits, newest first"]
    for p in hist.points:
        extra = f"  {', '.join(p.jobs[:2])}" if p.jobs else ""
        out.append(f"  {p.sha[:8]} {_day(p.created)} {p.state}  run {p.run}{extra}")
    red = first_red(hist.points)
    out.append("first red: " + (f"{red.sha[:8]} {_day(red.created)}, run {red.run}" if red else "none")
               + f"; {shape(hist.points)}")
    if hist.kind == CASE:
        out.append("pass here: the run was green, or no failed job's ctest log names the case")
    if hist.workflow == ANY:
        out.append(f"no job is named {hist.target} either" + (
            f"; nearest job names: {', '.join(hist.near)}" if hist.near else
            ": a misspelled job name reads here as a clean case"))
    out.extend(f"PR CI: {c.note}" for c in hist.pr)
    line = draft(hist, today)
    if line:
        out.append(f"draft for scripts/known-flakes.txt (not written; name the root cause): {line}")
    elif hist.kind == JOB:
        out.append("no draft: known-flakes.txt lists ctest cases; pass a case that failed in this job")
    return out


def as_json(hist: History, today: datetime.date) -> dict:
    red = first_red(hist.points)
    return {"target": hist.target, "kind": hist.kind, "branch": hist.branch,
            "workflow": hist.workflow, "counts": counts(hist.points), "shape": shape(hist.points),
            "first_red": None if red is None else {"sha": red.sha, "run": red.run, "created": red.created},
            "commits": [{"sha": p.sha, "run": p.run, "created": p.created, "state": p.state,
                         "jobs": p.jobs} for p in hist.points],
            "pr_ci": [{"job": c.job, "runs_it": c.runs_it, "ran": c.ran, "seen": c.seen,
                       "newest_run": c.newest} for c in hist.pr],
            "draft": draft(hist, today), "near_jobs": hist.near}
