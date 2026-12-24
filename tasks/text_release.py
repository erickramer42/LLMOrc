"""A held text a person released, posted only where a first post at its head would post it now (ADR-0150); GitHub only through pr_github's client."""

import json
from pathlib import Path
from typing import Optional, Tuple

from tasks import post_text, pr_armed_approval, pr_carry, pr_pair, pr_review
from tasks.board import Board, TaskError
from tasks.pr_github import GitHub
from tasks.pr_review import APPROVE, FULL_READ_LABELS, REQUEST_CHANGES, _denied, _note, _save
from tasks.projects import Project

LABEL_ANSWER = "the comment answering label "


def step(board: Board, proj: Project, gh: GitHub, number: int, head: str, path: Path, record: dict) -> str:
    """A pass's step for a head whose review the text check held: an APPROVE whose body passes the check, the text
    a person released as the pass's snapshot took it at the step's start (post_text.from_release) included, posts
    only when the decision a first post takes at this head passes now (refusal), and otherwise nothing posts, the
    release stays pending and its hold says why; any other review posts as post_released does."""
    review = record["review"]
    if review["event"] == APPROVE and post_text.passes(review["held_body"]):
        why = refusal(board, proj, gh, number, head, record)
        released = post_text.from_release(review["held_body"])
        if released:
            post_text.waits(board.dir.parent, proj.name, number, why or None)
        if why:
            return (f"not posted: the {'released' if released else 'held'} APPROVE at {head[:12]} waits, "
                    f"as a first post would: {why}")
    return post_released(gh, proj, number, head, path, record)


def refusal(board: Board, proj: Project, gh: GitHub, number: int, head: str, record: dict) -> str:
    """Why a first post would not approve the head now, or "": the head moved, a draft, an owner-armed approval
    the arming no longer approves (pr_armed_approval), checks not all passed, an approval at green whose hand check or
    signed rule no longer stands, or for a read's or a re-approval's APPROVE what _read_refusal names."""
    pull = gh.pull(number)
    if pull["head"] != head:
        return f"the head moved to {pull['head'][:12]}"
    if pull["draft"]:
        return f"#{number} is a draft, which gets no approval"
    review = record["review"]
    if review.get("armed_by"):
        earlier = record.get("earlier") or []
        if not earlier:
            return "no review stands under the owner-armed approval"
        return pr_armed_approval._refusal(board, proj, gh, pull, {**record, "review": earlier[-1]})
    got = gh.checks(head, proj.unrun_cancels)
    if not got.green:
        return got.why(head)
    if record.get("approved_at_green"):
        return _rule_refusal(board, proj, number, head, review["held_body"])
    return _read_refusal(board, proj, gh, pull, record)


def _read_refusal(board: Board, proj: Project, gh: GitHub, pull: dict, record: dict) -> str:
    """For a re-approval: a full-read label on the pull request with no carry, where a first post reads the head, or
    GitHub's reviews at the approved head contesting a carry (pr_carry.refusal); for a read's approval: a full-read
    label added since the read, or a reader no longer one of the project's workers (pr_review._known_readers)."""
    number, review = pull["number"], record["review"]
    labels = sorted(FULL_READ_LABELS.intersection(pull.get("labels") or []))
    old = record.get("reapproved_from")
    if old:
        if labels and not record.get("carried"):
            return f"labeled {', '.join(labels)}, where a first post at this head reads it, not re-approves it"
        return (pr_carry.refusal(board, gh, proj.github, number, old) or "") if record.get("carried") else ""
    added = sorted(set(labels) - set(review.get("labels") or []))
    if added:
        return f"labeled {', '.join(added)} since the read, which the approval did not pass under"
    if not record.get("task_id"):
        return ""
    try:
        pr_review._known_readers(proj, number, pr_pair.view(board, proj, record))
    except TaskError as exc:
        return str(exc)
    return ""


def _rule_refusal(board: Board, proj: Project, number: int, head: str, body: str) -> str:
    from scripts import approve_at_green
    try:
        approve_at_green.hand_checked(board, proj, number, head, body)
        approve_at_green.standing_rule(proj)
    except approve_at_green.CallBack as exc:
        return str(exc)
    return ""


def post_released(gh: GitHub, proj: Project, number: int, head: str, path: Path, record: dict) -> str:
    """Posts the held body of the record's review once a person released it, the review the held route would have
    posted, and saves the record as that review's: the fixed-words REQUEST_CHANGES kept under fixed for dismissal.
    The denylist and, for an APPROVE, the refused-text check run as on a first post, raising before anything posts:
    the review pr-watch posts naming refused text ends the release, so the next pass holds the text again. TextHeld
    while it is not released."""
    review = record["review"]
    event, body = review["event"], review["held_body"]
    _denied(proj, body)
    try:
        post_text.check(f"the {event} review at {head[:12]}", body)
    except post_text.TextHeld as held:
        held.standing = {k: review[k] for k in ("event", "id", "posted_utc", "body")} if review.get("id") else None
        raise
    note = pr_review.check_attribution(gh, proj, number) if event == APPROVE else ""
    posted = {**{k: v for k, v in review.items() if k not in ("text_held", "held_body")},
              "id": gh.post_review(number, head, event, body), "body": body}
    post_text.sent(body, review=True)
    if review.get("id"):
        posted["fixed"] = {"event": REQUEST_CHANGES, "id": review["id"], "posted_utc": review["posted_utc"],
                           "body": review["body"]}
    record["review"] = posted
    if event == APPROVE:
        _note(record, note)
    _save(path, record)
    return f"posted: {event} at {head[:12]}, the text a person released"


def unrouted(board: Board, proj: Project, pull: dict) -> str:
    """The pass's suffix for a hold released at this head that the step left standing: cleared when nothing at this
    head would post its text any longer (a label answer whose label is off), said with the command that ends it when
    no step posts it, else nothing."""
    records, number = board.dir.parent, pull["number"]
    found = post_text.entry(records, proj.name, number) or {}
    if not found.get("released") or found.get("head") != pull["head"]:
        return ""
    try:
        why, gone = _route(board, proj, pull, found)
        if gone:
            post_text.clear(records, proj.name, number)
            return f"; the released {found.get('what')} is no longer posted ({why}), so its hold is cleared"
        if why:
            post_text.waits(records, proj.name, number, why, ends=True)
            return f"; {post_text.holding(records, proj.name, number, pull['head'])}"
    except (OSError, ValueError, TaskError) as exc:
        return f"; the released hold is kept, unread: {exc}"
    return ""


def _route(board: Board, proj: Project, pull: dict, found: dict) -> Tuple[str, bool]:
    """Why no step at the head posts the released text, and whether that is because nothing would post it any
    longer; the reason a step waits on, or "", while a step does."""
    what = str(found.get("what") or "")
    if what.startswith(LABEL_ANSWER):
        name = what[len(LABEL_ANSWER):]
        return ("", False) if name in pull["labels"] else (f"the label {name} is off the pull request", True)
    record = _record(board, proj, pull)
    if pr_review.text_held(record) or (record or {}).get("attribution_hold"):
        return "", False
    return "no step at this head posts the released text", False


def _record(board: Board, proj: Project, pull: dict) -> Optional[dict]:
    path = pr_review.record_path(board, proj.github, pull["number"], pull["head"])
    try:
        record = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, ValueError) as exc:
        raise TaskError(f"{path.name} cannot be read: {exc}") from None
    return record if isinstance(record, dict) else None
