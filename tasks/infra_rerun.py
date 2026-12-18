"""One rerun of the failed jobs of a run that failed only on infrastructure (ADR-0082, ADR-0013): the decision and the record that keeps it once; GitHub only through pr_github's client."""

from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional

from agent_tools import ci
from tasks import stop_writes
from tasks.board import TaskError
from tasks.pr_github import PASSED_CHECKS, GitHub

NOTE = "after one infra rerun"
KEPT = 200
MAX_JOBS = 20
STARTED, WAIT = "started", "wait"
LOG_GRACE = timedelta(minutes=10)
UNREAD = "unread"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _fresh(job: dict, now: datetime) -> bool:
    try:
        done = datetime.fromisoformat(str(job.get("completed_at")).replace("Z", "+00:00"))
    except ValueError:
        return False
    return now - done < LOG_GRACE


class Cached:
    """A GitHub client that reads each job's log once, an unreadable one as None."""

    def __init__(self, gh: GitHub):
        self._gh, self._logs = gh, {}

    def __getattr__(self, name):
        return getattr(self._gh, name)

    def job_log(self, job_id: int) -> Optional[str]:
        if job_id not in self._logs:
            try:
                self._logs[job_id] = self._gh.job_log(job_id)
            except TaskError:
                self._logs[job_id] = None
        return self._logs[job_id]


def failed(newest: List[dict]) -> List[dict]:
    return [r for r in newest if r.get("conclusion") not in PASSED_CHECKS]


def _attempt(run: dict) -> int:
    return int(run.get("run_attempt") or 1)


def waiting(reran: Dict[str, int], newest: List[dict]) -> bool:
    """True while a run that was rerun still shows the attempt it was rerun at,
    which is the failure being rerun, not its result."""
    return any(str(r.get("id")) in reran and _attempt(r) <= reran[str(r["id"])] for r in newest)


def after(reran: Dict[str, int], newest: List[dict]) -> bool:
    return any(str(r.get("id")) in reran for r in newest)


def _verdict(gh: GitHub, runs: List[dict], now: datetime) -> str:
    """INFRA when every failed job of the runs is infra or the roll-up of failed jobs, one at
    least infra; WAIT when that holds but for logs not yet readable of jobs finished within
    LOG_GRACE; else "". A log that cannot be read later, a failed run with no failed job and a
    canceled run are not infra."""
    jobs = []
    for r in runs:
        if r.get("conclusion") == "cancelled":
            return ""
        try:
            jobs += gh.red_jobs(r["id"])
        except TaskError:
            return ""
    if not jobs or len(jobs) > MAX_JOBS:
        return ""
    names = [j.get("name") or "?" for j in jobs]
    kinds = []
    for job in jobs:
        text = None
        if "id" in job and job.get("conclusion") not in ci.INFRA_CONCLUSIONS:
            try:
                text = gh.job_log(job["id"])
            except TaskError:
                pass
        kind = ci.read_kind(job, text, [n for n in names if n != job.get("name")])
        kinds.append(UNREAD if kind == ci.OTHER and not text and _fresh(job, now) else kind)
    if not set(kinds) <= {ci.INFRA, ci.ROLLUP, UNREAD} or ci.INFRA not in kinds:
        return ""
    return WAIT if UNREAD in kinds else ci.INFRA


def try_rerun(gh: GitHub, reran: Dict[str, int], newest: List[dict], save: Callable[[], None],
              now: Optional[datetime] = None) -> str:
    """Reruns the failed jobs of each failed run once when every failed job is
    infra; STARTED when a rerun started, WAIT when it would but for a log GitHub
    has not yet made readable (the caller decides nothing yet), else "". Each run
    id is recorded with its attempt and saved before GitHub is asked, so a restart
    never reruns a run twice."""
    runs = failed(newest)
    if not runs or any(str(r["id"]) in reran for r in runs):
        return ""
    got = _verdict(gh, runs, now or _now())
    if got != ci.INFRA:
        return got
    for r in runs:
        reran[str(r["id"])] = _attempt(r)
    for old in list(reran)[:-KEPT]:
        del reran[old]
    save()
    started = []
    for r in runs:
        try:
            gh.rerun_failed(r["id"])
            started.append(r)
        except (TaskError, stop_writes.WritesStopped):
            del reran[str(r["id"])]
    if len(started) < len(runs):
        save()
    return STARTED if started else ""
