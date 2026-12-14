"""The hosted check of each blocker a pull request read holds (ADR-0091): run once per blocker at pr-watch's step and kept in the head's record; apply reads the record and never calls a model."""

from typing import Callable, List, Optional, Tuple

import config
import hosted_check
from tasks.board import DONE, TaskError
from tasks.projects import Project, ProjectError

PACK_CHARS = 60000


def text_of(blocker: dict) -> str:
    return f"claim: {blocker['claim']}; file: {blocker['file']}; quote: {blocker['quote']}"


def material(board, proj: Project, task: dict) -> Tuple[str, str]:
    """The read's diff, and its files at its commit as the pack, to PACK_CHARS."""
    diff = (board.dir / task["diff"]["path"]).read_text(encoding="utf-8")
    parts, room = [], PACK_CHARS
    for path in task.get("files") or []:
        try:
            chunk = f"=== {path} ===\n{proj.show(task['commit'], path)}\n"[:room]
        except ProjectError:
            continue
        parts.append(chunk)
        room -= len(chunk)
        if room <= 0:
            break
    return diff, "".join(parts)


def step(record: dict, blockers: List[dict], source: Callable[[dict], Tuple[str, str]],
         save: Callable[[], None], runner: Optional[hosted_check.Runner] = None) -> None:
    """Check each blocker the record has no row for, one call each, and save
    the record after each; the caller reads the setting. source gives a
    blocker's diff and pack. A blocker whose material cannot be read, or whose check
    fails or is cut off by the cap, gets a row that keeps it a blocker."""
    entry = record.setdefault("hosted", {"version": hosted_check.HOSTED_CHECK_VERSION,
                                         "items": [], "spent_usd": 0.0,
                                         "cap_usd": config.HOSTED_CHECK_CAP_USD})
    done = {i["finding"] for i in entry["items"]}
    checker = hosted_check.Checker(entry["cap_usd"], runner, entry["spent_usd"])
    for b in blockers:
        if b["finding"] in done:
            continue
        try:
            diff, pack = source(b)
            row = checker.check(text_of(b), diff, pack)
        except (OSError, KeyError, ValueError, TaskError, ProjectError) as exc:
            row = hosted_check.skipped(text_of(b), f"material: {exc}")
        entry["items"].append({"finding": b["finding"], **row})
        entry["spent_usd"] = round(checker.spent, 6)
        entry["summary"] = hosted_check.summarize(entry["items"], checker.spent, checker.cap)
        save()


def apply(record: dict, view: dict, rows: dict) -> Tuple[dict, dict]:
    """The view with each blocker its check refuted or found unclear a
    concern, and the checks in rows; a blocker with any other row stays."""
    items = {i["finding"]: i for i in (record.get("hosted") or {}).get("items", [])}
    if view["state"] != DONE or not items:
        return view, rows
    result = view["result"]
    blockers, demoted, checks = [], [], []
    for b in result["blockers"]:
        got = items.get(b["finding"])
        if got is not None and got["demoted"]:
            demoted.append({**b, "severity": "concern"})
        else:
            blockers.append(b)
        if got is not None:
            checks.append({"finding": b["finding"], "file": b["file"], "quote": b["quote"],
                           **{k: got.get(k) for k in ("verdict", "reason", "error")}})
    concerns = sorted(list(result["concerns"]) + demoted, key=lambda i: i["finding"])
    return ({**view, "result": {**result, "blockers": blockers, "concerns": concerns}},
            {**rows, "hosted": checks})


def line(check: dict) -> str:
    if check["verdict"] == hosted_check.SUPPORTED:
        return f"holds: the hosted check supported it: {check['reason']}"
    if check["verdict"] in hosted_check.DEMOTING:
        return f"kept as a concern: the hosted check answered {check['verdict']}: {check['reason']}"
    why = f": {check['error']}" if check.get("error") else ""
    return f"holds: the hosted check gave no verdict ({check['verdict']}{why})"
