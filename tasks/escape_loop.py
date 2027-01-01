"""The escape loop with no session (ADR-0161): a nightly pass stores new escape candidates and, when the project's setting is on, labels them; a weekly pass writes the scorecard; a labeled escape is told once to the project's inbox; files, local git and the project's notify line, a model only through the labeler's runners."""

import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

from llmorch import config
from tasks import escape_label, pr_escapes, pr_notify, pr_scorecard, profile_pin
from tasks import routes as model_routes
from tasks.board import Board
from tasks.projects import ProjectError, load_project, projects_path

KEY = "escape_loop"
ROUTES = ("lumo", "hosted")
MAX_LABELS_PER_PASS = 5
CANDIDATES_SHAPE = 'a candidates file is {"candidates": [{"pr": 231, "fix": sha, "paths": [...], "label": null}]}'

Found = Dict[int, Dict[str, Set[str]]]


def folder(board: Board) -> Path:
    return board.dir.parent / "escape_loop"


def store_path(board: Board, project: str) -> Path:
    return folder(board) / f"{project}.candidates.json"


def labels_path(board: Board, project: str) -> Path:
    return folder(board) / f"{project}.labels.json"


def scorecard_path(board: Board, project: str, today: date) -> Path:
    monday = today - timedelta(days=today.weekday())
    return folder(board) / f"{project}.scorecard-{monday.isoformat()}.json"


def settings(board: Board, project: str) -> dict:
    """The project's escape_loop.label setting: {"on": False, "routes": [], "lumo_command": None}
    unless the entry turns it on; raises ProjectError on a malformed entry."""
    try:
        entry = json.loads(profile_pin.read_path(Path(board.projects_file or projects_path())).read_text(encoding="utf-8"))["projects"][project].get(KEY)
    except (OSError, ValueError, KeyError, TypeError):
        entry = None
    raw = (entry or {}).get("label") if isinstance(entry, dict) else None
    if raw is None:
        return {"on": False, "routes": [], "lumo_command": None}
    where = f"project {project!r}: {KEY}.label"
    routes = raw.get("routes", list(ROUTES)) if isinstance(raw, dict) else None
    command = raw.get("lumo_command") if isinstance(raw, dict) else None
    if (not isinstance(raw, dict) or not isinstance(raw.get("on"), bool)
            or not isinstance(routes, list) or not routes or any(r not in ROUTES for r in routes)
            or (command is not None and not (isinstance(command, list) and command
                                              and all(isinstance(a, str) for a in command)))):
        raise ProjectError(f'{where} takes {{"on": true or false, "routes": a list of {ROUTES}, '
                           '"lumo_command": a list of strings with {system_file}}')
    return {"on": raw["on"], "routes": routes, "lumo_command": command}


def read_store(path: Path) -> List[dict]:
    if not path.is_file():
        return []
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))["candidates"]
        assert isinstance(rows, list) and all(isinstance(r, dict) and isinstance(r["pr"], int)
                                              and isinstance(r["fix"], str) for r in rows)
    except (OSError, ValueError, KeyError, TypeError, AssertionError):
        raise ProjectError(f"{path} is not a candidates file: {CANDIDATES_SHAPE}") from None
    return rows


def write_store(path: Path, rows: List[dict]) -> None:
    text = json.dumps({"candidates": sorted(rows, key=lambda r: (r["pr"], r["fix"]))}, indent=2) + "\n"
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def merge(rows: List[dict], found: Found, now: str) -> List[dict]:
    """The stored candidates plus each pair in found that is not stored; a stored
    pair keeps its first-seen time and label and gains any new paths."""
    by_pair = {(r["pr"], r["fix"]): dict(r) for r in rows}
    for pr, fixes in found.items():
        for fix, paths in fixes.items():
            row = by_pair.setdefault((pr, fix), {"pr": pr, "fix": fix, "paths": [],
                                                 "first_seen_utc": now, "label": None})
            row["paths"] = sorted(set(row.get("paths") or []) | set(paths))
    return list(by_pair.values())


def label_sets(rows: List[dict]) -> Dict[str, List[dict]]:
    """The labels file the scorecard reads: the stored labels by verdict; unclear stays unlabeled."""
    out: Dict[str, List[dict]] = {k: [] for k in pr_escapes.LABEL_KEYS}
    for r in sorted(rows, key=lambda r: (r["pr"], r["fix"])):
        verdict = (r.get("label") or {}).get("verdict")
        if verdict in out:
            out[verdict].append({"pr": r["pr"], "fix": r["fix"]})
    return out


def alert(board: Board, project: str, rows: List[dict]) -> List[str]:
    """Tells the project's inbox each labeled escape once; the pass lines of any
    that were sent or failed."""
    lines = []
    for r in rows:
        if (r.get("label") or {}).get("verdict") != escape_label.ESCAPED:
            continue
        text = (f"#{r['pr']} escaped review: fix {r['fix'][:8]} | "
                f"labeled by {r['label'].get('route', 'hand')} | {r['label']['reason']}")
        line = pr_notify.note(board, project, f"escape:{r['pr']}:{r['fix'][:12]}", text)
        if line:
            lines.append(line)
    return lines


def routes_of(cfg: dict, hosted_command: List[str]) -> List[Tuple[str, escape_label.Runner]]:
    """The configured routes that have a command, in the setting's order."""
    have = {"lumo": cfg["lumo_command"], "hosted": hosted_command or None}
    return [(r, escape_label.command_runner(have[r])) for r in cfg["routes"] if have[r]]


def _tries(row: dict) -> int:
    tries = row.get("tries")
    return tries if isinstance(tries, int) and not isinstance(tries, bool) and tries > 0 else 0


def label_pending(proj, merge_of: Dict[int, str], rows: List[dict],
                  routes: List[Tuple[str, escape_label.Runner]], now: str) -> int:
    """Labels unlabeled candidates in place, sending at most MAX_LABELS_PER_PASS of them to the
    routes whether or not a label comes back, so a route that answers badly is not paid for every
    candidate each pass; how many got a label. Each row counts its sends in tries and the fewest
    tries go first, so candidates that never get a label do not keep the rest from being sent."""
    done = tried = 0
    for r in sorted(rows, key=_tries):
        if r.get("label") or tried >= MAX_LABELS_PER_PASS or r["pr"] not in merge_of:
            continue
        try:
            pr_diff = proj.diff(f"{merge_of[r['pr']]}^1", merge_of[r["pr"]])[0]
            fix_diff = proj.git("diff", "--no-color", "--no-ext-diff", f"{r['fix']}^", r["fix"])
            subject = proj.git("log", "-1", "--format=%s", r["fix"]).strip()
        except ProjectError:
            continue
        tried += 1
        r["tries"] = _tries(r) + 1
        got = escape_label.label(routes, *escape_label.prompt(pr_diff, subject, fix_diff))
        if got:
            r["label"] = {**got, "labeled_utc": now}
            done += 1
    return done


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def nightly(board: Board, project: str, ref: str = pr_scorecard.MAIN_REF,
            hosted_command: Optional[List[str]] = None, now: Callable[[], str] = utc_now) -> List[str]:
    """Stores new candidates, labels some when the setting is on, writes the labels
    file and tells the inbox each labeled escape once; the pass's lines."""
    cfg = settings(board, project)
    _, prefix, tasks, records = pr_scorecard.inputs(board, project)
    proj = load_project(project, board.projects_file)
    lines = []
    stale = pr_escapes.refresh(proj, ref)
    if stale:
        lines.append(f"{ref} not refreshed, the window may be stale: {stale}")
    approved = pr_scorecard.pool_approved(tasks, records, prefix, None)
    found = pr_escapes.candidate_paths(proj, ref, approved)
    stamp = now()
    rows = merge(read_store(store_path(board, project)), found, stamp)
    if cfg["on"]:
        routes = routes_of(cfg, config.HOSTED_CHECK_COMMAND if hosted_command is None else hosted_command)
        if routes:
            with model_routes.sending_for(project):
                lines.append(f"labeled {label_pending(proj, pr_escapes.merges(proj, ref), rows, routes, stamp)} candidates")
        else:
            lines.append("labeler on, no route has a command; none labeled")
    write_store(store_path(board, project), rows)
    marks = labels_path(board, project)
    marks.parent.mkdir(parents=True, exist_ok=True)
    marks.write_text(json.dumps(label_sets(rows), indent=2) + "\n", encoding="utf-8")
    lines.append(f"{len(rows)} candidates stored, {sum(bool(r.get('label')) for r in rows)} labeled")
    return lines + alert(board, project, rows)


def weekly(board: Board, project: str, ref: str = pr_scorecard.MAIN_REF,
           today: Optional[date] = None) -> List[str]:
    """Writes this week's scorecard, with the stored labels, to the escape loop folder."""
    today = today or date.today()
    marks = labels_path(board, project)
    card = pr_scorecard.scorecard(board, project, None, ref, marks if marks.is_file() else None)
    out = scorecard_path(board, project, today)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(card, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return [f"scorecard written to {out}"]
