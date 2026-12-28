"""`roadmap stale`: the lines of a project's roadmap and the rows of its board that a merge left behind, with no model."""

import json
import re
import sys
from pathlib import Path
from typing import List, Optional, Set, Tuple

from agent_tools import VERSION, board_check, followups, lane_config, md_roadmap, review, roadmap
from tasks import dispatch_config, dispatch_state
from tasks.dispatch_hub import Hub
from tasks.projects import ProjectError, load_project, projects_path

ENDED = ("merged", "closed")


def _names(name: str, entry: dict) -> Tuple[Set[str], Set[str]]:
    """A projects.json entry's names (the project's and its github repository's) and its lane prefix, lower-cased."""
    names = {name.lower()}
    github = entry.get("github")
    if isinstance(github, str) and github.strip("/"):
        names.add(github.strip("/").rsplit("/", 1)[-1].lower())
    coordination = entry.get("coordination")
    prefix = coordination.get("lane_prefix") if isinstance(coordination, dict) else None
    return names, {prefix.lower()} if isinstance(prefix, str) and prefix else set()


def other_projects(project: str, file: Optional[Path] = None) -> Optional[re.Pattern]:
    """The pattern for a number named with a projects.json project other than this one (its name, its github repository's
    name, its lane prefix and digits), so its pull request numbers are not read from this repository; a name this project
    also goes by is left out. None when the file is unread or names no other project."""
    try:
        entries = json.loads((file or projects_path()).read_text(encoding="utf-8"))["projects"]
        items = [(n, e) for n, e in entries.items() if isinstance(e, dict)]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    own_names, own_prefixes = set(), set()
    names, prefixes = set(), set()
    for name, entry in items:
        got_names, got_prefixes = _names(name, entry)
        (own_names if name == project else names).update(got_names)
        (own_prefixes if name == project else prefixes).update(got_prefixes)
    return md_roadmap.other_projects(names - own_names, prefixes - own_prefixes)


def foreign_names(project: str, file: Optional[Path] = None) -> Set[str]:
    """The names (a project's, its github repository's) of every projects.json project but this one, lower-cased, less any name
    this project also goes by; empty when the file is unread."""
    try:
        entries = json.loads((file or projects_path()).read_text(encoding="utf-8"))["projects"]
        items = [(n, e) for n, e in entries.items() if isinstance(e, dict)]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return set()
    own: Set[str] = set()
    names: Set[str] = set()
    for name, entry in items:
        (own if name == project else names).update(_names(name, entry)[0])
    return names - own


def records_of(project: str) -> List[dict]:
    """The project's job records; none when it runs no dispatcher."""
    try:
        return dispatch_state.read_all(dispatch_config.load(project).state_dir)
    except (dispatch_config.DispatchError, OSError):
        return []


def state_reader(records: List[dict], hub: Optional[Hub]) -> md_roadmap.State:
    """A pull request's state from the job records first, then from GitHub; None when neither knows."""
    known = {r["pr"]: r["state"] for r in records if r.get("pr") and r["state"] in ENDED}

    def state(number: int) -> Optional[str]:
        return known.get(number) or (hub.state(number) if hub is not None else None)
    return state


def json_items(project: str, state_of: md_roadmap.State, names: set, notes: List[str],
               other: Optional[re.Pattern] = None) -> List[md_roadmap.Stale]:
    """The roadmap file's items not done whose id or ready slug has a merged job, or that cite a merged pull request."""
    rows = [r for r in sorted(followups.roadmap_rows(project), key=lambda r: r["rank"]) if r["state"] != "done"]
    states = md_roadmap.states_of((n for r in rows for n in md_roadmap.cites(roadmap.text(r), other)), state_of, notes)
    out = []
    for row in rows:
        own = {row["id"], *md_roadmap.SLUG.findall(str(row.get("ready") or ""))}
        why = [f"{w} has a merged job" for w in sorted(own & names)]
        why += [f"cites merged #{n}" for n in md_roadmap.cites(roadmap.text(row), other) if states.get(n) == md_roadmap.MERGED]
        if why:
            out.append(md_roadmap.Stale(f"roadmap item {row['id']}", "; ".join(why), md_roadmap.short(row["title"])))
    return out


def lines(project: str, hub: Optional[Hub] = None, records: Optional[List[dict]] = None) -> List[str]:
    """One line per stale roadmap line, json item and board row, then a note per source the scan could not read."""
    try:
        proj = load_project(project)
    except ProjectError as exc:
        return [f"stale scan: {exc}"]
    records = records_of(project) if records is None else records
    state_of = state_reader(records, hub)
    names = {r["item"] for r in records if r["state"] == "merged"}
    other = other_projects(project)
    notes: List[str] = []
    found: List[md_roadmap.Stale] = []
    cfg: dict = {}
    try:
        cfg = followups.load_config(project)
        if cfg.get("source", followups.MARKDOWN) == followups.ROADMAP:
            found += json_items(project, state_of, names, notes, other)
        else:
            found += md_roadmap.stale_roadmap(followups.roadmap_text(cfg), md_roadmap.settings(cfg), state_of, names, notes, other)
    except followups.FollowupsError as exc:
        notes.append(f"roadmap unread: {exc}")
    try:
        path = board_check.path_of(proj.root, board_check.rules(lane_config.load(proj)))
        found += md_roadmap.stale_board(path.read_text(encoding="utf-8"), md_roadmap.settings(cfg), state_of, notes, other)
    except (lane_config.LaneConfigError, OSError, followups.FollowupsError) as exc:
        notes.append(f"board unread: {exc}")
    return [str(s) for s in found] + notes


def main(args) -> int:
    try:
        proj = load_project(args.project) if args.project else review.project(None)
    except (roadmap.RoadmapError, review.ReviewError, ProjectError) as exc:
        print(f"cannot read the roadmap config: {exc}", file=sys.stderr)
        return 2
    got = lines(proj.name, Hub(proj.github) if proj.github else None)
    if args.json:
        print(json.dumps({"version": VERSION, "project": proj.name, "action": "stale", "result": got}, indent=1))
    else:
        print("\n".join(got) if got else "no stale line or row")
    return 1 if got else 0
