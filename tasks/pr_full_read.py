"""The full read a safety or abi read in part queues of the files it had in part (ADR-0013); reaches GitHub through pr_github's client."""

from pathlib import Path
from typing import List, Optional

from tasks import kinds, pr_github, pr_intent, pr_moves, pr_notify, pr_pair, pr_review, pr_verify
from tasks.board import CLAIMED, DONE, FAILED, OPEN, WITHDRAWN, Board, TaskError, _now
from tasks.projects import Project, ProjectError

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


def left(record: dict, view: dict, labeled: bool) -> List[str]:
    """The files a done full read left unread, and on a safety or abi pull
    request in part too, for the follow-up read made before its review posts."""
    result = view.get("result") or {}
    if view["state"] != DONE or record.get("read") != "full" or "partial" not in result:
        return []
    return list(result["partial"] if labeled else result.get("unread") or [])


def before(board: Board, proj: Project, number: int, path: Path, record: dict,
           view: dict) -> Optional[str]:
    """pr-watch's step for a done full read with files left, before its review
    posts: one read of those files, waited for, its answer merged in by
    pr_pair.view; None when none is due, or when the read could not be posted
    (kept as followup_error, so the review posts without it)."""
    entry = record.get("full_read")
    if entry is None:
        if record.get("followup_error"):
            return None
        labeled = bool(pr_review.FULL_READ_LABELS.intersection(record.get("labels") or []))
        files = left(record, view, labeled)
        if not files:
            return None
        out = _post(board, proj, number, path, record, files, before=True)
        if out.startswith("error:"):
            record["followup_error"] = out
            pr_review._save(path, record)
            return None
        return out
    state = board.peek(entry["task_id"])["state"]
    if entry.get("before") and state in PENDING:
        return f"waiting: full read {entry['task_id']} is {state}"
    return None


def _post(board: Board, proj: Project, number: int, path: Path, record: dict,
          files: List[str], before: bool = False) -> str:
    head, intent = record["head"], record.get("design_intent")
    payload = {"base": record.get("delta_from", record["base"]), "files": [], "whole": files,
               "question": pr_intent.question(QUESTION, number, intent,
                                              pr_intent.decided(proj, record))}
    if record.get("read") == "delta":
        payload = {"base": record["base"], "files": [], "earlier": [],
                   "question": pr_intent.question(pr_review.QUESTION, number, intent,
                                                  pr_intent.decided(proj, record))}
    cut = pr_moves.over_cap(proj, payload["base"], head, payload.get("whole"))
    if cut:
        payload["moves"] = cut["payload"]
    made = None
    try:
        made = pr_review._checkout(proj, number, head)
        out = board.submit(kinds.LARGE_DIFF_READ, proj.name, head, payload,
                           caller=f"pr-{number}")
    except TaskError as exc:
        if made:
            proj.remove_worktree(made, head)
        return f"error: full read not posted: {exc}"
    record["full_read"] = {"task_id": out["task_id"], "files": files, "created_utc": _now(),
                           **({"before": True} if before else {}),
                           **({"moves": cut["record"]} if cut else {})}
    if made:
        record["worktree"] = str(made)
        record.pop("worktree_removed_utc", None)
    pr_review._save(path, record)
    why = ("changed, after a delta read" if "earlier" in payload
           else "left unread or in part" if before else "read in part")
    return f"submitted: full read {out['task_id']} at {head[:12]} of {len(files)} files {why}"


def _over_cap(proj: Project, record: dict) -> Optional[str]:
    """Why a delta read's full read of the whole change cannot be posted: its diff
    is over the read cap and no moves-aware cut brings it under; None when it can."""
    if record.get("read") != "delta":
        return None
    base, head = record["base"], record["head"]
    try:
        _, _, lines, files = proj.diff(base, head)
    except ProjectError:
        return None
    if lines <= kinds.MAX_DIFF_LINES and files <= kinds.MAX_DIFF_FILES:
        return None
    if pr_moves.plan(proj, base, head):
        return None
    return (f"{lines} changed lines in {files} files, over the read cap of "
            f"{kinds.MAX_DIFF_LINES} lines and {kinds.MAX_DIFF_FILES} files")


def _refuse(proj: Project, gh: pr_github.GitHub, number: int, path: Path, record: dict,
            why: str) -> str:
    """Records the refusal once and posts one COMMENT saying the full read cannot run, so
    the author is not left waiting for it and pr-watch does not try it again."""
    body = (f"The full read of this change cannot run: {why}. Split the change, or read it "
            "in full by hand.")
    posted = pr_review._post(gh, proj, number, record["head"], pr_review.COMMENT, body, kept=False)
    record["full_read_error"] = {"why": why, "review": posted}
    pr_review._save(path, record)
    return f"posted: COMMENT at {record['head'][:12]}, the full read cannot run: {why}"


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
        if record.get("full_read_error"):
            return None
        files = scope(board, proj, record)
        if not files:
            return None
        refused = _over_cap(proj, record)
        if refused:
            return _refuse(proj, gh, number, path, record, refused)
        return _post(board, proj, number, path, record, files)
    if entry.get("settled"):
        return None
    view = board.peek(entry["task_id"])
    if entry.get("before"):
        if view["state"] in PENDING:
            board.withdraw(entry["task_id"], "the review at its head no longer waits on it")
        entry["settled"] = "superseded" if view["state"] in PENDING else "merged"
        pr_review._save(path, record)
        return None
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
            return pr_notify.hand_waiting(board, proj.name, number, record["head"],
                                          out["hand_waiting"])
        out["full_read"]["settled"] = "posted"
        pr_review._save(path, out)
        return (f"posted: {out['review']['event']} at {record['head'][:12]} after full read "
                f"{entry['task_id']}")
    pr_review._save(path, record)
    return None
