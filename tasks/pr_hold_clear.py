"""A coordinator's hand refutation of a holding review item at one head (ADR-0165); GitHub is read for the head and labels and never written."""

from datetime import datetime, timezone
from typing import List, Optional

from agent_tools import review, review_cleared
from tasks.board import TaskError
from tasks.dispatch_hub import Hub, HubError


class ClearError(TaskError):
    """The hold could not be cleared."""


def _labels(github: str, number: int) -> List[str]:
    try:
        return list(Hub(github).view(number)["labels"])
    except HubError as exc:
        raise ClearError(f"#{number}: the labels could not be read, nothing cleared: {exc}") from None


def clear(project: str, number: int, item: int, reason: str, quote: str, file: Optional[str] = None,
          head: Optional[str] = None, labels: Optional[List[str]] = None, folder=None) -> dict:
    """Records review item `item` (its number in agent_tools review) of the pull request as refuted by hand at its
    head: the reason in one line and a quote found verbatim in the file at that head. The item stops holding at
    that head only; a new head reopens it. A pull request carrying the project's safety label is refused."""
    reason = reason.strip()
    if not reason or "\n" in reason:
        raise ClearError("--reason takes one line")
    try:
        proj = review.project(project)
        label = proj.coordination.safety_label if proj.coordination else None
        if label and label in (labels if labels is not None else _labels(proj.github, number)):
            raise ClearError(f"#{number} carries the {label} label: the owner decides it (pr-decide), a hand check never clears it")
        at, state = (head, "head given") if head else review.pull_head(proj.github, number)
        repo = review.repo_at(proj, at)
        rep = review.report(proj.github, number, state, repo)
        if not 1 <= item <= len(rep.items):
            raise ClearError(f"#{number} has {len(rep.items)} open review items: item {item} is not one")
        found = rep.items[item - 1]
        if found.state != review.HOLDS:
            raise ClearError(f"item {item} does not hold at {repo.commit[:12]}: it is {found.state}")
        by_file = file or found.file
        lines = repo.lines(by_file)
        if lines is None or not quote.strip() or quote not in "\n".join(lines):
            raise ClearError(f"the quote is not verbatim in {by_file} at {repo.commit[:12]}")
        review_cleared.save(proj.github, number, {
            "file": found.file, "quote": found.quote, "head": repo.commit, "line": found.line, "claim": found.claim,
            "reason": reason, "by_file": by_file, "by_quote": quote,
            "utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}, folder)
    except (review.ReviewError, OSError, ValueError) as exc:
        raise ClearError(str(exc)) from None
    return {"pr": number, "item": item, "head": repo.commit, "file": found.file, "line": found.line}
