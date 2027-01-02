"""A project's open-work list as data: lanes take and finish items, only the coordinator adds or ranks them."""

import contextlib
import json
import os
import re
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
from pathlib import Path

from agent_tools import VERSION, lane_status, review, stale_lock
from agent_tools.report_fields import same_title
from tasks import dispatch_queue, dispatch_suggest, profile_pin, replace_retry
from tasks.projects import ProjectError, load_project, projects_path

STATES = ("open", "doing", "done")
FIXED = ("id", "rank", "title", "tags", "size", "detail", "ready", "source", "moves", "gate", "run", "inputs")
RUN_FIELDS = ("cmd", "resource", "not_before", "cwd")
RUN_FORM = ('{"cmd": "<shell command>", "resource": "<optional name, gpu by default>", "not_before": '
            '"<optional YYYY-MM-DDTHH:MM:SSZ>", "cwd": "<optional folder under the root>"}')
GATE_KINDS = ("date", "item", "person")
GATE_FORM = "date:YYYY-MM-DD, item:<id> or person:<name>"
LANE_FIELDS = ("state", "lane", "sha", "taken_utc", "done_utc")
SIZES = ("S", "S-M", "M", "M-L", "L")
LOCK_WAIT_S = 15.0
LOCK_STALE_S = 120.0
REPLACE_WAIT_S = 5.0
ASK = "ask the coordinator"
FILLER = frozenset({"a", "an", "the", "of", "for", "to", "and", "in", "on", "with", "is", "are"})
SLUG_WORDS = 4
TAG_FORM = "<model> <effort> [safety] [report] [docs] [area=<word>] [slug=<word>] [after=<id>] [size=<S..L>]"


class RoadmapError(Exception):
    """The config, the file, the lock or the request cannot be used; the message names the fix."""


@dataclass(frozen=True)
class Config:
    root: Path
    file: Path
    snapshot: Path
    relative: str
    trunk: str = ""


def config(proj) -> Config:
    """The project's roadmap block in projects.json: file, a path inside the root, and trunk, the ref a done sha must be on."""
    try:
        entry = json.loads(profile_pin.read_path(projects_path()).read_text(encoding="utf-8"))["projects"][proj.name]
    except (OSError, ValueError, KeyError):
        raise RoadmapError(f"cannot read {proj.name}'s entry in projects.json") from None
    block = entry.get("roadmap")
    if not isinstance(block, dict) or set(block) - {"file", "trunk"} or not (
            isinstance(block.get("file"), str) and block["file"].strip()) or not (
            isinstance(block.get("trunk", "x"), str) and block.get("trunk", "x").strip()):
        raise RoadmapError(f'{proj.name} needs a roadmap block in projects.json: {{"file": "<json path under the root>", '
                           f'"trunk": "<optional ref, such as origin/dev>"}}')
    path = (proj.root / block["file"]).resolve()
    return Config(proj.root, path, path.with_name(f"{path.stem}.snapshot.json"), block["file"], block.get("trunk", ""))


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_day(now: datetime | None = None, tz: tzinfo | None = None) -> str:
    """The calendar day a date gate is read against: the day on the clock where the roadmap is used, not the UTC day, so a date
    gate opens at local midnight. `now` and `tz` stand in for the clock and the zone in a test."""
    return (now or datetime.now(timezone.utc)).astimezone(tz).strftime("%Y-%m-%d")


def parse(text: str, name: str) -> list[dict]:
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise RoadmapError(f"{name} is not JSON: {exc}") from None
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise RoadmapError(f'{name} is {{"version": 1, "items": [...]}}')
    return data["items"]


def read(path: Path) -> list[dict]:
    try:
        return parse(path.read_text(encoding="utf-8"), path.name)
    except OSError:
        raise RoadmapError(f"no {path.name}: ask the coordinator to create it") from None


def dump(items: list[dict]) -> str:
    return json.dumps({"version": 1, "items": items}, indent=1, ensure_ascii=False) + "\n"


def write(path: Path, items: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=path.parent, delete=False,
                                     prefix=f".{path.name}.") as handle:
        handle.write(dump(items))
    replace(handle.name, path)


def replace(source: str, path: Path) -> None:
    """os.replace, retried while Windows refuses it because a reader or scanner holds the target open."""
    try:
        replace_retry.replace(source, path, REPLACE_WAIT_S)
    except PermissionError:
        with contextlib.suppress(OSError):
            os.unlink(source)
        raise RoadmapError(f"{path.name} stayed open in another process for {REPLACE_WAIT_S:g}s, so nothing "
                           f"was changed: close what holds it, then retry") from None


@contextlib.contextmanager
def locked(path: Path):
    """The file's lock, taken by creating a sibling file; a lock older than LOCK_STALE_S is a dead holder's."""
    lock = path.with_name(f"{path.name}.lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + LOCK_WAIT_S
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except (FileExistsError, PermissionError):
            if stale_lock.break_stale(lock, LOCK_STALE_S):
                continue
            if time.monotonic() > deadline:
                raise RoadmapError(f"{lock.name} is held by another lane: retry, or delete it if no lane runs "
                                   f"roadmap") from None
            time.sleep(0.05)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            lock.unlink()


def refusal(head: str, found: list) -> str:
    return head + ":" + "".join(f"{chr(10)}  {p}" for p in found)


def _text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def item_problems(item, at: int) -> list[str]:
    if not isinstance(item, dict):
        return [f"item {at} is not an object: {ASK}"]
    name = item.get("id") if _text(item.get("id")) else f"item {at}"
    out = []
    if not _text(item.get("id")):
        out.append(f"{name}: id is a non-empty string")
    if isinstance(item.get("rank"), bool) or not isinstance(item.get("rank"), int) or item["rank"] < 1:
        out.append(f"{name}: rank is a whole number, 1 or more")
    if not _text(item.get("title")):
        out.append(f"{name}: title is a non-empty string")
    if not (isinstance(item.get("tags"), list) and all(_text(t) for t in item["tags"])):
        out.append(f"{name}: tags is a list of non-empty strings")
    if item.get("size") not in SIZES:
        out.append(f"{name}: size is one of {', '.join(SIZES)}")
    out += [f"{name}: {field} is a non-empty string when present" for field in ("source", "moves") if field in item and not _text(item[field])]
    if "inputs" in item and not (isinstance(item["inputs"], list) and item["inputs"] and all(_text(p) for p in item["inputs"])):
        out.append(f"{name}: inputs is a list of files or folders, each a non-empty string, when present")
    if "ready" in item:
        out += [f"{name}: the ready tag queues nothing ({why}): {ASK}" for why in ready_problems(item)]
    if "gate" in item:
        out += [f"{name}: {why}" for why in gate_form_problems(item["gate"])]
    if "run" in item:
        out += [f"{name}: {why}" for why in run_problems(item["run"])]
    if item.get("state") not in STATES:
        return out + [f"{name}: state is one of {', '.join(STATES)}: {ASK}"]
    state = item["state"]
    for field in LANE_FIELDS[1:]:
        if field not in item or not (item[field] is None or _text(item[field])):
            out.append(f"{name}: {field} is a string or null")
    needs = {"open": (), "doing": ("lane",), "done": ("sha",)}[state]
    out += [f"{name}: a {state} item has a {f}: {ASK}" for f in needs if not item.get(f)]
    if state == "open":
        out += [f"{name}: an open item has {f}: {ASK}" for f in LANE_FIELDS[1:] if item.get(f)]
    return out


def text(item: dict) -> str:
    """What a dispatch job reads of an item: its title, then its detail."""
    return " ".join(p for p in (item.get("title"), item.get("detail")) if _text(p))


def ready_problems(item: dict) -> list[str]:
    """Why an item's ready tag would not queue it: the dispatcher's own reading of the tag with the item's text."""
    if not _text(item.get("ready")):
        return [f"write it as {TAG_FORM}"]
    _, problem = dispatch_queue.tagged(0, str(item.get("id")), text(item), item["ready"])
    return [problem.fix] if problem else []


def run_problems(run) -> list[str]:
    """Why an item's `run` (a long local run the run queue starts, RUN_FORM) cannot be used."""
    if not isinstance(run, dict) or set(run) - set(RUN_FIELDS):
        return [f"run is {RUN_FORM}"]
    out = []
    if not _text(run.get("cmd")):
        out.append("run.cmd is a non-empty string")
    if "resource" in run and not (isinstance(run["resource"], str) and re.fullmatch(r"[A-Za-z0-9_.-]+", run["resource"])):
        out.append("run.resource is a name of letters, digits and _.-")
    if "cwd" in run and not _text(run["cwd"]):
        out.append("run.cwd is a non-empty string when present")
    if "not_before" in run:
        try:
            if not isinstance(run["not_before"], str):
                raise ValueError
            datetime.strptime(run["not_before"], "%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            out.append("run.not_before is a UTC time written YYYY-MM-DDTHH:MM:SSZ")
    return out


def gate_parts(gate) -> tuple[str, str] | None:
    """A gate's kind and value, or None when it is not one of GATE_FORM."""
    if not isinstance(gate, str):
        return None
    kind, _, value = gate.partition(":")
    value = value.strip()
    return (kind, value) if kind in GATE_KINDS and value else None


def gate_text(gate: str) -> str:
    """A gate written with its spaces collapsed and none after the colon."""
    parts = gate_parts(" ".join(gate.split()))
    return f"{parts[0]}:{parts[1]}" if parts else " ".join(gate.split())


def gate_form_problems(gate) -> list[str]:
    parts = gate_parts(gate)
    if parts is None:
        return [f"gate is {GATE_FORM}"]
    if parts[0] == "date":
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", parts[1]):
                raise ValueError(parts[1])
            datetime.strptime(parts[1], "%Y-%m-%d")
        except ValueError:
            return [f"gate date {parts[1]!r} is a real day written YYYY-MM-DD"]
    return []


def gate_target(item: dict) -> str | None:
    """The id an item's gate waits for, None for a gate of another kind or none."""
    parts = gate_parts(item.get("gate"))
    return parts[1] if parts and parts[0] == "item" else None


def gate_link_problems(rows: list[dict]) -> list[str]:
    """An item gate that names no item, the item itself, or a circle of items that wait on each other."""
    by_id = {i["id"]: i for i in rows if _text(i.get("id"))}
    out = []
    for key, row in by_id.items():
        target = gate_target(row)
        if target == key:
            out.append(f"{key}: the gate waits for the item itself")
        elif target is not None and target not in by_id:
            out.append(f"{key}: the gate waits for item {target!r}, which is not on the roadmap")
    for key in by_id:
        chain, cur = [key], gate_target(by_id[key])
        while cur in by_id and cur not in chain:
            chain.append(cur)
            cur = gate_target(by_id[cur])
        if cur == key and len(chain) > 1 and key == min(chain):
            out.append(f"{', '.join(chain)}: their gates wait on each other, so none opens")
    return out


def gate_reason(item: dict, items: list, today: str) -> str | None:
    """Why an open item is gated now, or None when it has no gate or the gate is open: its date has come, the item it waits for
    is done. A person's decision opens only when the coordinator clears the gate."""
    parts = gate_parts(item.get("gate"))
    if item.get("state") != "open" or not item.get("gate"):
        return None
    if parts is None:
        return f"gate unreadable: {GATE_FORM}"
    kind, value = parts
    if kind == "date":
        return f"waits for {value}" if today < value else None
    if kind == "item":
        other = next((i for i in items if isinstance(i, dict) and i.get("id") == value), None)
        return None if other is not None and other.get("state") == "done" else f"waits for {value} to be done"
    return f"waits for {value}'s decision"


def shape_problems(items: list) -> list[str]:
    """Each item's fields and states, and the ids and ranks no two items share."""
    out = [p for at, item in enumerate(items, 1) for p in item_problems(item, at)]
    rows = [i for i in items if isinstance(i, dict)]
    out += gate_link_problems(rows)
    for key in ("id", "rank"):
        seen: dict = {}
        for i in rows:
            if key in i:
                seen.setdefault(i[key] if not isinstance(i[key], list) else None, []).append(i.get("id"))
        out += [f"{key} {value!r} is on {len(ids)} items ({', '.join(map(str, ids))}): {ASK} to renumber"
                for value, ids in seen.items() if len(ids) > 1 and value is not None]
    return out


def drift_problems(items: list, reference: list, source: str) -> list[str]:
    """What changed against the reference beyond a lane's own fields: a vanished item, a reworded or re-ranked
    one, an item added, a done item reopened."""
    now = {i["id"]: i for i in items if isinstance(i, dict) and _text(i.get("id"))}
    out = []
    for old in (r for r in reference if isinstance(r, dict) and _text(r.get("id"))):
        cur = now.get(old["id"])
        if cur is None:
            if old.get("state") != "done":
                out.append(f"{old['id']} vanished without done ({source}): restore it, or {ASK} to drop it")
            continue
        out += [f"{old['id']}: {f} changed from {old.get(f)!r} to {cur.get(f)!r} ({source}): restore it, or {ASK}"
                for f in FIXED if cur.get(f) != old.get(f)]
        if old.get("state") == "done" and any(cur.get(f) != old.get(f) for f in LANE_FIELDS):
            out.append(f"{old['id']}: a done item changed ({source}): restore it, or {ASK}")
    known = {r.get("id") for r in reference if isinstance(r, dict)}
    return out + [f"{i}: not in {source}: {ASK} to add it, then snapshot it" for i in now if i not in known]


def reference(cfg: Config, run=None) -> tuple[list | None, str]:
    """The items to compare with: the file at HEAD when git tracks it, else the saved snapshot."""
    code, out = lane_status._git(cfg.root, ["show", f"HEAD:./{cfg.relative}"], run)
    if code == 0:
        return parse(out, f"{cfg.relative} at HEAD"), f"{cfg.relative} at HEAD"
    if cfg.snapshot.is_file():
        return read(cfg.snapshot), cfg.snapshot.name
    return None, ""


def check(cfg: Config, items: list, run=None) -> list[str]:
    out = shape_problems(items)
    ref, source = reference(cfg, run)
    if ref is None:
        return out + [f"no snapshot or committed copy to compare with: {ASK} to run roadmap snapshot --coordinator"]
    return out + drift_problems(items, ref, source)


def _item(items: list, key: str) -> dict:
    for item in items:
        if item["id"] == key:
            return item
    raise RoadmapError(f"no item {key!r}: run roadmap list for the ids")


def _mutate(cfg: Config, change, coordinator: bool = False, run=None) -> dict:
    """Run change(items) under the lock on a file with no problems, write it and refresh the snapshot."""
    with locked(cfg.file):
        items = read(cfg.file)
        found = shape_problems(items) if coordinator else check(cfg, items, run)
        if found:
            raise RoadmapError(refusal("the file has problems, so nothing was changed", found))
        result = change(items)
        found = shape_problems(items)
        if found:
            raise RoadmapError(refusal("the change would break the file, so nothing was changed", found))
        write(cfg.file, items)
        if reference(cfg, run)[1] != f"{cfg.relative} at HEAD":
            write(cfg.snapshot, items)
        return result


def current(cfg: Config, key: str) -> dict:
    """The item as the file holds it now."""
    return dict(_item(read(cfg.file), key))


def take(cfg: Config, key: str, lane: str, clock=now_utc, run=None, day=None) -> dict:
    def change(items):
        item = _item(items, key)
        if item["state"] != "open":
            who = f" by {item['lane']}" if item.get("lane") else ""
            raise RoadmapError(f"{key} is {item['state']}{who}: take an open item, or {ASK}")
        why = gate_reason(item, items, (day or local_day)())
        if why:
            raise RoadmapError(f"{key} is gated, it {why}: take it once the gate opens, or {ASK}")
        item.update(state="doing", lane=lane, taken_utc=clock())
        return dict(item)
    return _mutate(cfg, change, run=run)


def on_trunk(cfg: Config, sha: str, run=None) -> str:
    """The full sha of a commit the trunk holds, else a RoadmapError naming the fix."""
    code, full = lane_status._git(cfg.root, ["rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}"], run)
    if code != 0 or not full:
        raise RoadmapError(f"{sha} is not a commit here: fetch, or pass the sha of the landed commit")
    top = cfg.trunk or lane_status.trunk(cfg.root, run)
    if top is None or lane_status._git(cfg.root, ["rev-parse", "--verify", "--quiet", top], run)[0] != 0:
        raise RoadmapError(f"no trunk ref {top or '(origin/HEAD, origin/main)'}: fetch first, or set the roadmap block's trunk")
    if lane_status._git(cfg.root, ["merge-base", "--is-ancestor", full, top], run)[0] != 0:
        raise RoadmapError(f"{sha} is not on {top.removeprefix('refs/remotes/')}: land it first, then mark it done")
    return full


def done(cfg: Config, key: str, sha: str, clock=now_utc, run=None) -> dict:
    def change(items):
        item = _item(items, key)
        if item["state"] != "doing":
            raise RoadmapError(f"{key} is {item['state']}: only a doing item is finished; run take first")
        item.update(state="done", sha=on_trunk(cfg, sha, run), done_utc=clock())
        return dict(item)
    finished = _mutate(cfg, change, run=run)
    if "report" in finished:
        from agent_tools import report_bug
        report_bug.tell_done(finished)
    if "issue" in finished:
        from agent_tools import issue_intake
        issue_intake.tell_done(finished)
    return finished


def release(cfg: Config, key: str, lanes: set, run=None) -> dict:
    """A doing item a dispatch job held put back to open when the job ends with nothing landed; refused when another lane
    holds it."""
    def change(items):
        item = _item(items, key)
        if item["state"] != "doing" or item.get("lane") not in lanes:
            who = f" by {item['lane']}" if item.get("lane") else ""
            raise RoadmapError(f"{key} is {item['state']}{who}, not held by {', '.join(sorted(lanes))}: {ASK}")
        item.update(state="open", lane=None, taken_utc=None)
        return dict(item)
    return _mutate(cfg, change, run=run)


def settle_run(cfg: Config, key: str, to: str, lane: str, sha: str = "", clock=now_utc) -> dict:
    """The run queue's own moves of an item that carries a `run`: open to doing for `lane`, doing back to open, or doing to done
    with sha (the commit the run ended on; a run lands nothing, so no trunk check). It writes only the item's lane fields."""
    def change(items):
        item = _item(items, key)
        if to == "doing" and item["state"] == "open":
            item.update(state="doing", lane=lane, taken_utc=clock())
        elif to in ("open", "done") and item["state"] == "doing" and item.get("lane") == lane:
            if to == "open":
                item.update(state="open", lane=None, taken_utc=None)
            else:
                item.update(state="done", sha=sha or lane, done_utc=clock())
        else:
            who = f" by {item['lane']}" if item.get("lane") else ""
            raise RoadmapError(f"{key} is {item['state']}{who}, so it cannot go to {to} for {lane}")
        return dict(item)
    return _mutate(cfg, change, coordinator=True)


def gate(cfg: Config, key: str, value: str | None, run=None) -> dict:
    """The coordinator gates an open item (GATE_FORM), or clears its gate with None: how a person's decision opens it."""
    def change(items):
        item = _item(items, key)
        if item["state"] != "open":
            raise RoadmapError(f"{key} is {item['state']}: only an open item is gated")
        if value is None:
            item.pop("gate", None)
        else:
            item["gate"] = gate_text(value)
        return dict(item)
    return _mutate(cfg, change, coordinator=True, run=run)


def history(project: str) -> list[dict]:
    """The project's dispatch job records, or none when it has no dispatcher or its records cannot be read."""
    from tasks import dispatch_config, dispatch_state
    try:
        return dispatch_state.read_all(dispatch_config.load(project).state_dir)
    except (dispatch_config.DispatchError, OSError, ValueError):
        return []


def _names_no_model(tag: str) -> bool:
    first = tag.split()[0] if tag.split() else ""
    return not first or "=" in first or first in ("safety", "report", "docs", "trunk")


def _tag_area(tag: str) -> str | None:
    found = re.search(r"(?:^|\s)area=([a-z0-9][a-z0-9_-]*)(?:\s|$)", tag)
    return found.group(1) if found else None


def _area_of(item: dict, tag: str, records: list[dict]) -> str | None:
    """The item's area: the tag's area= word (the only place the queue reads an area from), else the item's own roadmap tag that
    names an area the project's dispatch jobs carry. The queue does not read the fallback, so ready writes it into the stored tag
    as area= when it applies a suggestion read from it."""
    named = _tag_area(tag)
    if named:
        return named
    known = {r.get("area") for r in records if r.get("area")}
    return next((t for t in item.get("tags") or [] if t in known), None)


def guarded(item: dict, guard, notes: list[str] | None) -> None:
    """The intake rules on an item (roadmap_intake): a refusal stops the change, a warning goes to notes."""
    if guard is None:
        return
    warnings, refusals = guard(item)
    if refusals:
        raise RoadmapError(refusal("the item is refused, so nothing was changed", refusals + warnings))
    if notes is not None:
        notes.extend(warnings)


def ready(cfg: Config, key: str, tag: str | None, records: list[dict] | None = None, notes: list[str] | None = None,
          guard=None, extra: dict | None = None, why: str = "", warn: list[str] | None = None) -> dict:
    """The coordinator queues an open item for the dispatcher with a ready tag, checked the way the dispatcher reads it; no
    tag clears it, which needs a reason (`why`). A tag with no model takes the pair dispatch_suggest.basis suggests for the
    item's area and size; a hand tag that costs more than that gets the suggestion named beside it, in notes. `extra` sets the item's source, moves and inputs fields; `guard` is the intake rules, run on the item
    with the tag applied before the lock is taken, so its git and GitHub reads never hold the roadmap file."""
    def apply(item, notes):
        if item["state"] != "open":
            raise RoadmapError(f"{key} is {item['state']}: only an open item is queued")
        words = " ".join(tag.split())
        area = _area_of(item, words, records or [])
        if _names_no_model(words):
            found = dispatch_suggest.basis(area, text(item), records or [], "safety" in words.split())
            if not found:
                raise RoadmapError(f"the tag names no model, and {'area ' + area if area else 'no area'} has no suggestion to apply "
                                   f"(it needs an area, area=<word> or a roadmap tag naming one, and {dispatch_suggest.APPLY_MIN} merged jobs of the same "
                                   f"text size with no fault and at most one fix round, or for a non-safety item {dispatch_suggest.APPLY_MIN} clean merges of one pair with a recorded cost): "
                                   f"write {TAG_FORM}")
            words = f"{found[0]} {found[1]} {words}".strip()
            if area and not _tag_area(words):
                words = f"{words} area={area}"
            if notes is not None:
                notes.append(f"suggestion applied (no model in the tag): {found[0]} {found[1]}: {found[2]}")
        elif len(words.split()) < 2:
            raise RoadmapError(f"the tag {words!r} names a model and no effort: write {TAG_FORM}")
        elif notes is not None:
            model, effort = words.split()[:2]
            beside = dispatch_suggest.beside(model, effort, area, text(item), records or [], "safety" in words.split())
            if beside:
                notes.append(beside)
        item["ready"] = words
        item.update({k: v for k, v in (extra or {}).items() if v})

    def change(items):
        item = _item(items, key)
        if tag is None:
            if not why.strip():
                raise RoadmapError(f'clearing the tag drops {key} from the queue and needs a reason: pass --why "<text>"')
            item.pop("ready", None)
            return dict(item, cleared_why=" ".join(why.split()))
        apply(item, notes)
        return dict(item)

    if guard is not None and tag is not None:
        candidate = current(cfg, key)
        apply(candidate, None)
        guarded(candidate, guard, warn)
    return _mutate(cfg, change, coordinator=True)


def _guard_candidate(guard, warn: list[str] | None, key: str, title: str, rank: int, tags: list, size: str, detail: str,
                     extra: dict | None) -> None:
    """The intake rules on the item a new add or intake would write, run before the lock is taken: they read git and GitHub,
    and other writers wait only LOCK_WAIT_S for the file. An id that cannot be made is left to the change to refuse."""
    if guard is not None and key:
        guarded(_insert([], key, title, rank, tags, size, detail, extra), guard, warn)


def _insert(items: list, key: str, title: str, rank: int, tags: list, size: str, detail: str = "", extra: dict | None = None) -> dict:
    if any(i["id"] == key for i in items):
        raise RoadmapError(f"{key} exists: pick a new id")
    fresh = {"id": key, "rank": rank, "title": title, "tags": tags, "size": size, "state": "open",
             "lane": None, "sha": None, "taken_utc": None, "done_utc": None}
    if detail:
        fresh["detail"] = detail
    fresh.update({k: v for k, v in (extra or {}).items() if v})
    _place(items, fresh, rank)
    items.append(fresh)
    return dict(fresh)


def add(cfg: Config, key: str, title: str, rank: int, tags: list, size: str, detail: str = "", extra: dict | None = None,
        guard=None, warn: list[str] | None = None) -> dict:
    def change(items):
        return _insert(items, key, title, rank, tags, size, detail, extra)
    _guard_candidate(guard, warn, key, title, rank, tags, size, detail, extra)
    return _mutate(cfg, change, coordinator=True)


def report(cfg: Config, key: str, title: str, tags: list, size: str, detail: str, extra: dict, guard=None,
           warn: list[str] | None = None, vet=None, dry: bool = False) -> dict:
    """The one write a reporting session may make (report_bug): a new open item at the last rank, which carries no ready tag, gate
    or run, since `extra` may hold only a source and a report. `vet(items)` runs under the lock and refuses by raising, so a
    duplicate or an over-limit report writes nothing. No other item is read for change: this adds, it never edits."""
    if set(extra) - {"source", "report"}:
        raise RoadmapError(f"a report item carries a source and a report, not {', '.join(sorted(set(extra) - {'source', 'report'}))}")

    def change(items):
        if vet is not None:
            vet(items)
        return _insert(items, key, title, 1 + max((i["rank"] for i in items), default=0), tags, size, detail, extra)
    _guard_candidate(guard, warn, key, title, 1, tags, size, detail, extra)
    if dry:
        return change(read(cfg.file))
    return _mutate(cfg, change, coordinator=True)


def slug(title: str) -> str:
    """An id from a title: its first words, lower case, with the filler and a leading item number dropped."""
    words = [w for w in re.findall(r"[a-z0-9]+", title.lower().replace("'", "")) if w not in FILLER]
    while words and re.fullmatch(r"\d+[a-z]?", words[0]):
        words.pop(0)
    return "-".join(words[:SLUG_WORDS])


def intake(cfg: Config, title: str, size: str, tags: list, detail: str = "", key: str = "", rank: int = 0, extra: dict | None = None,
           guard=None, warn: list[str] | None = None) -> dict:
    """An owner's ask as a new open item: an id from the title, the last rank unless given; a duplicate id or title is refused."""
    def change(items):
        name = key or slug(title)
        if not name:
            raise RoadmapError("the title has no word to make an id of: pass the id as the first argument")
        for other in items:
            if same_title(other["title"]) == same_title(title):
                raise RoadmapError(f"{other['id']} already has this title ({other['state']}): extend it, or word the ask "
                                   f"differently")
        if any(i["id"] == name for i in items):
            raise RoadmapError(f"{name} exists: pass a new id as the first argument, or extend that item")
        return _insert(items, name, title, rank or 1 + max((i["rank"] for i in items), default=0), tags, size, detail, extra)
    _guard_candidate(guard, warn, key or slug(title), title, rank, tags, size, detail, extra)
    return _mutate(cfg, change, coordinator=True)


def _place(items: list, moved: dict, rank: int) -> None:
    for item in items:
        if item is not moved and item["rank"] >= rank:
            item["rank"] += 1
    moved["rank"] = rank


def move(cfg: Config, key: str, rank: int) -> dict:
    def change(items):
        item = _item(items, key)
        for other in items:
            if other["rank"] > item["rank"]:
                other["rank"] -= 1
        _place(items, item, rank)
        return dict(item)
    return _mutate(cfg, change, coordinator=True)


def snapshot(cfg: Config) -> int:
    with locked(cfg.file):
        items = read(cfg.file)
        found = shape_problems(items)
        if found:
            raise RoadmapError(refusal("the file has problems, so no snapshot was saved", found))
        write(cfg.snapshot, items)
    return len(items)


def gated_split(found: list[dict], everything: list, today: str) -> tuple[list[dict], list[tuple[dict, str]]]:
    """The listed items that are open work, and those gated now with the reason (the gate is read against every item)."""
    work, held = [], []
    for i in found:
        why = gate_reason(i, everything, today)
        (held.append((i, why)) if why else work.append(i))
    return work, held


def line(item: dict) -> str:
    who = f" {item['lane']}" if item.get("lane") else ""
    sha = f" {item['sha'][:10]}" if item.get("sha") else ""
    return (f"{item['rank']:>3} {item['id']}  [{item['state']}{who}{sha}]  {item['title']} "
            f"({item['size']}; {', '.join(item['tags'])})" + (f" ready: {item['ready']}" if item.get("ready") else ""))


def listing(items: list, state: str | None) -> list[dict]:
    keep = [i for i in items if state in (None, "all") or i["state"] == state]
    return sorted(keep, key=lambda i: i["rank"])


def _need_coordinator(args) -> None:
    if not args.coordinator:
        raise RoadmapError(f"roadmap {args.action} is the coordinator's: {ASK}, who passes --coordinator")


def _unknown_on_error(state_of):
    """A pull request lookup that answers None (state unknown) when GitHub cannot be asked (gh missing, offline, timed out, or
    the number is no pull request), with one line on stderr per failure: the rule about a stale reference only warns."""
    def look(number):
        try:
            return state_of(number)
        except OSError as exc:
            print(f"pull request {number}: state unknown ({exc})", file=sys.stderr)
            return None
    return look


def intake_guard(cfg: Config, project: str):
    """The intake rules for the project (roadmap_intake), as the function add, intake and ready call on an item: (warnings,
    refusals). None when the project is unnamed. Pull request states come from the dispatch records, the trunk's log and GitHub."""
    if not project:
        return None
    from agent_tools import roadmap_intake, roadmap_stale
    state_of = None
    with contextlib.suppress(ProjectError):
        github = load_project(project).github
        if github:
            from tasks.dispatch_hub import Hub
            state_of = _unknown_on_error(Hub(github).state)
    facts = roadmap_intake.Facts(cfg.root, cfg.trunk or lane_status.trunk(cfg.root), history(project), state_of)
    return roadmap_intake.Intake(project, facts, roadmap_stale.other_projects(project),
                                 foreign=frozenset(roadmap_stale.foreign_names(project))).split


def _run_arg(text: str | None) -> dict:
    """The `run` an add or intake carries from --run's JSON, nothing for no flag."""
    if not (text or "").strip():
        return {}
    try:
        return {"run": json.loads(text)}
    except ValueError:
        raise RoadmapError(f"--run is JSON: {RUN_FORM}") from None


def _inputs_arg(paths: list | None) -> list:
    """The `inputs` an add, intake or ready carries from each --inputs, in order and once each; a blank one is refused."""
    if any(not (p or "").strip() for p in paths or []):
        raise RoadmapError("--inputs names a file or folder: a blank one is refused")
    return list(dict.fromkeys(p.strip() for p in paths or []))


def _extra(args) -> dict:
    return {"source": (args.source or "").strip(), "moves": (args.moves or "").strip(), "gate": gate_text(args.gate or ""),
            "inputs": _inputs_arg(getattr(args, "inputs", None)), **_run_arg(getattr(args, "run", None))}


def _run(args, cfg: Config, project: str = "", warn: list[str] | None = None) -> tuple[object, list[str]]:
    action = args.action
    if action == "list":
        everything = read(cfg.file)
        work, held = gated_split(listing(everything, args.state), everything, local_day())
        if not held:
            return [dict(i) for i in work], [line(i) for i in work]
        return ([dict(i) for i in work] + [dict(i, gated=why) for i, why in held],
                [line(i) for i in work] + ["gated, not open work:"] + [f"{line(i)}  [{why}]" for i, why in held])
    if action == "check":
        problems = check(cfg, read(cfg.file))
        return problems, problems or ["OK"]
    if action == "take":
        item = take(cfg, args.id, args.lane)
        return item, [f"{item['id']}: doing by {item['lane']} since {item['taken_utc']}"]
    if action == "done":
        item = done(cfg, args.id, args.sha)
        return item, [f"{item['id']}: done at {item['sha'][:12]} {item['done_utc']}"]
    _need_coordinator(args)
    if action == "add":
        item = add(cfg, args.id, args.title, args.rank, [t for t in args.tags.split(",") if t], args.size,
                   args.detail or "", _extra(args), intake_guard(cfg, project), warn)
        return item, [f"added {line(item)}"]
    if action == "intake":
        item = intake(cfg, args.title, args.size, [t.strip() for t in args.tags.split(",") if t.strip()],
                      args.detail or "", args.id or "", args.rank or 0, _extra(args), intake_guard(cfg, project), warn)
        return item, [f"added {line(item)}"]
    if action in ("from-issue", "released"):
        from agent_tools import issue_intake
        return issue_intake.run(args, cfg, project, warn)
    if action == "rank":
        item = move(cfg, args.id, args.rank)
        return item, [f"{item['id']} is now rank {item['rank']}"]
    if action == "ready":
        if not args.clear and not (args.tag or "").strip():
            raise RoadmapError(f'roadmap ready needs a tag, "{TAG_FORM}", or --clear')
        notes: list[str] = []
        item = ready(cfg, args.id, None if args.clear else args.tag, history(project) if not args.clear else None, notes,
                     None if args.clear else intake_guard(cfg, project), _extra(args), args.why or "", warn)
        queued = f"{item['id']}: ready {item['ready']}" if item.get("ready") else f"{item['id']}: not queued ({item['cleared_why']})"
        return item, [queued, *notes]
    if action == "gate":
        if args.clear and (args.gate or "").strip():
            raise RoadmapError("roadmap gate takes --gate or --clear, not both")
        if not args.clear and not (args.gate or "").strip():
            raise RoadmapError(f"roadmap gate needs --gate <{GATE_FORM}>, or --clear")
        item = gate(cfg, args.id, None if args.clear else args.gate)
        return item, [f"{item['id']}: gate {item['gate']}" if item.get("gate") else f"{item['id']}: gate cleared"]
    count = snapshot(cfg)
    return count, [f"snapshot saved: {count} items"]


NEEDS = {"gate": ("id",), "take": ("id", "lane"), "done": ("id", "sha"), "add": ("id", "title", "rank", "size"),
         "intake": ("title", "size", "tags"), "rank": ("id", "rank"), "ready": ("id",), "from-issue": ("id", "title", "detail")}


def main(args) -> int:
    if args.action == "stale":
        from agent_tools import roadmap_stale
        return roadmap_stale.main(args)
    try:
        proj = load_project(args.project) if args.project else review.project(None)
        cfg = config(proj)
    except (RoadmapError, review.ReviewError, ProjectError) as exc:
        print(f"cannot read the roadmap config: {exc}", file=sys.stderr)
        return 2
    try:
        missing = [f"--{n}" if n != "id" else "an id" for n in NEEDS.get(args.action, ())
                   if getattr(args, n, None) in (None, "")]
        if missing:
            raise RoadmapError(f"roadmap {args.action} needs {', '.join(missing)}")
        warned: list[str] = []
        payload, lines = _run(args, cfg, proj.name, warned)
    except (RoadmapError, lane_status.LaneStatusError) as exc:
        print(f"cannot {args.action} the roadmap: {exc}", file=sys.stderr)
        return 1 if args.action in ("take", "done", "add", "intake", "rank", "ready", "gate", "from-issue", "released") else 2
    for warning in warned:
        print(warning, file=sys.stderr)
    if args.json:
        print(json.dumps({"version": VERSION, "project": proj.name, "action": args.action, "result": payload},
                         indent=1))
    else:
        print(chr(10).join(lines))
    return 1 if args.action == "check" and payload else 0
