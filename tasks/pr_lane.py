"""A pull request's blockers sent once to its lane when a review posts or a blocker is held (ADR-0096); the board's records and git through the project, sessions only through pr_ci's and pr_notify's pipes."""

import json
from typing import List, Optional

from tasks import pr_hand_check, pr_notify, pr_review
from tasks.board import Board
from tasks.projects import Project, ProjectError

CLAIM_CHARS = 160
POSTED, HELD = "posted", "held"


def row(file: str, line: Optional[int], claim: str, state: str) -> str:
    """One blocker as `file:line claim (state)`; the claim on one line, cut at CLAIM_CHARS."""
    claim = " ".join(claim.split())
    if len(claim) > CLAIM_CHARS:
        claim = claim[:CLAIM_CHARS - 3].rstrip() + "..."
    return f"{file}:{line} {claim} ({state})" if line else f"{file} {claim} ({state})"


def text(number: int, head: str, what: str, rows: List[str]) -> str:
    return f"#{number} {head[:8]} | {what} | blockers: " + "; ".join(rows)


def _rows(proj: Project, head: str, items: List[dict], state: str) -> List[str]:
    show = pr_review._shower(proj, head)
    return [row(i["file"], pr_review.line_of(show(i["file"]), i["quote"]), i["claim"], state)
            for i in items]


def message(board: Board, proj: Project, number: int, head: str) -> Optional[tuple]:
    """(the key, the text) of the blockers standing at the head: those the posted
    review carries, else those held for a hand check and not refuted; None when
    there are none."""
    path = pr_review.record_path(board, proj.github, number, head)
    record = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    review = record.get("review")
    if review:
        posted = [f for f in record.get("standing") or [] if f.get("severity") == "blocker"]
        if not posted:
            return None
        return (f"#{number} {head} lane posted {review.get('id')}",
                text(number, head, review["event"], _rows(proj, head, posted, POSTED)))
    check = pr_hand_check.read(board, proj.github, number, head)
    open_ = set(pr_hand_check.unsettled(check))
    held = [b for b in (check or {}).get("held") or [] if b["finding"] in open_]
    if not held:
        return None
    return (f"#{number} {head} lane held {sorted(open_)}",
            text(number, head, "held for a hand check", _rows(proj, head, held, HELD)))


def send(board: Board, project: str, branch: str, key: str, said: str) -> str:
    """Sends the text once per key to the session registered on the branch
    (pr_ci's waiters), else the project's inbox; "" when told before or with
    nowhere to tell, else the pass's line, `lane: unsent, ...` left to try again."""
    from tasks import pr_ci
    if pr_notify.told(board, project, key):
        return ""
    try:
        inbox = pr_notify.inbox_file(board, project)
    except ProjectError:
        inbox = None
    waiters = pr_ci.lane_waiters(board, project, branch)
    if waiters:
        _, unsent, why = pr_ci.deliver([(waiters[0], said)], inbox)
        if unsent:
            return f"lane: unsent, {why}"
    elif inbox is None:
        return ""
    else:
        why = pr_ci.send_texts(inbox, [said])
        if why:
            return f"lane: unsent, {why}"
    pr_notify.tell(board, project, key)
    return f"lane: {said}"


def step(board: Board, proj: Project, pull: dict) -> str:
    """The pass's suffix for the pull request's blockers sent to its lane, or ""."""
    got = message(board, proj, pull["number"], pull["head"])
    if got is None:
        return ""
    line = send(board, proj.name, pull.get("branch") or "", *got)
    return f"; {line}" if line else ""
