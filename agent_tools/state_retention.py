"""Which archives and transcripts on the backup host a run drops: past retention first, then the oldest to fit the cap."""

import re
from datetime import datetime, timezone
from typing import List, NamedTuple, Optional, Set

STAMP = "%Y%m%dT%H%M%SZ"
NAME = re.compile(r"state-([A-Za-z0-9_-]+)-(\d{8}T\d{6}Z)\.tar\.gz")


class Remote(NamedTuple):
    kind: str
    name: str
    size: int
    mtime: float


class Drop(NamedTuple):
    remote: Remote
    why: str


def safe_project(project: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", project)


def state_name(project: str, now: datetime) -> str:
    return f"state-{safe_project(project)}-{now.astimezone(timezone.utc).strftime(STAMP)}.tar.gz"


def stamp_of(name: str) -> Optional[datetime]:
    found = NAME.fullmatch(name)
    return datetime.strptime(found.group(2), STAMP).replace(tzinfo=timezone.utc) if found else None


def project_of(name: str) -> Optional[str]:
    """The project part of a state archive's name: the whole text between `state-` and the stamp, so `a-b` is not `a`."""
    found = NAME.fullmatch(name)
    return found.group(1) if found else None


def keep_names(names: List[str], daily: int, weekly: int) -> Set[str]:
    """The newest archive of each of the newest `daily` days, plus the newest archive of each of the `weekly` newest older weeks."""
    dated = sorted(((stamp_of(n), n) for n in names if stamp_of(n)), reverse=True)
    days: dict = {}
    weeks: dict = {}
    for when, name in dated:
        days.setdefault(when.date(), name)
        weeks.setdefault(tuple(when.isocalendar())[:2], name)
    kept = set(list(days.values())[:daily])
    extra = 0
    for name in weeks.values():
        if name not in kept and extra < weekly:
            kept.add(name)
            extra += 1
    return kept


def plan(listing: List[Remote], project: str, daily: int, weekly: int, cap_bytes: int) -> List[Drop]:
    """Each file to delete with its reason; the newest state archive is never one of them."""
    mine = safe_project(project)
    state = sorted((r for r in listing if r.kind == "state" and project_of(r.name) == mine), key=lambda r: r.name)
    kept = keep_names([r.name for r in state], daily, weekly)
    drops = [Drop(r, f"past retention ({daily} daily, {weekly} weekly)") for r in state if r.name not in kept]
    gone = {d.remote.name for d in drops}
    used = sum(r.size for r in listing if r.name not in gone)
    older = [r for r in state if r.name in kept][:-1]
    older += sorted((r for r in listing if r.kind == "transcripts"), key=lambda r: (r.mtime, r.name))
    for victim in older:
        if used <= cap_bytes:
            break
        drops.append(Drop(victim, "over the size cap"))
        used -= victim.size
    return drops
