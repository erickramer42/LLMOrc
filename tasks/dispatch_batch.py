"""Batches read from the job records: which jobs of one area share a batch branch, which batch a queued item joins, and when a batch closes (ADR-0169)."""

import re
from typing import Callable, Dict, List, NamedTuple, Optional

from tasks import dispatch_state

PREFIX = "dispatch/batch-"
DONE = "batched"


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
    """Each batch with no pull request yet: the latest record of each of its items, oldest start first."""
    out: Dict[str, List[dict]] = {}
    for rec in sorted(dispatch_state.latest_per_item(records), key=dispatch_state.newest):
        if rec.get("batch") and not rec.get("pr"):
            out.setdefault(rec["batch"], []).append(rec)
    return out


def next_id(records: List[dict], area: str) -> str:
    """<area>-<n>, n one past the highest the records hold for the area, a batch every member left included."""
    pattern = re.compile(re.escape(area) + r"-(\d+)")
    used = [int(found.group(1)) for rec in records for name in (rec.get("batch"), rec.get("left_batch"))
            if name and (found := pattern.fullmatch(name))]
    return f"{area}-{max(used, default=0) + 1}"


def joinable(rows: List[dict], batch_max: int, caps: Optional[Caps] = None) -> bool:
    """Whether a batch takes one more job now: every member ended batched, so no job writes to it, and it has room under
    batch_max and the fold cap."""
    return all(r["state"] == DONE for r in rows) and not full(rows, batch_max, caps)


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


def review(records: List[dict], items: list, batch_max: int, waits: tuple = (),
           live: Callable[[dict], bool] = lambda rec: True, landed: frozenset = frozenset(), caps: Optional[Caps] = None) -> List[Verdict]:
    """What is due for each batch with no pull request and no job at work (running, or waiting for its automatic retry):
    the members that ended batched, the members that ended any other way and leave, and whether it closes. It closes when a
    member leaves, when it is full (batch_max members or the fold cap), or when no queued item of its area can join; an item's `after` is met by a member, or by
    a done item of a roadmap file (`landed`)."""
    have = {r["item"] for r in records}
    merged = {r["item"] for r in records if r["state"] == "merged"} | landed
    held = {id(r) for r in waits}
    out = []
    for batch, rows in forming(records).items():
        if any((r["state"] == "running" and live(r)) or id(r) in held for r in rows):
            continue
        good = [r for r in rows if r["state"] == DONE]
        left = [r for r in rows if r["state"] != DONE]
        inside = {r["item"] for r in good}
        more = any(i.id not in have and joins(i, batch_max) and i.area == rows[0].get("area")
                   and (not i.after or i.after in merged or i.after in inside) for i in items)
        out.append(Verdict(batch, good, left, bool(left) or full(good, batch_max, caps) or not more))
    return out


def due(records: List[dict], items: list, batch_max: int, waits: tuple, live: Callable[[dict], bool],
        landed: frozenset = frozenset(), caps: Optional[Caps] = None) -> bool:
    """Whether a fill has a batch to settle: a member to take out or a pull request to open."""
    return any(v.left or (v.close and v.good) for v in review(records, items, batch_max, waits, live, landed, caps))


def lines(records: List[dict], batch_max: int) -> List[str]:
    """One line for each batch with no pull request yet."""
    return [f"batch {batch}: {len(rows)} of {batch_max} jobs, no pull request yet: "
            + ", ".join(f"{r['item']} {r['state']}" for r in rows) for batch, rows in forming(records).items()]
