"""One line to the project's inbox per pull request that left the open list merged, once per number and merge sha, and its review follow-ups as roadmap bullets when the project asks; the open numbers of the last pass are its state."""

import json
from pathlib import Path
from typing import List, Set

from tasks import pr_actions, pr_ci, pr_followups, pr_md_settle, pr_notify
from tasks.board import Board, TaskError
from tasks.pr_github import GitHub


def state_path(board: Board, project: str) -> Path:
    return pr_actions.path(board, project).with_name(f"{project}.open.json")


def _read(where: Path):
    try:
        return set(json.loads(where.read_text(encoding="utf-8"))["open"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _followups(board: Board, project: str, pull: dict, number: int, keep: Set[int]) -> List[str]:
    """The merge's review follow-ups as roadmap bullets (pr_followups); a pass that must try again keeps the number,
    so the next pass retries it and none is lost."""
    try:
        return [f"#{number} {x}" for x in pr_followups.step(board, project, pull, number)]
    except pr_followups.Retry as exc:
        keep.add(number)
        return [f"#{number} follow-ups: retry next pass: {exc}"]
    except TaskError as exc:
        return [f"#{number} follow-ups error: {exc}"]


def _settled(board: Board, project: str, landed: List[pr_md_settle.Merged], keep: Set[int]) -> List[str]:
    """The pass's merges marked on the markdown roadmap (pr_md_settle); a pass that must try again keeps their numbers."""
    try:
        return pr_md_settle.step(board, project, landed)
    except pr_followups.Retry as exc:
        keep.update(m.number for m in landed)
        return [f"roadmap settle: retry next pass: {exc}"]


def step(board: Board, project: str, gh: GitHub, open_now: Set[int]) -> List[str]:
    """Tells the inbox of each pull request gone from the open list since the last pass that merged,
    and the session registered on its branch a copy; the first pass with no state tells nothing."""
    where = state_path(board, project)
    before = _read(where)
    lines: List[str] = []
    keep = set(open_now)
    landed: List[pr_md_settle.Merged] = []
    for number in sorted((before or set()) - open_now):
        try:
            pull = gh.pull(number)
        except TaskError as exc:
            keep.add(number)
            lines.append(f"#{number} error: {exc}")
            continue
        if not pull["merged"]:
            continue
        said = f"merged: #{number} at {(pull['merge_sha'] or pull['head'])[:8]}"
        mark = pr_notify.merged_key(number, pull["merge_sha"] or pull["head"])
        got = pr_notify.note(board, project, mark, said)
        if got.startswith("notify:"):
            keep.add(number)
        elif got:
            for waiter in pr_ci.lane_waiters(board, project, pull.get("branch") or "")[:1]:
                pr_ci.send_texts(Path(waiter["session"]), [said])
                pr_notify.tell(board, project, mark + pr_notify.LANE_COPY)
        if got:
            lines.append(f"#{number} {got}")
        lines += _followups(board, project, pull, number, keep)
        landed.append(pr_md_settle.Merged(number, pull["merge_sha"] or pull["head"], pull.get("branch") or ""))
    lines += _settled(board, project, landed, keep)
    where.parent.mkdir(parents=True, exist_ok=True)
    where.write_text(json.dumps({"open": sorted(keep)}), encoding="utf-8")
    return lines
