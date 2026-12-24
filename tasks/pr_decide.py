"""A decision on a pull request's review item, kept in the pr-decide record (ADR-0158); GitHub is read for the head and never written, and the project's board is never touched."""

import hashlib
from datetime import datetime, timezone
from typing import Optional

from agent_tools import review, review_decided
from tasks.board import TaskError

CLAIM_CHARS = 220


class DecideError(TaskError):
    """The decision could not be recorded."""


def _text(number: int, item: "review.Item", line: Optional[int], why: str) -> str:
    where = f"{item.file}:{line}" if line else item.file
    claim = " ".join(item.claim.split())[:CLAIM_CHARS]
    return f"PR #{number} {where} ({item.severity}): {claim} Decided: {' '.join(why.split())}"


def decide(project: str, number: int, item: int, why: str, head: Optional[str] = None,
           folder=None, today: Optional[str] = None) -> dict:
    """Records the decision on review item `item` (its number in agent_tools review) of the pull request:
    a row in the pr-decide record, and the item marked decided so it stops holding. The board's Owner
    section is the owner's own, so nothing is written there."""
    if not why.strip():
        raise DecideError("say why: --why \"<the decision>\"")
    try:
        proj = review.project(project)
        at, state = (head, "head given") if head else review.pull_head(proj.github, number)
        rep = review.report(proj.github, number, state, review.repo_at(proj, at))
        if not 1 <= item <= len(rep.items):
            raise DecideError(f"#{number} has {len(rep.items)} open review items: item {item} is not one")
        found = rep.items[item - 1]
        if found.decision:
            raise DecideError(f"item {item} is already decided: {found.decision}")
        line = found.line
        digest = hashlib.sha256(_text(number, found, line, why).encode("utf-8")).hexdigest()[:4]
        ident = f"{today or datetime.now().strftime('%m-%d')}-{digest}"
        review_decided.save(proj.github, number, {
            "file": found.file, "quote": found.quote, "id": ident, "line": line, "claim": found.claim,
            "why": why.strip(), "utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}, folder)
    except (review.ReviewError, OSError, ValueError) as exc:
        raise DecideError(str(exc)) from None
    return {"pr": number, "item": item, "decision": ident, "file": found.file, "line": line}
