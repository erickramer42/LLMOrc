"""One rerun of the failed jobs of a run that failed only on infrastructure (ADR-0082, ADR-0013): the decision and the one record, shared by every watcher of a project, that keeps it once; GitHub only through pr_github's client."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional

from agent_tools import ci
from tasks import pr_service, stop_writes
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


class Reran(dict):
    """The run ids rerun mapped to the attempt each was rerun at, kept in one file for pr_ci,
    main_ci and ci_line, so a run one of them reran is never rerun by another. Loaded with the
    file's entries and a seed (an older record); claim and release hold a lock on the file."""

    def __init__(self, where: Path, seed: Optional[dict] = None):
        super().__init__()
        self.where = where
        self.reload()
        before = dict(self)
        self._take(seed or {})
        if dict(self) != before:
            self._write()

    def _take(self, entries: dict) -> None:
        for key, value in entries.items():
            self[str(key)] = max(self.get(str(key), 0), int(value))

    def reload(self) -> None:
        try:
            got = json.loads(self.where.read_text(encoding="utf-8"))
            self._take(got if isinstance(got, dict) else {})
        except (OSError, ValueError, TypeError):
            pass

    def _write(self) -> None:
        for old in list(self)[:-KEPT]:
            del self[old]
        self.where.parent.mkdir(parents=True, exist_ok=True)
        part = self.where.with_name(self.where.name + ".part")
        part.write_text(json.dumps(dict(self), indent=2), encoding="utf-8", newline="\n")
        part.replace(self.where)

    def _locked(self):
        return pr_service.lock(self.where.with_name(self.where.name + ".lock"))

    def claim(self, runs: List[dict]) -> bool:
        """Records the runs with their attempts, saved before GitHub is asked; False, recording
        nothing, when one was recorded by any watcher or the file cannot be locked or written."""
        try:
            with self._locked():
                self.reload()
                if any(str(r["id"]) in self for r in runs):
                    return False
                for r in runs:
                    self[str(r["id"])] = _attempt(r)
                self._write()
                return True
        except (pr_service.Busy, OSError):
            return False

    def release(self, runs: List[dict]) -> None:
        """Takes back the runs whose rerun GitHub did not start."""
        try:
            with self._locked():
                self.reload()
                for r in runs:
                    self.pop(str(r["id"]), None)
                self._write()
        except (pr_service.Busy, OSError):
            pass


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


def _superseded(runs: List[dict], head: Optional[Callable[[], str]]) -> bool:
    """True when head names the branch's commit now and a run is of another, or
    head cannot be read."""
    if head is None:
        return False
    try:
        now = head()
    except TaskError:
        return True
    return any(r.get("head_sha") != now for r in runs)


def try_rerun(gh: GitHub, reran: Reran, newest: List[dict], now: Optional[datetime] = None,
              flake=None, head: Optional[Callable[[], str]] = None) -> str:
    """Reruns the failed jobs of each failed run once when every failed job is
    infra; STARTED when a rerun started, WAIT when it would but for a log GitHub
    has not yet made readable (the caller decides nothing yet), else "". A run is
    rerun at most once whatever its attempt: one past its first was rerun already,
    by a watcher or by hand, and each run id is claimed in the shared record before
    GitHub is asked, so a restart or another watcher never reruns it again. With
    head (the branch's commit, read from GitHub just before the claim), a run of
    any other commit is left as it is: a superseded commit's rerun would hold the
    branch's concurrency group and queue the newest push. A failure that is not
    infra is rerun the same way when flake (flake_rerun.Flake) finds every failed
    case flaky on main, and the flake's root-cause task goes once the rerun has
    started."""
    runs = failed(newest)
    if not runs or any(str(r["id"]) in reran or _attempt(r) > 1 for r in runs):
        return ""
    got = _verdict(gh, runs, now or _now())
    found = flake.check(runs) if flake is not None and got == "" else None
    if got != ci.INFRA and found is None:
        return got
    if _superseded(runs, head) or not reran.claim(runs):
        return ""
    started = []
    for r in runs:
        try:
            gh.rerun_failed(r["id"])
            started.append(r)
        except (TaskError, stop_writes.WritesStopped):
            pass
    if len(started) < len(runs):
        reran.release([r for r in runs if r not in started])
    if found is not None and started:
        flake.told(found)
    return STARTED if started else ""
