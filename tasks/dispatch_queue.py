"""The dispatcher's queue: tagged follow-up lines parsed, ordered, and held back by what is already running."""

import re
from collections import Counter
from typing import Callable, List, Mapping, NamedTuple, Optional, Tuple, Union

from tasks import dispatch_batch, dispatch_done, dispatch_fill_holds, dispatch_state
from tasks.dispatch_config import SIZES

TAG = re.compile(r"\[ready:([^\]]*)\]")
EFFORTS = dispatch_state.EFFORTS
MODELS = dispatch_state.MODELS
MODEL_ID = re.compile(r"[a-z][a-z0-9]*-[a-z0-9][a-z0-9.-]*")
WORD = re.compile(r"[a-z0-9][a-z0-9_-]*")
ID_WORDS = 6
INTENT = re.compile(r"Design intent:\s*(.+?)(?=\s+[A-Z][A-Za-z ]{0,30}:\s|$)")
OPEN_STATES = dispatch_state.OPEN_STATES
COUNTED_STATES = (*OPEN_STATES, "blocked")
NO_MERGE = ("dropped", "closed", "done", "stale", "reported")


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
    size: Optional[str] = None
    key: Optional[str] = None
    docs: bool = False
    trunk: bool = False
    urgent: bool = False
    release: Optional[str] = None
    inputs: Tuple[str, ...] = ()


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
    found = {"model": model, "effort": effort, "safety": False, "area": None, "slug": None, "after": None, "report": False, "size": None, "docs": False,
             "trunk": False, "urgent": False}
    for word in rest:
        key, eq, value = word.partition("=")
        if word == "safety" and not found["safety"]:
            found["safety"] = True
        elif word in ("docs", "trunk", "urgent") and not found[word]:
            found[word] = True
        elif word == "report" and not found["report"]:
            found["report"] = True
        elif eq and key in ("area", "slug", "after") and found[key] is None and WORD.fullmatch(value):
            found[key] = value
        elif key == "size" and found["size"] is None and value.upper() in SIZES:
            found["size"] = value.upper()
        else:
            return None, (f"cannot read {word!r} in the tag: the options are safety, report, docs, trunk, urgent, area=<word>, slug=<word>, after=<slug>, "
                          f"size=<{'|'.join(SIZES)}>, each once")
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
    intent = dispatch_state.cut_intent(found.group(1).strip()) if found else None
    if fields["safety"] and not intent:
        return None, Problem(number, raw[:60], "a safety line carries 'Design intent: <what the change must keep true, and why>' in its text")
    return Item(fields["slug"] or slug_of(text), text, fields["model"], fields["effort"], fields["safety"],
                fields["area"], number, fields["after"], intent, fields["report"], fields["size"], docs=fields["docs"], trunk=fields["trunk"],
                urgent=fields["urgent"]), None


def tagged(number: int, key: str, text: str, tag: str) -> Tuple[Optional[Item], Optional[Problem]]:
    """The queued item for a roadmap item's text and its ready tag, or the problem; its id is the tag's slug, else the roadmap id."""
    fields, _ = _fields(tag)
    item, problem = parse_line(number, f"{text} [ready: {tag}]")
    if item is None:
        return None, Problem(number, key, problem.fix if problem else "write the tag as <model> <effort> ...")
    return item._replace(id=fields["slug"] or key, key=key), None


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


def _wait(slug: str, ended: dict, said: str, fix: str) -> str:
    """What an item waiting for another says: the plain wait, or that the other ended in a state that never merges, with the fix."""
    if slug in ended:
        return f"waits for {slug}, which ended {ended[slug]} and will not merge: {said}requeue {slug} under a new slug or {fix}"
    return f"waits for {slug}: {said}no merged pull request for it yet"


def _area_wait(area: str, count: int, per_area: int) -> str:
    if per_area == 1:
        return f"area {area} has a job running or an open pull request"
    return f"area {area} has {count} jobs running or open pull requests (per_area {per_area})"


def _limit(per_area: Union[int, Mapping[str, int]], area: Optional[str]) -> int:
    """The jobs `area` may hold: `per_area` itself when a number, else the area's own entry or the mapping's "default"."""
    return dispatch_batch.limit(per_area, area)


def _peers(item: Item, busy: List[dict], out: List[Entry], per_area: int) -> List[Tuple[str, str]]:
    """With the item's area allowed more than one job, the id and line of each other job of that area that runs or starts in this fill."""
    if per_area == 1 or not item.area:
        return []
    mine = [(r["item"], r["text"]) for r in busy if r.get("area") == item.area and r["item"] != item.id]
    return mine + [(e.item.id, e.item.text) for e in out if e.blocker is None and e.item.area == item.area]


def _batch_wait(area: Optional[str], batch: str, fill_holds: Optional[Mapping[str, dict]]) -> str:
    """Why an item of `area` waits on its forming batch: its pull request text is held for a person, or a job runs."""
    text_held = (fill_holds or {}).get(f"{dispatch_fill_holds.BATCH}{batch}", {}).get("why")
    if text_held:
        return f"area {area}: batch {batch} cannot open its pull request, its text is held for a person: {text_held}"
    return f"area {area}: batch {batch} has a job running or gets its pull request at the next fill"


def _slots_full(item: Item, used: int, max_jobs: int, paced: Optional[Tuple[int, str]]) -> Optional[str]:
    """Why the job slots hold an item: all of them in use, or the usage pace's share of them for an item not tagged urgent."""
    if used >= max_jobs:
        return f"all {max_jobs} job slots are in use"
    return paced[1] if paced and not item.urgent and used >= paced[0] else None


def plan(items: List[Item], records: List[dict], max_jobs: int, max_open: int, free_gb: Optional[float] = None,
         min_free_gb: float = 0.0, live: Callable[[dict], bool] = lambda rec: True,
         machine: Optional[str] = None, batch_max: int = 1,
         admit: Optional[Callable[[Item], Optional[str]]] = None, known: frozenset = frozenset(),
         landed: frozenset = frozenset(), per_area: Union[int, Mapping[str, int]] = 1,
         caps: Optional[dispatch_batch.Caps] = None,
         fill_holds: Optional[Mapping[str, dict]] = None, usage: Optional[Tuple[str, bool]] = None, paced: Optional[Tuple[int, str]] = None) -> Tuple[List[Entry], List[str]]:
    """Each item not yet run with what blocks it now (None when it can start) and the batch it starts in, and the ids that
    have a job record. A pull request counts against max_open from its job's start, and a batch counts as one from its first
    job's start, except a pull request marked folded or held for merge order (`dispatch mark`); an item that joins a batch
    needs a job slot only, and its `after` is met by a member of that batch. An item with nothing else in its way is asked of
    `admit`, and an answer holds it. `known` and `landed` are a roadmap file's item ids and its done ones: an `after` or a
    `needs` naming one waits for it, and a done one counts as merged. An area holds an item once its open or running jobs and
    those started in this fill reach `per_area`, a number or a mapping of an area to its number with "default" for the rest.
    An area's forming batch counts as one of its jobs: with `per_area` above 1 and room left, an item that cannot join the
    batch starts as a job of its own, in a batch of its own when batching is on. An item tagged trunk (it fixes a red
    trunk) is planned ahead of the rest. A report item (no build, no test, no pull request) takes no job slot and counts
    against no max_open, running or starting; free memory and the machine gate (quiet hours) still hold it. A batch at the fold cap `caps` takes no item. `fill_holds` is the fill holds by key
    (dispatch_fill_holds.read): a batch whose pull request text is held for a person is named in its area's wait. `usage` is the client's hold (dispatch_usage.hold): its words and whether an item tagged urgent starts anyway; it holds every other item, a report item too. `paced` is the usage pace's halve step (dispatch_pace.slots): the job slots an item not tagged urgent may fill and the words that hold it."""
    items = sorted(items, key=lambda i: not i.trunk)
    have = {r["item"] for r in records}
    merged = {r["item"] for r in records if r["state"] == "merged"} | landed
    ended = {r["item"]: r["state"] for r in dispatch_state.latest_per_item(records) if r["state"] in NO_MERGE}
    known = have | {i.id for i in items} | known
    busy = [r for r in records if dispatch_state.holds(r, live)]
    slots = sum(1 for r in busy if dispatch_state.takes_slot(r))
    forming = dispatch_batch.forming(records)
    inside = {id(r) for rows in forming.values() for r in rows}
    by_area = {r.get("area"): (batch, rows) for batch, rows in forming.items() for r in rows}
    alone = [r for r in dispatch_state.latest_per_item(records) if id(r) not in inside]
    coming = sum(1 for r in alone if dispatch_state.holds(r, live) and r.get("kind", "task") == "task"
                 and not r.get("pr") and not r.get("report"))
    skipped = dispatch_state.cap_skipped(records)
    opens = sum(1 for r in dispatch_state.latest_per_pr(records) if r["state"] in COUNTED_STATES and r["pr"] not in skipped) + len(forming) + coming
    areas = Counter(r["area"] for r in alone if r["state"] in OPEN_STATES and r.get("area") and (r["state"] != "running" or live(r)))
    out, taken, started, opened = [], Counter(), 0, 0
    for item in items:
        if item.id in have:
            continue
        batched = dispatch_batch.joins(item, batch_max)
        found = by_area.get(item.area) if item.area else None
        limit = _limit(per_area, item.area)
        held = bool(item.area) and areas[item.area] + taken[item.area] >= limit
        join = bool(batched and found and not held and dispatch_batch.joinable(found[1], batch_max, caps))
        alongside = bool(found and not join and limit > 1 and areas[item.area] + taken[item.area] + 1 < limit)
        together = {r["item"] for r in found[1]} if join else set()
        blocker = None
        if item.after and item.after not in known:
            blocker = f"plan error: after={item.after} names no item in the queue or the job records"
        elif item.after and item.after not in merged and item.after not in together:
            blocker = _wait(item.after, ended, "", f"take after={item.after} out of the tag")
        elif not item.after and (need := dispatch_done.needs(item.text, item.id, known, merged, together)):
            blocker = _wait(need, ended, f"its line says it needs {need}, ", "reword the line")
        elif usage and not (usage[1] and item.urgent):
            blocker = usage[0]
        elif free_gb is not None and free_gb < min_free_gb:
            blocker = f"free memory {free_gb:.1f} GB is under min_free_gb {min_free_gb:g}"
        elif machine:
            blocker = machine
        elif not item.report and (full := _slots_full(item, slots + started, max_jobs, paced)):
            blocker = full
        elif not join and not item.report and opens + opened >= max_open:
            blocker = f"{opens + opened} job pull requests are open or on the way (max_open {max_open})"
        elif held:
            blocker = _area_wait(item.area, areas[item.area] + taken[item.area], limit)
        elif found and not join and not alongside:
            blocker = _batch_wait(item.area, found[0], fill_holds)
        elif admit:
            peers = _peers(item, busy, out, limit)
            blocker = admit(item, peers) if peers else admit(item)
        batch = None
        if blocker is None:
            started += 0 if item.report else 1
            opened += 0 if join or item.report else 1
            if item.area:
                taken[item.area] += 1
            fresh = records + [{"batch": e.batch} for e in out if e.batch]
            batch = found[0] if join else dispatch_batch.next_id(fresh, item.area) if batched else None
        out.append(Entry(item, blocker, batch))
    return out, sorted(have)
