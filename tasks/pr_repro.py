"""The repro of each blocker a pull request's reads hold, run at the head the read saw and kept beside the review in its record and in the board's ledger (ADR-0105); shadow only: no verdict, hold or post reads a result."""

import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional

from tasks import pool_budget, repro_runner
from tasks.board import STAMP, Board, TaskError
from tasks.projects import Project

REPRO_VERSION = "rp1"
TRIES = 3
KEYS = ("task_id", "finding")


def ledger_path(board: Board, project: str) -> Path:
    return pool_budget.folder(board) / f"{project}.repros.jsonl"


def jobs(board: Board, record: dict) -> List[dict]:
    """The blockers with a repro in the done reads of the record's head (its first read, its pair's
    and its full read), each with the commit its read was at."""
    ids = (record.get("task_id"), record.get("pair_task"), *(record.get("group_tasks") or []),
           (record.get("full_read") or {}).get("task_id"))
    out = []
    for task_id in dict.fromkeys(i for i in ids if i):
        try:
            view = board.peek(task_id)
        except (TaskError, OSError, ValueError, KeyError):
            continue
        out += [{"task_id": task_id, "finding": b["finding"], "head": view["commit"], "repro": b["repro"]}
                for b in (view.get("result") or {}).get("blockers", []) if b.get("repro")]
    return out


def _row(entry: dict, job: dict) -> Optional[dict]:
    return next((r for r in entry["items"] if all(r[k] == job[k] for k in KEYS)), None)


def due(row: Optional[dict]) -> bool:
    """No row yet, or an error or a GPU-busy refusal with tries left."""
    return row is None or (
        (row["status"] == repro_runner.ERROR or bool(row.get("retry"))) and row.get("attempts", 1) < TRIES)


def step(board: Board, proj: Project, record: dict, save: Callable[[], None],
         clock: Callable[[], float] = time.monotonic, run: Optional[Callable] = None) -> List[str]:
    """Runs the repro of each blocker of the record's head with no result yet, at most the rule's
    per_head, and none after the rule's pass_s since the first; the project's rule
    names what may run. Never raises, and changes nothing in the record but its repro entry.
    The lines say what ran."""
    rule = proj.repro
    if rule is None:
        return []
    entry = record.get("repro") or {"version": REPRO_VERSION, "items": []}
    started, ran = clock(), []
    try:
        for job in jobs(board, record)[:rule.per_head]:
            prior = _row(entry, job)
            if not due(prior):
                continue
            if clock() - started >= rule.pass_s:
                break
            repro = job["repro"]
            result = (run or repro_runner.run)(proj, rule, job["head"], repro["command"], repro.get("cwd", ""), clock=clock)
            row = {**{k: job[k] for k in KEYS}, "command": repro["command"], "cwd": repro.get("cwd", ""),
                   **result, "attempts": (prior or {}).get("attempts", 0) + 1,
                   "ran_utc": datetime.now(timezone.utc).strftime(STAMP)}
            if prior is None:
                entry["items"].append(row)
            else:
                entry["items"][entry["items"].index(prior)] = row
            record["repro"] = entry
            pool_budget.append(ledger_path(board, proj.name), [{"project": proj.name, "pr": record.get("pr"),
                                                                "version": REPRO_VERSION, **row}])
            ran.append(row)
            save()
    except Exception as exc:  # noqa: BLE001
        entry["error"] = f"{type(exc).__name__}: {exc}"[:300]
        record["repro"] = entry
        save()
    if not ran:
        return []
    counts = {s: sum(1 for r in ran if r["status"] == s) for s in repro_runner.STATUSES}
    return ["repro: " + ", ".join(f"{n} {s}" for s, n in counts.items() if n) + f" at {str(record.get('head'))[:12]}"]
