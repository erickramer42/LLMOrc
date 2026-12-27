"""The review rules pr-watch runs over a text before it posts; a hit posts nothing and is held for a person."""

import contextlib
import contextvars
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, List, Optional, Tuple

from agent_tools import prose_tells
from agent_tools.prose_tells import Finding

FILE = "text_holds.json"
HOLDS = "pr_holds.json"
TEXT = "text check: "
RANK = {"COMMENT": 0, "REQUEST_CHANGES": 1, "APPROVE": 1}
FIXED = "Pull request #{number}: a review is held for a person; see the project's text holds."
_RELEASED: contextvars.ContextVar = contextvars.ContextVar("released_texts", default=frozenset())
_POSTED: contextvars.ContextVar = contextvars.ContextVar("posted_reviews", default=None)
_STANDING: contextvars.ContextVar = contextvars.ContextVar("standing_fixed", default=None)


class TextHeld(Exception):
    """Text a rule hits: nothing was posted. Not a TaskError, so no step that names a TaskError and moves on drops it
    before pr-watch records the hold."""

    def __init__(self, what: str, text: str, findings: List[Finding]):
        self.what, self.text, self.findings = what, text, list(findings)
        self.standing: Optional[dict] = None
        self.at: Optional[Tuple[str, int, str]] = None
        self.over: Optional[int] = None
        self.event: Optional[str] = None
        self.items: Optional[List[dict]] = None
        self.rules = ""
        first = self.findings[0]
        super().__init__(f"{what} held for a person, nothing posted: {len(self.findings)} text findings, "
                         f"line {first.line} {first.rule}")


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def check(what: str, text: str) -> None:
    """Raises TextHeld when the review rules hit the text; returns when it is clean or is the very text a person
    released at this head (released)."""
    found = prose_tells.check_review(text)
    if found and digest(text) not in _RELEASED.get():
        raise TextHeld(what, text, found)


def passes(text: str) -> bool:
    """Whether check lets the text through now: clean, or the very text a person released at this head."""
    return not prose_tells.check_review(text) or digest(text) in _RELEASED.get()


def in_pass() -> bool:
    """Whether a released block (released) is running, which fixed the released text when it started."""
    return _POSTED.get() is not None


def sent(text: str, event: Optional[str] = None) -> None:
    """Counts a checked text that has posted, so a released hold clears (released) once the text it held posts, whatever
    kind, or a review (its event) at its head that supersedes the held one (stronger)."""
    posted = _POSTED.get()
    if posted is not None:
        posted.append((digest(text), event))


def standing_id() -> Optional[int]:
    """The id of the fixed-words REQUEST_CHANGES the hold at this head posted, as the block (released) read it."""
    return _STANDING.get()


def stronger(event: Optional[str], what: object) -> bool:
    """Whether a posted review of the event is at least as strong as the review the hold's what names (RANK), so
    the held one no longer needs to post; a hold of anything but a review is never superseded so."""
    held = re.match(r"the (COMMENT|REQUEST_CHANGES|APPROVE) review at ", str(what or ""))
    return bool(held) and RANK.get(str(event), -1) >= RANK[held.group(1)]


def fixed(number: int) -> str:
    """The REQUEST_CHANGES posted in place of a held one: fixed words with only the pull request's number."""
    return FIXED.format(number=int(number))


def path(records: Path) -> Path:
    return records / FILE


def bad_files(records: Path) -> List[Path]:
    return sorted(records.glob(FILE + ".bad*"))


def load(records: Path) -> dict:
    """The held texts as {project: {number: entry}}; ValueError when the file cannot be read as that."""
    target = path(records)
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_bytes().decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{FILE} cannot be read: {exc}") from None
    if not isinstance(data, dict) or not all(
            isinstance(v, dict) and all(isinstance(e, dict) for e in v.values()) for v in data.values()):
        raise ValueError(f"{FILE} is not an object of projects, each an object of pull requests")
    return data


def entry(records: Path, project: str, number: int) -> Optional[dict]:
    """The pull request's held text, or None, also when the file cannot be read."""
    try:
        return load(records).get(project, {}).get(str(number))
    except (OSError, ValueError):
        return None


def _write(records: Path, data: dict) -> None:
    target = path(records)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def record(records: Path, project: str, number: int, head: str, held: TextHeld) -> str:
    """Keeps the held text, with each finding and its fix, under the project and pull request: the newest hold only.
    A file that cannot be read is moved aside to text_holds.json.bad (a stamped name when that is taken) and started
    again, so it never stops a hold, and holding() then holds every pull request until a person removes it; the note
    saying so, or ""."""
    now = datetime.now(timezone.utc)
    try:
        data, note = load(records), ""
    except ValueError as exc:
        bad = path(records).with_name(FILE + ".bad")
        if bad.exists():
            bad = bad.with_name(f"{bad.name}-{now.strftime('%Y%m%dT%H%M%S%f')}")
        path(records).replace(bad)
        data, note = {}, f"; {exc}, kept as {bad.name}"
    data.setdefault(project, {})[str(number)] = {
        "head": head, "what": held.what, "held_utc": now.isoformat(timespec="seconds"),
        "findings": [{"line": f.line, "rule": f.rule, "text": f.text, "fix": f.fix} for f in held.findings],
        "text": held.text, "digest": digest(held.text), **({"standing": held.standing} if held.standing else {}),
        **({"over": held.over} if held.over is not None else {}),
        **({"items": [dict(i) for i in held.items]} if held.items is not None else {}),
        **({"review_rules": held.rules} if held.rules else {})}
    _write(records, data)
    return note


def release(records: Path, project: str, number: int) -> None:
    """Marks the pull request's held text released by a person, so that same text posts at its head; the hold stays
    in force, released and pending, until that text or a review posts there (released). ValueError when the file cannot be read."""
    data = load(records)
    found = data.get(project, {}).get(str(number))
    if found and found.get("digest"):
        found["released"] = found["digest"]
        _write(records, data)


def waits(records: Path, project: str, number: int, why: Optional[str]) -> None:
    """Keeps on a released hold what the head's step did instead of posting its text (holding says it), or drops that
    with why None."""
    data = load(records)
    found = data.get(project, {}).get(str(number))
    if found and found.get("released") and found.get("waits") != why:
        if why:
            found["waits"] = why
        else:
            found.pop("waits", None)
        _write(records, data)


def end_released(records: Path, project: str, number: int, keep: Optional[Callable[[dict], None]] = None) -> bool:
    """Clears the pull request's hold when a person released it already, which a second release asks; whether it
    did. keep, given, first writes what refuses an approval in place of the held text that never posted
    (text_stand_in.keeper); its OSError or ValueError keeps the hold."""
    found = load(records).get(project, {}).get(str(number))
    if not found or not found.get("released"):
        return False
    if keep is not None:
        keep(found)
    clear(records, project, number)
    return True


def _kept(keep: Optional[Callable[[dict], None]], found: dict) -> bool:
    """Whether a released hold may clear with its text unposted: keep, given, wrote what refuses an approval in
    its place (text_stand_in.keeper), an OSError or ValueError keeping the hold."""
    if keep is None:
        return True
    try:
        keep(found)
    except (OSError, ValueError):
        return False
    return True


def clear(records: Path, project: str, number: int) -> None:
    data = load(records)
    if data.get(project, {}).pop(str(number), None) is not None:
        _write(records, {k: v for k, v in data.items() if v})


def superseded(shown: Optional[dict], found: dict) -> bool:
    """Whether the head's record (shown) has a posted review that the released held text (found) no longer needs to
    post: the held text itself, a clear that failed in the pass that posted it, or a review posted since the hold
    (another than the one that stood when it was held, over) of the same kind or stronger than a held review. Never
    while the record still keeps the held review's stand-in (held), whose blockers no review has posted."""
    review, released = (shown or {}).get("review"), found.get("released")
    if not released or not isinstance(review, dict) or review.get("text_held"):
        return False
    if digest(str(review.get("body") or "")) == released:
        return True
    return (not (shown or {}).get("held") and review.get("id") is not None and review.get("id") != found.get("over")
            and stronger(review.get("event"), found.get("what")))


@contextlib.contextmanager
def released(records: Path, project: str, number: int, head: str, shown: Optional[dict] = None,
             keep: Optional[Callable[[dict], None]] = None) -> Iterator[None]:
    """While the block runs, the text a person released for the pull request at this head passes check; a release at
    another head lets nothing through and is cleared, the person having released it, once keep, given, wrote what
    refuses an approval at the held head in place of the text that never posted there (text_stand_in.keeper), the
    hold staying when it cannot. A released hold clears when the
    block posted (sent) the text it held, or a review at least as strong as the held one (stronger), and ends without
    an error, or when the head's record (shown) has a posted review that supersedes it (superseded). The block reads
    the fixed-words review a hold posted at this head (standing_id), the held text's or else the one the head's
    record keeps with its stand-in, as they stood when it started."""
    found = entry(records, project, number) or {}
    already = superseded(shown, found)
    if found.get("released") and (found.get("head") != head or already):
        if already or _kept(keep, found):
            clear_quietly(records, project, number)
        found = {}
    ok = {found["released"]} if found.get("released") else set()
    stand = (shown or {}).get("held") if (shown or {}).get("head") == head else None
    standing = (found.get("standing") or {}).get("id") if found.get("head") == head else None
    if standing is None and isinstance(stand, dict):
        standing = (stand.get("fixed") or {}).get("id")
    posted: List[Tuple[str, Optional[str]]] = []
    tokens = _RELEASED.set(frozenset(ok)), _POSTED.set(posted), _STANDING.set(standing)
    done = False
    try:
        yield
        done = True
    finally:
        _RELEASED.reset(tokens[0])
        _POSTED.reset(tokens[1])
        _STANDING.reset(tokens[2])
    if done and ok and any(text in ok or stronger(event, found.get("what")) for text, event in posted):
        clear_quietly(records, project, number)


def clear_quietly(records: Path, project: str, number: int) -> None:
    try:
        clear(records, project, number)
    except (OSError, ValueError):
        return


def reason(held: TextHeld) -> str:
    """The pr-watch hold's reason for a held text."""
    return f"{TEXT}{held}; the text is in {FILE}"


def hand_part(was: Optional[str]) -> str:
    """A hold's reason without its text hold: what a person or a label set."""
    if not was:
        return ""
    at = was.find(TEXT)
    return was if at < 0 else was[:at].rstrip("; ")


def joined(was: Optional[str], why: str) -> str:
    """A hold's reason with a text hold added: a hand or label reason kept in front, an earlier text hold replaced."""
    hand = hand_part(was)
    return f"{hand}; {why}" if hand else why


def holding(records: Path, project: str, number: int, head: str, shown: Optional[dict] = None) -> Optional[str]:
    """Why a text hold stands on the pull request, or None: the text part of its pr-watch hold, else a held text not
    yet cleared (a release keeps it until its review posts, whatever the head) unless the head's record (shown) has
    posted it already (superseded). The hold lives in the held texts only, whatever a record keeps. ValueError or
    OSError when a file cannot be read or a held-texts file was moved aside, which a caller treats as held."""
    holds = records / HOLDS
    data = json.loads(holds.read_bytes().decode("utf-8")) if holds.is_file() else {}
    if not isinstance(data, dict) or not isinstance(data.get(project, {}), dict):
        raise ValueError(f"{HOLDS} is not an object of projects, each an object of pull requests")
    why = str(data.get(project, {}).get(str(number)) or "")
    if TEXT in why:
        return why[why.find(TEXT):]
    bad = bad_files(records)
    if bad:
        raise ValueError(f"{bad[0].name} keeps held texts no pass can read: read it, then remove it")
    found = load(records).get(project, {}).get(str(number))
    if not found or (found.get("head") == head == (shown or {}).get("head")
                     and superseded(shown, found)):
        return None
    pending = "; released, held until that review posts" if found.get("released") else ""
    if found.get("released") and found.get("waits"):
        pending = (f"; released, not posted, the step at this head said: {found['waits']}; it posts when that step "
                   "posts this very text, and "
                   f"`python -m tasks pr-hold --project {project} --pr {number} --release` again, once no hand or "
                   "label reason is left, ends the hold")
    return f"{TEXT}{found.get('what')} held for a person at {str(found.get('head'))[:12]}{pending}"
