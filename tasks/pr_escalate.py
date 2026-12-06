"""Two REQUEST_CHANGES rounds, then the owner's move (ADR-0034): the rounds a pull request's records hold and the escalated review's first lines; pure, no board, git or network."""

from typing import List, Optional

MAX_ROUNDS = 2
APPROVE, REQUEST_CHANGES = "APPROVE", "REQUEST_CHANGES"
HOLD = "for the owner: "


def _reviews(record: dict) -> List[dict]:
    return list(record.get("earlier") or []) + ([record["review"]] if record.get("review") else [])


def rounds(records: List[dict], head: str) -> List[str]:
    """The pull request's other heads whose latest review is a REQUEST_CHANGES
    posted after its latest APPROVE and its latest escalation, oldest first."""
    since = max((r["posted_utc"] for rec in records for r in _reviews(rec)
                 if r.get("event") == APPROVE or r.get("escalated")), default="")
    out = sorted((rec["review"]["posted_utc"], rec["head"]) for rec in records
                 if rec["head"] != head and rec.get("review")
                 and rec["review"]["event"] == REQUEST_CHANGES
                 and rec["review"]["posted_utc"] > since)
    return [h for _, h in out]


def escalates(records: List[dict], record: dict) -> Optional[List[str]]:
    """The rounds that turn a REQUEST_CHANGES at the record's head into a
    COMMENT for the owner: those of an escalation already at the head, else
    the pull request's rounds once there are MAX_ROUNDS; None otherwise."""
    earlier = [r["escalated"]["rounds"] for r in _reviews(record) if r.get("escalated")]
    if earlier:
        return earlier[0]
    heads = rounds(records, record["head"])
    return heads if len(heads) >= MAX_ROUNDS else None


def why(heads: List[str]) -> str:
    return (f"Changes were requested at {len(heads)} earlier heads of this pull request "
            f"({', '.join(h[:12] for h in heads)}), so this review does not request them "
            "again: the items below go to the owner, and pr-watch holds this pull request "
            "until the owner releases it.")


def reason(record: dict) -> Optional[str]:
    """The hold's reason for an escalated review at the record's head that no
    hold was placed for yet, or None."""
    review = record.get("review") or {}
    if not review.get("escalated") or any(r.get("escalated", {}).get("held_utc")
                                          for r in _reviews(record)):
        return None
    heads = review["escalated"]["rounds"]
    return (f"{HOLD}changes were requested at {len(heads)} earlier heads; review "
            f"{review.get('id')} at {record['head'][:12]} lists the items")
