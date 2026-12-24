"""The review rules pr-watch runs over a text before it posts; a hit posts nothing and is held for a person."""

import contextlib
import contextvars
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

from agent_tools import prose_tells
from agent_tools.prose_tells import Finding

FILE = "text_holds.json"
HOLDS = "pr_holds.json"
TEXT = "text check: "
RANK = {"COMMENT": 0, "REQUEST_CHANGES": 1, "APPROVE": 1}
FIXED = "Pull request #{number}: a review is held for a person; see the project's text holds."
_RELEASED: contextvars.ContextVar = contextvars.ContextVar("released_texts", default=frozenset())
_POSTED: contextvars.ContextVar = contextvars.ContextVar("posted_reviews", default=None)
_KEPT: contextvars.ContextVar = contextvars.ContextVar("kept_holds", default=None)


class TextHeld(Exception):
    """Text a rule hits: nothing was posted. Not a TaskError, so no step that names a TaskError and moves on drops it
    before pr-watch records the hold."""

    def __init__(self, what: str, text: str, findings: List[Finding]):
        self.what, self.text, self.findings = what, text, list(findings)
        self.standing: Optional[dict] = None
        self.at: Optional[Tuple[str, int, str]] = None
        self.before: Optional[dict] = None
        self.before_known = False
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


def from_release(text: str) -> bool:
    """Whether the text is the one a person released at this head, as the pass's snapshot (released) took it when
    the step started, whatever the held-texts file says since."""
    return digest(text) in _RELEASED.get()


def sent(text: str, review: bool = False) -> None:
    """Counts a checked text that has posted, so a released hold clears (released) once the text it held posts, whatever
    kind, or a `review` posts at its head."""
    posted = _POSTED.get()
    if posted is not None:
        posted.append((digest(text), review))


@contextlib.contextmanager
def collecting() -> Iterator[List[TextHeld]]:
    """Gathers the reviews held while the block runs (keep), each saved in its record as the posted one is."""
    found: List[TextHeld] = []
    token = _KEPT.set(found)
    try:
        yield found
    finally:
        _KEPT.reset(token)


def keep(held: TextHeld, project: str, number: int, head: str) -> None:
    """Notes a review held at the head, its record saved as the posted one is, for the hold that collecting's caller
    records; with no caller it is the next pr-watch pass, whose post of the held text the text check holds again."""
    held.at = (project, int(number), head)
    found = _KEPT.get()
    if found is not None:
        found.append(held)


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
    """Keeps the held text, with each finding and its fix, under the project and pull request: the newest hold only,
    with the head record as it was before the held post (before, when the holder knew it; kept from the hold it
    replaces when that held the same text at the same head).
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
    old = data.get(project, {}).get(str(number)) or {}
    new = {"head": head, "what": held.what, "held_utc": now.isoformat(timespec="seconds"),
           "findings": [{"line": f.line, "rule": f.rule, "text": f.text, "fix": f.fix} for f in held.findings],
           "text": held.text, "digest": digest(held.text), **({"standing": held.standing} if held.standing else {})}
    if held.before_known:
        new["before"] = held.before
    elif "before" in old and (old.get("digest"), old.get("head")) == (new["digest"], head):
        new["before"] = old["before"]
    data.setdefault(project, {})[str(number)] = new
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


def end_released(records: Path, project: str, number: int) -> bool:
    """Clears the pull request's hold when a person released it already, which a second release asks; whether it
    did."""
    found = load(records).get(project, {}).get(str(number))
    if not found or not found.get("released"):
        return False
    clear(records, project, number)
    return True


def clear(records: Path, project: str, number: int) -> None:
    data = load(records)
    if data.get(project, {}).pop(str(number), None) is not None:
        _write(records, {k: v for k, v in data.items() if v})


def superseded(shown: Optional[dict], released_digest: Optional[str]) -> bool:
    """Whether the head's record (shown) has a posted review that the released text no longer needs to post: the
    held text itself, a clear that failed in the pass that posted it, or a later review of the same kind or stronger
    posted over the held one the record keeps under earlier."""
    review = (shown or {}).get("review")
    if not released_digest or not isinstance(review, dict) or review.get("text_held"):
        return False
    if digest(str(review.get("body") or "")) == released_digest:
        return True
    rank = RANK.get(str(review.get("event")), -1)
    earlier = shown.get("earlier") if isinstance(shown.get("earlier"), list) else []
    return any(isinstance(e, dict) and e.get("text_held") and digest(str(e.get("held_body") or "")) == released_digest
               and RANK.get(str(e.get("event")), len(RANK)) <= rank for e in earlier)


@contextlib.contextmanager
def released(records: Path, project: str, number: int, head: str, shown: Optional[dict] = None) -> Iterator[None]:
    """While the block runs, the text a person released for the pull request at this head passes check; a release at
    another head lets nothing through and is cleared, the person having released it. A released hold clears when the
    block posted (sent) the text it held, or a review, and ends without an error, or when the head's record (shown)
    has a posted review that supersedes it (superseded)."""
    found = entry(records, project, number) or {}
    already = superseded(shown, found.get("released"))
    if found.get("released") and (found.get("head") != head or already):
        clear_quietly(records, project, number)
        found = {}
    ok = {found["released"]} if found.get("released") else set()
    posted: List[Tuple[str, bool]] = []
    tokens = _RELEASED.set(frozenset(ok)), _POSTED.set(posted)
    done = False
    try:
        yield
        done = True
    finally:
        _RELEASED.reset(tokens[0])
        _POSTED.reset(tokens[1])
    if done and ok and any(review or text in ok for text, review in posted):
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
    yet cleared (a release keeps it until its review posts, whatever the head), else a review the head's record
    (shown) keeps held for its text, not yet posted. ValueError or OSError when a file cannot be read or a
    held-texts file was moved aside, which a caller treats as held."""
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
    if not found:
        return _record_held(shown, head)
    pending = "; released, held until that review posts" if found.get("released") else ""
    if found.get("released") and found.get("waits"):
        pending = (f"; released, not posted, the step at this head said: {found['waits']}; it posts when that step "
                   "posts this very text, and "
                   f"`python -m tasks pr-hold --project {project} --pr {number} --release` again, once no hand or "
                   "label reason is left, ends the hold and drops the held text")
    return f"{TEXT}{found.get('what')} held for a person at {str(found.get('head'))[:12]}{pending}"


def _record_held(shown: Optional[dict], head: str) -> Optional[str]:
    review = (shown or {}).get("review")
    if not isinstance(review, dict) or not review.get("text_held") or (shown or {}).get("head") != head:
        return None
    return f"{TEXT}the {review.get('event')} review at {head[:12]} is held for its text and not yet posted"
