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
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import adjudication
import diff_reader
from diff_reader import diff_paths
from tasks import board_split, kinds
from tasks.board_split import SPLIT
from tasks.projects import CLAIM_MINUTES, Project, ProjectError, load_project

BOARD_VERSION = "b21"
OPEN, CLAIMED, DONE, FAILED, WITHDRAWN = "open", "claimed", "done", "failed", "withdrawn"
FINISHED = (DONE, FAILED, WITHDRAWN)
TASK_ID = re.compile(r"task_\d{8}_\d{6}_[0-9a-f]{6}")
POSTED_BY_PR = re.compile(r"pr-(\d+)")
MAX_ATTEMPTS = 2   # the answer, then one retry of its rejected items
LOCK_WAIT_S = 5.0
LOCK_STALE_S = 30.0
SIDES = ("A", "B")
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def _code_hash() -> str:
    """A hash of the code that decides a claim and checks an answer, as on disk."""
    here = Path(__file__).resolve().parent
    files = [here / "board.py", here / "board_split.py", here / "kinds.py",
             here / "projects.py", here / "quotes.py", Path(adjudication.__file__),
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


class TaskError(ValueError):
    """A request the board refuses; the message says why."""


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

    @contextlib.contextmanager
    def _locked(self, task_id: str):
        self._read(task_id)
        with _lock_file(self._path(task_id).with_suffix(".lock"),
                        f"task {task_id} is busy; try again"):
            yield self._read(task_id)

    def _project(self, name: str) -> Project:
        return load_project(name, self.projects_file)

    def _due(self, task: dict) -> datetime:
        """When the claim ends with no answer: its lease after the claim or
        the worker's last answer."""
        claim = task["claim"]
        last = task["attempts"][-1]["submitted_utc"] if task["attempts"] else claim["claimed_utc"]
        try:
            lease = self._project(task["project"]).lease(claim["worker"])
        except ProjectError:
            lease = CLAIM_MINUTES
        return datetime.strptime(last, STAMP).replace(tzinfo=timezone.utc) + timedelta(
            minutes=lease)

    def _lapse(self, task: dict) -> bool:
        """Ends a claim with no answer within its lease: an answer already
        sent finishes as it stands, else the task reopens with the claim kept
        in its history and may fall back to the pool. True when the task
        changed."""
        if task["state"] != CLAIMED or _utc() < self._due(task):
            return False
        claim = task["claim"]
        claim["expired_utc"] = _now()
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
               workers: Optional[List[str]] = None) -> dict:
        return self._submit(kind, project, commit, payload, caller, workers)

    def _submit(self, kind: str, project: str, commit: str, payload, caller: str = "cli",
                workers: Optional[List[str]] = None, part: Optional[dict] = None) -> dict:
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
                                                 payload.get("whole"), payload.get("deleted"))
                cited = list(dict.fromkeys(changed + cited))
            named = proj.matching_rules(cited)
            files = list(dict.fromkeys(cited + list(proj.always) + named))
            _deny(proj, payload, "the task")
            rules = {r: None if proj.tracked(full, r) else proj.read_working(r)[1] for r in named}
        except (kinds.PayloadError, ProjectError, OSError) as exc:
            raise TaskError(str(exc)) from None
        task_id = f"task_{datetime.now(timezone.utc):%Y%m%d_%H%M%S}_{secrets.token_hex(3)}"
        task = {"task_id": task_id, "kind": kind, "kind_version": kinds.KINDS[kind]["version"],
                "board_version": BOARD_VERSION, "judge_version": adjudication.JUDGE_VERSION,
                "project": project, "commit": full, "state": OPEN, "created_utc": _now(),
                "caller": caller, "payload": payload, "files": files, "rules": rules, "claim": None,
                "attempts": [], "result": None, "failure": None, "workers": workers,
                "cost": {"submit_chars": _chars(payload), "result_chars": 0,
                         "caller_tokens": None, "claim_chars": 0, "worker_chars": 0}}
        if part:
            task["part"] = part
        self.dir.mkdir(parents=True, exist_ok=True)
        if diff is not None:
            diff["path"] = f"{task_id}/diff.patch"
            task["diff"], task["cost"]["diff_chars"] = diff, len(text)
            (self.dir / task_id).mkdir()
            with open(self.dir / diff["path"], "w", encoding="utf-8", newline="") as f:
                f.write(text)
        self._write(task)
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
        request reads first, then oldest first; finished_since: only the
        tasks finished at or after it; poster: a pattern the task's caller
        matches."""
        since = _since(finished_since)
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
            if worker is not None and not _may_claim(task, worker):
                continue
            order[task["task_id"]] = _claim_order(task)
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
        """Holds an open task for the workers whose names match a pattern."""
        workers = _patterns(workers)
        if not workers:
            raise TaskError("name at least one worker pattern")
        with self._locked(task_id) as task:
            if task["state"] != OPEN:
                raise TaskError(f"task {task_id} is {task['state']}")
            if _fallback(task):
                _end_fallback(task, f"reserved for {', '.join(workers)}")
            task["workers"] = workers
            self._write(task)
        return {"task_id": task_id, "workers": workers}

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
        with self._locked(task_id) as task:
            if self._lapse(task):
                self._write(task)
            if task["state"] in FINISHED:
                raise TaskError(f"task {task_id} is {task['state']}")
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
            checkout = proj.checkout(task["commit"])
            tracked = [p for p in task["files"] if proj.tracked(task["commit"], p)]
            dirty = proj.dirty(checkout, tracked)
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
        return {"worker": worker, "claimed_utc": _now(), "code": LOADED_CODE,
                "checkout": str(checkout),
                "files": files, "working_hashes": hashes, "missing": missing}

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
            late = _expired_claim(task, worker)
            if late:
                now = {OPEN: "claim it again", CLAIMED: "another worker holds it now"}
                if task["state"] == OPEN and not _may_claim(task, worker):
                    now[OPEN] = f"it is held for workers matching {', '.join(task['workers'])}"
                raise TaskError(f"task {task_id}: your claim expired at {late['expired_utc']}; "
                                + now.get(task["state"], f"the task is {task['state']}"))
            if task["state"] != CLAIMED or task["claim"]["worker"] != worker:
                raise TaskError(f"task {task_id} is not claimed by this worker")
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
                        "instructions": "Fix or drop each rejected item and call submit_result "
                                        "again with those items only; items that passed stand."}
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
        settled = {o["finding"] for a in task["attempts"] for o in a["outcomes"]
                   if o["outcome"] == "passed"}
        sources = _Sources(self, task)
        out, seen = [], set()
        for raw in items:
            item, why = spec["item"](raw, task["payload"])
            finding = item["finding"] if item else (raw.get("finding") if isinstance(raw, dict)
                                                     else None)
            if why is None and (finding in seen or finding in settled):
                why = f"finding {finding} already has an item"
            for target in spec["checked"](item) if why is None else []:
                why = why or sources.check(target)
            if item:
                seen.add(finding)
            out.append({"finding": finding, "outcome": "rejected" if why else "passed",
                        "why": why, "item": item})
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
        task["finished_utc"] = _now()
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
        listed = {f["path"] for f in task["claim"]["files"]}
        return [p for p in diff_paths(self._diff_text(task)) if p in listed]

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
    """Holds a lock file, created exclusively; one older than LOCK_STALE_S is
    taken over, and one held past LOCK_WAIT_S refuses with busy."""
    deadline = time.monotonic() + LOCK_WAIT_S
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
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
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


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


def _since(stamp: Optional[str]) -> Optional[str]:
    if not stamp:
        return None
    try:
        return datetime.strptime(stamp.strip(), STAMP).strftime(STAMP)
    except ValueError:
        raise TaskError(f"finished_since {stamp!r} is not UTC as YYYY-MM-DDTHH:MM:SSZ") from None


def _finished_utc(task: dict) -> Optional[str]:
    """When the task finished; a record from before b12 has no finished_utc,
    so its withdrawal, lapse or last answer stands in."""
    if task["state"] not in FINISHED:
        return None
    if task.get("withdrawn"):
        return task["withdrawn"]["withdrawn_utc"]
    claim = task["claim"] or {}
    last = task["attempts"][-1]["submitted_utc"] if task["attempts"] else None
    return task.get("finished_utc") or claim.get("expired_utc") or last or task["created_utc"]


def _holds_row(task: dict) -> dict:
    row = {"workers": task["workers"]} if task.get("workers") else {}
    if task.get("pair"):
        row["side"] = task["pair"]["side"]
    if task.get("part"):
        row["part"] = f"{task['part']['number']} of {task['part']['of']} of {task['part']['read']}"
    return row


def _claims_row(task: dict) -> dict:
    row = {"worker": task["claim"]["worker"]} if task["claim"] else {}
    if task.get("claims"):
        row["expired_claims"] = len(task["claims"])
    return row


def _patterns(workers) -> Optional[List[str]]:
    out = [w.strip() for w in workers or [] if isinstance(w, str) and w.strip()]
    return out or None


def _claim_order(task: dict) -> tuple:
    """Pull request reads first, then by age, a split read's parts at its
    own age and in order."""
    part = task.get("part") or {}
    return (POSTED_BY_PR.fullmatch(task["caller"]) is None,
            part.get("posted_utc") or task["created_utc"], part.get("number", 0), task["task_id"])


def _may_claim(task: dict, worker: str) -> bool:
    patterns = task.get("workers")
    return not patterns or any(fnmatch.fnmatchcase(worker, p) for p in patterns)


def _notes(task: dict, latest: str = "") -> str:
    """Every attempt's note, then latest, each once, one per line."""
    notes = [a.get("note", "").strip() for a in task["attempts"]] + [latest.strip()]
    return "\n".join(dict.fromkeys(n for n in notes if n))


class _Sources:
    """The task's files as quote sources, read once per check."""

    def __init__(self, board: Board, task: dict):
        self.board, self.task = board, task
        self.diff = board._diff_text(task)
        self.cache: Dict[str, Optional[str]] = {}

    def _text(self, path: str) -> Optional[str]:
        if path not in self.cache:
            proj = self.board._project(self.task["project"])
            hashes = self.task["claim"]["working_hashes"]
            if path in hashes:
                text, digest = proj.read_working(path)
                self.cache[path] = text if digest == hashes[path] else None
            else:
                self.cache[path] = proj.show(self.task["commit"], path)
        return self.cache[path]

    def check(self, target: dict) -> Optional[str]:
        """Why one of a checked item's quotes fails, or None; target is one of
        the kind's `checked`, its `what` the quote's field, and `changed`
        when it must be from a changed file."""
        what = target.get("what", "quote")
        listed = [f["path"] for f in self.task["claim"]["files"]]
        if target.get("changed"):
            listed = self.board._changed(self.task)
        name = target["file"].strip().replace("\\", "/")
        path = next((p for p in listed if p == name or name.endswith("/" + p)
                     or p.endswith("/" + name)), None)
        if path is None:
            return f"{target['file']!r} is not one of the task's " + (
                "changed files" if target.get("changed") else "files")
        try:
            text = self._text(path)
        except ProjectError as exc:
            return f"{path} could not be read: {exc}"
        if text is None:
            return f"{path} changed since the claim; its quotes cannot be checked"
        finding = {"claim": target["claim"], "file": path, "quote": target["quote"]}
        files = {path: text}
        outcome = adjudication.judge_file_finding(finding, adjudication.file_sources(files),
                                                  adjudication.file_hunk_spans(self.diff, files))
        if outcome == adjudication.HEDGE and target["hedge_ok"]:
            return None
        return {adjudication.KEPT: None,
                adjudication.QUOTE: f"the {what} is not in {path} at {self.task['commit'][:12]}",
                adjudication.HEDGE: f"the {target['field']} hedges",
                adjudication.LINK: f"the {target['field']} names only code outside the "
                                   f"changed part the {what} is from",
                }.get(outcome, "the item has no checkable content")


def _deny(proj: Project, value, what: str) -> None:
    text = json.dumps(value, ensure_ascii=False)
    for pattern in proj.deny_patterns():
        if pattern.search(text):
            raise TaskError(f"{what} matches {proj.name}'s denylist; nothing was sent")


def _read_diff(proj: Project, base: str, head: str, whole: Optional[List[str]] = None,
               deleted: Optional[List[str]] = None):
    """(the diff's record fields, its text, the changed paths at head), the
    change to the whole files (and the deleted ones) alone when given, or
    ProjectError when the change is empty, over the kind's cap, or misses a
    whole or deleted file."""
    full = proj.resolve(base)
    text, changed, lines, files = proj.diff(full, head, whole and whole + (deleted or []))
    if not text.strip():
        raise ProjectError(f"no change from {full[:12]} to {head[:12]}")
    unchanged = [p for p in whole or [] if p not in changed]
    if unchanged:
        raise ProjectError(f"whole names files the change does not have at {head[:12]}: "
                           + ", ".join(unchanged))
    gone = {path for path, _, deleted_here in board_split.file_lines(text) if deleted_here}
    kept = [p for p in deleted or [] if p not in gone]
    if kept:
        raise ProjectError(f"deleted names files the change does not delete by {head[:12]}: "
                           + ", ".join(kept))
    if lines > kinds.MAX_DIFF_LINES or files > kinds.MAX_DIFF_FILES:
        raise ProjectError(f"the diff has {lines} changed lines in {files} files, over the "
                           f"cap of {kinds.MAX_DIFF_LINES} lines and {kinds.MAX_DIFF_FILES} "
                           "files: post it in parts")
    changed = [proj.check_path(p) for p in changed]
    return {"base": full, "changed_lines": lines, "changed_files": files}, text, changed


def _diff_stats(diff: dict) -> dict:
    return {k: diff[k] for k in ("base", "changed_lines", "changed_files")}


def _spec(task: dict) -> dict:
    """The task's kind at the version it was posted under."""
    return kinds.spec(task["kind"], task.get("kind_version"))


def _bundle(task: dict, directory: Path) -> dict:
    kind = _spec(task)
    last = task["attempts"][-1]["outcomes"] if task["attempts"] else []
    bundle = {"task_id": task["task_id"], "kind": task["kind"], "kind_version": kind["version"],
              "instructions": kind["instructions"], "commit": task["commit"],
              "checkout": task["claim"]["checkout"]}
    if task.get("diff"):
        bundle["diff"] = {"read_from": str(directory / task["diff"]["path"]),
                          **_diff_stats(task["diff"])}
    bundle["files"] = task["claim"]["files"]
    if "findings" in task["payload"]:
        bundle["findings"] = [{"index": i, **f}
                              for i, f in enumerate(task["payload"]["findings"])]
    if task["payload"].get("whole"):
        bundle["whole"] = task["payload"]["whole"]
    if task.get("part"):
        bundle["part"] = {k: task["part"][k] for k in ("number", "of", "read")}
    if task["payload"].get("earlier"):
        bundle["earlier"] = [{"index": i, **f} for i, f in enumerate(task["payload"]["earlier"])]
    if task["payload"].get("replies"):
        bundle["replies"] = task["payload"]["replies"]
    bundle.update({"question": task["payload"]["question"], "attempt": len(task["attempts"]) + 1,
                   "rejected": [{"finding": o["finding"], "why": o["why"]} for o in last
                                if o["outcome"] == "rejected"]})
    return bundle


def _view(task: dict) -> dict:
    """What a submitter gets back: the state, and once done, only the items
    whose quotes were checked, the unclear ones, and what failed."""
    view = {"task_id": task["task_id"], "kind": task["kind"], "state": task["state"],
            "commit": task["commit"], "kind_version": task["kind_version"],
            "judge_version": task["judge_version"]}
    if task.get("workers"):
        view["workers"] = task["workers"]
    if task.get("diff"):
        view["diff"] = _diff_stats(task["diff"])
    if task["claim"]:
        view["worker"] = task["claim"]["worker"]
        if task["claim"].get("expired_utc"):
            view["claim_expired_utc"] = task["claim"]["expired_utc"]
    if task.get("claims"):
        view["expired_claims"] = [{k: c[k] for k in ("worker", "claimed_utc", "expired_utc")}
                                  for c in task["claims"]]
    if task.get("superseded_claims"):
        view["superseded_claims"] = [{k: c.get(k) for k in ("worker", "claimed_utc", "code",
                                                            "superseded_utc")}
                                     for c in task["superseded_claims"]]
    if task["state"] == DONE:
        view["result"] = task["result"]
    if task["state"] in FINISHED:
        view["finished_utc"] = _finished_utc(task)
    if task["failure"]:
        view["failure"] = task["failure"]
    if task.get("withdrawn"):
        view["withdrawn"] = task["withdrawn"]
    if task.get("pair"):
        view["pair"] = task["pair"]
    if task.get("fallbacks"):
        view["fallbacks"] = task["fallbacks"]
    if task["claim"] and task["claim"]["missing"]:
        view["missing_files"] = task["claim"]["missing"]
    return view
