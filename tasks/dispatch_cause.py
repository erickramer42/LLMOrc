"""Why a fix round started, written on its record: one of CAUSES as `start_cause`, and for red CI the failing jobs and their first failed steps as `start_failed` (read from the pull request's checks and the CI line's jobs read of that head, never a read of its own)."""

from typing import Dict, List, Optional

NOTE, PRE_READ, RED, CONFLICT, HELD, PERSON, RESEND = "note", "pre-read", "red CI", "conflict", "held", "person", "resend"
LIST, LIST_BY = "read list", "read-list"
CAUSES = (NOTE, PRE_READ, LIST, RED, CONFLICT, HELD, PERSON, RESEND)
BY_STARTER: Dict[str, str] = {"pre-read": PRE_READ, LIST_BY: LIST, "red-past-cap": RED, "hand-check": HELD, "ready-check": NOTE, "stale-fix": NOTE}


def of(problem: str, by: Optional[str] = None, noted: bool = False, asked: bool = False, resent: bool = False) -> str:
    """The cause of a round: a resend of a kept or faulted round first, then a starter that is not a person (`by`), a person's
    `dispatch fix`, a note left on a running job, else the problem the pull request showed. A posted hand check's extra round
    on a red pull request is red CI, so it names its jobs."""
    if resent:
        return RESEND
    if by:
        cause = BY_STARTER.get(by, NOTE)
        return RED if cause == HELD and problem.startswith("red") else cause
    if asked:
        return PERSON
    if noted:
        return NOTE
    return RED if problem.startswith("red") else CONFLICT if problem.startswith("conflict") else HELD


def named(cause: str, failed: Optional[List[dict]] = None) -> dict:
    """The record fields of a fix round's cause; a red CI round also takes the failing jobs, each {"job", "step"} with the step
    None when no jobs read named it."""
    out: dict = {"start_cause": cause}
    if cause == RED:
        out["start_failed"] = [{"job": f["job"], "step": f.get("step")} for f in failed or []]
    return out


def fields(problem: str, scope: dict, hand: dict, extra: Optional[dict], asked: bool, resent: bool,
           failed: Optional[List[dict]]) -> dict:
    """`named(of(...))` for the fix round the problem starts, with the starter the round's scope or hand check carries."""
    return named(of(problem, scope.get("started_by") or hand.get("started_by"), bool(extra), asked, resent), failed)


def mark(new: dict, cause: str, failed: Optional[List[dict]] = None) -> dict:
    """The cause on a new record when it is a fix round (any other kind is left as it is)."""
    if new.get("kind") == "fix":
        new.update(named(cause, failed))
    return new
