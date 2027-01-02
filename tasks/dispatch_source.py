"""The dispatcher's queue from a roadmap file: its ready-tagged open items, taken at a job's start and settled at its end (ADR-0143)."""

import subprocess
from datetime import datetime, timezone
from typing import Callable, List, NamedTuple, Optional, Tuple

from agent_tools import followups, lane_status, roadmap
from tasks import dispatch_job, dispatch_queue, dispatch_state
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub, HubError
from tasks.projects import ProjectError, load_project

RELEASED = ("closed", "dropped", "done", "reported")
ENDED = ("merged", "stale", *RELEASED)
RETRY = ("merged", *RELEASED, "stale")
NO_PULL = ("done", "reported")
NOT_SETTLED = " is not settled ("
RELEASE_TAG = "release:"
FAILS = (roadmap.RoadmapError, ProjectError, lane_status.LaneStatusError, dispatch_job.JobError, HubError)


class Queue(NamedTuple):
    items: List[dispatch_queue.Item]
    problems: List[dispatch_queue.Problem]
    known: frozenset = frozenset()
    landed: frozenset = frozenset()
    roadmap: bool = False


def from_roadmap(project: str) -> bool:
    """Whether the project's followups config names the roadmap file as the source; a project with no config reads markdown."""
    try:
        return followups.load_config(project).get("source") == followups.ROADMAP
    except followups.FollowupsError:
        return False


def read(project: str) -> Queue:
    """The open items with a ready tag in rank order and the problems of the tagged ones not queued, with every item's id and
    the done ones' ids for after= and needs."""
    rows = followups.roadmap_rows(project)
    items, problems, seen = [], [], set()
    today = roadmap.local_day()
    for row in sorted(rows, key=lambda r: r["rank"]):
        if row["state"] != "open" or "ready" not in row or roadmap.gate_reason(row, rows, today):
            continue
        item, problem = dispatch_queue.tagged(row["rank"], row["id"], roadmap.text(row), row["ready"])
        if item and item.id in seen:
            item, problem = None, dispatch_queue.Problem(row["rank"], row["id"], f"the id {item.id!r} is already queued: "
                                                                                f"give the tag a new slug=<word>")
        if item:
            seen.add(item.id)
            items.append(item._replace(release=release_of(row), inputs=inputs_of(row)))
        elif problem:
            problems.append(problem)
    return Queue(items, problems, frozenset(r["id"] for r in rows), frozenset(r["id"] for r in rows if r["state"] == "done"), True)


def release_of(row: dict) -> Optional[str]:
    """The release a roadmap item's tag `release:<name>` names, the first such tag; None without one."""
    tags = row.get("tags") if isinstance(row.get("tags"), list) else []
    return next((t[len(RELEASE_TAG):].strip() for t in tags
                 if isinstance(t, str) and t.startswith(RELEASE_TAG) and t[len(RELEASE_TAG):].strip()), None)


def inputs_of(row: dict) -> Tuple[str, ...]:
    """The local files and folders a roadmap item's `inputs` names, which a run_in job gets copied into its clone
    (tasks/dispatch_clone_inputs.py); none without the field."""
    got = row.get("inputs")
    return tuple(x for x in got if isinstance(x, str) and x.strip()) if isinstance(got, list) else ()


def _config(cfg: Config) -> roadmap.Config:
    return roadmap.config(load_project(cfg.project))


def take(cfg: Config, rec: dict) -> Optional[str]:
    """Why a roadmap item's job must not start: the roadmap refused to take the item for the job's lane; None once it is taken,
    and for a job with no roadmap item."""
    if not rec.get("roadmap"):
        return None
    try:
        roadmap.take(_config(cfg), rec["roadmap"], rec["lane"])
    except FAILS as exc:
        return f"the roadmap did not take {rec['roadmap']}: {exc}"
    return None


def _at(text: object) -> Optional[datetime]:
    """A stamp as an aware time (a stamp with no zone counts as UTC); None when it cannot be read."""
    try:
        when = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _live(every: List[dict], key: str, lane: Optional[str]) -> bool:
    """Whether a record that has not ended holds the roadmap item `key` on the lane now: lanes are reused, so a closed job and a
    running one of a retagged slug can share one."""
    return any(r.get("roadmap") == key and r.get("lane") == lane and r["state"] not in ENDED for r in every)


def _peer(every: List[dict], rows: List[dict], key: str, held: dict) -> Optional[dict]:
    """The ended record of the item's own job that holds the roadmap item `key` for a lane the ending round does not run on: the
    same roadmap item under another job name (a retagged slug is a round of the same job); the latest one that ended at or after the
    item was taken (a job's record is stamped before its take, so its start can come before `taken_utc` and its end cannot). None
    when the item is not doing, a lane of the ending rounds holds it, or any record of that lane for the item has not ended: a
    running or blocked holder keeps its item."""
    lane, taken = held.get("lane"), _at(held.get("taken_utc"))
    if held["state"] != "doing" or not lane or taken is None or lane in {r["lane"] for r in rows if r.get("lane")}:
        return None
    if _live(every, key, lane):
        return None
    found = [r for r in every if r.get("roadmap") == key and r.get("lane") == lane and r["item"] != rows[-1]["item"]
             and (r["state"] in RELEASED or (r["state"] == "merged" and r.get("pr")))
             and (over := _at(r.get("ended"))) is not None and over >= taken]
    return max(found, key=lambda r: (_at(r["started"]), str(r.get("ended") or "")), default=None)


def _superseded(cfg: Config, records: List[dict], rec: dict) -> bool:
    """Whether the item's hold now is not this ended record's: another job took it after the record ended, or a record that has not
    ended holds it on the same lane. Settling the record again would open or finish an item that job holds."""
    key = next((r["roadmap"] for r in records if r["item"] == rec["item"] and r.get("roadmap")), None) or rec.get("roadmap")
    if not key:
        return False
    try:
        held = roadmap.current(_config(cfg), key)
    except FAILS:
        return False
    if held["state"] != "doing":
        return False
    taken, ended = _at(held.get("taken_utc")), _at(rec.get("ended"))
    return _live(records, key, held.get("lane")) or (taken is not None and ended is not None and taken > ended)


def retry(cfg: Config, records: List[dict], hub: Optional[Hub] = None, run: Callable = subprocess.run) -> List[str]:
    """Each ended record whose roadmap item was not settled (its `settled` says so) settled again, merged ones first so a later
    round of the same item then finds it done, and none of its other rounds is settled while a merge of it is not; a record that
    settles is written, and a line names it. A record whose item another job holds now (it took the item after the record ended,
    or a record that has not ended holds it on the lane) stays as it is. Only an item's own
    job's merged pull request marks it done: a pull request a roadmap line cites never does."""
    if not from_roadmap(cfg.project):
        return []
    todo = [r for r in records if r["state"] in RETRY and NOT_SETTLED in str(r.get("settled") or "")]
    out, waiting = [], set()
    for rec in sorted(todo, key=lambda r: r["state"] != "merged"):
        if rec["item"] in waiting or _superseded(cfg, records, rec):
            continue
        said = settle(cfg, rec, rec["state"], hub, run)
        if rec["state"] == "merged" and NOT_SETTLED in str(said):
            waiting.add(rec["item"])
        if said and NOT_SETTLED not in said:
            dispatch_state.write(cfg.state_dir, rec)
            out.append(f"{rec['item']} round {rec['round']}: {said}")
    return out


def settle(cfg: Config, rec: dict, state: str, hub: Optional[Hub] = None, run: Callable = subprocess.run) -> Optional[str]:
    """What an ended job did to its roadmap item, kept in the record as `settled`: merged marks it done at the merge commit; an
    end with nothing landed puts it back to open; stale leaves it open; an item already done stays done, whichever way the job
    ended. None for a job with no roadmap item."""
    if not from_roadmap(cfg.project):
        return None
    every = dispatch_state.read_all(cfg.state_dir)
    rows = [r for r in every if r["item"] == rec["item"]] + [rec]
    key = next((r["roadmap"] for r in rows if r.get("roadmap")), None)
    if not key:
        return None
    try:
        held = roadmap.current(_config(cfg), key)
        peer = _peer(every, rows, key, held) if state in RELEASED else None
        if held["state"] == "done" and state in ("merged", *RELEASED):
            said = f"its roadmap item {key} is already done at {held['sha'][:10]}"
        elif peer is not None and peer["state"] == "merged":
            sha = (hub or Hub(cfg.github, acts=cfg.state_dir, host=cfg.github_host)).merge_sha(peer["pr"])
            dispatch_job.fetch(cfg, run=run)
            roadmap.done(_config(cfg), key, sha)
            said = f"its roadmap item {key} is done at {sha[:10]}, merged as #{peer['pr']} by its job {peer['item']}"
        elif state == "merged":
            sha = (hub or Hub(cfg.github, acts=cfg.state_dir, host=cfg.github_host)).merge_sha(rec["pr"])
            dispatch_job.fetch(cfg, run=run)
            roadmap.done(_config(cfg), key, sha)
            said = f"its roadmap item {key} is done at {sha[:10]}"
        elif state in RELEASED:
            lanes = {r["lane"] for r in rows if r.get("lane")}
            roadmap.release(_config(cfg), key, lanes | ({peer["lane"]} if peer is not None else set()))
            said = f"its roadmap item {key} is open again: retag it with a new slug= to run it again, or clear its tag"
        else:
            said = f"its roadmap item {key} stays open: retag it with a new slug= to run it, or clear its tag"
    except FAILS as exc:
        said = f"its roadmap item {key} is not settled ({exc}): settle it by hand"
    rec["settled"] = said
    return said
