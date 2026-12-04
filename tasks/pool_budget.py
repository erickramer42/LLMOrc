"""The worker pool's entry in projects.json, its cost ledger and the stage of a local day's spend (ADR-0006); files only, no network."""

import json
from datetime import datetime
from pathlib import Path
from typing import List, NamedTuple, Optional, Tuple

from tasks.board import Board, TaskError
from tasks.projects import ProjectError, projects_path

OPEN, WARNING, LIGHT_ONLY, REACHED = "open", "warning", "light only", "budget reached"
WARN_SHARE = 0.8
MODEL_SLOT = "{model}"


class Limits(NamedTuple):
    daily_usd: float
    light_overflow_usd: float


def limits(project: str, entry: dict) -> Limits:
    """The pool entry's day cap and light overflow; raises ProjectError."""
    daily, overflow = entry.get("daily_usd"), entry.get("light_overflow_usd", 0)
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (daily, overflow)
               ) or daily <= 0 or overflow < 0:
        raise ProjectError(f"project {project!r}: pool takes daily_usd, a positive number of "
                           "dollars, and light_overflow_usd, zero or more")
    return Limits(float(daily), float(overflow))


class PoolSpec(NamedTuple):
    """A project's pool from projects.json: the command, with MODEL_SLOT
    where the model goes; the strong and light models; the paths that take
    the strong one; the prefix of each worker's name; the day's limits; and
    whether a second model checks each blocker (pr_verify)."""
    command: Tuple[str, ...]
    strong: str
    light: str
    strong_paths: Tuple[str, ...]
    prefix: str
    limits: Limits
    check_blockers: bool = False


def pool_spec(board: Board, project: str) -> PoolSpec:
    """The project's pool entry, checked; raises ProjectError."""
    path = Path(board.projects_file or projects_path())
    try:
        entry = json.loads(path.read_text(encoding="utf-8"))["projects"][project]["pool"]
    except (OSError, ValueError, KeyError, TypeError):
        entry = None
    if entry is None:
        raise ProjectError(f"project {project!r} has no pool in {path.name}")
    command = entry.get("command") if isinstance(entry, dict) else None
    if (not isinstance(command, list) or not command
            or not all(isinstance(a, str) for a in command)
            or sum(a.count(MODEL_SLOT) for a in command) != 1):
        raise ProjectError(f"project {project!r}: pool.command takes a list of strings "
                           f"with {MODEL_SLOT} once")
    texts = [entry.get(k) for k in ("strong_model", "light_model", "workers")]
    if not all(isinstance(t, str) and t.strip() for t in texts):
        raise ProjectError(f"project {project!r}: pool takes strong_model, light_model and "
                           "workers, each a non-empty string")
    strong_paths = entry.get("strong_paths", [])
    if not isinstance(strong_paths, list) or not all(isinstance(p, str) for p in strong_paths):
        raise ProjectError(f"project {project!r}: pool.strong_paths takes a list of paths")
    check = entry.get("check_blockers", False)
    if not isinstance(check, bool):
        raise ProjectError(f"project {project!r}: pool.check_blockers takes true or false")
    return PoolSpec(tuple(command), texts[0], texts[1], tuple(strong_paths), texts[2],
                    limits(project, entry), check)


def configured(projects_file: Path, project: str) -> Optional[Limits]:
    """The project's pool limits in the projects file; None when it has no
    pool; raises ProjectError on a pool whose limits are not numbers."""
    try:
        entry = json.loads(projects_file.read_text(encoding="utf-8"))["projects"][project]["pool"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return limits(project, entry) if isinstance(entry, dict) else None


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


def entries(path: Path) -> List[dict]:
    """Every ledger entry, cost as a float; raises TaskError on a line that
    is not a ledger entry, so an unreadable ledger claims nothing."""
    rows = []
    if not path.is_file():
        return rows
    for n, text in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        try:
            item = json.loads(text)
            item["cost_usd"] = float(item["cost_usd"])
            if not isinstance(item["day"], str):
                raise TypeError
        except (ValueError, KeyError, TypeError):
            raise TaskError(f"{path.name} line {n} is not a ledger entry") from None
        rows.append(item)
    return rows


def spent(path: Path, day: str) -> tuple:
    """(dollars, reads) the ledger holds for the day."""
    costs = [e["cost_usd"] for e in entries(path) if e["day"] == day]
    return round(sum(costs), 4), len(costs)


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
