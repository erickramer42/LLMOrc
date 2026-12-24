"""A held review a person released: the head's step runs again, and the text check lets the released text through only where that step posts it (ADR-0150)."""

import json
from pathlib import Path
from typing import Optional

from tasks import post_text, pr_armed_approval, pr_review
from tasks.board import Board, TaskError
from tasks.pr_github import GitHub
from tasks.projects import Project

LABEL_ANSWER = "the comment answering label "


def step(board: Board, proj: Project, gh: GitHub, number: int, head: str, path: Path, record: dict) -> str:
    """A pass's step for a head whose review the text check held. Unreleased, the text is held again. Released, as the
    pass's snapshot took it when the step started (post_text.from_release), the record goes back to what it was
    before the held post (before_post) and the step that posted it runs again unchanged, with every decision, gate,
    carry, hand check, label and reader check it takes; the text check lets the body through only when that step
    posts the released text itself. A step that posts nothing and changes nothing gets the held record back."""
    review = record["review"]
    if not post_text.from_release(review["held_body"]):
        _held_again(head, review)
    before = pre_post(board.dir.parent, proj.name, number, record)
    _write(path, before)
    try:
        line = _again(board, proj, gh, number, head, record)
    finally:
        restored = _settle(path, before, record)
    if restored:
        return f"not posted: the released {review['event']} at {head[:12]} waits, as a first post would: {line}"
    return line


def _held_again(head: str, review: dict) -> None:
    """Raises TextHeld for a held review whose text a person has not released, the fixed-words review that stands for
    it named; returns when the rules no longer hit its text."""
    try:
        post_text.check(f"the {review['event']} review at {head[:12]}", review["held_body"])
    except post_text.TextHeld as held:
        held.standing = {k: review[k] for k in ("event", "id", "posted_utc", "body")} if review.get("id") else None
        raise


def pre_post(records: Path, project: str, number: int, record: Optional[dict]) -> Optional[dict]:
    """The head record as it was before its review was held: the record itself when its review is not held, else the
    record the hold kept (post_text.record's before), else as before_post rebuilds it."""
    if not pr_review.text_held(record):
        return record
    found = post_text.entry(records, project, number) or {}
    if "before" in found and found.get("digest") == post_text.digest(record["review"]["held_body"]):
        return found["before"]
    return before_post(record)


def before_post(record: dict) -> Optional[dict]:
    """The record rebuilt as before its held review: the review it replaced (a held one shown as GitHub shows it, the
    fixed words of a held REQUEST_CHANGES, or passed over when nothing of it posted), or no review on a read's record,
    or None for a record its held post made."""
    earlier, skipped = list(record.get("earlier") or []), []
    while earlier:
        last = earlier.pop()
        if not last.get("text_held") or last.get("id"):
            shown = {k: v for k, v in last.items() if k not in ("text_held", "held_body")}
            return {**record, "review": shown, "earlier": earlier + skipped[::-1]}
        skipped.append(last)
    if not record.get("task_id"):
        return None
    return {**record, "review": None, "earlier": skipped[::-1]}


def _again(board: Board, proj: Project, gh: GitHub, number: int, head: str, record: dict) -> str:
    """The step that posted the held review, run again: an approval at green's script, an owner-armed approval's
    step, else the head's review step in pr-watch."""
    if record.get("approved_at_green"):
        return _at_green(board, proj, gh, number, head, record["review"]["held_body"])
    if record["review"].get("armed_by"):
        said = pr_armed_approval.step(board, proj, gh, gh.pull(number)).lstrip("; ")
        return said or "the owner's arming no longer stands"
    from tasks import pr_watch
    return pr_watch._next(board, proj, gh, number, head)


def _at_green(board: Board, proj: Project, gh: GitHub, number: int, head: str, body: str) -> str:
    from scripts import approve_at_green
    try:
        body = approve_at_green.hand_checked(board, proj, number, head, body)
        pull = gh.pull(number)
        if pull["head"] != head:
            return approve_at_green.moved(head, pull["head"])
        got = gh.checks(head, proj.unrun_cancels)
        if not got.green:
            return got.why(head)
        return approve_at_green.post(board, proj, gh, pull, got, body)
    except approve_at_green.CallBack as exc:
        return str(exc)


def _settle(path: Path, before: Optional[dict], record: dict) -> bool:
    """After the step ran again: the held record back when the step left the record as it was before the held post,
    and whether it did; else the fixed-words REQUEST_CHANGES of the held review kept where it is dismissed, under the
    review the step posted (fixed) or among the record's earlier reviews."""
    after = _read(path)
    if after == before:
        _write(path, record)
        return True
    held = record["review"]
    if not held.get("id") or after is None:
        return False
    fixed = {"event": held["event"], "id": held["id"], "posted_utc": held["posted_utc"], "body": held["body"]}
    review = after.get("review")
    if review and review != (before or {}).get("review") and not review.get("text_held"):
        review.setdefault("fixed", fixed)
    else:
        after.setdefault("earlier", []).append(fixed)
    _write(path, after)
    return False


def _read(path: Path) -> Optional[dict]:
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, ValueError) as exc:
        raise TaskError(f"{path.name} cannot be read: {exc}") from None


def _write(path: Path, record: Optional[dict]) -> None:
    if record is None:
        path.unlink(missing_ok=True)
    else:
        pr_review._save(path, record)


def end(board: Board, project: str, number: int) -> None:
    """Ends a release no step posted, which a second release asks: the held text is cleared, and a head record
    still holding that text goes back to what it was before (before_post), so the head's step runs afresh and the
    text check holds whatever it would post that a rule hits."""
    records = board.dir.parent
    found = post_text.entry(records, project, number) or {}
    if not found.get("released"):
        return
    repo = pr_review.github_project(board, project).github
    path = pr_review.record_path(board, repo, number, str(found.get("head")))
    record = _read(path)
    held = pr_review.text_held(record) and post_text.digest(record["review"]["held_body"]) == found["released"]
    before = pre_post(records, project, number, record) if held else record
    if post_text.end_released(records, project, number) and held:
        _write(path, before)


def unrouted(board: Board, proj: Project, pull: dict, line: str) -> str:
    """The pass's suffix for a hold released at this head that the pass left standing, its step having posted
    neither the released text nor any review: cleared when nothing at this head would post the text any longer (a
    label answer whose label is off), else kept with the step's line, which its hold names with the command that
    ends it."""
    records, number = board.dir.parent, pull["number"]
    found = post_text.entry(records, proj.name, number) or {}
    if not found.get("released") or found.get("head") != pull["head"]:
        return ""
    what = str(found.get("what") or "")
    try:
        if what.startswith(LABEL_ANSWER) and what[len(LABEL_ANSWER):] not in pull["labels"]:
            post_text.clear(records, proj.name, number)
            return (f"; the released {what} is no longer posted (the label {what[len(LABEL_ANSWER):]} is off the "
                    "pull request), so its hold is cleared")
        post_text.waits(records, proj.name, number, line)
        return f"; {post_text.holding(records, proj.name, number, pull['head'])}"
    except (OSError, ValueError, TaskError) as exc:
        return f"; the released hold is kept, unread: {exc}"
