"""The full read a safety or abi read in part queues of the files it had in part (ADR-0013); reaches GitHub through pr_github's client."""

from pathlib import Path
from typing import List, Optional

from tasks import kinds, pr_github, pr_hand_check, pr_pair, pr_review, pr_verify
from tasks.board import CLAIMED, FAILED, OPEN, WITHDRAWN, Board, TaskError, _now
from tasks.projects import Project

QUESTION = ("Pull request #{n}. An earlier read of this change at this commit read the files "
            "in this diff only in part: read each whole and mark it (full). Report the defects "
            "this change brings in.")
PENDING = (OPEN, CLAIMED)


def _in_part(record: dict) -> bool:
    review = record.get("review") or {}
    return review.get("event") == pr_review.COMMENT and bool(review.get("read_in_part"))


def scope(board: Board, proj: Project, record: dict) -> List[str]:
    """The files the read had in part, when its posted review is the COMMENT
    of the full-read rule and the read marks how each file was read; for a
    delta read, every file the pull request changes (ADR-0024)."""
    if not _in_part(record) or not record.get("task_id"):
        return []
    if record.get("read") == "delta":
        return proj.diff(record["base"], record["head"])[1]
    return list((pr_pair.view(board, proj, record).get("result") or {}).get("partial") or [])


def _post(board: Board, proj: Project, number: int, path: Path, record: dict,
          files: List[str]) -> str:
    head = record["head"]
    payload = {"base": record.get("delta_from", record["base"]), "files": [], "whole": files,
               "question": QUESTION.format(n=number)}
    if record.get("read") == "delta":
        payload = {"base": record["base"], "files": [],
                   "question": pr_review.QUESTION.format(n=number), "earlier": []}
    made = None
    try:
        made = pr_review._checkout(proj, number, head)
        out = board.submit(kinds.LARGE_DIFF_READ, proj.name, head, payload,
                           caller=f"pr-{number}")
    except TaskError as exc:
        if made:
            proj.remove_worktree(made, head)
        return f"error: full read not posted: {exc}"
    record["full_read"] = {"task_id": out["task_id"], "files": files, "created_utc": _now()}
    if made:
        record["worktree"] = str(made)
        record.pop("worktree_removed_utc", None)
    pr_review._save(path, record)
    why = "changed, after a delta read" if "earlier" in payload else "read in part"
    return f"submitted: full read {out['task_id']} at {head[:12]} of {len(files)} files {why}"


def step(board: Board, proj: Project, gh: pr_github.GitHub, number: int, path: Path,
         record: dict) -> Optional[str]:
    """pr-watch's step for a reviewed head: post one full read of the files
    a safety or abi read had in part, wait for it and the checks of its
    blockers (pr_verify), then post the review again with its answer
    merged in (pr_pair.view); None once it settled,
    or when none is due. A full read the review no longer needs is
    withdrawn; NotGreen passes up while an approval waits on checks."""
    entry = record.get("full_read")
    if entry is None:
        files = scope(board, proj, record)
        return _post(board, proj, number, path, record, files) if files else None
    if entry.get("settled"):
        return None
    view = board.peek(entry["task_id"])
    if not _in_part(record):
        if view["state"] in PENDING:
            board.withdraw(entry["task_id"], "the review at its head no longer waits on it")
        entry["settled"] = "superseded"
    elif view["state"] in PENDING:
        by = f" by {view['worker']}" if view.get("worker") else ""
        return f"waiting: full read {entry['task_id']} is {view['state']}{by}"
    elif view["state"] in (FAILED, WITHDRAWN):
        entry["settled"] = view["state"]
    else:
        checking = pr_verify.step(board, proj, record, pr_pair.view(board, proj, record),
                                  pr_verify.pool(board, proj),
                                  lambda: pr_review._save(path, record))
        if checking:
            return checking
        out = pr_review.review(board, proj.name, number, gh, require_checks=True,
                               full_read=True, hand_gate=proj.hand_check_blockers)
        if out.get("hand_waiting"):
            return pr_hand_check.waiting_line(out["hand_waiting"], record["head"])
        out["full_read"]["settled"] = "posted"
        pr_review._save(path, out)
        return (f"posted: {out['review']['event']} at {record['head'][:12]} after full read "
                f"{entry['task_id']}")
    pr_review._save(path, record)
    return None
