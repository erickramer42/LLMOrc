"""The worker pool's cost ledger and the stage of a local day's spend (ADR-0006); files only, no network."""

import json
from datetime import datetime
from pathlib import Path
from typing import List, NamedTuple, Optional

from tasks.board import Board, TaskError

OPEN, WARNING, LIGHT_ONLY, REACHED = "open", "warning", "light only", "budget reached"
WARN_SHARE = 0.8


class Limits(NamedTuple):
    daily_usd: float
    light_overflow_usd: float


def folder(board: Board) -> Path:
    return board.dir.parent / "worker_pool"


def ledger_path(board: Board, project: str) -> Path:
    return folder(board) / f"{project}.costs.jsonl"


def health_path(board: Board, project: str) -> Path:
    return folder(board) / f"{project}.health.json"


def day_of(when: datetime) -> str:
    return when.astimezone().date().isoformat()


def entry(read: dict, when: datetime) -> dict:
    """The ledger line for one read: its calls' turns, cost and time summed."""
    calls = read.get("calls") or []
    return {"time": when.astimezone().isoformat(timespec="seconds"), "day": day_of(when),
            "task_id": read["task_id"], "pr": read["pr"], "poster": read.get("poster"),
            "side": read.get("side"),
            "worker": read["worker"], "model": read.get("model"), "outcome": read["outcome"],
            "calls": len(calls), "turns": sum(c.get("num_turns") or 0 for c in calls),
            "cost_usd": round(sum(c["total_cost_usd"] for c in calls), 4),
            "duration_ms": sum(c.get("duration_ms") or 0 for c in calls),
            "secs": read.get("secs")}


def append(path: Path, entries: List[dict]) -> None:
    if not entries:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.writelines(json.dumps(e, ensure_ascii=False) + "\n" for e in entries)


def spent(path: Path, day: str) -> tuple:
    """(dollars, reads) the ledger holds for the day; raises TaskError on a
    line that is not a ledger entry, so an unreadable ledger claims nothing."""
    total, reads = 0.0, 0
    if not path.is_file():
        return total, reads
    for n, text in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        try:
            item = json.loads(text)
            cost = float(item["cost_usd"])
            same_day = item["day"] == day
        except (ValueError, KeyError, TypeError):
            raise TaskError(f"{path.name} line {n} is not a ledger entry") from None
        if same_day:
            total, reads = total + cost, reads + 1
    return round(total, 4), reads


def stage(dollars: float, limits: Limits) -> str:
    if dollars >= limits.daily_usd + limits.light_overflow_usd:
        return REACHED
    if dollars >= limits.daily_usd:
        return LIGHT_ONLY
    if dollars >= WARN_SHARE * limits.daily_usd:
        return WARNING
    return OPEN


def today(path: Path, when: datetime, limits: Limits) -> dict:
    """The day's spend, reads, dollars per read and stage, for the health file."""
    day = day_of(when)
    dollars, reads = spent(path, day)
    return {"day": day, "spent_usd": dollars, "reads": reads,
            "usd_per_read": round(dollars / reads, 2) if reads else None,
            "stage": stage(dollars, limits), "daily_usd": limits.daily_usd,
            "light_overflow_usd": limits.light_overflow_usd}


def describe(budget: dict) -> str:
    return (f"pool budget {budget['stage']}: ${budget['spent_usd']:.2f} of "
            f"${budget['daily_usd']:g} spent {budget['day']}, {budget['reads']} reads"
            + (f" at ${budget['usd_per_read']:.2f} each" if budget["usd_per_read"] else "")
            + (f", light reads to ${budget['daily_usd'] + budget['light_overflow_usd']:g}"
               if budget["stage"] == LIGHT_ONLY else ""))


def current(board: Board, project: str, when: datetime) -> Optional[dict]:
    """The budget the pool's last pass found, when it is today's and past the warning share."""
    try:
        health = json.loads(health_path(board, project).read_text(encoding="utf-8"))
        budget = health["budget"]
        late = budget["day"] == day_of(when) and budget["stage"] != OPEN
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return budget if late else None
