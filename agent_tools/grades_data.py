"""The per-area facts behind the quality grades: blockers from the stored records, churn and reverts from the log, escape candidates from blame (ADR-0126); files and local git, no model."""

import re
from datetime import date, datetime, time, timezone
from typing import Dict, List, Optional, Tuple

from tasks import pool_budget, pr_escapes, pr_scorecard
from tasks.board import Board
from tasks.pr_rules import pr_records
from tasks.projects import Project, ProjectError, load_project

ROOT_AREA, OTHER_AREA = "(root)", "other"
REVERT = re.compile(r'(?i)revert(\([^)]*\))?!?:|revert "')
SEP, REC = "\x1f", "\x1e"
Areas = Tuple[Tuple[str, Tuple[str, ...]], ...]


def area_of(path: str, areas: Areas) -> str:
    """The first named area with a prefix of the path, else other; with no named areas the top folder, or (root)."""
    if not areas:
        return path.split("/", 1)[0] if "/" in path else ROOT_AREA
    return next((name for name, prefixes in areas if path.startswith(prefixes)), OTHER_AREA)


def commits(proj: Project, ref: str, since: date, areas: Areas) -> List[dict]:
    """Each non-merge commit on the ref since a local date: sha, subject, and its changed lines by area."""
    text = proj.git("log", "--no-merges", "--no-renames", f"--since={since.isoformat()} 00:00:00",
                    "--numstat", f"--format={REC}%H{SEP}%s", ref)
    out = []
    for chunk in text.split(REC)[1:]:
        head, _, body = chunk.partition("\n")
        sha, _, subject = head.partition(SEP)
        lines: Dict[str, int] = {}
        for row in body.splitlines():
            add, _, rest = row.partition("\t")
            gone, _, path = rest.partition("\t")
            if path:
                area = area_of(path, areas)
                lines[area] = lines.get(area, 0) + (int(add) + int(gone) if add.isdigit() and gone.isdigit() else 0)
        out.append({"sha": sha, "subject": subject, "lines": lines, "revert": bool(REVERT.match(subject))})
    return out


def top_folders(proj: Project, ref: str) -> List[str]:
    return [d for d in proj.git("ls-tree", "-d", "--name-only", ref).splitlines() if d]


def _blockers(board: Board, project: str, repo: str, start: datetime, areas: Areas
              ) -> Tuple[Dict[str, List[dict]], list, list, Optional[str]]:
    pairs = pr_records(board, repo)
    records = [rec for _, rec in pairs]
    tasks = pr_scorecard.board_tasks(board, project)
    named = {(rec["pr"], rec.get("task_id")): path.name for path, rec in pairs}
    rows, _ = pr_scorecard.walked(records, tasks)
    try:
        prefix = pool_budget.pool_spec(board, project).prefix
    except ProjectError:
        prefix = None
    out: Dict[str, List[dict]] = {}
    for item in rows:
        if item["severity"] == "blocker" and pr_scorecard.utc(item["first_utc"]) >= start:
            item["record"] = named.get((item["pr"], item["task_id"]), item["task_id"])
            out.setdefault(area_of(item["file"], areas), []).append(item)
    return out, records, tasks, prefix


def collect(board: Board, project: str, since: date, ref: str, areas: Areas, fetch: bool = True) -> dict:
    """Per area: the blockers, commits, reverts and escape candidates of the window, each with its source."""
    proj = load_project(project, board.projects_file)
    start = datetime.combine(since, time.min).astimezone(timezone.utc)
    blockers, records, tasks, prefix = _blockers(board, project, proj.github or "", start, areas)
    stale = pr_escapes.refresh(proj, ref) if fetch else None
    approved = pr_scorecard.pool_approved(tasks, records, prefix, start)
    found = pr_escapes.candidate_paths(proj, ref, approved)
    escapes: Dict[str, List[dict]] = {}
    for pr, fixes in sorted(found.items()):
        for fix, paths in fixes.items():
            for area in sorted({area_of(p, areas) for p in paths}):
                escapes.setdefault(area, []).append({"pr": pr, "fix": fix[:12],
                                                     "paths": sorted(p for p in paths if area_of(p, areas) == area)})
    log = commits(proj, ref, since, areas)
    folders = [] if areas else top_folders(proj, ref)
    return {"blockers": blockers, "escapes": escapes, "commits": log, "folders": folders,
            "not_fetched": stale, "approved_by_pool": len(approved)}
