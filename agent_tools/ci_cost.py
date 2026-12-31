"""A pull request's CI cost: runner minutes, queue wait, wasted and red runs, review rounds and time to merge-ready, through gh GET only (ADR-0148); the rest is pure."""

import math
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import quote

from agent_tools import ci
from tasks import github_host
from tasks.pr_github import PASSED_CHECKS, newest_workflow_runs, pull_request_runs

WORST = 5
JOB_LINES = 4
DEFAULT_LIMIT = 20
MAX_LIMIT = 100
RUN_PAGES = 5
BEFORE = timedelta(days=1)
CANCELLED = "cancelled"


def stamp(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text.replace("Z", "+00:00")) if text else None


def gap(start: str | None, end: str | None) -> int:
    a, b = stamp(start), stamp(end)
    return max(0, round((b - a).total_seconds())) if a and b else 0


def minutes(seconds: float) -> int:
    return math.ceil(seconds / 60)


def span(seconds: float | None) -> str:
    if seconds is None:
        return "none"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60:02d}s"
    return f"{seconds // 3600}h {seconds % 3600 // 60:02d}m"


def number(value: float) -> str:
    return str(int(value)) if value == int(value) else f"{value:.1f}"


@dataclass
class JobCost:
    name: str
    conclusion: str
    runtime_s: int
    billable_ms: int
    queue_s: int
    failed: bool
    step: str | None

    @property
    def runtime_min(self) -> int:
        return minutes(self.runtime_s)

    @property
    def billable_min(self) -> int:
        return minutes(self.billable_ms / 1000)


@dataclass
class RunCost:
    id: int
    workflow: str
    head: str
    event: str
    conclusion: str
    created_at: str
    superseded: bool
    jobs: list[JobCost] = field(default_factory=list)

    @property
    def runtime_min(self) -> int:
        return sum(j.runtime_min for j in self.jobs)

    @property
    def billable_min(self) -> int:
        return sum(j.billable_min for j in self.jobs)

    @property
    def queue_s(self) -> int:
        return max((j.queue_s for j in self.jobs), default=0)

    @property
    def cancelled(self) -> bool:
        return self.conclusion == CANCELLED

    @property
    def red(self) -> bool:
        return self.conclusion not in PASSED_CHECKS | {CANCELLED, "in_progress", "queued", "?"}

    @property
    def red_job(self) -> JobCost | None:
        return next((j for j in self.jobs if j.failed), None)


@dataclass
class Cost:
    number: int
    state: str
    branch: str
    head: str
    merged: bool
    runs: list[RunCost]
    first_push: str
    reviews: int = 0
    first_review: str | None = None
    rounds: int = 0
    ready_at: str | None = None
    ready_note: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def billable_min(self) -> int:
        return sum(r.billable_min for r in self.runs)

    @property
    def runtime_min(self) -> int:
        return sum(r.runtime_min for r in self.runs)

    @property
    def queue_total_s(self) -> int:
        return sum(r.queue_s for r in self.runs)

    @property
    def queue_max_s(self) -> int:
        return max((r.queue_s for r in self.runs), default=0)

    @property
    def cancelled(self) -> list[RunCost]:
        return [r for r in self.runs if r.cancelled]

    @property
    def superseded(self) -> list[RunCost]:
        return [r for r in self.runs if r.superseded]

    @property
    def red(self) -> list[RunCost]:
        return [r for r in self.runs if r.red]

    @property
    def to_ready_s(self) -> int | None:
        return gap(self.first_push, self.ready_at) if self.ready_at else None


def listed(gh: ci.Gh, path: str, key: str | None = None, pages: int = 100) -> list[dict]:
    out = []
    for page in range(1, pages + 1):
        data = gh.json(f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}") or ([] if key is None else {})
        got = (data if key is None else data.get(key)) or []
        out += got
        if len(got) < 100:
            break
    return out


def branch_runs(gh: ci.Gh, pull: dict, shas: set[str]) -> list[dict]:
    """The branch's workflow runs that list the pull request or ran one of its commits."""
    floor = stamp(pull["created_at"]) - BEFORE
    out = []
    for page in range(1, RUN_PAGES + 1):
        got = (gh.json(f"actions/runs?branch={quote(pull['head']['ref'], safe='')}&per_page=100&page={page}")
               or {}).get("workflow_runs") or []
        out += got
        if len(got) < 100 or min(stamp(r["created_at"]) for r in got) < floor:
            break
    return [r for r in out if pull["number"] in [p.get("number") for p in r.get("pull_requests") or []]
            or r.get("head_sha") in shas]


def run_cost(gh: ci.Gh, run: dict, final: str) -> RunCost:
    rid = int(run["id"])
    jobs = listed(gh, f"actions/runs/{rid}/jobs?filter=all", "jobs")
    timing = gh.json(f"actions/runs/{rid}/timing", missing=True) or {}
    billed = {jr.get("job_id"): jr.get("duration_ms") or 0
              for part in (timing.get("billable") or {}).values() for jr in part.get("job_runs") or []}
    costs = []
    for job in jobs:
        failed = ci.failing(job) and job.get("conclusion") != CANCELLED
        costs.append(JobCost(job.get("name") or "?", job.get("conclusion") or job.get("status") or "?",
                             gap(job.get("started_at"), job.get("completed_at")), billed.get(job.get("id"), 0),
                             gap(job.get("created_at"), job.get("started_at") or job.get("completed_at")),
                             failed, ci.failed_step(job) if failed else None))
    conclusion = (run.get("conclusion") if run.get("status") == "completed" else run.get("status")) or "?"
    return RunCost(rid, run.get("name") or str(run.get("workflow_id")), run.get("head_sha") or "",
                   run.get("event") or "?", conclusion, run["created_at"], run.get("head_sha") != final, costs)


def merge_ready(raw: list[dict], head: str, hold: str | None) -> tuple[str | None, str]:
    """When every workflow's newest run at the head had passed, or why that is not so."""
    if hold:
        return None, f"held: {hold}"
    kept, _ = pull_request_runs([r for r in raw if r.get("head_sha") == head])
    newest = list(newest_workflow_runs(kept).values())
    if not newest:
        return None, "no workflow run at the head"
    for run in newest:
        if run.get("status") != "completed":
            return None, f"{run.get('name')} is {run.get('status')} at the head"
        if run.get("conclusion") not in PASSED_CHECKS:
            return None, f"{run.get('name')} is {run.get('conclusion')} at the head"
    return max(r.get("updated_at") or "" for r in newest), ""


def rounds(runs: list[RunCost], first_review: str | None) -> int:
    first = {}
    for run in runs:
        first[run.head] = min(run.created_at, first.get(run.head, run.created_at))
    return sum(1 for seen in first.values() if first_review and seen > first_review)


def read(gh: ci.Gh, pull: dict, hold: str | None = None) -> Cost:
    n, head = int(pull["number"]), pull["head"]["sha"]
    shas = {c["sha"] for c in listed(gh, f"pulls/{n}/commits")}
    raw = branch_runs(gh, pull, shas | {head})
    runs = sorted((run_cost(gh, r, head) for r in raw), key=lambda r: (r.created_at, r.id))
    seen = [x["submitted_at"] for x in listed(gh, f"pulls/{n}/reviews")
            if x.get("submitted_at") and x.get("state") != "PENDING"]
    first_review = min(seen, default=None)
    ready_at, note = merge_ready(raw, head, hold)
    return Cost(n, pull.get("state") or "?", pull["head"]["ref"], head, bool(pull.get("merged_at")), runs,
                min([pull["created_at"]] + [r.created_at for r in runs]), len(seen), first_review,
                rounds(runs, first_review), ready_at, note)


def merged_since(gh: ci.Gh, since: str, limit: int) -> tuple[list[dict], bool]:
    """The pull requests merged since the local date, newest update first, and whether more were left."""
    try:
        floor = datetime.strptime(since, "%Y-%m-%d").astimezone()
    except ValueError:
        raise ci.CiError(f"--since {since!r} is not a date; pass YYYY-MM-DD") from None
    out, page = [], 1
    while True:
        got = gh.json(f"pulls?state=closed&sort=updated&direction=desc&per_page=100&page={page}") or []
        for pull in got:
            if stamp(pull["updated_at"]) < floor:
                return out, False
            if pull.get("merged_at") and stamp(pull["merged_at"]) >= floor:
                if len(out) == limit:
                    return out, True
                out.append(pull)
        if len(got) < 100:
            return out, False
        page += 1


def target_pull(ghs: list[ci.Gh], text: str, host: str = github_host.DEFAULT_HOST) -> tuple[ci.Gh, dict, list[str]]:
    tgt = ci.target(text, host)
    if tgt.sha:
        raise ci.CiError("ci-cost reads a pull request, not a commit; pass its number, URL or a run's id")
    gh, pull, notes, _ = ci.locate(ghs, tgt)
    return gh, pull, notes


def rollup(costs: list[Cost]) -> dict:
    def med(values):
        values = [v for v in values if v is not None]
        return statistics.median(values) if values else None
    return {"pulls": len(costs),
            "median": {"billable_min": med(c.billable_min for c in costs),
                       "runtime_min": med(c.runtime_min for c in costs),
                       "queue_total_s": med(c.queue_total_s for c in costs),
                       "cancelled_runs": med(len(c.cancelled) for c in costs),
                       "superseded_runs": med(len(c.superseded) for c in costs),
                       "red_runs": med(len(c.red) for c in costs),
                       "review_rounds": med(c.rounds for c in costs),
                       "to_ready_s": med(c.to_ready_s for c in costs)},
            "worst_minutes": [c.number for c in sorted(
                costs, key=lambda c: (c.billable_min, c.runtime_min), reverse=True)[:WORST]],
            "worst_to_ready": [c.number for c in sorted(
                (c for c in costs if c.to_ready_s is not None), key=lambda c: c.to_ready_s,
                reverse=True)[:WORST]]}


def _red_line(run: RunCost) -> str:
    job = run.red_job
    where = f"job {job.name}, step {job.step or '?'}" if job else "no failed job listed"
    return (f"  red: run {run.id} {run.workflow} {run.conclusion} at {run.head[:8]}"
            f"{' (superseded)' if run.superseded else ''}: {where}")


def _workflows(runs: list[RunCost]) -> list[str]:
    out = []
    for name in sorted({r.workflow for r in runs}):
        mine = [r for r in runs if r.workflow == name]
        out.append(f"  {name}: {len(mine)} runs, {sum(r.billable_min for r in mine)} billable min, "
                   f"{sum(r.runtime_min for r in mine)} runtime min")
        jobs = {}
        for run in mine:
            for job in run.jobs:
                row = jobs.setdefault(job.name, [0, 0, 0])
                row[0] += 1
                row[1] += job.billable_min
                row[2] += job.runtime_min
        top = sorted(jobs.items(), key=lambda kv: (-kv[1][1], -kv[1][2], kv[0]))[:JOB_LINES]
        out.extend(f"    {job}: {n} runs, {b} billable min, {m} runtime min" for job, (n, b, m) in top)
        if len(jobs) > len(top):
            out.append(f"    ... {len(jobs) - len(top)} more jobs; --json has them all")
    return out


def describe(cost: Cost) -> list[str]:
    where = "merged" if cost.merged else cost.state
    out = [f"ci-cost #{cost.number} ({where}) {cost.branch} at {cost.head[:12]}: {len(cost.runs)} runs, "
           f"{cost.billable_min} billable min, {cost.runtime_min} runtime min"]
    out.extend(f"({note})" for note in cost.notes)
    out += _workflows(cost.runs)
    out.append(f"queue wait: {span(cost.queue_total_s)} over the runs, longest {span(cost.queue_max_s)}")
    out.append(f"cancelled: {len(cost.cancelled)} runs, {sum(r.runtime_min for r in cost.cancelled)} runtime min; "
               f"superseded (not at the head): {len(cost.superseded)} runs, "
               f"{sum(r.runtime_min for r in cost.superseded)} runtime min")
    out.append(f"red: {len(cost.red)} runs")
    out.extend(_red_line(r) for r in cost.red)
    out.append(f"reviews: {cost.reviews}, {cost.rounds} pushes after the first")
    if cost.ready_at:
        out.append(f"merge-ready {cost.ready_at}, {span(cost.to_ready_s)} after the first push {cost.first_push}")
    else:
        out.append(f"not merge-ready: {cost.ready_note}")
    return out


def _roll_line(roll: dict) -> str:
    m = roll["median"]
    return (f"median: {number(m['billable_min'])} billable min, {number(m['runtime_min'])} runtime min, "
            f"queue {span(m['queue_total_s'])}, {number(m['cancelled_runs'])} cancelled, "
            f"{number(m['superseded_runs'])} superseded, {number(m['red_runs'])} red, "
            f"{number(m['review_rounds'])} review rounds, merge-ready "
            f"{span(m['to_ready_s'])} after the first push")


def describe_summary(costs: list[Cost], since: str, truncated: bool, repo: str) -> list[str]:
    roll = rollup(costs)
    more = f"; the newest {len(costs)} only, raise --limit for more" if truncated else ""
    out = [f"ci-cost {repo} since {since}: {roll['pulls']} merged pull requests{more}"]
    if not costs:
        return out
    out.append(_roll_line(roll))
    by = {c.number: c for c in costs}
    out.append(f"worst {WORST} by billable then runtime minutes:")
    out.extend(f"  #{n} {by[n].branch}: {by[n].billable_min} billable min, {by[n].runtime_min} runtime min, "
               f"{len(by[n].red)} red, {by[n].rounds} rounds" for n in roll["worst_minutes"])
    out.append(f"worst {WORST} by time from the first push to merge-ready:")
    out.extend(f"  #{n} {by[n].branch}: {span(by[n].to_ready_s)}, {len(by[n].runs)} runs, "
               f"{by[n].rounds} rounds" for n in roll["worst_to_ready"])
    return out


def _job_json(job: JobCost) -> dict:
    return {"name": job.name, "conclusion": job.conclusion, "runtime_s": job.runtime_s,
            "billable_min": job.billable_min, "queue_s": job.queue_s, "step": job.step}


def as_json(cost: Cost) -> dict:
    return {"pull": cost.number, "state": cost.state, "merged": cost.merged, "branch": cost.branch,
            "head": cost.head, "notes": cost.notes, "billable_min": cost.billable_min,
            "runtime_min": cost.runtime_min,
            "queue": {"total_s": cost.queue_total_s, "max_s": cost.queue_max_s},
            "runs": [{"id": r.id, "workflow": r.workflow, "head": r.head, "event": r.event,
                      "conclusion": r.conclusion, "created_at": r.created_at, "superseded": r.superseded,
                      "billable_min": r.billable_min, "runtime_min": r.runtime_min, "queue_s": r.queue_s,
                      "jobs": [_job_json(j) for j in r.jobs]} for r in cost.runs],
            "cancelled": {"runs": [r.id for r in cost.cancelled],
                          "runtime_min": sum(r.runtime_min for r in cost.cancelled)},
            "superseded": {"runs": [r.id for r in cost.superseded],
                           "runtime_min": sum(r.runtime_min for r in cost.superseded)},
            "red": [{"run": r.id, "workflow": r.workflow, "head": r.head, "superseded": r.superseded,
                     "job": r.red_job.name if r.red_job else None,
                     "step": r.red_job.step if r.red_job else None} for r in cost.red],
            "reviews": cost.reviews, "first_review": cost.first_review, "rounds": cost.rounds,
            "first_push": cost.first_push, "merge_ready_at": cost.ready_at,
            "to_ready_s": cost.to_ready_s, "not_ready": cost.ready_note or None}


def brief(cost: Cost) -> dict:
    return {"pull": cost.number, "branch": cost.branch, "runs": len(cost.runs),
            "billable_min": cost.billable_min, "runtime_min": cost.runtime_min,
            "queue_total_s": cost.queue_total_s, "cancelled": len(cost.cancelled),
            "superseded": len(cost.superseded), "red": len(cost.red), "rounds": cost.rounds,
            "to_ready_s": cost.to_ready_s}


def summary_json(costs: list[Cost], since: str, truncated: bool, repo: str) -> dict:
    return {"repo": repo, "since": since, "truncated": truncated, "summary": rollup(costs),
            "pulls": [brief(c) for c in costs]}
