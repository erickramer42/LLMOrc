"""A fix round's note: a person's round scoped to held items, kept beside fix_due while held, dropped when refused."""

from typing import Callable, List, Optional

from tasks import dispatch_end, dispatch_late, dispatch_orphan, dispatch_state
from tasks.dispatch_config import Config, DispatchError
from tasks.dispatch_hub import Hub

Notify = Callable[[str, str], str]


class NotHeld(DispatchError):
    """A named --only item that is no review item holding at the head; `name` is the item."""

    def __init__(self, name: str, message: str):
        super().__init__(message)
        self.name = name


def _scope(hub: Hub, cfg: Config, rec: dict, fixes: List[dict], extra: dict) -> dict:
    """The record fields of a person's extra round, or DispatchError when it is not due or names no held item."""
    past = len(fixes) >= cfg.fix_rounds
    if past and extra.get("by") == dispatch_orphan.STALE_BY:
        raise DispatchError(f"#{rec['pr']} has had its {cfg.fix_rounds} fix rounds: the extra round is a person's to give, "
                            "so pr-watch's stale fix starts none")
    if past and any(f.get("extra_round") for f in fixes):
        raise DispatchError(f"#{rec['pr']} has had its extra round: read the job log and decide")
    try:
        held = dispatch_end.held_items(cfg, hub.view(rec["pr"]))
    except dispatch_end.ReviewUnread as exc:
        raise DispatchError(f"the review records could not be read: {exc}") from None
    for name in extra["only"]:
        if not any(f" {name}:" in f" {line}" for line in held):
            raise NotHeld(name, f"{name} is not a review item holding at the head: " + ("; ".join(held) or "none hold"))
    return {"extra_round": past, "only": list(extra["only"]), "owner_note": extra["note"], **_by(extra)}


def _by(extra: dict) -> dict:
    """What started a round on a note when it was not a person: `started_by`, which m68 does not count as a hand step."""
    return {"started_by": extra["by"]} if extra.get("by") else {}


def refused(cfg: Config, rec: dict, prior: Optional[dict], line: str, notify: Notify) -> str:
    """The line of a round refused once the gate opened; a note kept before this call (prior) is put back and dropped through
    dispatch_late.drop, so the line and report_to say so."""
    if not prior:
        return line
    rec[dispatch_late.KEPT] = prior
    return dispatch_late.drop(cfg, rec, line, notify)


def scoped(cfg: Config, hub: Hub, rec: dict, fixes: List[dict], extra: Optional[dict], capped: bool, by_person: bool,
           prior: Optional[dict], notify: Notify, due: dict) -> dict:
    """The record fields of a round on a note (_scope under the cap, _past_cap past it for a person's), or {}; a refusal of
    a round that met a note kept before this call drops that note and says so in the DispatchError, except when only this
    call's own note names an item that no longer holds: the kept note goes back beside `due` (the fix_due marks it had) and
    the error names that item alone."""
    try:
        return (_scope(hub, cfg, rec, fixes, extra) if extra and not capped
                else _past_cap(extra) if extra and capped and by_person else {})
    except DispatchError as exc:
        if not prior:
            raise
        if isinstance(exc, NotHeld) and exc.name not in prior["only"]:
            rec.update(due)
            rec[dispatch_late.KEPT] = prior
            dispatch_state.write(cfg.state_dir, rec)
            raise
        raise DispatchError(refused(cfg, rec, prior, str(exc), notify)) from None


def rekept(cfg: Config, rec: dict, problem: str, extra: dict, asked: bool, line: str, first: Optional[List[dict]] = None) -> str:
    """The round's note kept again beside fix_due after a refusal the next fill may not meet (a failed disarm); the line.
    first is the failing jobs of a first start (None for a resend), kept beside it."""
    rec.update(fix_due=problem, fix_due_asked=asked)
    if first is not None:
        rec[dispatch_late.FIRST] = first
    dispatch_late.keep(rec, extra, asked)
    dispatch_state.write(cfg.state_dir, rec)
    return f"{line}; the round with its note is {dispatch_late.GATED}"


def gated(cfg: Config, rec: dict, problem: str, extra: Optional[dict], asked: bool, first: Optional[List[dict]], waits: str) -> str:
    """The round the start gate holds (waits, why): its cause kept beside fix_due, with the failing jobs of a first start and
    any note, for the next fill; the line."""
    rec.update(fix_due=problem, fix_due_asked=asked)
    if first is not None:
        rec[dispatch_late.FIRST] = first
    if extra:
        dispatch_late.keep(rec, extra, asked)
    dispatch_state.write(cfg.state_dir, rec)
    n = (rec.get(dispatch_late.KEPT) or {}).get("notes", 0)
    noted = f" with its {n} note{'s' if n != 1 else ''}" if n > 1 else " with its note" if extra else ""
    return f"no fix job for #{rec['pr']}: {waits}; the round{noted} is {dispatch_late.GATED}"


def _past_cap(extra: dict) -> dict:
    """The record fields of the one more round a person asked past the round cap."""
    return {"cap_extra": True, "only": list(extra["only"]), "owner_note": extra["note"], **_by(extra)}
