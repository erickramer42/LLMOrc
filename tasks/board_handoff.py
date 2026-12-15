"""Stranded claims and split parts on the task board, and a pull request read handed to named workers with a brief each (ADR-0042); board records only, no git or network."""

import contextlib
import json
import math
import string
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

from tasks import board as board_module
from tasks import board_split
from tasks.board_records import CLAIMED, FINISHED, OPEN, POSTED_BY_PR, STAMP, TaskError
from tasks.board_split import SPLIT
from tasks.projects import worker_matches

MINUTES = 30
PER_WORKER = 4
HISTORIES = ("claims", "superseded_claims", "withdrawn_claims")
ROOT = Path(__file__).resolve().parent.parent

BRIEF = """You are task board worker {worker}. Read pull request #{pr} of project {project} at commit {commit}: {count} held for you alone, taken in this order, one claim at a time.

{tasks}

For each task, run from {root}:
1. Claim it: {env}python -m tasks claim <task_id> --worker {worker}
   The claim prints the instructions, the diff (diff.read_from) and the files to read (files[].read_from, and shared[] on a later part). Follow its instructions.
2. Read the diff and every listed file whole, first line to last, with no range skipped. Read a shared[] file whole too unless you read it whole for an earlier task here.
3. Write the answer's items, as the instructions describe, to that task's own scratch file named above; no other reader writes it. With no findings, write [].
4. Submit: {env}python -m tasks submit-result <task_id> <scratch file> --worker {worker} --note "<note>"
   The note names every changed file of the task, each followed by exactly (full) or (part) with nothing else inside the brackets: (full) only for a file read whole.
5. A reply with status retry lists rejected items: fix or drop each, write only those to the scratch file, and submit again.
Never claim or answer a task not listed here, and never a read held for m36-hold (an experiment read).
Reply with each task id and its final state."""


def _when(stamp: str) -> datetime:
    return datetime.strptime(stamp, STAMP).replace(tzinfo=timezone.utc)


def _claims(task: dict) -> List[dict]:
    return [c for c in [task["claim"], *(c for h in HISTORIES for c in task.get(h) or [])] if c]


def _activity(task: dict) -> Dict[str, str]:
    """Each worker's last claim or answer on the task."""
    out: Dict[str, str] = {}
    for claim in _claims(task):
        sent = claim.get("attempts") or (task["attempts"] if claim is task["claim"] else [])
        for stamp in [claim["claimed_utc"], *(a["submitted_utc"] for a in sent)]:
            out[claim["worker"]] = max(out.get(claim["worker"], ""), stamp)
    return out


def _last(task: dict) -> str:
    """When the claim was made or last answered."""
    return task["attempts"][-1]["submitted_utc"] if task["attempts"] else task["claim"]["claimed_utc"]


def _tasks(board) -> List[dict]:
    """Every task as it stands, a lapsed claim or idle part's hold ended."""
    out = []
    for path in sorted(board.dir.glob("task_*.json")) if board.dir.is_dir() else []:
        task = json.loads(path.read_text(encoding="utf-8"))
        if task["state"] == CLAIMED or board_split.held_part(task):
            with contextlib.suppress(TaskError):
                task = board._current(task["task_id"])
        out.append(task)
    return out


def _pr(task: dict) -> Optional[int]:
    found = POSTED_BY_PR.fullmatch(task["caller"])
    return int(found.group(1)) if found else None


def _where(task: dict) -> dict:
    part = task.get("part")
    return {"task_id": task["task_id"], "read": part["read"] if part else task["task_id"],
            **({"part": f"{part['number']} of {part['of']}"} if part else {}), "pr": _pr(task),
            "poster": task["caller"]}


def _held_since(task: dict, by_id: Dict[str, dict]) -> str:
    """When a part was last held anew: its read's last claim or answer, its
    reservation, or its fall back to the pool."""
    read = by_id.get(task["part"]["read"])
    parts = [by_id[i] for i in read["split"]["parts"] if i in by_id] if read and read.get("split") else [task]
    fallback = (task.get("fallbacks") or [{}])[-1].get("held_utc") or ""
    return max(board_split.last_active(parts or [task]), task.get("reserved_utc") or "", fallback)


def stranded(board, minutes: float = MINUTES) -> dict:
    """Claims with no claim or answer for minutes, and open parts held for
    patterns no live worker matches, idle for minutes; a live worker claimed
    or answered a task within minutes."""
    now = board_module._utc()
    since = now - timedelta(minutes=minutes)
    tasks = _tasks(board)
    by_id = {t["task_id"]: t for t in tasks}
    live = sorted({w for t in tasks for w, s in _activity(t).items() if _when(s) >= since})
    claims, parts = [], []
    for task in tasks:
        if task["state"] == CLAIMED and _when(_last(task)) < since:
            claims.append({**_where(task), "worker": task["claim"]["worker"],
                           "claimed_utc": task["claim"]["claimed_utc"], "last_utc": _last(task),
                           "minutes": int((now - _when(_last(task))).total_seconds() // 60)})
        elif (task["state"] == OPEN and task.get("part") and task.get("workers")
              and not any(worker_matches(w, p) for w in live for p in task["workers"])):
            held = _held_since(task, by_id)
            if _when(held) < since:
                parts.append({**_where(task), "workers": task["workers"], "held_utc": held,
                              "minutes": int((now - _when(held)).total_seconds() // 60)})
    return {"minutes": minutes, "live": live, "claims": claims, "parts": parts}


def stranded_lines(out: dict) -> List[str]:
    def at(row):
        part = f", part {row['part']} of {row['read']}" if "part" in row else ""
        by = f"pr {row['pr']}" if row["pr"] is not None else f"posted by {row['poster']}"
        return f"{row['task_id']} ({by}{part})"
    lines = [f"claim {at(r)}: {r['worker']} claimed {r['claimed_utc']}, nothing since "
             f"{r['last_utc']} ({r['minutes']} min)" for r in out["claims"]]
    lines += [f"part {at(r)}: held for {', '.join(r['workers'])}, which no live worker matches, "
              f"since {r['held_utc']} ({r['minutes']} min)" for r in out["parts"]]
    return lines or [f"nothing stranded past {out['minutes']:g} min"]


def _names(prefix: str, pr: int, count: int, tasks: List[dict]) -> List[str]:
    """count worker names prefix-<pr>a, b, ..., skipping any a task names."""
    used = {n for t in tasks for n in [*(c["worker"] for c in _claims(t)), *(t.get("workers") or [])]}
    free = [f"{prefix}-{pr}{c}" for c in string.ascii_lowercase if f"{prefix}-{pr}{c}" not in used]
    if len(free) < count:
        raise TaskError(f"no free worker names left under {prefix}-{pr}")
    return free[:count]


def _groups(tasks: List[dict], per: int = PER_WORKER) -> List[List[dict]]:
    """The tasks in order, in as few groups of about per as balance evenly."""
    if not tasks:
        return []
    size, extra = divmod(len(tasks), math.ceil(len(tasks) / per))
    out, at = [], 0
    for k in range(math.ceil(len(tasks) / per)):
        n = size + (1 if k < extra else 0)
        out.append(tasks[at:at + n])
        at += n
    return out


def brief(board, read: dict, worker: str, tasks: List[dict], scratch: Path) -> str:
    rows = []
    for task in tasks:
        part = task.get("part")
        what = (f"part {part['number']} of {part['of']}, files {', '.join(task['payload']['whole'])}"
                if part else "the whole read")
        rows.append(f"- {task['task_id']}: {what}; scratch file {scratch / (task['task_id'] + '.json')}")
    default = board_module.records_dir() / "tasks"
    env = "" if board.dir.resolve() == default.resolve() else f"LLMORCH_RECORDS_DIR={board.dir.parent} "
    count = f"{len(tasks)} task" + ("s" if len(tasks) > 1 else "")
    return BRIEF.format(worker=worker, pr=_pr(read), project=read["project"],
                        commit=read["commit"][:12], count=count, tasks="\n".join(rows),
                        root=ROOT, env=env)


def _take(board, task: dict, minutes: float, reason: str) -> Optional[str]:
    """Why the task stays with its worker, else None once it is open to take:
    a claim with a claim or answer within minutes stays, an older one is
    withdrawn with the reason."""
    if task["state"] != CLAIMED:
        return None
    if _when(_last(task)) >= board_module._utc() - timedelta(minutes=minutes):
        return f"claimed or answered within {minutes:g} min"
    try:
        board.release(task["task_id"], reason)
    except TaskError as exc:
        return str(exc)
    return None


def hand_off(board, task_id: str, to: str, minutes: float = MINUTES,
             reason: Optional[str] = None, scratch: Optional[Path] = None) -> dict:
    """Hands a pull request read's unfinished tasks (a split read's parts, else
    the read) to workers to-<pr>a, b, ..., about PER_WORKER tasks each:
    each stale claim withdrawn (_take), each task reserved, and a brief
    per worker. A paired read or one posted by no pull request is refused."""
    first = board._read(task_id)
    read = board._read(first["part"]["read"]) if first.get("part") else first
    pr, at = _pr(read), f"read {read['task_id']}"
    if pr is None:
        raise TaskError(f"{at} was posted by {read['caller']}, not by a pull request (pr-<n>); "
                        "hand-off takes pull request reads only")
    if read.get("pair"):
        raise TaskError(f"{at} is side {read['pair']['side']} of a pair, whose readers are "
                        "measured; it is not handed off")
    targets = board._parts(read) if read["state"] == SPLIT else [board._current(read["task_id"])]
    unfinished = [t for t in targets if t["state"] not in FINISHED]
    if not unfinished:
        raise TaskError(f"{at} has no unfinished task")
    reason = reason or f"no claim or answer for {minutes:g} min; handed off to {to}-{pr}"
    left, open_ = [], []
    for task in unfinished:
        why = _take(board, task, minutes, reason)
        if why:
            left.append({"task_id": task["task_id"], "worker": task["claim"]["worker"], "why": why})
        else:
            open_.append(task)
    released = [t["task_id"] for t in open_ if t["state"] == CLAIMED]
    groups = _groups(open_)
    scratch = Path(scratch or Path(tempfile.gettempdir()) / "tasks-hand-off")
    scratch.mkdir(parents=True, exist_ok=True)
    out = []
    for worker, group in zip(_names(to, pr, len(groups), _tasks(board)), groups):
        held = []
        for task in group:
            try:
                board.reserve(task["task_id"], [worker])
                held.append(board._read(task["task_id"]))
            except TaskError as exc:
                left.append({"task_id": task["task_id"], "why": str(exc)})
        if held:
            out.append({"worker": worker, "tasks": [t["task_id"] for t in held],
                        "brief": brief(board, read, worker, held, scratch)})
    return {"read": read["task_id"], "pr": pr, "released": released, "reason": reason,
            "left": left, "reservations": out}


def hand_off_lines(out: dict) -> List[str]:
    lines = [f"read {out['read']} (pr {out['pr']})"]
    if out["released"]:
        lines.append(f"claims withdrawn ({out['reason']}): {', '.join(out['released'])}")
    lines += [f"left {r['task_id']}" + (f" with {r['worker']}" if r.get("worker") else "")
              + f": {r['why']}" for r in out["left"]]
    for r in out["reservations"]:
        lines += ["", f"=== brief for {r['worker']}: {', '.join(r['tasks'])} ===", r["brief"]]
    return lines
