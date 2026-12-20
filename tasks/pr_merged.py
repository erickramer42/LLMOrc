"""One line to the project's inbox per pull request that left the open list merged, once per number and merge sha; the open numbers of the last pass are its state."""

import json
from pathlib import Path
from typing import List, Set

from tasks import pr_actions, pr_ci, pr_notify
from tasks.board import Board, TaskError
from tasks.pr_github import GitHub


def state_path(board: Board, project: str) -> Path:
    return pr_actions.path(board, project).with_name(f"{project}.open.json")


def _read(where: Path):
    try:
        return set(json.loads(where.read_text(encoding="utf-8"))["open"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def step(board: Board, project: str, gh: GitHub, open_now: Set[int]) -> List[str]:
    """Tells the inbox of each pull request gone from the open list since the last pass that merged,
    and the session registered on its branch a copy; the first pass with no state tells nothing."""
    where = state_path(board, project)
    before = _read(where)
    lines: List[str] = []
    keep = set(open_now)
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
        got = pr_notify.note(board, project, f"#{number} {pull['merge_sha'] or pull['head']} merged", said)
        if got.startswith("notify:"):
            keep.add(number)
        elif got:
            for waiter in pr_ci.lane_waiters(board, project, pull.get("branch") or "")[:1]:
                pr_ci.send_texts(Path(waiter["session"]), [said])
        if got:
            lines.append(f"#{number} {got}")
    where.parent.mkdir(parents=True, exist_ok=True)
    where.write_text(json.dumps({"open": sorted(keep)}), encoding="utf-8")
    return lines
