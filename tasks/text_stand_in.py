"""A review the text check held, kept in its head record as a stand-in that every approve and carry path reads as the posted review (ADR-0150)."""

import json
from pathlib import Path
from typing import Callable, Iterator, List, Optional

from tasks import post_text

KEY = "held"
NOT_APPROVABLE = ("COMMENT", "REQUEST_CHANGES")


def held(record: Optional[dict]) -> Optional[dict]:
    """The record's stand-in for a review held for its text, or None."""
    found = (record or {}).get(KEY)
    return found if isinstance(found, dict) and found.get("event") else None


def unposted(record: Optional[dict]) -> bool:
    """Whether the record's review is the stand-in itself, kept there when no posted review stood (text_held)."""
    return bool(((record or {}).get("review") or {}).get("text_held"))


def _shown(stand: dict) -> dict:
    fixed = stand.get("fixed") or {}
    return {"event": stand["event"], "id": fixed.get("id"), "posted_utc": stand["posted_utc"],
            "body": fixed.get("body", ""), "text_held": True,
            **({"review_rules": stand["review_rules"]} if stand.get("review_rules") else {})}


def as_posted(record: dict) -> dict:
    """The record as the approve and carry paths read it: a held review in place of the posted one, as it would read
    had it posted (its fixed-words review's id for a REQUEST_CHANGES, none for another event), with the items that
    stand after it (standing) for the next head's delta read."""
    stand = held(record)
    if not stand:
        return record
    shown = {**record, "review": record["review"] if unposted(record) else _shown(stand)}
    if "standing" in stand:
        shown["standing"] = stand["standing"]
    return shown


def refusal(record: Optional[dict]) -> Optional[str]:
    """Why a held COMMENT or REQUEST_CHANGES makes the record's head not approvable, or None."""
    stand = held(record)
    if not stand or stand["event"] not in NOT_APPROVABLE:
        return None
    return f"the {stand['event']} review at {str(record['head'])[:12]} is held for its text and not yet posted"


def unwritten(records: Path, project: str, number: int, record: Optional[dict]) -> Optional[str]:
    """Why a text hold on the pull request leaves its head not approvable when the head record keeps no stand-in
    (its write failed, or the hold came from another head), or None: the text part of the pull request's hold, else a
    held COMMENT or REQUEST_CHANGES at the head in the held texts, released or not, until that text posts. A file
    that cannot be read raises, which refuses too."""
    if held(record):
        return None
    path = records / post_text.HOLDS
    why = str((json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {})
              .get(project, {}).get(str(number)) or "")
    if post_text.TEXT in why:
        return f"a text hold stands and the head record keeps no stand-in: {why}"
    found = post_text.load(records).get(project, {}).get(str(number)) or {}
    what = str(found.get("what") or "")
    if (any(what.startswith(f"the {event} review at ") for event in NOT_APPROVABLE)
            and found.get("head") == (record or {}).get("head", found.get("head"))):
        return f"{what} is held for its text, not yet posted, and the head record keeps no stand-in"
    return None


def keeper(board, repo: str, number: int) -> Callable[[dict], None]:
    """What writes a held COMMENT or REQUEST_CHANGES review's stand-in into its head record from its held-texts entry
    before that entry clears with the text unposted (post_text.released, end_released), so a stand-in whose write
    failed when the text was held still refuses an approval at that head (unwritten) once the entry is gone. It
    writes nothing for another hold, a head with no record, or a record that keeps a stand-in or has a posted review
    superseding the held one (post_text.superseded); an OSError or ValueError, when the record cannot be read or
    written, keeps the entry."""
    def write(found: dict) -> None:
        from tasks import pr_review
        what, head = str(found.get("what") or ""), str(found.get("head") or "")
        event = next((e for e in NOT_APPROVABLE if what.startswith(f"the {e} review at ")), None)
        path = pr_review.record_path(board, repo, number, head) if event and head else None
        if path is None or not path.is_file():
            return
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            raise ValueError(f"{path.name} is not a review record")
        if held(record) or post_text.superseded(record, found):
            return
        items = found.get("items")
        keep(record, event, what, found.get("standing"), pr_review._now(),
             items if isinstance(items, list) else None, rules=str(found.get("review_rules") or ""))
        pr_review._save(path, record)
    return write


def refusal_or_hold(records: Path, project: str, number: int, record: Optional[dict]) -> Optional[str]:
    """Why the head is not approvable: its stand-in (refusal), else a text hold with no stand-in (unwritten)."""
    return refusal(record) or unwritten(records, project, number, record)


def chain(review: Optional[dict]) -> Iterator[dict]:
    """The review and each fixed-words review nested under it (fixed), outermost first."""
    while isinstance(review, dict) and review:
        yield review
        review = review.get("fixed")


def ids(record: dict) -> List[int]:
    """Every review id the record keeps, the nested fixed-words ones and the stand-in's included."""
    kept = [record.get("review"), (record.get("attribution_hold") or {}).get("fixed"), held(record)]
    kept += list(record.get("earlier") or []) + list(record.get("attribution_reviews") or [])
    return [r["id"] for top in kept for r in chain(top) if r.get("id") is not None]


def attach(review: dict, fixed: Optional[dict]) -> None:
    """Keeps fixed, and what it nests, at the end of the review's chain, unless the chain knows its id already."""
    known = {r.get("id") for r in chain(review)}
    for one in list(chain(fixed)):
        if one.get("id") not in known:
            last = list(chain(review))[-1]
            last["fixed"] = {k: v for k, v in one.items() if k != "fixed"}
            known.add(one.get("id"))


def keep(record: dict, event: str, what: str, standing: Optional[dict], now: str,
         items: Optional[List[dict]] = None, rules: str = "") -> None:
    """Writes the stand-in for the held review into the record, with the ids of the reviews posted then (known), the
    fixed-words review a held REQUEST_CHANGES posted, those of an earlier stand-in nested under it, and the items that
    stand after the held review (items, kept as standing; an earlier stand-in's when the held post gave none); with
    no posted review at the head a stand-in with a fixed-words review is the record's review too, marked text_held,
    so its dismissal finds it, and the review route runs again from there. rules is the review rules version the
    held review was decided under (TextHeld.rules, kept in its held-texts entry), which the stand-in carries as a
    posted review would; "" when its post named none, which stale_rules reads as stale."""
    old = held(record) or {}
    fixed = dict(standing) if standing else None
    if fixed:
        attach(fixed, old.get("fixed"))
    else:
        fixed = old.get("fixed")
    own = {r.get("id") for r in chain(fixed)}
    record[KEY] = {"event": event, "what": what, "posted_utc": now,
                   "known": [i for i in ids({**record, KEY: None}) if i not in own],
                   **({"fixed": fixed} if fixed else {}), **({"review_rules": rules} if rules else {})}
    kept = items if items is not None else old.get("standing")
    if kept is not None:
        record[KEY]["standing"] = [dict(i) for i in kept]
    if fixed and (not record.get("review") or unposted(record)):
        record["review"] = _shown(record[KEY])


def _drop(record: dict) -> Optional[dict]:
    stand = record.pop(KEY, None)
    if unposted(record):
        record["review"] = None
    return stand if isinstance(stand, dict) else None


def replaced(record: dict) -> None:
    """Drops the stand-in under the review the review step just posted, which decided the head afresh, that review
    keeping its fixed-words reviews (fixed)."""
    stand = record.pop(KEY, None)
    if isinstance(stand, dict) and stand.get("fixed") and record.get("review"):
        attach(record["review"], stand["fixed"])


def settle(record: dict) -> None:
    """Drops the stand-in once a review of its kind or stronger (post_text.RANK) posted at the head since the hold,
    the posted review keeping the stand-in's fixed-words reviews (fixed) for their dismissal, or earlier keeping
    them when the stand-in was the record's review, and the record keeping the stand-in's standing items when it
    keeps none of its own."""
    stand = held(record)
    if not stand:
        return
    skip = set(stand.get("known") or []) | {r.get("id") for r in chain(stand.get("fixed"))}
    since = [r for r in [record.get("review") or {}] + list(record.get("attribution_reviews") or [])
             if r.get("id") is not None and r["id"] not in skip and not r.get("text_held")]
    if not any(post_text.RANK.get(str(r.get("event")), -1) >= post_text.RANK.get(stand["event"], 9) for r in since):
        return
    _drop(record)
    if "standing" in stand and "standing" not in record:
        record["standing"] = stand["standing"]
    if not stand.get("fixed"):
        return
    if record.get("review"):
        attach(record["review"], stand["fixed"])
    else:
        record.setdefault("earlier", []).append(dict(stand["fixed"]))
