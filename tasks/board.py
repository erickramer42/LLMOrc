"""The task board: one JSON record per task under <records>/tasks/, shared
by every process that names the same directory (the CLI, the MCP server).

A task is open until a worker claims it, then claimed until its answer is
checked: done, or failed. A worker holds one claim at a time. A pull
request read over the project's size line for the claiming worker splits
into parts (tasks.board_split), and reads as one task from its parts. A claim
with no answer within its lease (the project's claim_minutes, or its
worker_claim_minutes for the worker) ends: the task reopens, or finishes
on the answer already sent; a pull request read reopened so falls back to
the project's pool. A claim records the board code it was made under; an answer
is checked only under that code, so a claim from older code is made again
before its answer counts. A submitter withdraws a task that is not finished. Every
change to a record holds the task's lock file, created exclusively, so
two workers never both claim a task. A worker's quotes are checked
against the files at the task's commit (or, for git-ignored files, the
working tree as hashed at the claim) by
adjudication.judge_finding; an item that fails goes back once with the
reason, then is reported as unverified. Nothing here calls a model.
"""

import contextlib
import fnmatch
import hashlib
import json
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional, Tuple

from llmorch import adjudication, anchor, diff_reader, pack_facts
from tasks import board_split, board_worktrees, kinds, pool_live
from tasks.board_files import _deny, _index_context, _read_diff, _Sources
from tasks.board_records import (
    CLAIM_WORKTREE,
    CLAIMED,
    DONE,
    FAILED,
    FINISHED,
    OPEN,
    POSTED_BY_PR,
    RETRY,
    STAMP,
    WITHDRAWN,
    TaskError,
    _bundle,
    _claim_order,
    _claims_row,
    _diff_stats,
    _finished_utc,
    _holds_row,
    _may_claim,
    _notes,
    _patterns,
    _since,
    _spec,
    _stale_read,
    _view,
    changed_files,
)
from tasks.board_split import SPLIT
from tasks.projects import CLAIM_MINUTES, Project, ProjectError, load_project, worker_matches

BOARD_VERSION = "b33"
FACTS_FILE = "facts.txt"
TASK_ID = re.compile(r"task_\d{8}_\d{6}_[0-9a-f]{6}")
ID_TRIES = 8
MAX_ATTEMPTS = 2   # the answer, then one retry of its rejected items
LOCK_WAIT_S = 5.0
LOCK_STALE_S = 30.0
LOCK_BEAT_S = 5.0
SIDES = ("A", "B")


def _code_hash() -> str:
    """A hash of the code that decides a claim and checks an answer, as on disk."""
    here = Path(__file__).resolve().parent
    files = [here / "board.py", here / "board_split.py", here / "board_records.py",
             here / "board_files.py", here / "board_context.py", here / "board_moves.py",
             here / "kinds.py", here / "projects.py", here / "quotes.py", Path(adjudication.__file__),
             Path(diff_reader.__file__)]
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.name.encode("utf-8") + b"\0" + path.read_bytes())
    return digest.hexdigest()[:16]


LOADED_CODE = _code_hash()


def _check_code() -> None:
    """Refuses a worker's step in a process whose board code is older than the disk's."""
    try:
        current = _code_hash()
    except OSError as exc:
        raise TaskError(f"the board's code could not be read: {exc}") from None
    if current != LOADED_CODE:
        raise TaskError("the board's code on disk changed since this process started "
                        f"(loaded {LOADED_CODE}, on disk {current}): call again, as the MCP "
                        "server reloads its board code on its next call; restart any other "
                        "process")


def records_dir() -> Path:
    root = Path(__file__).resolve().parent.parent
    return Path(os.environ.get("LLMORCH_RECORDS_DIR") or root / "mcp_records")


def _utc() -> datetime:
    return datetime.now(timezone.utc)


def _now() -> str:
    return _utc().strftime(STAMP)


def _chars(value) -> int:
    return len(json.dumps(value, ensure_ascii=False))


class Board:
    def __init__(self, directory: Optional[Path] = None,
                 projects_file: Optional[Path] = None):
        self.dir = Path(directory or records_dir() / "tasks")
        self.projects_file = projects_file

    # Storage

    def _path(self, task_id: str) -> Path:
        if not TASK_ID.fullmatch(task_id or ""):
            raise TaskError(f"not a task id: {task_id!r}")
        return self.dir / f"{task_id}.json"

    def _read(self, task_id: str) -> dict:
        path = self._path(task_id)
        if not path.is_file():
            raise TaskError(f"no task {task_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    def _write(self, task: dict) -> None:
        path = self._path(task["task_id"])
        tmp = path.with_suffix(f".{secrets.token_hex(4)}.tmp")
        tmp.write_text(json.dumps(task, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        if task["state"] in FINISHED:
            board_worktrees.prune(self, task)

    @contextlib.contextmanager
    def _locked(self, task_id: str):
        self._read(task_id)
        with _lock_file(self._path(task_id).with_suffix(".lock"),
                        f"task {task_id} is busy; try again"):
            yield self._read(task_id)

    def _reserve_id(self) -> str:
        self.dir.mkdir(parents=True, exist_ok=True)
        for _ in range(ID_TRIES):
            task_id = f"task_{datetime.now(timezone.utc):%Y%m%d_%H%M%S}_{secrets.token_hex(3)}"
            try:
                (self.dir / task_id).mkdir()
            except FileExistsError:
                continue
            if not self._path(task_id).exists():
                return task_id
            (self.dir / task_id).rmdir()
        raise TaskError(f"no free task id after {ID_TRIES} tries; try again")

    def _project(self, name: str) -> Project:
        return load_project(name, self.projects_file)

    def _due(self, task: dict) -> datetime:
        """When the claim ends with no answer: its lease after the claim or
        the worker's last answer."""
        claim = task["claim"]
        last = task["attempts"][-1]["submitted_utc"] if task["attempts"] else claim["claimed_utc"]
        try:
            proj = self._project(task["project"])
            read = POSTED_BY_PR.fullmatch(task["caller"]) and not task.get("pair")
            lease = (proj.read_lease(claim["worker"]) if read and not task["attempts"]
                     else proj.lease(claim["worker"]))
        except ProjectError:
            lease = CLAIM_MINUTES
        return datetime.strptime(last, STAMP).replace(tzinfo=timezone.utc) + timedelta(
            minutes=lease)

    def _orphaned(self, task: dict) -> bool:
        """A pool worker's claim whose pass no longer runs: the pass claims and
        answers under its lock, which the system frees when the process ends."""
        try:
            prefix = self._project(task["project"]).pool_workers
        except ProjectError:
            return False
        return bool(prefix and fnmatch.fnmatchcase(task["claim"]["worker"], prefix + "*")
                    and pool_live.dead(pool_live.lock_path(self.dir, task["project"])))

    def _lapse(self, task: dict) -> bool:
        """Ends a claim with no answer within its lease: an answer already
        sent finishes as it stands, else the task reopens with the claim kept
        in its history and may fall back to the pool. True when the task
        changed."""
        if task["state"] != CLAIMED:
            return False
        orphaned = self._orphaned(task)
        if not orphaned and _utc() < self._due(task):
            return False
        claim = task["claim"]
        claim["expired_utc"] = _now()
        if orphaned:
            claim["orphaned"] = True
        if task["attempts"] and claim.get("code") == LOADED_CODE:
            self._finish(task)
        else:
            _release(task, "claims")
            self._fall_back(task, claim["worker"])
        return True

    def _fall_back(self, task: dict, worker: str) -> None:
        """After a claim on a pull request read ends with no answer: an
        unheld, unpaired read is held for the project's pool when the worker
        is outside it; a read held for the pool so returns to every worker
        when the pool's own claim ends so."""
        try:
            prefix = self._project(task["project"]).pool_workers
        except ProjectError:
            prefix = None
        if not prefix or not POSTED_BY_PR.fullmatch(task["caller"]) or task.get("pair"):
            return
        pool = prefix + "*"
        if _fallback(task):
            if fnmatch.fnmatchcase(worker, pool):
                _end_fallback(task, f"the pool's claim by {worker} ended with no answer")
        elif ((not task.get("workers") or board_split.held_part(task))
              and not fnmatch.fnmatchcase(worker, pool)):
            task["workers"] = [pool]
            task.setdefault("fallbacks", []).append({"worker": worker, "pool": pool,
                                                     "held_utc": _now()})

    def _current(self, task_id: str) -> dict:
        """The task as stored, after ending a lapsed claim or an idle part's hold."""
        task = self._read(task_id)
        if task["state"] != CLAIMED and not board_split.held_part(task):
            return task
        with self._locked(task_id) as task:
            if self._lapse(task) or self._idle(task):
                self._write(task)
            return task

    def _idle(self, task: dict) -> bool:
        return board_split.idle(self, task, _utc())

    def _parts(self, task: dict) -> List[dict]:
        return [self._current(i) for i in task["split"]["parts"]]

    def _split_view(self, task: dict) -> dict:
        """A split read's view as one task's (board_split.view); any other task's view."""
        return board_split.view(self, task, _view(task)) if task["state"] == SPLIT else _view(task)

    def _split_part(self, task_id: str, worker: str) -> str:
        """The task to claim or answer for task_id: a split read's part the
        worker holds, else its first open part the worker may claim; any
        other task is itself."""
        task = self._read(task_id)
        if task["state"] != SPLIT:
            return task_id
        part, why = board_split.part_for(self._parts(task), worker, _may_claim)
        if part is None:
            raise TaskError(f"task {task_id} was split into parts for "
                            f"{task['split']['worker']}, and none is open for you: {why}")
        return part

    def source(self, task_id: str, finding: int) -> Tuple[str, int]:
        """The task that raised a finding of the task's view, and its number
        there: a split read's part, else the task itself."""
        task = self._read(task_id)
        got = board_split.source(self._parts(task), finding) if task["state"] == SPLIT else None
        return got or (task_id, finding)

    # Submitters

    def submit(self, kind: str, project: str, commit: str, payload, caller: str = "cli",
               workers: Optional[List[str]] = None, ahead: bool = False) -> dict:
        """Posts a task; one posted ahead is claimed before the reads beside it (_claim_order)."""
        return self._submit(kind, project, commit, payload, caller, workers, ahead=ahead)

    def _submit(self, kind: str, project: str, commit: str, payload, caller: str = "cli",
                workers: Optional[List[str]] = None, part: Optional[dict] = None,
                ahead: bool = False) -> dict:
        workers = _patterns(workers)
        if kind not in kinds.KINDS:
            raise TaskError(f"no task kind {kind!r}; kinds: {', '.join(kinds.KINDS)}")
        diff, text = None, ""
        try:
            spec = kinds.KINDS[kind]
            payload = spec["payload"](payload)
            proj = self._project(project)
            full = proj.resolve(commit)
            proj.checkout(full)
            cited = [proj.check_path(p) for p in spec["cited"](payload)]
            if spec["diff"]:
                diff, text, changed = _read_diff(proj, payload["base"], full,
                                                 payload.get("whole"), payload.get("deleted"),
                                                 payload.get("hunks"), payload.get("first"),
                                                 payload.get("moves"))
                cited = list(dict.fromkeys(changed + cited))
            named = proj.matching_rules(cited)
            files = list(dict.fromkeys(cited + list(proj.always) + named))
            context = _index_context(proj, full, text, files) if diff is not None else None
            files += context["files"] if context else []
            _deny(proj, payload, "the task")
            held = set(proj.tracked_paths(full, named))
            rules = {r: None if r in held else proj.read_working(r)[1] for r in named}
        except (kinds.PayloadError, ProjectError, OSError) as exc:
            raise TaskError(str(exc)) from None
        task_id = self._reserve_id()
        task = {"task_id": task_id, "kind": kind, "kind_version": kinds.KINDS[kind]["version"],
                "board_version": BOARD_VERSION, "judge_version": adjudication.JUDGE_VERSION,
                "project": project, "commit": full, "state": OPEN, "created_utc": _now(),
                "caller": caller, "payload": payload, "files": files, "rules": rules, "claim": None,
                "attempts": [], "result": None, "failure": None, "workers": workers,
                "cost": {"submit_chars": _chars(payload), "result_chars": 0,
                         "caller_tokens": None, "claim_chars": 0, "worker_chars": 0}}
        if context:
            task["context"] = context
        if ahead:
            task["ahead"] = True
        if proj.comments_forbidden():
            task["comments"] = "forbidden"
        if part:
            shared = ([f for f in proj.always if f not in cited + named]
                      if part["number"] > 1 else [])
            task["part"] = {**part, "shared": shared} if shared else part
        if diff is not None:
            diff["path"] = f"{task_id}/diff.patch"
            task["diff"], task["cost"]["diff_chars"] = diff, len(text)
            with open(self.dir / diff["path"], "w", encoding="utf-8", newline="") as f:
                f.write(text)
        self._write(task)
        if diff is None:
            (self.dir / task_id).rmdir()
        out = {"task_id": task_id, "state": OPEN, "files": files}
        if diff is not None:
            out["diff"] = _diff_stats(diff)
        return out

    def submit_pair(self, kind: str, project: str, commit: str, payload, sides,
                    caller: str = "cli") -> dict:
        """Posts the task twice, each copy held for one side's worker patterns
        and naming the other; a worker's bundle never names the other copy."""
        sides = [_patterns(side) for side in sides or []]
        if len(sides) != 2 or not all(sides):
            raise TaskError("a pair takes two sides, each with a worker pattern")
        first = self.submit(kind, project, commit, payload, caller, sides[0])
        try:
            second = self.submit(kind, project, commit, payload, caller, sides[1])
        except TaskError:
            self.withdraw(first["task_id"], "the other copy of its pair was refused")
            raise
        ids = [first["task_id"], second["task_id"]]
        for i, task_id in enumerate(ids):
            with self._locked(task_id) as task:
                task["pair"] = {"id": ids[0], "side": SIDES[i], "other": ids[1 - i]}
                self._write(task)
        return {"pair": ids[0], "tasks": [{**out, "side": SIDES[i], "workers": sides[i]}
                                          for i, out in enumerate((first, second))]}

    def get(self, task_id: str, caller_tokens: Optional[int] = None) -> dict:
        with self._locked(task_id) as task:
            self._lapse(task)
            view = self._split_view(task)
            task["cost"]["result_chars"] += _chars(view)
            if caller_tokens is not None:
                task["cost"]["caller_tokens"] = int(caller_tokens)
            self._write(task)
        return view

    def peek(self, task_id: str) -> dict:
        """The task's view, not counted as a fetch of its result."""
        return self._split_view(self._current(task_id))

    def part_activity(self, task_id: str) -> Optional[Tuple[str, int]]:
        """(when a part of the task's read was last posted, claimed or
        answered, the lease it is idle for), or None when the task is no
        part of a split read."""
        return board_split.activity(self, self._current(task_id))

    def sent_item(self, task_id: str, finding: int) -> Optional[dict]:
        """The last item a worker sent for a finding, as sent, checked or not;
        a split read's from the part that raised it."""
        task_id, finding = self.source(task_id, finding)
        task = self._read(task_id)
        items = [o["item"] for a in task["attempts"] for o in a["outcomes"]
                 if o["finding"] == finding and o.get("item")]
        return items[-1] if items else None

    def wait(self, task_id: str, seconds: float) -> None:
        """Returns once the task is finished, or the time is up."""
        deadline = time.monotonic() + max(0.0, seconds)
        while (self.peek(task_id)["state"] not in FINISHED
               and time.monotonic() < deadline):
            time.sleep(1.0)

    def list(self, state: Optional[str] = None, limit: int = 20,
             worker: Optional[str] = None, finished_since: Optional[str] = None,
             poster: Optional[str] = None) -> List[dict]:
        """Newest first. worker: only the tasks that worker may claim, pull
        request reads and tasks posted AGING_MINUTES ago or more first, then
        the rest, each oldest first (_claim_order); finished_since: only the
        tasks finished at or after it; poster: a pattern the task's caller
        matches."""
        since, now = _since(finished_since), _utc()
        rows, order = [], {}
        for path in sorted(self.dir.glob("task_*.json"), reverse=True) if self.dir.is_dir() else []:
            task = json.loads(path.read_text(encoding="utf-8"))
            if task["state"] == CLAIMED or board_split.held_part(task):
                try:
                    task = self._current(task["task_id"])
                except TaskError:
                    pass
            if task["state"] == SPLIT:
                if worker is not None:
                    continue
                view = self._split_view(task)
                task = {**task, "state": view["state"], "finished_utc": view.get("finished_utc")}
            if state and task["state"] != state:
                continue
            if worker is not None and not _may_claim(task, worker) and not self._stale_for(
                    task, worker, now):
                continue
            order[task["task_id"]] = _claim_order(task, now)
            finished = _finished_utc(task)
            if since and not (finished and finished >= since):
                continue
            if poster and not fnmatch.fnmatchcase(task["caller"], poster):
                continue
            rows.append({"task_id": task["task_id"], "kind": task["kind"],
                         "project": task["project"], "commit": task["commit"][:12],
                         "state": task["state"], "created_utc": task["created_utc"],
                         "poster": task["caller"],
                         **({"finished_utc": finished} if finished else {}),
                         **_holds_row(task), **_claims_row(task), **kinds.KINDS[task["kind"]]["row"](task)})
            if worker is None and len(rows) >= limit:
                break
        if worker is not None:
            rows.sort(key=lambda row: order[row["task_id"]])
        return rows[:limit]

    def withdraw(self, task_id: str, reason: str) -> dict:
        """Takes an open or claimed task off the board; its record stays."""
        if not reason.strip():
            raise TaskError("say why the task is withdrawn")
        with self._locked(task_id) as task:
            now = self._split_view(task)["state"]
            if now in FINISHED:
                raise TaskError(f"task {task_id} is {now}")
            parts = task["split"]["parts"] if task["state"] == SPLIT else []
            task["state"] = WITHDRAWN
            task["withdrawn"] = {"withdrawn_utc": _now(), "reason": reason.strip()}
            self._write(task)
        for part in parts:
            with contextlib.suppress(TaskError):
                self.withdraw(part, f"its read {task_id} was withdrawn: {reason.strip()}")
        return _view(task)

    def reserve(self, task_id: str, workers: List[str]) -> dict:
        """Holds an open task for the workers whose names match a pattern,
        from now (reserved_utc)."""
        workers = _patterns(workers)
        if not workers:
            raise TaskError("name at least one worker pattern")
        with self._locked(task_id) as task:
            if task["state"] != OPEN:
                raise TaskError(f"task {task_id} is {task['state']}")
            if _fallback(task):
                _end_fallback(task, f"reserved for {', '.join(workers)}")
            task["workers"], task["reserved_utc"] = workers, _now()
            self._write(task)
        return {"task_id": task_id, "workers": workers}

    def release(self, task_id: str, reason: str) -> dict:
        """Ends a claim with no answer sent: the task reopens, the claim kept
        in withdrawn_claims with the reason, so its worker's answer is
        refused; a claim whose answer waits on a retry stays, to finish on
        that answer when its lease ends."""
        if not reason.strip():
            raise TaskError("say why the claim is withdrawn")
        with self._locked(task_id) as task:
            if self._lapse(task):
                self._write(task)
            if task["state"] != CLAIMED:
                raise TaskError(f"task {task_id} is {task['state']}")
            if task["attempts"]:
                raise TaskError(f"task {task_id}: {task['claim']['worker']} sent an answer "
                                f"that waits on a retry; its claim finishes on that answer at "
                                f"{self._due(task).strftime(STAMP)}")
            task["claim"].update(withdrawn_utc=_now(), reason=reason.strip())
            _release(task, "withdrawn_claims")
            self._write(task)
        return _view(task)

    def end_fallback(self, task_id: str, why: str) -> bool:
        """Returns an open pull request read held for the pool after an
        expired claim to every worker; False when it is not held so."""
        if not _fallback(self._read(task_id)):
            return False
        with self._locked(task_id) as task:
            if task["state"] != OPEN or not _fallback(task):
                return False
            _end_fallback(task, why)
            self._write(task)
        return True

    # Workers

    def claim(self, task_id: str, worker: str) -> dict:
        """A split read's claim claims its part (_split_part)."""
        _check_code()
        task_id = self._split_part(task_id, worker)
        digest = hashlib.sha256(worker.encode("utf-8")).hexdigest()[:16]
        with _lock_file(self.dir / f"worker_{digest}.lock",
                        f"another claim by {worker} is under way; try again"):
            held = self._held_by(worker, task_id)
            if held:
                raise TaskError(f"you hold task {held['task_id']} (claimed "
                                f"{held['claim']['claimed_utc']}): a worker holds one claim at "
                                "a time, so answer it, or let its claim end at "
                                f"{self._due(held).strftime(STAMP)}, before claiming another")
            return self._claim_locked(task_id, worker)

    def _stale_for(self, task: dict, worker: str, now: datetime) -> bool:
        """Whether the worker is the project's pool and the task an open pull
        request read unclaimed past the project's stale_minutes, so the pool
        may claim it whatever it is held for (ADR-0050)."""
        try:
            project = self._project(task["project"])
        except ProjectError:
            return False
        return bool(project.pool_workers
                    and fnmatch.fnmatchcase(worker, project.pool_workers + "*")
                    and _stale_read(task, now, project.pool_stale_minutes))

    def stale_notice(self, task_id: str) -> Optional[dict]:
        """The task's fallback to the pool for a stale read, once: the entry,
        marked as told, or None when there is none to tell."""
        with self._locked(task_id) as task:
            for entry in task.get("fallbacks") or []:
                if "stale_minutes" in entry and "told_utc" not in entry:
                    entry["told_utc"] = _now()
                    self._write(task)
                    return entry
        return None

    def _held_by(self, worker: str, task_id: str) -> Optional[dict]:
        """A task other than task_id the worker holds a live claim on, or None."""
        for path in sorted(self.dir.glob("task_*.json")) if self.dir.is_dir() else []:
            task = json.loads(path.read_text(encoding="utf-8"))
            if (task["task_id"] == task_id or task["state"] != CLAIMED
                    or task["claim"]["worker"] != worker):
                continue
            task = self._current(task["task_id"])
            if task["state"] == CLAIMED and task["claim"]["worker"] == worker:
                return task
        return None

    def _claim_locked(self, task_id: str, worker: str) -> dict:
        """A read another worker split since claim resolved its part claims
        the part open to this worker (_split_part), once the read's lock is
        released."""
        with self._locked(task_id) as task:
            if task["state"] != SPLIT:
                return self._claim_held(task, worker)
        return self._claim_locked(self._split_part(task_id, worker), worker)

    def _claim_held(self, task: dict, worker: str) -> dict:
        """The claim of a task whose lock is held: _claim_locked's body."""
        task_id = task["task_id"]
        if self._lapse(task):
            self._write(task)
        if task["state"] in FINISHED:
            raise TaskError(f"task {task_id} is {task['state']}")
        if not _may_claim(task, worker) and self._stale_for(task, worker, _utc()):
            pool = self._project(task["project"]).pool_workers + "*"
            task["workers"] = [pool]
            task.setdefault("fallbacks", []).append({
                "worker": None, "pool": pool, "held_utc": _now(),
                "stale_minutes": self._project(task["project"]).pool_stale_minutes})
        if not _may_claim(task, worker):
            raise TaskError(f"task {task_id} is held for workers matching "
                            f"{', '.join(task['workers'])}")
        if task["state"] == CLAIMED and task["claim"]["worker"] != worker:
            raise TaskError(f"task {task_id} is claimed by another worker")
        if task["state"] == CLAIMED and task["claim"].get("code") != LOADED_CODE:
            task["claim"]["superseded_utc"] = _now()
            _release(task, "superseded_claims")
        if task["state"] == OPEN:
            self._refuse_moved_rules(task)
            first = board_split.split(self, task, worker, POSTED_BY_PR, _now())
            if first:
                return self._claim_locked(first, worker)
            task["claim"] = self._claim(task, worker)
            task["state"] = CLAIMED
        bundle = _bundle(task, self.dir)
        task["cost"]["claim_chars"] += _chars(bundle)
        self._write(task)
        return bundle

    def _refuse_moved_rules(self, task: dict) -> None:
        """Withdraws a task whose untracked rule file, hashed at its post, is
        gone or changed, and refuses the claim; a task posted before b19
        has no rules recorded."""
        for path, sha in (task.get("rules") or {}).items():
            try:
                moved = None if sha is None or self._project(task["project"]).read_working(
                    path)[1] == sha else "changed"
            except OSError:
                moved = "is gone"
            except ProjectError as exc:
                raise TaskError(str(exc)) from None
            if moved:
                why = f"rule file {path} {moved} since the task was posted"
                task["state"] = WITHDRAWN
                task["withdrawn"] = {"withdrawn_utc": _now(), "reason": why}
                self._write(task)
                raise TaskError(f"task {task['task_id']}: {why}, so the board withdrew it; "
                                "post it again (a pull request read: pr-submit --fresh)")

    def _claim(self, task: dict, worker: str) -> dict:
        try:
            proj = self._project(task["project"])
            tracked = proj.tracked_paths(task["commit"], task["files"])
            checkout, made, dirty = _claim_checkout(proj, task["commit"], tracked)
            dirty = proj.dirty(checkout, tracked) if dirty is None else dirty
            if dirty:
                raise TaskError(f"the checkout has changes to {', '.join(dirty)}; "
                                "commit them, or post the task at a commit that has them")
            files, hashes, missing = [], {}, []
            for path in task["files"]:
                if path in tracked:
                    files.append({"path": path, "read_from": str(checkout / path)})
                elif (proj.root / path).is_file():
                    hashes[path] = proj.read_working(path)[1]
                    files.append({"path": path, "read_from": str(proj.root / path)})
                else:
                    missing.append(path)
        except ProjectError as exc:
            raise TaskError(str(exc)) from None
        facts = self._facts(task, proj, worker)
        return {"worker": worker, "claimed_utc": _now(), "code": LOADED_CODE,
                "checkout": str(checkout), **({"worktree": str(checkout)} if made else {}),
                "files": files, "working_hashes": hashes, "missing": missing,
                **({"facts": facts} if facts else {})}

    def _facts(self, task: dict, proj: Project, worker: str) -> Optional[dict]:
        """The computed facts (ADR-0069) of the task's diff, written next to
        it, when the kind takes them and the project's facts_workers names
        the worker: the file's path under the board and its count of lines;
        None, and no file, when the diff yields no fact (a diff with no C or
        C++ source file always). The facts read base files from the
        project's repository and no symbol index, so a fact that needs the
        index's types never fires."""
        if not (_spec(task).get("facts") and task.get("diff")
                and any(worker_matches(worker, p) for p in proj.facts_workers)):
            return None
        lines = pack_facts.diff_facts(self._diff_text(task), {}, pack_facts.git_reader(str(proj.root)))
        if not lines:
            return None
        path = Path(task["diff"]["path"]).parent / FACTS_FILE
        (self.dir / path).write_text("\n".join([pack_facts.SECTION_TITLE, *lines]) + "\n",
                                     encoding="utf-8")
        return {"path": path.as_posix(), "lines": len(lines)}

    def claim_worktree(self, task_id: str) -> Optional[str]:
        """The worktree a claim of the task made for its commit, or None."""
        return board_worktrees.made_by_claim(self._read(task_id))

    def submit_result(self, task_id: str, worker: str, items, note: str = "",
                      model: str = "") -> dict:
        """note: for a kind that takes one, why an answer has no items; model:
        the model that wrote the answer, kept with the attempt when given. An
        answer to a split read goes to the part the worker holds."""
        _check_code()
        if self._read(task_id)["state"] == SPLIT:
            held = self._split_part(task_id, worker)
            if self._read(held)["state"] != CLAIMED:
                raise TaskError(f"task {task_id} was split into parts and you hold none: "
                                f"claim {held}, its next part open to you, first")
            task_id = held
        with self._locked(task_id) as task:
            if self._lapse(task):
                self._write(task)
            if task["state"] == WITHDRAWN:
                raise TaskError(f"task {task_id} is withdrawn")
            taken = _withdrawn_claim(task, worker)
            if taken:
                raise TaskError(f"task {task_id}: your claim was withdrawn at "
                                f"{taken['withdrawn_utc']}: {taken['reason']}")
            late = _expired_claim(task, worker)
            if late:
                now = {OPEN: "claim it again", CLAIMED: "another worker holds it now"}
                if task["state"] == OPEN and not _may_claim(task, worker):
                    now[OPEN] = f"it is held for workers matching {', '.join(task['workers'])}"
                raise TaskError(f"task {task_id}: your claim expired at {late['expired_utc']}; "
                                + now.get(task["state"], f"the task is {task['state']}"))
            if task["state"] != CLAIMED or task["claim"]["worker"] != worker:
                raise TaskError(f"task {task_id} is not claimed by this worker: send the answer "
                                "under the exact worker name you claimed it with (a local "
                                "client: the one new_worker_name gave you for this claim), never "
                                "a new one; if unsure, call claim_task for this task with that "
                                "name, which returns the task while you hold it")
            if task["claim"].get("code") != LOADED_CODE:
                raise TaskError(f"task {task_id}: the board's code changed since your claim "
                                f"(claimed under {task['claim'].get('code')}, now {LOADED_CODE}); "
                                "claim it again, then send your whole answer again")
            try:
                note = kinds.note(note)
            except kinds.PayloadError as exc:
                raise TaskError(str(exc)) from None
            task["cost"]["worker_chars"] += _chars(items) + len(note)
            spec = _spec(task)
            if spec["note"] and items == [] and note.strip():
                outcomes = []
            else:
                outcomes = self._check(task, items)
            if spec["note"] and (items or note.strip()):
                outcomes += self._note_rejections(task, _notes(task, note))
            task["attempts"].append({"submitted_utc": _now(), "items": items,
                                     "outcomes": outcomes, "note": note,
                                     **({"model": model} if model else {})})
            rejected = [o for o in outcomes if o["outcome"] == "rejected"]
            if rejected and len(task["attempts"]) < MAX_ATTEMPTS:
                self._write(task)
                return {"task_id": task_id, "state": CLAIMED, "status": "retry",
                        "rejected": [{k: o[k] for k in ("finding", "why")} for o in rejected],
                        "instructions": RETRY}
            self._finish(task)
            self._write(task)
            return _view(task)

    def _check(self, task: dict, items) -> List[dict]:
        spec = _spec(task)
        if not isinstance(items, list) or not items:
            return [{"finding": None, "outcome": "rejected",
                     "why": "the answer must be a non-empty list of items"
                            + (", or no items and a note on what you read" if spec["note"]
                               else "")}]
        settled = {}
        for attempt in task["attempts"]:
            for o in attempt["outcomes"]:
                if o["outcome"] == "passed":
                    settled.setdefault(o["finding"], o["item"])
        free = _free_numbers(task, items) if spec.get("numbers") else None
        given = _given_numbers(task, items, settled) if spec.get("numbers") else []
        sources = _Sources(self, task)
        out, seen = [], {}
        for place, sent in enumerate(items):
            numbered = False
            if (free is not None and isinstance(sent, dict) and sent.get("finding") is None
                    and "earlier" not in sent):
                item, why = spec["item"]({**sent, "finding": 0}, task["payload"])
                if item is not None:
                    number = _take(item, None, place, (settled, seen), given, free)
                    if number is None:
                        item, why = spec["item"](sent, task["payload"])
                    else:
                        item, numbered = {**item, "finding": number}, True
            else:
                item, why = spec["item"](sent, task["payload"])
            finding = item["finding"] if item else (sent.get("finding") if isinstance(sent, dict)
                                                     else None)
            if why is None and (finding in seen or finding in settled):
                earlier = seen[finding] if finding in seen else settled[finding]
                if free is None or "earlier" in item:
                    why = f"finding {finding} already has an item"
                elif not _same_item(item, earlier):
                    number = _take(item, finding, place, (settled, seen), given, free)
                    if number is None:
                        why = f"finding {finding} already has an item"
                    else:
                        item, finding, numbered = {**item, "finding": number}, number, True
            for target in spec["checked"](item) if why is None else []:
                why = why or sources.check(target)
            if item:
                seen.setdefault(finding, item)
            out.append({"finding": finding, "outcome": "rejected" if why else "passed",
                        "why": why, "item": item, **({"numbered": True} if numbered else {})})
        return out

    def _finish(self, task: dict) -> None:
        spec = _spec(task)
        passed, last = {}, {}
        for attempt in task["attempts"]:
            for o in attempt["outcomes"]:
                if o["outcome"] == "passed":
                    passed.setdefault(o["finding"], o["item"])
                elif isinstance(o["finding"], int):
                    last[o["finding"]] = o["why"]
        note = _notes(task) if spec["note"] else ""
        unverified = [{"finding": f, "why": why} for f, why in sorted(last.items())
                      if f not in passed]
        task["result"] = spec["result"](passed, unverified, task["payload"], note)
        if spec["diff"] and task["result"].get("blockers"):
            diff = self._diff_text(task)
            task["result"]["blockers"] = [{**b, "anchor": anchor.find(diff, b["file"], b["quote"], task["commit"])}
                                          for b in task["result"]["blockers"]]
        task["finished_utc"] = _now()
        if task.get("diff", {}).get("moved") is not None:
            task["result"]["moved"] = task["diff"]["moved"]
        if spec["note"]:
            changed = self._changed(task)
            task["result"]["unread"] = kinds.unnamed(note, changed)
            task["result"]["partial"] = kinds.partial(note, changed)
        task["state"] = DONE
        if not passed and not last and not note:
            task["state"], task["failure"] = FAILED, "no item had the answer's shape"
        try:
            _deny(self._project(task["project"]), task["result"], "the result")
        except (ProjectError, TaskError) as exc:
            task["state"], task["result"], task["failure"] = FAILED, None, str(exc)

    def _diff_text(self, task: dict) -> str:
        if not task.get("diff"):
            return ""
        return (self.dir / task["diff"]["path"]).read_text(encoding="utf-8")

    def _changed(self, task: dict) -> List[str]:
        """The changed files the claim listed."""
        return changed_files(task, self.dir)

    def _note_rejections(self, task: dict, notes: str) -> List[dict]:
        """The note's rejections: changed files it does not name, then those
        it names with no (full) or (part)."""
        changed, out = self._changed(task), []
        for paths, why in ((kinds.unnamed(notes, changed), "does not name these changed files: "
                            "{}; name each file you read"),
                           (kinds.unmarked(notes, changed), "names these changed files with "
                            "neither (full) nor (part): {}; mark each file you name")):
            if paths:
                out.append({"finding": None, "outcome": "rejected", "item": None,
                            "why": "the note " + why.format(", ".join(paths))})
        return out


def _free_numbers(task: dict, items: list):
    """The finding numbers, lowest first, that no earlier attempt's outcome
    and no item of this answer holds: what the board gives an item that
    gives no number, or reuses one for another finding."""
    used = {o["finding"] for a in task["attempts"] for o in a["outcomes"]}
    used |= {i["finding"] for i in items if isinstance(i, dict) and isinstance(i.get("finding"), int)}
    return (n for n in range(kinds.MAX_FINDINGS) if n not in used)


def _given_numbers(task: dict, items: list, settled: dict) -> List[tuple]:
    """The numbers the board gave items that were rejected, that never
    passed and that no item of this answer holds, lowest first: each as
    (number, the number the item was sent under, its place in the answer),
    from the latest attempt that gave it."""
    held = {i["finding"] for i in items if isinstance(i, dict) and isinstance(i.get("finding"), int)}
    given = {}
    for attempt in task["attempts"]:
        sent = attempt["items"] if isinstance(attempt["items"], list) else []
        for place, o in enumerate(attempt["outcomes"]):
            if (o.get("numbered") and o["outcome"] == "rejected" and place < len(sent)
                    and isinstance(sent[place], dict)):
                given[o["finding"]] = (sent[place].get("finding"), place)
    return [(n, *given[n]) for n in sorted(given) if n not in settled and n not in held]


def _take(item: dict, sent, place: int, held: tuple, given: List[tuple], free):
    """The number for an item the board numbers, sent under `sent` (None
    for no number) at `place`: when it is a passed finding or an earlier
    item of this answer sent again (held: those items by number), that
    number, so it stands as it was; when it is the retry of a rejected
    item the board numbered (sent under the same number, or both with
    none), that item's number, the one at its place first, which is taken
    out of `given`; else the lowest free number, or None when none is
    left."""
    for numbers in held:
        same = next((f for f, other in numbers.items() if _same_item(item, other)), None)
        if same is not None:
            return same
    match = [g for g in given if g[1] == sent]
    if not match:
        return next(free, None)
    taken = next((g for g in match if g[2] == place), match[0])
    given.remove(taken)
    return taken[0]


def _same_item(item: dict, other: dict) -> bool:
    """Whether two items are one finding sent again: equal but for the number."""
    return ({k: v for k, v in item.items() if k != "finding"}
            == {k: v for k, v in (other or {}).items() if k != "finding"})


def _withdrawn_claim(task: dict, worker: str) -> Optional[dict]:
    """The worker's latest claim on the task, when it was withdrawn and the
    worker holds no claim on the task now."""
    if task["claim"] and task["claim"]["worker"] == worker:
        return None
    mine = sorted((c for c in [*(task.get("claims") or []), *(task.get("withdrawn_claims") or [])]
                   if c["worker"] == worker), key=lambda c: c["claimed_utc"])
    return mine[-1] if mine and mine[-1].get("withdrawn_utc") else None


def _expired_claim(task: dict, worker: str) -> Optional[dict]:
    """The worker's latest claim on the task, when it expired and the worker
    holds no claim on the task now."""
    if task["claim"] and task["claim"]["worker"] == worker and not task["claim"].get("expired_utc"):
        return None
    mine = [c for c in [*(task.get("claims") or []), task["claim"]]
            if c and c["worker"] == worker and c.get("expired_utc")]
    return mine[-1] if mine else None


@contextlib.contextmanager
def _lock_file(lock: Path, busy: str):
    """Holds a lock file, created exclusively and holding the holder's nonce;
    one older than LOCK_STALE_S is a dead holder's and is taken over, and one
    held past LOCK_WAIT_S refuses with busy. A live holder refreshes the
    file's time every LOCK_BEAT_S, so a long hold (a git worktree add, a
    split's submits) never reads as stale, and it deletes the file only while
    it holds its own nonce, so a holder that was taken over never deletes the
    newcomer's lock."""
    nonce = secrets.token_hex(8)
    deadline = time.monotonic() + LOCK_WAIT_S
    while True:
        try:
            handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > LOCK_STALE_S:
                    lock.unlink()
                    continue
            except FileNotFoundError:
                continue
            if time.monotonic() > deadline:
                raise TaskError(busy) from None
            time.sleep(0.05)
            continue
        try:
            os.write(handle, nonce.encode("ascii"))
        finally:
            os.close(handle)
        break
    stop = threading.Event()
    beat = threading.Thread(target=_beat, args=(lock, nonce, stop), daemon=True)
    beat.start()
    try:
        yield
    finally:
        stop.set()
        beat.join()
        if _holds(lock, nonce):
            lock.unlink(missing_ok=True)


def _holds(lock: Path, nonce: str) -> bool:
    try:
        return lock.read_text(encoding="ascii") == nonce
    except (OSError, UnicodeDecodeError):
        return False


def _beat(lock: Path, nonce: str, stop: threading.Event) -> None:
    """Refreshes the lock's time while its holder holds it."""
    while not stop.wait(LOCK_BEAT_S):
        if not _holds(lock, nonce):
            return
        try:
            os.utime(lock)
        except OSError:
            return


def _claim_checkout(proj: Project, commit: str, tracked: List[str]) -> Tuple[Path, bool, Optional[List[str]]]:
    """The checkout at the commit when it has no changes to the tracked files,
    else the claim's own detached worktree there (made if missing) when the
    project names a worktrees folder; whether the claim's worktree is used;
    the checkout's changed tracked files when this read them, else None."""
    try:
        checkout = proj.checkout(commit)
        if proj.worktrees is None:
            return checkout, False, None
        if not proj.dirty(checkout, tracked):
            return checkout, False, []
    except ProjectError:
        if proj.worktrees is None:
            raise
    own = proj.root / proj.worktrees / CLAIM_WORKTREE.format(head=commit[:12])
    if own.is_dir():
        return own.resolve(), True, None
    return proj.add_worktree(commit, own.name), True, None


def _fallback(task: dict) -> Optional[dict]:
    """The task's fallback to the pool while it holds the task, or None."""
    last = (task.get("fallbacks") or [None])[-1]
    if last and "ended_utc" not in last and task.get("workers") == [last["pool"]]:
        return last
    return None


def _end_fallback(task: dict, why: str) -> None:
    last = _fallback(task)
    last["ended_utc"], last["why"] = _now(), why
    task["workers"] = None


def _release(task: dict, history: str) -> None:
    """Ends the current claim into the named history with the attempts made
    under it, and reopens the task."""
    claim = task["claim"]
    if task["attempts"]:
        claim["attempts"], task["attempts"] = task["attempts"], []
    task.setdefault(history, []).append(claim)
    task["claim"], task["state"] = None, OPEN
