"""Batches read from the job records: which jobs of one area share a batch branch, which batch a queued item joins, and when a batch closes (ADR-0169)."""

import re
from collections import Counter
from datetime import datetime
from typing import Callable, Dict, List, Mapping, NamedTuple, Optional, Union

from tasks import dispatch_done, dispatch_state

PREFIX = "dispatch/batch-"
DONE = "batched"
LANDED = "landed_from"


class Caps(NamedTuple):
    """The fold cap: a batch takes at most `parts` members and at most `files` changed files, `count` reading the files of its members."""
    parts: int
    files: int
    count: Callable[[List[dict]], int]


def full(rows: List[dict], batch_max: int, caps: Optional[Caps] = None) -> bool:
    """Whether a batch takes no more: it has batch_max members or the fold cap's parts, or its members changed the fold cap's files."""
    if len(rows) >= (batch_max if caps is None else min(batch_max, caps.parts)):
        return True
    return caps is not None and bool(rows) and caps.count(rows) >= caps.files


def branch(batch: str) -> str:
    return f"{PREFIX}{batch}"


def joins(item, batch_max: int) -> bool:
    """Whether a queued item is batched: batching is on, the line has an area, and it is neither a safety nor a report line."""
    return batch_max > 1 and bool(item.area) and not item.safety and not item.report


def forming(records: List[dict]) -> Dict[str, List[dict]]:
    """Each batch with no pull request yet: the latest record of each of its items, oldest start first. A member dropped
    because its change landed on the trunk (`LANDED`) is not one: the batch is rebuilt without it."""
    out: Dict[str, List[dict]] = {}
    for rec in sorted(dispatch_state.latest_per_item(records), key=dispatch_state.newest):
        if rec.get("batch") and not rec.get("pr") and not rec.get(LANDED):
            out.setdefault(rec["batch"], []).append(rec)
    return out


def next_id(records: List[dict], area: str) -> str:
    """<area>-<n>, n one past the highest the records hold for the area, a batch every member left included."""
    pattern = re.compile(re.escape(area) + r"-(\d+)")
    used = [int(found.group(1)) for rec in records for name in (rec.get("batch"), rec.get("left_batch"), was(rec))
            if name and (found := pattern.fullmatch(name))]
    return f"{area}-{max(used, default=0) + 1}"


def was(rec: dict) -> Optional[str]:
    """The batch the record was in before its batch closed with others as one pull request (ADR-0189); None for any other."""
    return (rec.get("fold") or {}).get("from")


def folded(rows: List[dict]) -> bool:
    """Whether the rows are a set of batches closed as one: it takes no member and waits for nothing but its pull request."""
    return any(r.get("fold") for r in rows)


def joinable(rows: List[dict], batch_max: int, caps: Optional[Caps] = None) -> bool:
    """Whether a batch takes one more job now: every member ended batched, so no job writes to it, it has room under
    batch_max and the fold cap, and it is not a set of batches closed as one."""
    return all(r["state"] == DONE for r in rows) and not full(rows, batch_max, caps) and not folded(rows)


def enter(rec: dict, batch: str, records: List[dict]) -> dict:
    """The new record put in its batch: the first member starts from the trunk; a later one starts from the batch branch,
    names the items before it and is offered the newest member's worktree."""
    if not batch:
        return rec
    rows = forming(records).get(batch, [])
    rec["batch"] = batch
    if rows:
        rec.update(base=branch(batch), batch_with=[r["item"] for r in rows], prev_worktree=rows[-1].get("worktree"))
    return rec


class Verdict(NamedTuple):
    batch: str
    good: List[dict]
    left: List[dict]
    close: bool


def limit(per_area: Union[int, Mapping[str, int]], area: Optional[str]) -> int:
    """The jobs `area` may hold: `per_area` itself when a number, else the area's own entry or the mapping's "default"."""
    if isinstance(per_area, Mapping):
        return per_area.get(area, per_area.get("default", 1))
    return per_area


def area_jobs(records: List[dict], live: Callable[[dict], bool]) -> Counter:
    """The open or running jobs of each area outside every forming batch."""
    inside = {id(r) for rows in forming(records).values() for r in rows}
    return Counter(r["area"] for r in dispatch_state.latest_per_item(records)
                   if id(r) not in inside and r["state"] in dispatch_state.OPEN_STATES and r.get("area")
                   and (r["state"] != "running" or live(r)))


def aged(rows: List[dict], age_h: Optional[int], now: Optional[datetime]) -> bool:
    """Whether the batch's first member started `age_h` hours ago or more; a start that cannot be read says no."""
    if not age_h or not rows:
        return False
    try:
        began = min(datetime.fromisoformat(str(r["started"])) for r in rows)
        return ((now or datetime.now().astimezone()) - began).total_seconds() >= age_h * 3600
    except (KeyError, TypeError, ValueError):
        return False


def startable(item, area: Optional[str], merged: set, inside: set, names: set, busy: Counter,
              per_area: Union[int, Mapping[str, int]], admit: Optional[Callable]) -> bool:
    """Whether a queued item of the batch's area could join it now: nothing it waits for is still ahead of it. Its `after`
    is met by a member or a merged item, its line `needs` no unmerged item, the area has room under `per_area`, and
    `admit` does not hold it. A job slot, memory or max_open only delays it, so they are not asked."""
    if item.after:
        if item.after not in merged and item.after not in inside:
            return False
    elif dispatch_done.needs(item.text, item.id, names, merged, inside):
        return False
    if busy[area] >= limit(per_area, area):
        return False
    return not (admit and admit(item))


def review(records: List[dict], items: list, batch_max: int, waits: tuple = (),
           live: Callable[[dict], bool] = lambda rec: True, landed: frozenset = frozenset(), caps: Optional[Caps] = None,
           known: frozenset = frozenset(), per_area: Union[int, Mapping[str, int]] = 1,
           admit: Optional[Callable] = None, age_h: Optional[int] = None, now: Optional[datetime] = None) -> List[Verdict]:
    """What is due for each batch with no pull request and no job at work (running, or waiting for its automatic retry):
    the members that ended batched, the members that ended any other way and leave, and whether it closes. It closes when a
    member leaves, when it is full (batch_max members or the fold cap), when its first member started `age_h` hours ago, or
    when no queued item of its area can start in it now (see `startable`; an `after` is met by a member, or by a done item
    of a roadmap file, `landed`)."""
    have = {r["item"] for r in records}
    merged = {r["item"] for r in records if r["state"] == "merged"} | landed
    names = have | {i.id for i in items} | known
    held = {id(r) for r in waits}
    busy = area_jobs(records, live)
    out = []
    for batch, rows in forming(records).items():
        if any((r["state"] == "running" and live(r)) or id(r) in held for r in rows):
            continue
        good = [r for r in rows if r["state"] == DONE]
        left = [r for r in rows if r["state"] != DONE]
        inside = {r["item"] for r in good}
        area = rows[0].get("area")
        close = bool(left) or full(good, batch_max, caps) or aged(rows, age_h, now) or folded(rows)
        if not close:
            close = not any(i.id not in have and joins(i, batch_max) and i.area == area
                            and startable(i, area, merged, inside, names, busy, per_area, admit) for i in items)
        out.append(Verdict(batch, good, left, close))
    return out


def due(records: List[dict], items: list, batch_max: int, waits: tuple, live: Callable[[dict], bool],
        landed: frozenset = frozenset(), caps: Optional[Caps] = None, **more) -> bool:
    """Whether a fill has a batch to settle: a member to take out or a pull request to open. `more` is review's other keywords."""
    return any(v.left or (v.close and v.good) for v in review(records, items, batch_max, waits, live, landed, caps, **more))


def lines(records: List[dict], batch_max: int) -> List[str]:
    """One line for each batch with no pull request yet."""
    return [f"batch {batch}: {len(rows)} of {batch_max} jobs, no pull request yet: "
            + ", ".join(f"{r['item']} {r['state']}" for r in rows) for batch, rows in forming(records).items()]
