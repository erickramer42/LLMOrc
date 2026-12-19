"""When pr-watch reads a pull request's later head, and the shadow reads of heads replaced before they settled (ADR-0024); GitHub only through pr_github's client."""

import json
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional, Tuple

from tasks import kinds, pool_budget, pr_intent, pr_review
from tasks.board import CLAIMED, OPEN, Board, TaskError
from tasks.pr_github import GitHub
from tasks.projects import Project, ProjectError

SETTLE_MINUTES = 15
SHADOW_EVERY = 3
SHADOW = re.compile(r"pr-shadow-(\d+)")
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def clock() -> datetime:
    return datetime.now(timezone.utc)


def seen_path(board: Board) -> Path:
    return board.dir.parent / "pr_seen.json"


def skipped_path(board: Board) -> Path:
    return board.dir.parent / "pr_skipped.jsonl"


def seen(board: Board, proj: Project, number: int, head: str) -> Tuple[datetime, List[str]]:
    """When pr-watch first saw the head, and a line for the head seen before
    it when that one got no read (skip)."""
    path = seen_path(board)
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    entries = data.setdefault(proj.name, {})
    entry = entries.get(str(number))
    if entry and entry["head"] == head:
        return datetime.strptime(entry["seen_utc"], STAMP).replace(tzinfo=timezone.utc), []
    when = clock()
    lines = skip(board, proj, number, entry, head, when) if entry else []
    entries[str(number)] = {"head": head, "seen_utc": when.strftime(STAMP)}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return when, lines


def skip(board: Board, proj: Project, number: int, entry: dict, head: str,
         when: datetime) -> List[str]:
    """Records the head seen before as skipped when it has no read, with a
    shadow read when its commit id is a multiple of SHADOW_EVERY."""
    old = entry["head"]
    if pr_review.record_path(board, proj.github, number, old).is_file():
        return []
    row = {"project": proj.name, "pr": number, "head": old, "seen_utc": entry["seen_utc"],
           "replaced_by": head, "replaced_utc": when.strftime(STAMP), "shadow_task": None}
    line = f"skipped {old[:12]}, replaced before it settled"
    if int(old, 16) % SHADOW_EVERY == 0:
        try:
            row["shadow_task"], tree = shadow(board, proj, number, old)
            row.update({"worktree": str(tree)} if tree else {})
            line += f"; shadow read {row['shadow_task']}"
        except (TaskError, ProjectError) as exc:
            row["shadow_error"] = str(exc)
            line += f"; no shadow read: {exc}"
    with open(skipped_path(board), "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")
    return [line]


def shadow(board: Board, proj: Project, number: int, head: str) -> Tuple[str, Optional[Path]]:
    """Posts a read of the pull request's change at the head for the pool's
    workers alone, never posted to GitHub (the pool takes its light model);
    its task and the worktree made for it."""
    spec = pool_budget.pool_spec(board, proj.name)
    records = sorted((r for _, r in pr_review.pr_records(board, proj.github, number)
                      if r.get("base")), key=lambda r: r["created_utc"])
    if not records:
        raise TaskError("no earlier read names the pull request's base")
    base = proj.git("merge-base", records[-1]["base"], head).strip()
    intent = next((r["design_intent"] for r in reversed(records) if r.get("design_intent")), None)
    payload = {"base": base, "files": [], "earlier": [],
               "question": pr_intent.question(pr_review.QUESTION, number, intent,
                                              pr_intent.decided(proj, {}))}
    made = pr_review._checkout(proj, number, head)
    try:
        out = board.submit(kinds.LARGE_DIFF_READ, proj.name, head, payload,
                           caller=f"pr-shadow-{number}", workers=[spec.prefix + "*"])
    except TaskError:
        if made:
            proj.remove_worktree(made, head)
        raise
    return out["task_id"], made


def prune(board: Board, proj: Project) -> List[str]:
    """Removes each shadow read's worktree once its task is over; a line per
    worktree removed or kept for a reason."""
    path = skipped_path(board)
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()
            ] if path.is_file() else []
    out = []
    for row in rows:
        if (row["project"] != proj.name or not row.get("worktree")
                or row.get("worktree_removed_utc")
                or board.peek(row["shadow_task"])["state"] in (OPEN, CLAIMED)):
            continue
        try:
            gone = proj.remove_worktree(Path(row["worktree"]), row["head"])
        except ProjectError as exc:
            out.append(f"kept {row['worktree']}: {exc}")
            continue
        row["worktree_removed_utc"] = clock().strftime(STAMP)
        out.append(f"removed {row['worktree']}" if gone else f"{row['worktree']} was already gone")
    if out:
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return out


def wait(board: Board, proj: Project, gh: GitHub, number: int, head: str,
         first_seen: datetime) -> Optional[str]:
    """None when the head may be read: the pull request has no read yet,
    SETTLE_MINUTES passed since pr-watch first saw the head, or every check
    at it finished; else what it waits on."""
    if not any(r.get("task_id") for _, r in pr_review.pr_records(board, proj.github, number)):
        return None
    left = first_seen + timedelta(minutes=SETTLE_MINUTES) - clock()
    if left <= timedelta(0):
        return None
    checks = gh.checks(head, proj.unrun_cancels)
    if not checks.pending and (checks.passed or checks.failed or checks.excused):
        return None
    return (f"settling: {head[:12]} waits for its checks ({checks.waiting() or 'none ran yet'}) "
            f"or {math.ceil(left.total_seconds() / 60)} more quiet minutes")
