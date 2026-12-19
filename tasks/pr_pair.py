"""Two first readers of a pull request and the full read of what they had in part (ADR-0013): when a pair's read settles and the union of the answers; reads git through the project, no network."""

from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional, Tuple

from tasks import board as boards
from tasks import pr_groups
from tasks.board import CLAIMED, DONE, FAILED, OPEN, STAMP, WITHDRAWN, Board, TaskError
from tasks.pr_rules import SCOPED, SIDE_B
from tasks.projects import Project, ProjectError
from tasks.quotes import same

PENDING = (OPEN, CLAIMED)
FULL_READ = "F"
SHIFTS = {"B": SIDE_B, FULL_READ: SCOPED}
NAMES = {"A": "Side A", "B": "Side B", FULL_READ: "Full read"}


def is_union(record: dict) -> bool:
    """Whether the record's read is two first readers, whose review takes both sides."""
    return bool(record.get("first_readers") and record.get("pair_task"))


def sides(board: Board, proj: Project, records: List[dict], record: dict, changed: List[str],
          labels: List[str], pair: Optional[bool]) -> Optional[Tuple[Tuple[str, ...], ...]]:
    """Each side's worker patterns when the read is posted as a pair, else
    None. Under a first_read rule, the pull request's first full read pairs
    and the record gets first_readers; under any other rule, a read the rule
    covers, side B measured only. pair True always pairs, False never."""
    rule = proj.pair
    if pair and rule is None:
        raise TaskError(f"project {proj.name!r} has no pair rule in projects.json")
    if rule is None or pair is False:
        return None
    if not rule.first_read:
        return rule.sides if pair or rule.covers(changed, labels) else None
    if record["read"] != "full":
        if pair:
            raise TaskError("two first readers read in full; this read is a delta")
        return None
    if not pair and not first(board, records, record["head"]):
        return None
    until = (boards._utc() + timedelta(minutes=rule.wait_minutes)).strftime(STAMP)
    record["first_readers"] = {"wait_minutes": rule.wait_minutes, "until_utc": until}
    return rule.sides


def first(board: Board, records: List[dict], head: str) -> bool:
    """No read of the pull request at another head was done and reviewed."""
    return not any(r.get("task_id") and r.get("review") and r["head"] != head
                   and state(board, r) == DONE for r in records)


def _row(side: str, view: dict) -> dict:
    why = view.get("failure") or (view.get("withdrawn") or {}).get("reason") or ""
    return {"side": side, "task_id": view["task_id"], "state": view["state"],
            "worker": view.get("worker"), "why": why}


def _late(until_utc: str) -> bool:
    return boards._utc() >= datetime.strptime(until_utc, STAMP).replace(tzinfo=timezone.utc)


def _settled(record: dict, a: dict, b: dict) -> Tuple[str, List[dict]]:
    """The pair's state and each side's row: open or claimed while a side
    is, until one has answered and the wait is over; done once a side
    answered and the other is finished or late; else failed, or withdrawn
    when no side failed."""
    rows = [_row("A", a), _row("B", b)]
    answered = [r for r in rows if r["state"] == DONE]
    pending = [r for r in rows if r["state"] in PENDING]
    if pending and (not answered or not _late(record["first_readers"]["until_utc"])):
        return pending[0]["state"], rows
    if answered:
        return DONE, rows
    return (FAILED if any(r["state"] == FAILED for r in rows) else WITHDRAWN), rows


def state(board: Board, record: dict) -> str:
    """The read's state, both sides' for two first readers, every group's for a read in groups."""
    if record.get("group_tasks"):
        return pr_groups.state(board, record)
    a = board.peek(record["task_id"])
    if not is_union(record):
        return a["state"]
    return _settled(record, a, board.peek(record["pair_task"]))[0]


def view(board: Board, proj: Project, record: dict,
         get: Optional[Callable[[str], dict]] = None) -> dict:
    """The read's view: side A's for a single read; for two first readers,
    one view of both with sides, one_side (the side the review goes
    without, or None) and the union of the answers once done; with the
    answer of the full read of the files it had in part merged in once
    both are done (full_read)."""
    get = get or board.peek
    if record.get("group_tasks"):
        return _with_full_read(board, proj, record, pr_groups.view(
            record, get, lambda results: union(results, _shower(proj, record["head"]),
                                               board.sent_item, disjoint=True)), get)
    a = get(record["task_id"])
    if not is_union(record):
        return _with_full_read(board, proj, record, a, get)
    b = get(record["pair_task"])
    settled, rows = _settled(record, a, b)
    out = {**{k: v for k, v in a.items() if k not in ("result", "failure", "worker")},
           "state": settled, "sides": rows, **record["first_readers"]}
    if settled in (FAILED, WITHDRAWN):
        return {**out, "failure": "; ".join(f"side {r['side']}: {r['why'] or r['state']}"
                                            for r in rows)}
    if settled != DONE:
        return out
    answered = [(r["side"], v) for r, v in zip(rows, (a, b)) if r["state"] == DONE]
    missing = [r["side"] for r in rows if r["state"] != DONE]
    both = {**out, "worker": answered[0][1].get("worker"), "one_side": missing[0] if missing
            else None, "result": union([(s, v["result"], v["task_id"]) for s, v in answered],
                                       _shower(proj, record["head"]), board.sent_item)}
    return _with_full_read(board, proj, record, both, get)


def _shower(proj: Project, head: str) -> Callable[[str], Optional[str]]:
    texts: Dict[str, Optional[str]] = {}

    def show(path: str) -> Optional[str]:
        if path not in texts:
            try:
                texts[path] = proj.show(head, path)
            except ProjectError:
                texts[path] = None
        return texts[path]
    return show


def _with_full_read(board: Board, proj: Project, record: dict, read: dict,
                    get: Callable[[str], dict]) -> dict:
    """The read's view with its full read's answer merged in, once both are
    done: findings numbered from SCOPED, a file in part only when both read
    it in part, and partial_any keeping every file the read had in part, so
    the full read freezes nothing."""
    entry = record.get("full_read")
    if not entry or read["state"] != DONE:
        return read
    full = get(entry["task_id"])
    if full["state"] != DONE:
        return read
    first = read["result"]
    result = union([("A", first, read["task_id"]), (FULL_READ, full["result"], full["task_id"])],
                   _shower(proj, record["head"]), board.sent_item)
    if "partial" in result:
        result["partial_any"] = sorted(set(first.get("partial_any", first.get("partial", [])))
                                       | set(full["result"].get("partial") or []))
    row = {"task_id": full["task_id"], "worker": full.get("worker")}
    if full.get("parts"):
        row["parts"] = full["parts"]
    return {**read, "result": result, "full_read": row}


def union(results: List[Tuple[str, dict, str]], show: Callable[[str], Optional[str]],
          sent: Callable[[str, int], Optional[dict]], disjoint: bool = False) -> dict:
    """One result from each side's (side, result, task): side A's findings
    keep their numbers, side B's are numbered from SIDE_B and a full read's
    (side F) from SCOPED. A finding of one
    side that overlaps one of the other (same) is one finding: the blocker
    of the two, else side A's, with sides naming both and also the other's
    number. Files count as read in full when any side read them in full
    (partial, unread); partial_any names those some side read in part. With disjoint, the
    results are a read's groups of different files (side Gk numbered from pr_groups.shift(k)):
    a file is in partial or unread when any group has it so."""
    items: List[dict] = []
    unverified: List[dict] = []
    for side, result, task_id in results:
        shift = pr_groups.shift(int(side[1:])) if disjoint else SHIFTS.get(side, 0)
        for key in ("blockers", "concerns"):
            for item in result.get(key) or []:
                item = {**item, "finding": item["finding"] + shift, "sides": [side]}
                at = next((n for n, i in enumerate(items)
                           if side not in i["sides"] and same(i, item, show)), None)
                if at is None:
                    items.append(item)
                    continue
                old = items[at]
                keep, other = ((item, old) if item["severity"] == "blocker"
                               and old["severity"] != "blocker" else (old, item))
                items[at] = {**keep, "sides": sorted(set(old["sides"]) | {side}),
                             "also": other["finding"]}
        for u in result.get("unverified") or []:
            got = sent(task_id, u["finding"])
            row = {**u, "finding": u["finding"] + shift}
            unverified.append({**row, "item": {**got, "finding": row["finding"]}} if got else row)
    out = {"blockers": [i for i in items if i["severity"] == "blocker"],
           "concerns": [i for i in items if i["severity"] == "concern"],
           "unverified": unverified,
           "note": "\n\n".join(
               f"{f'Group {int(s[1:]) + 1}' if disjoint else NAMES[s]}: {r.get('note') or ''}"
               for s, r, _ in results)}
    for key in ("partial", "unread"):
        lists = [r[key] for _, r, _ in results if key in r]
        if disjoint and lists:
            out[key] = list(dict.fromkeys(p for found in lists for p in found))
        elif len(lists) == len(results):
            out[key] = [p for p in lists[0] if all(p in other for other in lists[1:])]
    if "partial" in out:
        out["partial_any"] = sorted({p for _, r, _ in results for p in r.get("partial", [])})
    if not disjoint and results[0][0] == "A" and "earlier" in results[0][1]:
        out["earlier"] = results[0][1]["earlier"]
    return out


def wait(board: Board, record: dict, seconds: float) -> None:
    """Waits up to the seconds for the read, both sides of two first readers."""
    board.wait(record["task_id"], seconds)
    for task_id in record.get("group_tasks") or []:
        board.wait(task_id, seconds)
    if is_union(record):
        board.wait(record["pair_task"], seconds)


def _workers(view: dict) -> List[Optional[str]]:
    """The read's worker, or each worker of a split read's parts."""
    if view.get("parts"):
        return list(dict.fromkeys(p.get("worker") for p in view["parts"]))
    return [view.get("worker")]


def workers(view: dict) -> List[Optional[str]]:
    """The workers whose answers the review takes, the full read's last."""
    full = _workers(view["full_read"]) if view.get("full_read") else []
    if "groups" in view:
        return list(dict.fromkeys(r["worker"] for r in view["groups"])) + full
    if "sides" not in view:
        return _workers(view) + full
    return [r["worker"] for r in view["sides"] if r["state"] == DONE] + full


def _by(view: dict, name: Callable[[Optional[str]], str]) -> str:
    """Who read a read: its worker, or a split read's workers and parts."""
    who = " and ".join(name(w) for w in _workers(view))
    parts = view.get("parts")
    return (f"{who} in {len(parts)} parts ({', '.join(p['task_id'] for p in parts)})"
            if parts else who)


def readers(view: dict, name: Callable[[Optional[str]], str]) -> str:
    """Who read the change, for the review's first line."""
    full = view.get("full_read")
    then = (f", then the files read in part by {_by(full, name)} in full read "
            f"{full['task_id']}" if full else "")
    if "groups" in view:
        return pr_groups.readers(view, name) + then
    if "sides" not in view:
        return f"read by {_by(view, name)}{then}"
    done = [r for r in view["sides"] if r["state"] == DONE]
    if not view.get("one_side"):
        return ("read by two first readers, "
                + " and ".join(f"{name(r['worker'])} (side {r['side']})" for r in done) + then)
    other = next(r for r in view["sides"] if r["side"] == view["one_side"])
    wait = f"within the {view['wait_minutes']}-minute wait"
    what = {OPEN: f"was not claimed {wait}", CLAIMED: f"gave no answer {wait}",
            FAILED: "failed", WITHDRAWN: "was withdrawn"}[other["state"]]
    if other["state"] in (FAILED, WITHDRAWN) and other["why"]:
        what += f" ({other['why']})"
    return (f"read by {name(done[0]['worker'])} (side {done[0]['side']}) alone: the other "
            f"first reader, {other['task_id']}, {what}, so this review rests on one reader")


def settle(board: Board, record: dict, view: dict) -> None:
    """Keeps on the posted review which sides it took and the findings both
    sides made, and withdraws a side still open or claimed."""
    if "sides" not in view:
        return
    result = view.get("result") or {}
    record["review"]["first_readers"] = {
        "sides": view["sides"], "one_side": view.get("one_side"),
        "both": [[i["finding"], i["also"]] for k in ("blockers", "concerns")
                 for i in result.get(k) or [] if "also" in i]}
    for row in view["sides"]:
        if row["state"] in PENDING:
            try:
                board.withdraw(row["task_id"], "the review posted on the other first reader "
                                               "after the wait")
            except TaskError:
                continue


def waiting(view: dict) -> str:
    """What two first readers wait on, for pr-watch's line."""
    rows = ", ".join(f"{r['task_id']} (side {r['side']}) {r['state']}"
                     + (f" by {r['worker']}" if r["state"] == CLAIMED and r["worker"] else "")
                     for r in view["sides"])
    answered = any(r["state"] == DONE for r in view["sides"])
    return (f"first readers {rows}" + (f"; the review takes the answered side alone after "
                                        f"{view['until_utc']}" if answered else ""))
