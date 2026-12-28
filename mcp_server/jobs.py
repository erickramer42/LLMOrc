"""The review queue: one worker runs debates one at a time on the one GPU, each job leased to one server (ADR-0003, 0009, 0073)."""

import hashlib
import logging
import os
import socket
import sqlite3
import threading
import time
import uuid
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from llmorch import agent_client, debate, pack_facts, retrieval, reviewer_prompt
from llmorch.adjudication import JUDGE_VERSION
from llmorch.config import MODELS, ROLE_PROVIDERS
from mcp_server.job_store import LEASE_FIELDS, JobStore
from mcp_server.tokens import LOCAL_TENANT

QUEUED, RUNNING, DONE, FAILED, LOST, CANCELED = (
    "queued", "running", "done", "failed", "lost", "canceled")
FINISHED = (DONE, FAILED, LOST, CANCELED)
MAX_STARTS = 3
MAX_SLOTS = 16
LEASE_SECONDS = 900.0
POLL_SECONDS = 2.0


class QueueFull(Exception):
    """The queue holds max_pending reviews already."""


class _Canceled(Exception):
    pass


class _LeaseLost(Exception):
    """Another server holds the job now; this one's writes are refused."""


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
    """What a checkpoint must match to be resumed: the server's debates
    have the pack's facts only on request (debate.run_debate_facts_on_request)."""
    return {"prompt": reviewer_prompt.prompt_version(pack_facts.REQUESTED), "judge": JUDGE_VERSION,
            "pack": retrieval.format_version(pack_facts.REQUESTED),
            "models": dict(MODELS), "providers": dict(ROLE_PROVIDERS)}


def _try_lock(handle) -> bool:
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def take_slot(records_dir: Path):
    """The lowest free worker slot of the job store: (holder name, lock
    handle), the name the same for every server that takes that slot, or
    (None, None) with all MAX_SLOTS held. The OS drops the lock when the
    process ends, so a restarted server gets its slot back and two live
    servers never share one."""
    digest = hashlib.sha1(str(Path(records_dir).resolve()).encode("utf-8")).hexdigest()[:8]
    for slot in range(1, MAX_SLOTS + 1):
        handle = open(Path(records_dir) / f"worker-slot-{slot}.lock", "a+b")
        if _try_lock(handle):
            if slot > 1:
                logging.warning("worker slots 1-%d of %s are held by live servers; this "
                                "one uses slot %d", slot - 1, records_dir, slot)
            return f"{socket.gethostname()}:{digest}:{slot}", handle
        handle.close()
    return None, None


class ReviewQueue:
    """run is debate.run_debate_facts_on_request (run_debate with the pack's
    facts only on request) or a stand-in with its signature; interface
    is stamped into every record; on_finish(job, result) sees each finished
    job, and on_trace(job, events, started_ns, ended_ns, result) each one
    this server ran, with the (time_ns, round, agent) of each agent call.
    holder names this server in the lease table (unique among live servers;
    a restart that reuses it takes its own jobs back at once; without one,
    start takes the lowest free worker slot of the store, whose name a
    restart gets again, else a random name); a lease lasts lease_seconds
    past each checkpoint, agent call, model request or hosted check;
    poll_seconds is how often the store is read for other servers' jobs."""

    def __init__(self, records_dir: Path, interface: dict,
                 max_pending: int = 4,
                 run: Callable[..., dict] = debate.run_debate_facts_on_request,
                 on_finish: Optional[Callable[[dict, Optional[dict]], None]] = None,
                 on_trace: Optional[Callable[..., None]] = None,
                 holder: Optional[str] = None, lease_seconds: float = LEASE_SECONDS,
                 poll_seconds: float = POLL_SECONDS,
                 clock: Callable[[], float] = time.time):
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
        self.holder = holder or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self._named = holder is not None
        self._slot = None
        self._lease = lease_seconds
        self._poll = poll_seconds
        self._clock = clock
        self._gens: dict = {}
        self._stopped = False
        self._cond = threading.Condition()
        self._worker: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._worker is None:
            if not self._named and self._slot is None:
                self.records_dir.mkdir(parents=True, exist_ok=True)
                name, self._slot = take_slot(self.records_dir)
                if name:
                    self.holder = name
                else:
                    logging.warning("all %d worker slots of %s are held; this server "
                                    "has a name no restart reuses", MAX_SLOTS, self.records_dir)
            self._sync()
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
            if job["state"] == QUEUED and self._finish(record_id, CANCELED, None):
                return CANCELED
            if job["state"] in (QUEUED, RUNNING):
                self.store.request_cancel(record_id)
                return RUNNING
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
        hidden = ("args", "rounds", "versions") + LEASE_FIELDS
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
        kept = {k: v for k, v in job.items() if k not in ("args", "rounds")}
        self._jobs[job["record_id"]] = {**kept, "round": None, "agent": None, "result": None}

    def _sync(self) -> None:
        """Take in what other servers submitted, ran and ended: a stored job
        whose lease has lapsed counts as queued, since any server may claim it."""
        now = self._clock()
        rows = {r["record_id"]: r for r in self.store.in_states(QUEUED, RUNNING)}
        with self._cond:
            for record_id, row in rows.items():
                if record_id in self._gens:
                    continue
                lapsed = row["state"] == RUNNING and (
                    row["lease_expires"] is None or row["lease_expires"] <= now
                    or row["lease_holder"] == self.holder)
                state = QUEUED if lapsed else row["state"]
                if record_id in self._jobs:
                    self._jobs[record_id].update(state=state, starts=row["starts"],
                                                 started_utc=row["started_utc"])
                else:
                    self._remember({**row, "state": state})
            for record_id, job in self._jobs.items():
                if (record_id in self._gens or record_id in rows
                        or job["state"] not in (QUEUED, RUNNING)):
                    continue
                row = self.store.get(record_id)
                if row is not None and row["state"] in FINISHED:
                    job.update(state=row["state"], error=row["error"],
                               finished_utc=row["finished_utc"])
            self._cond.notify_all()

    def _expiry(self) -> float:
        return self._clock() + self._lease

    def _claim(self, record_id: str) -> Optional[dict]:
        """Lease the job to this server and settle what a restart settled: the
        job as it will run, or None when another server won it or it ended."""
        job = self.store.claim(record_id, self.holder, self._expiry(), self._clock(), _now())
        if job is None:
            self._sync()
            return None
        self._gens[record_id] = job["lease_gen"]
        self._update(record_id, state=RUNNING, started_utc=job["started_utc"],
                     starts=job["starts"])
        previous = job["starts"] - 1
        current = versions()
        ended = None
        if record_path(self._dir(job), record_id).is_file():
            ended = (DONE, None)
        elif job["args"] is None:
            ended = (FAILED, "its input was not kept; submit it again")
        elif previous >= MAX_STARTS:
            ended = (FAILED, f"interrupted {previous} times; "
                     "no verdict was reached, review it by hand")
        if ended is not None:
            self._end(record_id, *ended)
            return None
        if job["versions"] != current:
            job["rounds"] = None
        if self._held_write(record_id, versions=current, rounds=job["rounds"]) is None:
            self._lost(record_id)
            return None
        return job

    def _held_write(self, record_id: str, renew: bool = True, **fields) -> Optional[bool]:
        """A write fenced by the job's lease token; None when refused."""
        gen = self._gens.get(record_id)
        if gen is None:
            return None
        return self.store.write_held(record_id, self.holder, gen,
                                     self._expiry() if renew else None, **fields)

    def _lost(self, record_id: str) -> None:
        """Forget a job another server holds now; it writes nothing more."""
        self._gens.pop(record_id, None)
        self._sync()

    def _end(self, record_id: str, state: str, error: Optional[str]) -> bool:
        """Close a held job in the store and the cache, without metrics."""
        ended = _now()
        fields = {"state": state, "error": error, "finished_utc": ended,
                  "args": None, "rounds": None}
        if self._held_write(record_id, renew=False, **fields) is None:
            self._lost(record_id)
            return False
        self._gens.pop(record_id, None)
        with self._cond:
            self._jobs[record_id].update(state=state, error=error, finished_utc=ended)
            self._cond.notify_all()
        return True

    def _dir(self, job: dict) -> Path:
        return tenant_dir(self.records_dir, job.get("tenant"))

    def _update(self, record_id: str, **fields) -> None:
        with self._cond:
            self._jobs[record_id].update(fields)
            self._cond.notify_all()

    def _finish(self, record_id: str, state: str, error: Optional[str],
                result: Optional[dict] = None) -> bool:
        """Stores the end, runs on_finish, and only then lets a waiter see it,
        so a caller that saw the job finish also sees its metrics. False when
        the store refused it: a queued job another server claimed first, or a
        held job whose lease is lost."""
        ended = _now()
        if record_id in self._gens:
            fields = {"state": state, "error": error, "finished_utc": ended,
                      "args": None, "rounds": None}
            stored = self._held_write(record_id, renew=False, **fields) is not None
        else:
            stored = self.store.cancel_queued(record_id, ended)
        if not stored:
            self._lost(record_id)
            return False
        self._gens.pop(record_id, None)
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
            self._cond.notify_all()
        return True

    def stop(self, timeout: float = 10.0) -> None:
        """Stop taking jobs; the one running ends first. Its lease lapses
        unless it finishes, and another server resumes it."""
        with self._cond:
            self._stopped = True
            self._cond.notify_all()
        if self._worker is not None:
            self._worker.join(timeout)
        if self._slot is not None:
            with suppress(OSError):
                self._slot.close()
            self._slot = None

    def _next(self) -> Optional[str]:
        """The next job to run: round-robin across the tenants with queued
        jobs, after the one served last, and oldest first within a tenant;
        None once stopped."""
        while not self._stopped:
            try:
                self._sync()
            except sqlite3.Error:
                time.sleep(self._poll)
                continue
            with self._cond:
                queued = sorted((j for j in self._jobs.values() if j["state"] == QUEUED),
                                key=lambda j: j["submitted_utc"])
                if queued:
                    tenants = sorted({job_tenant(j) for j in queued})
                    tenant = next((t for t in tenants if t > self._last_tenant), tenants[0])
                    self._last_tenant = tenant
                    return next(j["record_id"] for j in queued if job_tenant(j) == tenant)
                self._cond.wait(self._poll)
        return None

    def _work(self) -> None:
        while True:
            record_id = self._next()
            if record_id is None:
                return
            self._busy = True
            try:
                self._run_one(record_id)
            finally:
                self._busy = False

    def _checkpoint(self, record_id: str, rounds: list) -> None:
        cancel = self._held_write(record_id, rounds=rounds)
        if cancel is None:
            raise _LeaseLost()
        if cancel:
            raise _Canceled()

    def _run_one(self, record_id: str) -> None:
        job = self._claim(record_id)
        if job is None:
            return
        started_ns, events = time.time_ns(), []
        result = self._run_job(job, events)
        if self._on_trace is not None:
            try:
                self._on_trace(self._view(self._jobs[record_id]), events, started_ns,
                               time.time_ns(), result)
            except Exception:  # noqa: BLE001 - tracing never stops the queue
                pass

    def _progress(self, record_id: str, events: list, event: dict) -> None:
        events.append((time.time_ns(), event.get("round"), event.get("agent")))
        self._update(record_id, round=event.get("round"), agent=event.get("agent"))
        self._held_write(record_id)

    def _renew(self, record_id: str) -> None:
        """Move the lease on as a model request or hosted check starts, so it
        need outlast only one of them; a store fault never fails the request,
        and a lost lease is found at the next checkpoint."""
        with suppress(sqlite3.Error):
            self._held_write(record_id)

    def _run_job(self, job: dict, events: list) -> Optional[dict]:
        record_id = job["record_id"]
        proposal, code_diff, code_context, header, index_path = job["args"]
        resumed = job.get("rounds") or []
        interface = {**self.interface, "caller": job["caller"], "tenant": job_tenant(job)}
        if job.get("request_id"):
            interface["request_id"] = job["request_id"]
        if resumed:
            interface["resumed_after_round"] = len(resumed)
        try:
            with agent_client.requests_noted(lambda: self._renew(record_id)):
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
        except _LeaseLost:
            self._lost(record_id)
            return None
        except Exception as exc:  # noqa: BLE001 - a server fault, not a verdict
            self._finish(record_id, FAILED, f"{type(exc).__name__}: {exc}")
            return None
        return result if self._finish(record_id, DONE, None, result) else None

    def join(self, timeout: float = 30.0) -> None:
        """Wait until the queue is empty and the worker idle (tests)."""
        deadline = time.monotonic() + timeout
        while (self.live() or self._busy) and time.monotonic() < deadline:
            time.sleep(0.01)
