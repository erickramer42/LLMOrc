"""The cost view's figures from the pool's cost ledger, the board's task records, the measured savings file and session transcripts (ADR-0015); files only, no network."""

import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from typing import Dict, List, Optional

from scripts import token_burn
from tasks import dispatch_ledger, pool_budget, profile_pin
from tasks.board import Board, TaskError
from tasks.board_records import _finished_utc
from tasks.projects import projects_path

SAVINGS_FILE = Path(__file__).resolve().parent.parent / "docs" / "measured_savings.json"
SINGLE = "single"
WORKER_SUFFIX = re.compile(r"-(?:[0-9a-f]{6}|[0-9a-f]{16}|\d+)$")
STAMP = "%Y-%m-%dT%H:%M:%SZ"
TOP_SESSIONS = 10


def window(today: date, days: int) -> List[str]:
    return [(today - timedelta(days=n)).isoformat() for n in range(days - 1, -1, -1)]


def _start(today: date, days: int) -> datetime:
    """Local midnight of the window's first day."""
    return datetime.combine(today - timedelta(days=days - 1), datetime.min.time()).astimezone()


def pool(board: Board, project: str, today: date, days: int) -> dict:
    """Spend per local day against the cap, split by pair side, and dollars
    per read by model and side, over the window ending today."""
    days_shown = window(today, days)
    rows = [r for r in pool_budget.entries(pool_budget.ledger_path(board, project))
            if r["day"] in days_shown]
    cap = pool_budget.configured(Path(board.projects_file or projects_path()), project)
    per_day = {d: {"day": d, "spent_usd": 0.0, "reads": 0, "by_side": {}, "route_usd": 0.0}
               for d in days_shown}
    models: Dict[tuple, dict] = {}
    for r in rows:
        side = r.get("side") or SINGLE
        day = per_day[r["day"]]
        day["spent_usd"] += r["cost_usd"]
        day["route_usd"] += r["cost_usd"] if r.get("route") else 0.0
        day["reads"] += 1
        day["by_side"][side] = day["by_side"].get(side, 0.0) + r["cost_usd"]
        key = (r.get("model") or "unknown", side)
        group = models.setdefault(key, {"model": key[0], "side": key[1], "reads": 0,
                                        "not_done": 0, "cost_usd": 0.0})
        group["reads"] += 1
        group["not_done"] += r.get("outcome") != "done"
        group["cost_usd"] += r["cost_usd"]
    for day in per_day.values():
        day["spent_usd"] = round(day["spent_usd"], 2)
        day["by_side"] = {k: round(v, 2) for k, v in day["by_side"].items()}
        own = day.pop("route_usd")
        day["stage"] = pool_budget.stage(round(day["spent_usd"] - own, 2), cap) if cap else None
    by_model = sorted(models.values(), key=lambda g: (-g["cost_usd"], g["model"], g["side"]))
    for g in by_model:
        g["cost_usd"] = round(g["cost_usd"], 2)
        g["usd_per_read"] = round(g["cost_usd"] / g["reads"], 2)
    done = [r["cost_usd"] for r in rows if r.get("outcome") == "done"]
    return {"cap": cap._asdict() if cap else None, "days": list(per_day.values()),
            "by_model": by_model, "spent_usd": round(sum(r["cost_usd"] for r in rows), 2),
            "reads": len(rows), "done_reads": len(done),
            "median_usd_per_done_read": round(median(done), 4) if done else None}


def _utc(stamp: str) -> datetime:
    return datetime.strptime(stamp, STAMP).replace(tzinfo=timezone.utc)


def worker_family(worker: str) -> str:
    """A worker's name without the per-read or per-session suffix: the pool's
    havne-sub-pool-3f9a1c and havne-sub-pool-77e0b2 are one row, and
    stdio-2c60d0fd785d401f is stdio."""
    return WORKER_SUFFIX.sub("", worker)


def first_claim(task: dict) -> Optional[dict]:
    claims = [*(task.get("claims") or []), *(task.get("superseded_claims") or []), task["claim"]]
    claims = [c for c in claims if c and c.get("claimed_utc")]
    return min(claims, key=lambda c: c["claimed_utc"]) if claims else None


def _spread(values: List[float]) -> dict:
    ordered = sorted(values)
    return {"n": len(ordered),
            "median_minutes": round(median(ordered), 1) if ordered else None,
            "p90_minutes": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.9))], 1)
            if ordered else None}


def projects(board: Board) -> dict:
    """The project names in the projects file, with whether each has a pool, and
    the one to show first: the first with a pool, else the first; names only."""
    path = Path(board.projects_file or projects_path())
    try:
        entries = json.loads(profile_pin.read_path(path).read_text(encoding="utf-8"))["projects"]
        rows = [{"name": name, "pool": isinstance(e, dict) and isinstance(e.get("pool"), dict)}
                for name, e in sorted(entries.items())]
    except (OSError, ValueError, KeyError, AttributeError):
        raise TaskError(f"{path.name} is not a projects file: copy examples/projects.example.json "
                        "and name your projects") from None
    return {"projects": rows, "default": next((r["name"] for r in rows if r["pool"]),
                                              rows[0]["name"] if rows else None)}


def pool_prefix(board: Board, project: str) -> Optional[str]:
    """The prefix of the project's pool workers' names, None without a pool."""
    try:
        entry = json.loads(profile_pin.read_path(Path(board.projects_file or projects_path())).read_text(
            encoding="utf-8"))["projects"][project]["pool"]["workers"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return entry if isinstance(entry, str) and entry else None


def board_view(board: Board, project: str, since: datetime, now: datetime,
               prefix: Optional[str] = None) -> dict:
    """Reads by worker and time to first claim for the project's tasks
    posted since the window began; open tasks give their wait so far. Done
    reads are also counted per local day of finishing, by worker family, and
    those not answered by a worker with the pool's prefix as free."""
    workers: Dict[str, dict] = {}
    per_day: Dict[str, Dict[str, int]] = {}
    free_days: Dict[str, int] = {}
    waits: Dict[str, List[float]] = {}
    open_waits = []
    for path in sorted(board.dir.glob("task_*.json")):
        try:
            task = json.loads(path.read_text(encoding="utf-8"))
            created = _utc(task["created_utc"])
        except (OSError, ValueError, KeyError, TypeError):
            raise TaskError(f"{path.name} is not a task record") from None
        if task.get("project") != project or created < since:
            continue
        claim = first_claim(task)
        if claim is None:
            if task["state"] == "open":
                open_waits.append((now - created).total_seconds() / 60)
            continue
        family = worker_family(claim["worker"])
        waits.setdefault(family, []).append(
            (_utc(claim["claimed_utc"]) - created).total_seconds() / 60)
        answered = worker_family((task["claim"] or claim)["worker"])
        row = workers.setdefault(answered, {"worker": answered, "done": 0, "failed": 0,
                                            "withdrawn": 0, "other": 0})
        row[task["state"] if task["state"] in ("done", "failed", "withdrawn") else "other"] += 1
        if task["state"] == "done":
            day = _utc(_finished_utc(task)).astimezone().date().isoformat()
            per_day.setdefault(day, {})
            per_day[day][answered] = per_day[day].get(answered, 0) + 1
            if not (prefix and (task["claim"] or claim)["worker"].startswith(prefix)):
                free_days[day] = free_days.get(day, 0) + 1
    return {"reads_per_day": per_day, "free_reads_per_day": free_days,
            "reads_by_worker": sorted(workers.values(), key=lambda r: (-r["done"], r["worker"])),
            "time_to_claim": {"all": _spread([w for ws in waits.values() for w in ws]),
                              "by_worker": {k: _spread(v) for k, v in sorted(waits.items())},
                              "open_now": _spread(open_waits)}}


def savings(path: Path = SAVINGS_FILE) -> List[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["savings"]


def saved(days_shown: List[str], free_days: Dict[str, int], pool_view: dict) -> dict:
    """An estimate of what the free reads of each day would have cost the pool:
    their count times the median cost of the pool's done reads in the window.
    The basis is returned with it; with no pool read to price against, no dollars."""
    price = pool_view["median_usd_per_done_read"]
    per_day = [{"day": d, "free_reads": free_days.get(d, 0),
                "saved_usd": round(free_days.get(d, 0) * price, 2) if price is not None else None}
               for d in days_shown]
    free = sum(r["free_reads"] for r in per_day)
    return {"estimate": True, "per_day": per_day, "free_reads": free,
            "total_usd": round(free * price, 2) if price is not None else None,
            "basis": {"median_usd_per_done_pool_read": price,
                      "pool_reads_priced": pool_view["done_reads"],
                      "text": "free reads (not by a pool worker) times the median cost of the "
                              "pool's done reads in this window; an estimate, not a bill"}}


def view(board: Board, project: str, days: int, now: datetime) -> dict:
    today = now.astimezone().date()
    start = _start(today, days)
    shown = window(today, days)
    spent = pool(board, project, today, days)
    reads = board_view(board, project, start.astimezone(timezone.utc), now,
                       pool_prefix(board, project))
    free_days = reads.pop("free_reads_per_day")
    by_day = reads.pop("reads_per_day")
    reads["reads_per_day"] = [{"day": d, "by_family": by_day.get(d, {})} for d in shown]
    return {"project": project, "days": days, "as_of": now.astimezone().isoformat(timespec="seconds"),
            "pool": spent, "board": reads, "savings": savings(),
            "saved": saved(shown, free_days, spent)}


class Sessions:
    """Session usage from a transcript folder, each file's calls kept until
    its size or modification time changes."""

    def __init__(self, folder: Path, prices_file: Optional[Path] = None):
        self.folder, self.prices_file = folder, prices_file
        self._files: Dict[str, tuple] = {}

    def _calls(self, path: Path) -> dict:
        stat = path.stat()
        key = (stat.st_mtime_ns, stat.st_size)
        held = self._files.get(str(path))
        if held is None or held[0] != key:
            tally = token_burn.Tally(datetime.min.replace(tzinfo=timezone.utc), None)
            tally.session(path)
            held = (key, tally.usage)
            self._files[str(path)] = held
        return held[1]

    def view(self, days: int, now: datetime) -> dict:
        """Per-day totals and the costliest sessions of the window, at list prices: an estimate."""
        prices = token_burn.load_prices(self.prices_file or token_burn.prices_path())
        today = now.astimezone().date()
        shown = set(window(today, days))
        since = _start(today, days)
        tally = token_burn.Tally(since, None)
        paths = transcript_files(self.folder)
        for path in paths:
            if datetime.fromtimestamp(path.stat().st_mtime).astimezone() >= since:
                tally.usage.update({k: v for k, v in self._calls(path).items() if v[0] in shown})
        project = {p.stem: (p.parent.name if p.parent != self.folder else "") for p in paths}
        per_session = token_burn.totals(tally, "session", prices)
        for row in per_session:
            row["project"] = project.get(row["session"], "")
        return {"days": days, "as_of": now.astimezone().isoformat(timespec="seconds"),
                "label": "list-price estimate, not a bill", "folder": str(self.folder),
                "transcripts": len(paths),
                "per_day": token_burn.totals(tally, "day", prices),
                "top_sessions": sorted(per_session, key=lambda r: -r["estimate_usd"])[:TOP_SESSIONS],
                "sessions": len(per_session)}


def job(log: Path, prices) -> dict:
    """One job's priced spend and wall time split into model, tool and wait, from the usage ledger beside its stream log
    when there is one, else from the log's own rows (no times then, so no wall split). `prices` is dispatch.prices. A message
    that waited on the build slot, the memory floor or the test line in a tool call counts as wait, one that called a tool as
    tool, and one that called none as model; the same split gives the wall time: model is the time from the last input to the
    message's end, tool a tool call's time less its wait (a helper's own tool, Task or Agent, counts through the helper's
    lines) and wait the time on the slot, the floor or the test line. `by_tool` shares a message's spend among the tools it called."""
    lines, source = dispatch_ledger.lines_of(log)
    spend = {"model": 0.0, "tool": 0.0, "wait": 0.0}
    wall = {"model": 0.0, "tool": 0.0, "wait": 0.0}
    by_tool: Dict[str, float] = {}
    unpriced = 0
    for line in lines:
        usd = dispatch_ledger.priced(line, prices)
        tools = [t for t in line.get("tools") or [] if isinstance(t, dict)]
        kind = "wait" if any(t.get("wait_s") for t in tools) else "tool" if tools else "model"
        unpriced += usd is None
        spend[kind] += usd or 0.0
        for t in tools:
            by_tool[str(t.get("name"))] = by_tool.get(str(t.get("name")), 0.0) + (usd or 0.0) / len(tools)
            if t.get("name") not in dispatch_ledger.SUBAGENT_TOOLS:
                wall["tool"] += max(0.0, float(t.get("s") or 0) - float(t.get("wait_s") or 0))
            wall["wait"] += float(t.get("wait_s") or 0)
        wall["model"] += max(0.0, float(line.get("end") or 0) - float(line.get("start") or 0))
    return {"source": source, "messages": len(lines), "unpriced": unpriced, "cost_usd": round(sum(spend.values()), 4),
            "cost_split": {k: round(v, 4) for k, v in spend.items()},
            "by_tool": {k: round(v, 4) for k, v in sorted(by_tool.items(), key=lambda kv: -kv[1])},
            "wall_s": {k: round(v, 1) for k, v in wall.items()} if source == "ledger" else None}


def transcript_files(folder: Path) -> List[Path]:
    """Main-session transcripts in folder and in each project folder directly
    under it, so one setting covers a single project or every project."""
    return sorted(list(folder.glob("*.jsonl")) + list(folder.glob("*/*.jsonl")))
