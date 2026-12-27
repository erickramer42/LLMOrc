"""A re-read of a review's concerns when the pull request's author replies (ADR-0013); reaches GitHub through pr_github's client."""

import json
from pathlib import Path
from typing import List, Optional, Tuple

from agent_tools import review_decided
from tasks import kinds, pr_answers, pr_github, pr_pair, pr_review, pr_verify
from tasks.board import CLAIMED, DONE, FAILED, OPEN, WITHDRAWN, Board, TaskError
from tasks.projects import Project

MAX_REREADS = 2
DECIDED = "pr-decide"
REDECIDED = "no-concern-holds"
QUESTION = ("The pull request's author replied to these findings after the review. "
            "Judge each from the code at this commit.")


def concerns(board: Board, proj: Project, record: dict, view: dict) -> Optional[List[dict]]:
    """The concerns that stand at the head, less those refuted since, in
    finding order: on a safety or abi pull request those its COMMENT gives the
    owner (ADR-0035), so a re-read that refutes them all approves it; None
    when a blocker not refuted by hand holds the review or the read is not done."""
    if view["state"] != DONE:
        return None
    labeled = bool(pr_review.FULL_READ_LABELS.intersection(record.get("labels") or []))
    result = pr_verify.apply(board, proj, record, view, labeled, set())[0]["result"]
    gone = {r["finding"] for r in (record["review"] or {}).get("refuted") or []}
    if any(b["finding"] not in gone for b in result.get("blockers") or []):
        return None
    return sorted((c for c in result.get("concerns") or [] if c["finding"] not in gone),
                  key=lambda c: c["finding"])


def refutations_path(board: Board, repo: str) -> Path:
    return board.dir.parent / "pr_reviews" / f"{repo.replace('/', '__')}.refutations.jsonl"


def _audit(board: Board, repo: str, number: int, record: dict, entry: dict,
           dropped: List[Tuple[dict, dict]]) -> None:
    """Appends each concern a re-read dropped, for the hand check (ADR-0002,
    Thirty-Third Measurement)."""
    where = refutations_path(board, repo)
    where.parent.mkdir(parents=True, exist_ok=True)
    with open(where, "a", encoding="utf-8") as out:
        for concern, item in dropped:
            out.write(json.dumps({
                "pr": number, "head": record["head"], "read": record["task_id"],
                "reread": entry["task_id"], "replies": entry["replies"],
                "concern": {k: concern[k] for k in ("finding", "file", "quote", "claim")},
                "refutation": {k: item[k] for k in ("file", "quote", "reason")},
                "posted_utc": record["review"]["posted_utc"]}, ensure_ascii=False) + "\n")


def _settle(board: Board, proj: Project, gh: pr_github.GitHub, number: int, record: dict,
            entry: dict) -> Optional[str]:
    """The step for the latest re-read while it is unsettled, or None once
    it failed or was withdrawn (marked so in the record)."""
    view = board.get(entry["task_id"])
    if view["state"] in (OPEN, CLAIMED):
        by = f" by {view['worker']}" if view.get("worker") else ""
        return f"waiting: re-read {entry['task_id']} is {view['state']}{by}"
    if view["state"] in (FAILED, WITHDRAWN):
        entry["settled"] = view["state"]
        return None
    sent = {c["finding"]: c for c in entry["concerns"]}
    dropped = [(sent[entry["findings"][r["finding"]]], r)
               for r in (view.get("result") or {}).get("refuted") or []]
    out = pr_review.review(board, proj.name, number, gh, reread=(entry["task_id"], dropped))
    _audit(board, proj.github, number, out, entry, dropped)
    return (f"posted: {out['review']['event']} at {record['head'][:12]} after re-read "
            f"{entry['task_id']}, {len(dropped)} of {len(sent)} concerns dropped")


def _new_replies(gh: pr_github.GitHub, number: int, record: dict) -> List[dict]:
    """The author's replies since the first review at the head that no
    re-read took, so a reply sent while a re-read ran still counts."""
    author = gh.pull(number).get("author")
    if not author:
        return []
    return pr_answers.unanswered(record, gh.replies(number, author))


def _decided(board: Board, proj: Project, gh: pr_github.GitHub, number: int, record: dict,
             items: List[dict]) -> Optional[str]:
    """The step once the owner decided every concern standing at the head (pr-decide): the review
    is posted again with them set aside, so a clean draft gets its COMMENT; None while one is open."""
    rows = review_decided.load(proj.github, number)
    found = [(c, rows.get((c["file"], c["quote"]))) for c in items]
    if not items or not all(row for _, row in found):
        return None
    dropped = [(c, {"file": c["file"], "quote": c["quote"],
                    "reason": f"decided by hand ({row['id']}): {row['why']}"}) for c, row in found]
    out = pr_review.review(board, proj.name, number, gh, reread=(DECIDED, dropped))
    return (f"posted: {out['review']['event']} at {record['head'][:12]} after the owner decided "
            f"{len(dropped)} concerns")


def _redecided(board: Board, proj: Project, gh: pr_github.GitHub, number: int, record: dict) -> Optional[str]:
    """The step for a COMMENT that gave a safety or abi pull request's concerns to the owner (its record's
    for_owner, ADR-0035), posted before no concern held a review: the review is decided again from the same read,
    no read redone, so its concerns are follow-up rows and a read with no blocker approves once every check passed
    and the full-read rule holds (ADR-0092); None for any other review."""
    if record["review"]["event"] != pr_review.COMMENT or not record["review"].get("for_owner"):
        return None
    out = pr_review.review(board, proj.name, number, gh, require_checks=True, reread=(REDECIDED, []))
    return (f"posted: {out['review']['event']} at {record['head'][:12]} from the same read, "
            "its concerns for the owner now follow-ups")


def step(board: Board, proj: Project, gh: pr_github.GitHub, number: int, path: Path,
         record: dict) -> Optional[str]:
    """pr-watch's step for a head whose review is not an approval: decide again a COMMENT that gave the concerns
    to the owner, settle the latest re-read, or post one for the author's new replies, or None when none applies."""
    if record["review"]["event"] not in (pr_review.COMMENT, pr_review.REQUEST_CHANGES) or not record.get("task_id"):
        return None
    redecided = _redecided(board, proj, gh, number, record)
    if redecided:
        return redecided
    rereads = record.setdefault("rereads", [])
    if rereads and not rereads[-1].get("settled"):
        line = _settle(board, proj, gh, number, record, rereads[-1])
        if line is not None:
            return line
        pr_review._save(path, record)
    view = pr_pair.view(board, proj, record, board.get)
    items = concerns(board, proj, record, view)
    labeled = pr_review.FULL_READ_LABELS.intersection(record.get("labels") or [])
    if not items or (labeled and pr_review._read_in_part(view)):
        return None
    settled = _decided(board, proj, gh, number, record, items)
    if settled:
        return settled
    new = _new_replies(gh, number, record)
    if not new:
        return None
    if len(rereads) >= MAX_REREADS:
        return (f"replied: {len(new)} new replies after {MAX_REREADS} re-reads at "
                f"{record['head'][:12]}; a hand check (pr-review --refuted)")
    texts = [r["text"] for r in new]
    if len(new) > kinds.MAX_REPLIES or sum(map(len, texts)) > kinds.MAX_TEXT:
        return (f"replied: {len(new)} new replies, over the re-read cap at "
                f"{record['head'][:12]}; a hand check (pr-review --refuted)")
    payload = {"findings": [{k: c[k] for k in ("claim", "file", "quote")} for c in items],
               "replies": [{k: r[k] for k in ("author", "created_utc", "text")} for r in new],
               "question": QUESTION}
    try:
        out = board.submit(kinds.SECOND_READ, proj.name, record["head"], payload,
                           caller=f"pr-{number}")
    except (TaskError, kinds.PayloadError) as exc:
        return f"error: re-read not posted: {exc}"
    rereads.append({"task_id": out["task_id"], "replies": [r["id"] for r in new],
                    "findings": [c["finding"] for c in items], "concerns": items})
    pr_review._save(path, record)
    return (f"submitted: re-read {out['task_id']} at {record['head'][:12]} for "
            f"{len(new)} replies")
