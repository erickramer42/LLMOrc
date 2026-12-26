"""The machine's share of dispatch starts between the projects of one projects file, from free memory, round-robin, a trunk item first (ADR-0178)."""

import json
import math
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Sequence

from tasks import dispatch_state, profile_pin
from tasks.board import records_dir
from tasks.dispatch_config import Config, Machine
from tasks.dispatch_config import parse_machine as parse
from tasks.dispatch_queue import Entry

YOUNG_MIN = 5
OWED_MIN = 30
Say = Callable[[str], None]


class Other(NamedTuple):
    """Another project of the projects file: its queued items that have a slot of their own, and its job records."""
    project: str
    ready: Sequence[Entry]
    records: Sequence[dict]


def _top(path: Path) -> dict:
    try:
        top = json.loads(profile_pin.read_path(Path(path)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return top if isinstance(top, dict) else {}


def machine(path: Path) -> Machine:
    """The machine block of the projects file at path; the defaults when the file cannot be read or has none."""
    return parse(_top(path).get("machine"))


def names(path: Path) -> List[str]:
    """The projects of the file that have a dispatch block, by name."""
    projects = _top(path).get("projects")
    if not isinstance(projects, dict):
        return []
    return sorted(n for n, e in projects.items() if isinstance(e, dict) and isinstance(e.get("dispatch"), dict))


def places(free: Optional[float], floor: float, job_gb: float, young: int = 0) -> Optional[int]:
    """How many more jobs the free memory takes over the floor, less the young jobs that may not hold theirs yet; None when
    the free memory cannot be read."""
    if free is None:
        return None
    return max(0, math.floor((free - floor) / job_gb + 1e-9) - young)


def young(records: Sequence[dict], now: datetime, live: Callable[[dict], bool] = dispatch_state.live) -> int:
    """The running jobs started less than YOUNG_MIN minutes ago."""
    def new(rec: dict) -> bool:
        try:
            return now - datetime.fromisoformat(str(rec.get("started"))) < timedelta(minutes=YOUNG_MIN)
        except (TypeError, ValueError):
            return False
    return sum(1 for r in records if r.get("state") == "running" and new(r) and live(r))


def turn(projects: Sequence[str], last: Optional[str]) -> List[str]:
    """The projects in name order, from the one after the last served."""
    order = sorted(projects)
    if last is None:
        return order
    cut = next((i for i, p in enumerate(order) if p > last), len(order))
    return order[cut:] + order[:cut]


def allot(wants: Dict[str, Sequence[bool]], room: Optional[int], last: Optional[str]) -> Dict[str, int]:
    """How many of each project's ready items start: each list holds, for each ready item, whether it is tagged trunk. The
    trunk items of every project take places first, then the rest, one place to each project in turn from the one after the
    last served; with room None (the free memory unread) every ready item starts."""
    if room is None:
        return {p: len(w) for p, w in wants.items()}
    got = {p: 0 for p in wants}
    order = turn(list(wants), last)
    for trunk in (True, False):
        left = {p: sum(1 for t in wants[p] if t == trunk) for p in order}
        while room > 0 and any(left.values()):
            for p in order:
                if room > 0 and left[p]:
                    left[p] -= 1
                    got[p] += 1
                    room -= 1
    return got


def share_file() -> Path:
    return records_dir() / "dispatch" / "machine-share.json"


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _owed_out(stamp, now: datetime) -> bool:
    try:
        return now - datetime.fromisoformat(str(stamp)) > timedelta(minutes=OWED_MIN)
    except (TypeError, ValueError):
        return False


def take(cfg: Config, ready: Sequence[Entry], records: Sequence[dict], free: Optional[float], others: Sequence[Other], say: Say,
         dry: bool = False, now: Optional[datetime] = None, path: Optional[Path] = None,
         live: Callable[[dict], bool] = dispatch_state.live) -> List[Entry]:
    """The ready items this project starts now, trunk items first, under the machine's share; the others are said once. A
    project given a place it has not taken in OWED_MIN minutes gives up its turn until its own fill runs. Writes the turn
    only when another project of the file has a dispatch block and the run is not dry."""
    now = now or datetime.now().astimezone()
    box = machine(cfg.projects_file) if cfg.project in names(cfg.projects_file) else Machine()
    floor = cfg.min_free_gb if box.floor_gb is None else box.floor_gb
    mine = sorted(ready, key=lambda e: not e.item.trunk)
    every = [*records, *(r for o in others for r in o.records)]
    room = places(free, floor, box.job_gb, young(every, now, live))
    path = path or share_file()
    state = _read(path) if others else {}
    owed = dict(state.get("owed") or {})
    wants = {cfg.project: [e.item.trunk for e in mine]}
    for o in others:
        if o.ready and not _owed_out(owed.get(o.project), now):
            wants[o.project] = [e.item.trunk for e in o.ready]
    got = allot(wants, room, state.get("last"))
    start = mine[:got[cfg.project]]
    given = ", ".join(p for p in got if p != cfg.project and got[p])
    for e in mine[len(start):]:
        say(f"{e.item.id} waits: free memory {free:.1f} GB takes {room} more job(s) over the floor {floor:g} GB at machine.job_gb "
            f"{box.job_gb:g}" + (f"; the turn gives places to {given}" if given else ""))
    if others and not dry:
        queued = {o.project for o in others if o.ready}
        for p in [*owed, *got]:
            if p == cfg.project or p not in queued or got.get(p) == 0:
                owed.pop(p, None)
            elif got.get(p):
                owed.setdefault(p, now.isoformat(timespec="seconds"))
        last = cfg.project if any(not e.item.trunk for e in start) else state.get("last")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"last": last, "owed": owed}, indent=1) + "\n", encoding="utf-8")
    return start
