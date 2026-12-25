"""Dismisses the account's own earlier REQUEST_CHANGES once a later read finds no blocker (ADR-0013); GitHub through pr_github's client."""

from pathlib import Path
from typing import Dict, List

from tasks import post_text, pr_hand_check, pr_pair, pr_review, pr_rules, pr_verify, text_stand_in
from tasks.board import DONE, Board, TaskError, _now
from tasks.pr_github import GitHub
from tasks.projects import Project

MESSAGE = ("Superseded by review {id} ({event}) at {head}, a later review that found no "
           "blocker standing.")


def _read_clear(board: Board, proj: Project, record: dict) -> bool:
    """Whether the head's review is not a REQUEST_CHANGES and rests on a done
    read that names every changed file as read; an escalated COMMENT, whose
    blockers may stand, never does (ADR-0034)."""
    review = record.get("review") or {}
    if (review.get("event") == pr_review.REQUEST_CHANGES or not review.get("id")
            or not record.get("task_id") or review.get("escalated")):
        return False
    view = pr_pair.view(board, proj, record)
    result = view.get("result") or {}
    return view["state"] == DONE and not result.get("unread") and _no_blocker(board, proj, record, view)


def _no_blocker(board: Board, proj: Project, record: dict, view: dict) -> bool:
    """Whether the read at the head, with its second-model, hosted and hand checks and the
    refutations the posted review kept, holds no blocker and no blocker whose check gave no
    verdict: a blocker a check left unanswered was kept as a concern, never cleared. The
    labels are the record's with those the posted review read under, as a label can come
    after the read and only adds blockers."""
    labels = list(record.get("labels") or []) + list((record.get("review") or {}).get("labels") or [])
    labeled = bool(pr_review.FULL_READ_LABELS.intersection(labels))
    try:
        view, rows = pr_verify.apply(board, proj, record, view, labeled, set())
        view, gone, _ = pr_rules.refutations(board, view, record, {}, set())
        view, _, _ = pr_hand_check.gate(board, proj.github, record, view, rows, False)
    except (TaskError, KeyError, OSError, ValueError):
        return False
    result = view.get("result") or {}
    refuted = {item["finding"] for item, _ in gone}
    return (view["state"] == DONE and not result.get("blockers") and not result.get("settled_only")
            and not set(result.get("unchecked") or []) - refuted)


def _stale(board: Board, repo: str, number: int, record: dict) -> Dict[int, str]:
    """Each REQUEST_CHANGES the records hold, at any head, posted before the
    head's review: its id and head, each fixed-words one posted for a held review (fixed, at any depth, and a
    stand-in's) as well."""
    posted = record["review"]["posted_utc"]
    out = {}
    for _, other in pr_review.pr_records(board, repo, number):
        kept = [other.get("review"), text_stand_in.held(other)] + list(other.get("earlier") or [])
        for review in (r for top in kept for r in text_stand_in.chain(top)):
            if (review.get("event") == pr_review.REQUEST_CHANGES and review.get("id")
                    and review["posted_utc"] < posted):
                out[int(review["id"])] = other["head"]
    return out


def blocking(board: Board, repo: str, number: int, record: dict) -> Dict[int, str]:
    """Each REQUEST_CHANGES the records hold posted before the head's review
    that no record shows dismissed: its id and head, the blocks still on the
    pull request."""
    gone = {int(d["id"]) for _, other in pr_review.pr_records(board, repo, number)
            for review in [other.get("review") or {}] + list(other.get("earlier") or [])
            for d in review.get("dismissed") or []}
    return {i: h for i, h in _stale(board, repo, number, record).items() if i not in gone}


def _dismiss(gh: GitHub, number: int, record: dict, stale: Dict[int, str],
             done: List[dict]) -> None:
    """Dismisses each stale review GitHub still lists as CHANGES_REQUESTED
    by the account that posted the head's review, appending it to done."""
    review = record["review"]
    listed = gh.reviews(number)
    me = next(((r.get("user") or {}).get("login") for r in listed
               if r.get("id") == review["id"]), None)
    if not me:
        raise TaskError(f"review {review['id']} is not listed on #{number}")
    message = MESSAGE.format(id=review["id"], event=review["event"], head=record["head"][:12])
    post_text.check(f"the dismissal message at {record['head'][:12]}", message)
    for r in listed:
        if (r.get("id") in stale and r.get("state") == "CHANGES_REQUESTED"
                and (r.get("user") or {}).get("login") == me):
            gh.dismiss_review(number, r["id"], message)
            post_text.sent(message)
            done.append({"id": r["id"], "head": stale[r["id"]], "dismissed_utc": _now()})


def step(board: Board, proj: Project, gh: GitHub, number: int, path: Path,
         record: dict) -> str:
    """pr-watch's step for a reviewed head: once a read at the head finds no
    blocker, dismisses this account's earlier REQUEST_CHANGES, never
    posting a review. Returns the suffix for the pass's line, "" when none
    was due; a failure is named there and tried again next pass."""
    review = record.get("review") or {}
    if "dismissed" in review or not _read_clear(board, proj, record):
        return ""
    stale = _stale(board, proj.github, number, record)
    if not stale:
        return ""
    done: List[dict] = []
    try:
        _dismiss(gh, number, record, stale, done)
    except TaskError as exc:
        return f" (dismissal failed: {exc})"
    review["dismissed"] = done
    pr_review._save(path, record)
    return f" (dismissed {', '.join(str(d['id']) for d in done)})" if done else ""
