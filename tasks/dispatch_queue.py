"""The dispatcher's queue: tagged follow-up lines parsed, ordered, and held back by what is already running."""

import re
from typing import Callable, List, NamedTuple, Optional, Tuple

from tasks import dispatch_batch, dispatch_done, dispatch_state

TAG = re.compile(r"\[ready:([^\]]*)\]")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
MODELS = ("opus", "sonnet", "haiku", "fable")
MODEL_ID = re.compile(r"[a-z][a-z0-9]*-[a-z0-9][a-z0-9.-]*")
WORD = re.compile(r"[a-z0-9][a-z0-9_-]*")
ID_WORDS = 6
INTENT = re.compile(r"Design intent:\s*(.+?)(?=\s+[A-Z][A-Za-z ]{0,30}:\s|$)")
OPEN_STATES = ("running", "draft", "ready", "held", "armed", "merge-ready", "unverified", "question", "batched")
COUNTED_STATES = (*OPEN_STATES, "blocked")


class Item(NamedTuple):
    id: str
    text: str
    model: str
    effort: str
    safety: bool
    area: Optional[str]
    line: int
    after: Optional[str] = None
    intent: Optional[str] = None
    report: bool = False


class Problem(NamedTuple):
    line: int
    text: str
    fix: str


def _fields(body: str) -> Tuple[Optional[dict], str]:
    words = body.split()
    if len(words) < 2:
        return None, "write [ready: <model> <effort>] with a model alias and an effort level"
    model, effort, rest = words[0], words[1], words[2:]
    if model not in MODELS and not MODEL_ID.fullmatch(model):
        return None, f"unknown model {model!r}: use one of {', '.join(MODELS)} or a full model id"
    if effort not in EFFORTS:
        return None, f"unknown effort {effort!r}: use one of {', '.join(EFFORTS)}"
    found = {"model": model, "effort": effort, "safety": False, "area": None, "slug": None, "after": None, "report": False}
    for word in rest:
        key, eq, value = word.partition("=")
        if word == "safety" and not found["safety"]:
            found["safety"] = True
        elif word == "report" and not found["report"]:
            found["report"] = True
        elif eq and key in ("area", "slug", "after") and found[key] is None and WORD.fullmatch(value):
            found[key] = value
        else:
            return None, f"cannot read {word!r} in the tag: the options are safety, report, area=<word>, slug=<word>, after=<slug>, each once"
    if found["report"] and found["safety"]:
        return None, "a report line has no pull request, so it cannot be a safety line: drop one of report and safety"
    return found, ""


def slug_of(text: str) -> str:
    return "-".join(re.findall(r"[a-z0-9]+", text.lower())[:ID_WORDS]) or "item"


def parse_line(number: int, raw: str) -> Tuple[Optional[Item], Optional[Problem]]:
    """The queued item for a follow-up line, or the problem naming the line and the fix; (None, None) for an untagged line."""
    tags = TAG.findall(raw)
    if not tags and "[ready" not in raw:
        return None, None
    if len(tags) != 1:
        return None, Problem(number, raw[:60], "carry exactly one well-formed [ready: <model> <effort> ...] tag")
    fields, why = _fields(tags[0])
    if fields is None:
        return None, Problem(number, raw[:60], why)
    text = re.sub(r"\s+", " ", TAG.sub("", raw)).strip()
    text = re.sub(r"^-\s*", "", text)
    found = INTENT.search(text)
    intent = found.group(1).strip() if found else None
    if fields["safety"] and not intent:
        return None, Problem(number, raw[:60], "a safety line carries 'Design intent: <what the change must keep true, and why>' in its text")
    return Item(fields["slug"] or slug_of(text), text, fields["model"], fields["effort"], fields["safety"],
                fields["area"], number, fields["after"], intent, fields["report"]), None


def parse(lines: List[str]) -> Tuple[List[Item], List[Problem]]:
    """The queued items in the file's order and the problems of the tagged lines that are not queued; a repeated id is a problem."""
    items, problems, seen = [], [], set()
    for number, raw in enumerate(lines, 1):
        item, problem = parse_line(number, raw)
        if item and item.id in seen:
            item, problem = None, Problem(number, raw[:60], f"the id {item.id!r} is already used above: add slug=<word>")
        if item:
            seen.add(item.id)
            items.append(item)
        elif problem:
            problems.append(problem)
    return items, problems


class Entry(NamedTuple):
    item: Item
    blocker: Optional[str]
    batch: Optional[str] = None


def plan(items: List[Item], records: List[dict], max_jobs: int, max_open: int, free_gb: Optional[float] = None,
         min_free_gb: float = 0.0, live: Callable[[dict], bool] = lambda rec: True,
         machine: Optional[str] = None, batch_max: int = 1) -> Tuple[List[Entry], List[str]]:
    """Each item not yet run with what blocks it now (None when it can start) and the batch it starts in, and the ids that
    have a job record. A pull request counts against max_open from its job's start, and a batch counts as one from its first
    job's start, except a pull request marked folded or held for merge order (`dispatch mark`); an item that joins a batch
    needs a job slot only, and its `after` is met by a member of that batch."""
    have = {r["item"] for r in records}
    merged = {r["item"] for r in records if r["state"] == "merged"}
    known = have | {i.id for i in items}
    busy = [r for r in records if r["state"] == "running" and live(r)]
    forming = dispatch_batch.forming(records)
    inside = {id(r) for rows in forming.values() for r in rows}
    by_area = {rows[0].get("area"): (batch, rows) for batch, rows in forming.items()}
    alone = [r for r in dispatch_state.latest_per_item(records) if id(r) not in inside]
    coming = sum(1 for r in alone if r["state"] == "running" and live(r) and r.get("kind", "task") == "task"
                 and not r.get("pr") and not r.get("report"))
    skipped = dispatch_state.cap_skipped(records)
    opens = sum(1 for r in dispatch_state.latest_per_pr(records) if r["state"] in COUNTED_STATES and r["pr"] not in skipped) + len(forming) + coming
    areas = {r.get("area") for r in alone if r["state"] in OPEN_STATES and r.get("area") and (r["state"] != "running" or live(r))}
    out, taken, started, opened = [], set(), 0, 0
    for item in items:
        if item.id in have:
            continue
        batched = dispatch_batch.joins(item, batch_max)
        found = by_area.get(item.area) if item.area else None
        held = bool(item.area) and (item.area in areas or item.area in taken)
        join = bool(batched and found and not held and dispatch_batch.joinable(found[1], batch_max))
        together = {r["item"] for r in found[1]} if join else set()
        blocker = None
        if item.after and item.after not in known:
            blocker = f"plan error: after={item.after} names no item in the queue or the job records"
        elif item.after and item.after not in merged and item.after not in together:
            blocker = f"waits for {item.after}: no merged pull request for it yet"
        elif not item.after and (need := dispatch_done.needs(item.text, item.id, known, merged, together)):
            blocker = f"waits for {need}: its line says it needs {need}, no merged pull request for it yet"
        elif free_gb is not None and free_gb < min_free_gb:
            blocker = f"free memory {free_gb:.1f} GB is under min_free_gb {min_free_gb:g}"
        elif machine:
            blocker = machine
        elif len(busy) + started >= max_jobs:
            blocker = f"all {max_jobs} job slots are in use"
        elif not join and opens + opened >= max_open:
            blocker = f"{opens + opened} job pull requests are open or on the way (max_open {max_open})"
        elif held:
            blocker = f"area {item.area} has a job running or an open pull request"
        elif found and not join:
            blocker = f"area {item.area}: batch {found[0]} has a job running or gets its pull request at the next fill"
        batch = None
        if blocker is None:
            started += 1
            opened += 0 if join or item.report else 1
            if item.area:
                taken.add(item.area)
            batch = found[0] if join else dispatch_batch.next_id(records, item.area) if batched else None
        out.append(Entry(item, blocker, batch))
    return out, sorted(have)
