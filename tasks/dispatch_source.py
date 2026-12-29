"""The dispatcher's queue from a roadmap file: its ready-tagged open items, taken at a job's start and settled at its end (ADR-0143)."""

import subprocess
from typing import Callable, List, NamedTuple, Optional

from agent_tools import followups, lane_status, roadmap
from tasks import dispatch_job, dispatch_queue, dispatch_state
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub, HubError
from tasks.projects import ProjectError, load_project

RELEASED = ("closed", "dropped", "done", "reported")
NO_PULL = ("done", "reported")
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
    for row in sorted(rows, key=lambda r: r["rank"]):
        if row["state"] != "open" or "ready" not in row:
            continue
        item, problem = dispatch_queue.tagged(row["rank"], row["id"], roadmap.text(row), row["ready"])
        if item and item.id in seen:
            item, problem = None, dispatch_queue.Problem(row["rank"], row["id"], f"the id {item.id!r} is already queued: "
                                                                                f"give the tag a new slug=<word>")
        if item:
            seen.add(item.id)
            items.append(item._replace(release=release_of(row)))
        elif problem:
            problems.append(problem)
    return Queue(items, problems, frozenset(r["id"] for r in rows), frozenset(r["id"] for r in rows if r["state"] == "done"), True)


def release_of(row: dict) -> Optional[str]:
    """The release a roadmap item's tag `release:<name>` names, the first such tag; None without one."""
    tags = row.get("tags") if isinstance(row.get("tags"), list) else []
    return next((t[len(RELEASE_TAG):].strip() for t in tags
                 if isinstance(t, str) and t.startswith(RELEASE_TAG) and t[len(RELEASE_TAG):].strip()), None)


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


def settle(cfg: Config, rec: dict, state: str, hub: Optional[Hub] = None, run: Callable = subprocess.run) -> Optional[str]:
    """What an ended job did to its roadmap item, kept in the record as `settled`: merged marks it done at the merge commit; an
    end with nothing landed puts it back to open; stale leaves it open; an item already done stays done, whichever way the job
    ended. None for a job with no roadmap item."""
    if not from_roadmap(cfg.project):
        return None
    rows = [r for r in dispatch_state.read_all(cfg.state_dir) if r["item"] == rec["item"]] + [rec]
    key = next((r["roadmap"] for r in rows if r.get("roadmap")), None)
    if not key:
        return None
    try:
        held = roadmap.current(_config(cfg), key)
        if held["state"] == "done" and state in ("merged", *RELEASED):
            said = f"its roadmap item {key} is already done at {held['sha'][:10]}"
        elif state == "merged":
            sha = (hub or Hub(cfg.github, acts=cfg.state_dir)).merge_sha(rec["pr"])
            dispatch_job.fetch(cfg, run=run)
            roadmap.done(_config(cfg), key, sha)
            said = f"its roadmap item {key} is done at {sha[:10]}"
        elif state in RELEASED:
            roadmap.release(_config(cfg), key, {r["lane"] for r in rows if r.get("lane")})
            said = f"its roadmap item {key} is open again: retag it with a new slug= to run it again, or clear its tag"
        else:
            said = f"its roadmap item {key} stays open: retag it with a new slug= to run it, or clear its tag"
    except FAILS as exc:
        said = f"its roadmap item {key} is not settled ({exc}): settle it by hand"
    rec["settled"] = said
    return said
