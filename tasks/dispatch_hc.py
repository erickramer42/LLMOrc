"""A hand check posted on a job pull request starts the job's next fix round with no person's command (ADR-0143, Auto-route)."""

from datetime import datetime, timedelta
from typing import List, Optional, Set, Union

from agent_tools import person_review, review
from tasks import dispatch_batch_areas, dispatch_end, dispatch_state
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub, HubError, Pull

STARTED_BY = "hand-check"
PERSON = "held: a person's review at the head"
SLACK_S = 60
SAFETY = "a safety pull request's hand check is the owner's: no round starts from it"


def when(text) -> Optional[datetime]:
    try:
        got = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return got if got.tzinfo else got.astimezone()


def during_a_round(rev: dict, rounds: List[dict]) -> bool:
    """Whether the review was submitted while one of the item's rounds ran, from its start to its end (now while it runs),
    SLACK_S either side: a job may run under the owner's own login, so such a review may be the job's own. ReviewUnread when its submit time cannot be read."""
    at = when(rev.get("at"))
    if at is None:
        raise dispatch_end.ReviewUnread(f"review {rev.get('id')} names no readable submit time")
    slack, now = timedelta(seconds=SLACK_S), datetime.now().astimezone()
    for rnd in rounds:
        began = when(rnd.get("started"))
        if began is None or began - slack <= at <= (when(rnd.get("ended")) or now) + slack:
            return True
    return False


def posted(cfg: Config, hub: Hub, pull: Pull, rounds: List[dict]) -> List[dict]:
    """The hand checks posted at the head: the owner login's reviews there that comment or ask for changes, less those the
    review records posted and those submitted while one of the item's rounds ran (a job's own, whatever its login).
    ReviewUnread when GitHub, the review records or a review's time cannot be read."""
    if not cfg.owner:
        return []
    try:
        found = hub.person_reviews(pull["number"], cfg.owner, pull["head"])
        found = person_review.not_ours(found, review.posted(cfg.github, pull["number"])) if found else []
    except (HubError, *dispatch_end.UNREAD) as exc:
        raise dispatch_end.ReviewUnread(str(exc)) from None
    return [rev for rev in found if not during_a_round(rev, rounds)]


def used(records: List[dict], rec: dict) -> Set[str]:
    """The review ids the job's rounds already took (for batches closed as one pull request, any member's round on it); a
    round whose start ended before its client took none."""
    return {str(i) for r in records if dispatch_batch_areas.same(rec, r) and dispatch_state.spent(r) for i in r.get("hand_reviews") or []}


def all_red(fixes: List[dict]) -> bool:
    return bool(fixes) and all(str(f.get("due") or "").startswith("red") for f in fixes)


def fields(cfg: Config, hub: Hub, rec: dict, records: List[dict], fixes: List[dict], problem: str) -> Union[dict, str]:
    """The record fields of a fix round a posted hand check starts, with `extra_round` for the one round past fix_rounds;
    {} when no hand check starts it, so the round is the event's own as before; and, when the review is the round's only
    cause, why no round starts: a safety pull request, a review that cannot be read, or one every round already took."""
    alone = problem.startswith(PERSON)
    if not cfg.owner:
        return {}
    try:
        pull = hub.view(rec["pr"])
        if rec["safety"] or dispatch_end.is_safety(cfg, pull):
            return SAFETY if alone else {}
        found = posted(cfg, hub, pull, [r for r in records if dispatch_batch_areas.same(rec, r)])
    except (HubError, dispatch_end.ReviewUnread) as exc:
        return f"the hand check could not be read, no round starts from it: {exc}" if alone else {}
    taken = used(records, rec)
    fresh = [str(r["id"]) for r in found if r.get("id") is not None and str(r["id"]) not in taken]
    if not fresh:
        why = "each review at the head already started a round" if found else "no review at the head is the hand checker's"
        return f"no hand check starts a round: {why}; a person decides" if alone else {}
    out = {"started_by": STARTED_BY, "hand_reviews": fresh}
    if len(fixes) < cfg.fix_rounds:
        return out
    if any(f.get("extra_round") for f in fixes) or not all_red(fixes):
        return {}
    return {**out, "extra_round": True}


def due(cfg: Config, hub: Hub, rec: dict, records: List[dict]) -> bool:
    """Whether a posted hand check starts a round on a job blocked at the fix_rounds cap, the one round past it."""
    fixes = [r for r in records if dispatch_batch_areas.same(rec, r) and r["kind"] == "fix" and not r.get("retry") and not r.get("config")
             and not r.get("ci_round") and dispatch_state.spent(r)]
    got = fields(cfg, hub, rec, records, fixes, PERSON)
    return isinstance(got, dict) and bool(got)
