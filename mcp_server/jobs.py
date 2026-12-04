"""The review queue: one worker thread runs debates one at a time, since
they share one GPU (ADR-0003), with every job kept in SQLite (ADR-0009)."""

import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import debate
from adjudication import JUDGE_VERSION
from config import MODELS, ROLE_PROVIDERS
from mcp_server.job_store import JobStore
from mcp_server.tokens import LOCAL_TENANT
from retrieval import PACK_FORMAT_VERSION
from reviewer_prompt import PROMPT_VERSION

QUEUED, RUNNING, DONE, FAILED, LOST, CANCELED = (
    "queued", "running", "done", "failed", "lost", "canceled")
FINISHED = (DONE, FAILED, LOST, CANCELED)
MAX_STARTS = 3


class QueueFull(Exception):
    """The queue holds max_pending reviews already."""


class _Canceled(Exception):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def tenant_dir(records_dir: Path, tenant: Optional[str]) -> Path:
    """Where a tenant's records are written; None is a job from before
    tenancy, whose record is in records_dir itself."""
    return Path(records_dir) if tenant is None else Path(records_dir) / "tenants" / tenant


def job_tenant(job: dict) -> str:
    """The tenant a job belongs to; a job from before tenancy is local's."""
    return job.get("tenant") or LOCAL_TENANT


def record_path(records_dir: Path, record_id: str) -> Path:
    return Path(records_dir) / f"decision_{record_id}.json"


def marker_path(records_dir: Path, record_id: str) -> Path:
    """Where servers before ADR-0009 kept a job; still read as lost or failed."""
    return Path(records_dir) / f"pending_{record_id}.json"


def versions() -> dict:
    """What a checkpoint must match to be resumed."""
    return {"prompt": PROMPT_VERSION, "judge": JUDGE_VERSION, "pack": PACK_FORMAT_VERSION,
            "models": dict(MODELS), "providers": dict(ROLE_PROVIDERS)}


class ReviewQueue:
    """run is debate.run_debate or a stand-in with its signature; interface
    is stamped into every record; on_finish(job, result) sees each finished
    job, and on_trace(job, events, started_ns, ended_ns, result) each one
    this server ran, with the (time_ns, round, agent) of each agent call."""

    def __init__(self, records_dir: Path, interface: dict,
                 max_pending: int = 4,
                 run: Callable[..., dict] = debate.run_debate,
                 on_finish: Optional[Callable[[dict, Optional[dict]], None]] = None,
                 on_trace: Optional[Callable[..., None]] = None):
        self.records_dir = Path(records_dir)
        self.interface = dict(interface)
        self.max_pending = max_pending
        self.store = JobStore(self.records_dir)
        self._run = run
        self._on_finish = on_finish
        self._on_trace = on_trace
        self._jobs: dict = {}
        self._last_tenant = ""
        self._busy = False
        self._cond = threading.Condition()
        self._worker: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._worker is None:
            self._recover()
            self._worker = threading.Thread(target=self._work, name="review-worker",
                                            daemon=True)
            self._worker.start()

    def submit(self, proposal: str, code_diff: str, code_context: str = "",
               header_artifact: bool = False,
               index_path: Optional[str] = None, caller: str = "stdio",
               request_id: Optional[str] = None,
               idempotency_key: Optional[str] = None, tenant: str = LOCAL_TENANT) -> str:
        """Queue a review and return its debate id; QueueFull if full. A key
        this caller used before returns that review's id instead."""
        with self._cond:
            if idempotency_key:
                earlier = self.store.by_key(caller, idempotency_key)
                if earlier is not None:
                    return earlier["record_id"]
            if self._waiting() >= self.max_pending:
                raise QueueFull(f"{self.max_pending} reviews already wait")
            record_id = debate.new_debate_id()
            job = {"record_id": record_id, "state": QUEUED, "caller": caller, "tenant": tenant,
                   "request_id": request_id, "idempotency_key": idempotency_key,
                   "submitted_utc": _now(), "versions": versions(),
                   "args": [proposal, code_diff, code_context, header_artifact, index_path],
                   "diff_sha256": debate.text_sha256(code_diff) if code_diff else None,
                   "context_sha256": debate.text_sha256(code_context) if code_context else None}
            try:
                self.store.insert(job)
            except sqlite3.IntegrityError:
                return self.store.by_key(caller, idempotency_key)["record_id"]
            self._remember(job)
            self._cond.notify_all()
        return record_id

    def cancel(self, record_id: str, caller: str) -> Optional[str]:
        """Cancel the caller's queued or running review; its state after, or
        None if the caller has no such review. A running one stops at its
        next round boundary."""
        with self._cond:
            job = self._jobs.get(record_id) or self.store.get(record_id)
            if job is None or job["caller"] != caller:
                return None
            if job["state"] == QUEUED:
                self._finish(record_id, CANCELED, None)
                return CANCELED
            if job["state"] == RUNNING and record_id in self._jobs:
                self._jobs[record_id]["cancel"] = True
            return job["state"]

    def status(self, record_id: str) -> Optional[dict]:
        """A job's state without its inputs, or None if this server never had it."""
        with self._cond:
            job = self._jobs.get(record_id)
            if job is None:
                stored = self.store.get(record_id)
                return None if stored is None else self._view(stored)
            view = self._view(job)
            if job["state"] == QUEUED:
                view["queue_position"] = 1 + sum(
                    1 for j in self._jobs.values()
                    if j["state"] == QUEUED and j["submitted_utc"] < job["submitted_utc"])
            return view

    @staticmethod
    def _view(job: dict) -> dict:
        hidden = ("args", "rounds", "versions", "cancel")
        view = {k: v for k, v in job.items() if k not in hidden}
        for key in ("round", "agent", "result", "started_utc", "finished_utc", "error"):
            view.setdefault(key, None)
        return view

    def active_count(self, caller: str) -> int:
        """The caller's reviews that are queued or running."""
        with self._cond:
            return sum(1 for j in self._jobs.values()
                       if j["caller"] == caller and j["state"] in (QUEUED, RUNNING))

    def tenant_active_count(self, tenant: str) -> int:
        """The tenant's reviews that are queued or running."""
        with self._cond:
            return sum(1 for j in self._jobs.values()
                       if job_tenant(j) == tenant and j["state"] in (QUEUED, RUNNING))

    def live(self) -> list:
        """Every queued or running job, oldest first."""
        with self._cond:
            ids = [j["record_id"] for j in self._jobs.values()
                   if j["state"] in (QUEUED, RUNNING)]
        return [s for s in (self.status(i) for i in ids) if s]

    def wait_for_change(self, record_id: str, seen: tuple, timeout: float) -> None:
        """Block until the job's (state, round, agent) differs from seen,
        or timeout seconds pass."""
        def changed():
            job = self._jobs.get(record_id)
            return job is None or (job["state"], job.get("round"), job.get("agent")) != seen
        with self._cond:
            self._cond.wait_for(changed, timeout)

    def _waiting(self) -> int:
        return sum(1 for j in self._jobs.values() if j["state"] == QUEUED)

    def _remember(self, job: dict) -> None:
        self._jobs[job["record_id"]] = {**job, "round": None, "agent": None, "result": None}

    def _recover(self) -> None:
        """Requeue what a stopped server left queued or running."""
        current = versions()
        for job in self.store.in_states(QUEUED, RUNNING):
            record_id = job["record_id"]
            if record_path(self._dir(job), record_id).is_file():
                self.store.update(record_id, state=DONE, args=None, rounds=None)
                continue
            if job["args"] is None:
                self.store.update(record_id, state=FAILED, finished_utc=_now(),
                                  error="its input was not kept; submit it again")
                continue
            if job["starts"] >= MAX_STARTS:
                self.store.update(record_id, state=FAILED, finished_utc=_now(), args=None,
                                  rounds=None, error=f"interrupted {job['starts']} times; "
                                  "no verdict was reached, review it by hand")
                continue
            if job["versions"] != current:
                job["rounds"] = None
            job["state"] = QUEUED
            self.store.update(record_id, state=QUEUED, rounds=job["rounds"],
                              versions=current)
            self._remember(job)

    def _dir(self, job: dict) -> Path:
        return tenant_dir(self.records_dir, job.get("tenant"))

    def _update(self, record_id: str, **fields) -> None:
        with self._cond:
            self._jobs[record_id].update(fields)
            self._cond.notify_all()

    def _finish(self, record_id: str, state: str, error: Optional[str],
                result: Optional[dict] = None) -> None:
        """Stores the end, runs on_finish, and only then lets a waiter see it,
        so a caller that saw the job finish also sees its metrics."""
        ended = _now()
        self.store.update(record_id, state=state, error=error, finished_utc=ended,
                          args=None, rounds=None)
        fields = {"state": state, "error": error, "finished_utc": ended, "result": result}
        with self._cond:
            job = self._jobs.get(record_id)
            seen = None if job is None else {**job, **fields}
        if self._on_finish is not None and seen is not None:
            try:
                self._on_finish(self._view(seen), result)
            except Exception:  # noqa: BLE001 - metrics never stop the queue
                pass
        with self._cond:
            if job is not None:
                job.update(fields)
                job.pop("args", None)
                job.pop("rounds", None)
            self._cond.notify_all()

    def _next(self) -> str:
        """The next job to run: round-robin across the tenants with queued
        jobs, after the one served last, and oldest first within a tenant."""
        with self._cond:
            self._cond.wait_for(lambda: any(j["state"] == QUEUED for j in self._jobs.values()))
            queued = sorted((j for j in self._jobs.values() if j["state"] == QUEUED),
                            key=lambda j: j["submitted_utc"])
            tenants = sorted({job_tenant(j) for j in queued})
            tenant = next((t for t in tenants if t > self._last_tenant), tenants[0])
            self._last_tenant = tenant
            return next(j["record_id"] for j in queued if job_tenant(j) == tenant)

    def _work(self) -> None:
        while True:
            record_id = self._next()
            if self._jobs[record_id]["state"] == QUEUED:
                self._busy = True
                try:
                    self._run_one(record_id)
                finally:
                    self._busy = False

    def _checkpoint(self, record_id: str, rounds: list) -> None:
        self.store.update(record_id, rounds=rounds)
        if self._jobs[record_id].get("cancel"):
            raise _Canceled()

    def _run_one(self, record_id: str) -> None:
        started_ns, events = time.time_ns(), []
        result = self._run_job(record_id, events)
        if self._on_trace is not None:
            try:
                self._on_trace(self._view(self._jobs[record_id]), events, started_ns,
                               time.time_ns(), result)
            except Exception:  # noqa: BLE001 - tracing never stops the queue
                pass

    def _progress(self, record_id: str, events: list, event: dict) -> None:
        events.append((time.time_ns(), event.get("round"), event.get("agent")))
        self._update(record_id, round=event.get("round"), agent=event.get("agent"))

    def _run_job(self, record_id: str, events: list) -> Optional[dict]:
        job = self._jobs[record_id]
        proposal, code_diff, code_context, header, index_path = job["args"]
        resumed = job.get("rounds") or []
        starts = job.get("starts", 0) + 1
        started = _now()
        self.store.update(record_id, state=RUNNING, started_utc=started, starts=starts)
        self._update(record_id, state=RUNNING, started_utc=started, starts=starts)
        interface = {**self.interface, "caller": job["caller"], "tenant": job_tenant(job)}
        if job.get("request_id"):
            interface["request_id"] = job["request_id"]
        if resumed:
            interface["resumed_after_round"] = len(resumed)
        try:
            result = self._run(
                proposal, code_diff, code_context, header_artifact=header,
                index_path=index_path, debate_id=record_id,
                records_dir=self._dir(job),
                on_progress=lambda e: self._progress(record_id, events, e),
                interface=interface, resume_rounds=resumed or None,
                on_round=lambda rounds: self._checkpoint(record_id, rounds))
        except _Canceled:
            self._finish(record_id, CANCELED, None)
            return None
        except Exception as exc:  # noqa: BLE001 - a server fault, not a verdict
            self._finish(record_id, FAILED, f"{type(exc).__name__}: {exc}")
            return None
        self._finish(record_id, DONE, None, result)
        return result

    def join(self, timeout: float = 30.0) -> None:
        """Wait until the queue is empty and the worker idle (tests)."""
        deadline = time.monotonic() + timeout
        while (self.live() or self._busy) and time.monotonic() < deadline:
            time.sleep(0.01)
