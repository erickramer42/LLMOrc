"""A held text a person released: each route runs again as it would, and the release only lets that very text pass the text check at its head (ADR-0150)."""

from tasks import post_text
from tasks.board import Board, TaskError
from tasks.projects import Project

LABEL_ANSWER = "the comment answering label "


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
