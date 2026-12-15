"""One rerun of the failed jobs of a run that failed only on infrastructure (ADR-0082, ADR-0013): the decision and the record that keeps it once; GitHub only through pr_github's client."""

from typing import Callable, Dict, List, Optional

from agent_tools import ci
from tasks import stop_writes
from tasks.board import TaskError
from tasks.pr_github import PASSED_CHECKS, GitHub

NOTE = "after one infra rerun"
KEPT = 200
MAX_JOBS = 20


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


def _all_infra(gh: GitHub, runs: List[dict]) -> bool:
    """Every failed job of the runs is infra or the roll-up of failed jobs, one at least infra;
    a log that cannot be read, a failed run with no failed job and a canceled run are not."""
    jobs = []
    for r in runs:
        if r.get("conclusion") == "cancelled":
            return False
        try:
            jobs += gh.red_jobs(r["id"])
        except TaskError:
            return False
    if not jobs or len(jobs) > MAX_JOBS:
        return False
    names = [j.get("name") or "?" for j in jobs]
    kinds = []
    for job in jobs:
        text = None
        if "id" in job and job.get("conclusion") not in ci.INFRA_CONCLUSIONS:
            try:
                text = gh.job_log(job["id"])
            except TaskError:
                pass
        kinds.append(ci.read_kind(job, text, [n for n in names if n != job.get("name")]))
    return set(kinds) <= {ci.INFRA, ci.ROLLUP} and ci.INFRA in kinds


def try_rerun(gh: GitHub, reran: Dict[str, int], newest: List[dict], save: Callable[[], None]) -> bool:
    """Reruns the failed jobs of each failed run once when every failed job is
    infra; True when a rerun started. Each run id is recorded with its attempt
    and saved before GitHub is asked, so a restart never reruns a run twice."""
    runs = failed(newest)
    if not runs or any(str(r["id"]) in reran for r in runs) or not _all_infra(gh, runs):
        return False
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
    return bool(started)
