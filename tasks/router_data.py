"""The per-class, per-reader table behind the router: reads, valid blockers, approvals, escape candidates and cost from the stored records, the pool ledger and git (ADR-0128); no model."""

import json
import os
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from tasks import pool_budget, pr_escapes, pr_scorecard, router
from tasks.board import Board
from tasks.pr_rules import pr_records
from tasks.projects import ProjectError, load_project

LEDGER_MODEL = "done"
Areas = Tuple[Tuple[str, Tuple[str, ...]], ...]


def _labels(prefix: Optional[str], tasks: List[dict], ledger: List[dict]) -> Dict[str, str]:
    """Each board task's reader label: pool:<model the ledger's done row names>, lumo or tribunal; a pool task with no done ledger row, and any other reader, has none."""
    models = {r["task_id"]: r.get("model") for r in ledger
              if r.get("outcome") == LEDGER_MODEL and r.get("task_id") and r.get("model")}
    out: Dict[str, str] = {}
    for t in tasks:
        kind = pr_scorecard.reader((t.get("claim") or {}).get("worker"), prefix)
        if kind == pr_scorecard.POOL and t["task_id"] in models:
            out[t["task_id"]] = f"{router.POOL}:{models[t['task_id']]}"
        elif kind == pr_scorecard.LUMO:
            out[t["task_id"]] = router.LUMO
        elif kind == pr_scorecard.TRIBUNAL:
            out[t["task_id"]] = router.TRIBUNAL
    return out


def _last_approvals(records: List[dict]) -> Dict[int, Tuple[str, str]]:
    """Each pull request whose last posted review is an approval: its time and the task that posted it."""
    last: Dict[int, Tuple[str, str, str]] = {}
    for rec in records:
        rv = rec.get("review")
        if isinstance(rv, dict) and rv.get("event"):
            now = (rv["posted_utc"], rv["event"], rec.get("task_id") or "")
            if rec["pr"] not in last or now > last[rec["pr"]]:
                last[rec["pr"]] = now
    return {pr: (at, task) for pr, (at, event, task) in last.items() if event == "APPROVE"}


def _rates(cell: dict) -> dict:
    reads, approvals = cell["reads"], cell["approvals"]
    return {"valid_blockers_per_read": round(cell["blockers"]["valid"] / reads, 3),
            "escapes_per_approval": round(cell["escape_candidates"] / approvals, 3) if approvals else None,
            "usd_per_read": round(cell["usd"] / reads, 3)}


def collect(board: Board, project: str, since: Optional[date], ref: str, fetch: bool = True) -> dict:
    """One cell per class and reader label, each with its counts, rates and trace of records, blockers and escapes."""
    proj = load_project(project, board.projects_file)
    if not proj.github:
        raise ProjectError(f"project {project!r} names no github repository in projects.json")
    start = datetime.combine(since, time.min).astimezone(timezone.utc) if since else None
    pairs = pr_records(board, proj.github)
    records = [rec for _, rec in pairs]
    names = {rec.get("task_id"): path.name for path, rec in pairs}
    tasks = pr_scorecard.board_tasks(board, project)
    try:
        prefix = pool_budget.pool_spec(board, project).prefix
    except ProjectError:
        prefix = None
    ledger = pool_budget.entries(pool_budget.ledger_path(board, project))
    labels = _labels(prefix, tasks, ledger)
    cost: Dict[str, float] = {}
    for r in ledger:
        cost[r.get("task_id")] = cost.get(r.get("task_id"), 0.0) + r["cost_usd"]
    cells: Dict[Tuple[str, str], dict] = {}
    where: Dict[str, Tuple[str, str]] = {}

    def cell(key: Tuple[str, str]) -> dict:
        return cells.setdefault(key, {"class": key[0], "reader": key[1], "reads": 0,
                                      "blockers": {"stored": 0, "refuted_by_hand": 0, "valid": 0},
                                      "approvals": 0, "escape_candidates": 0, "usd": 0.0,
                                      "trace": {"reads": [], "blockers": [], "escapes": []}})

    for rec in records:
        rv, route, label = rec.get("review"), rec.get("route") or {}, labels.get(rec.get("task_id"))
        if (isinstance(rv, dict) and rv.get("event") and rec.get("read") in ("full", "delta") and label
                and route.get("class") and (start is None or pr_scorecard.utc(rv["posted_utc"]) >= start)):
            key = (route["class"], label)
            where[rec["task_id"]] = key
            c = cell(key)
            c["reads"] += 1
            c["usd"] += cost.get(rec["task_id"], 0.0)
            c["trace"]["reads"].append(names[rec["task_id"]])
    rows, _ = pr_scorecard.walked(records, tasks)
    for item in rows:
        key = where.get(item.get("found_by"))
        if key and item["severity"] == "blocker" and (start is None or pr_scorecard.utc(item["first_utc"]) >= start):
            c = cells[key]
            c["blockers"]["stored"] += 1
            c["blockers"]["refuted_by_hand"] += item["state"] == "refuted_by_hand"
            c["trace"]["blockers"].append({"pr": item["pr"], "file": item["file"], "state": item["state"],
                                           "record": names.get(item["found_by"])})
    approved = {pr: (at, task) for pr, (at, task) in _last_approvals(records).items()
                if task in where and (start is None or pr_scorecard.utc(at) >= start)}
    stale = pr_escapes.refresh(proj, ref) if fetch else None
    found = pr_escapes.candidate_paths(proj, ref, {pr: at for pr, (at, _) in approved.items()})
    for pr, fixes in sorted(found.items()):
        c = cells[where[approved[pr][1]]]
        c["approvals"] += 1
        c["escape_candidates"] += len(fixes)
        c["trace"]["escapes"] += [{"pr": pr, "fix": fix[:12], "paths": sorted(paths)}
                                  for fix, paths in sorted(fixes.items())]
    out = []
    for key in sorted(cells):
        c = cells[key]
        c["blockers"]["valid"] = c["blockers"]["stored"] - c["blockers"]["refuted_by_hand"]
        c["usd"] = round(c["usd"], 4)
        c["rates"] = _rates(c)
        out.append(c)
    return {"project": project, "repo": proj.github, "ref": ref,
            "since": since.isoformat() if since else None,
            "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "not_fetched": stale, "cells": out}


def area_grades(grades_file: Path, areas: Areas) -> List[dict]:
    """The graded areas of a grades file with the path prefixes each covers: its named prefixes, else its top folder; an area with no grade or no prefix is left out."""
    try:
        data = json.loads(grades_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    named = dict(areas)
    out = []
    for row in data.get("areas") or []:
        if row.get("grade") not in tuple(router.LETTERS):
            continue
        name = row["area"]
        prefixes = list(named.get(name, ())) if named else [name if name == router.ROOT_AREA else name + "/"]
        if prefixes:
            out.append({"area": name, "grade": row["grade"], "prefixes": prefixes})
    return out


def write(report: dict, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    slim = {**report, "cells": [{k: v for k, v in c.items() if k != "trace"} for c in report["cells"]]}
    tmp.write_text(json.dumps(slim, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path
