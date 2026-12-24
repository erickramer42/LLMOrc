"""The review rules pr-watch runs over a text before it posts; a hit posts nothing and is held for a person."""

import contextlib
import contextvars
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, List, Optional

from agent_tools import prose_tells
from agent_tools.prose_tells import Finding

FILE = "text_holds.json"
HOLDS = "pr_holds.json"
TEXT = "text check: "
_RELEASED: contextvars.ContextVar = contextvars.ContextVar("released_texts", default=frozenset())


class TextHeld(Exception):
    """Text a rule hits: nothing was posted. Not a TaskError, so no step that names a TaskError and moves on drops it
    before pr-watch records the hold."""

    def __init__(self, what: str, text: str, findings: List[Finding]):
        self.what, self.text, self.findings = what, text, list(findings)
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


def path(records: Path) -> Path:
    return records / FILE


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
    A file that cannot be read is moved aside to text_holds.json.bad and started again, so it never stops a hold;
    the note saying so, or ""."""
    try:
        data, note = load(records), ""
    except ValueError as exc:
        bad = path(records).with_name(FILE + ".bad")
        path(records).replace(bad)
        data, note = {}, f"; {exc}, kept as {bad.name}"
    data.setdefault(project, {})[str(number)] = {
        "head": head, "what": held.what, "held_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "findings": [{"line": f.line, "rule": f.rule, "text": f.text, "fix": f.fix} for f in held.findings],
        "text": held.text, "digest": digest(held.text)}
    _write(records, data)
    return note


def release(records: Path, project: str, number: int) -> None:
    """Marks the pull request's held text released by a person, so that same text posts at its head."""
    try:
        data = load(records)
    except ValueError:
        return
    found = data.get(project, {}).get(str(number))
    if found and found.get("digest"):
        found["released"] = found["digest"]
        _write(records, data)


@contextlib.contextmanager
def released(records: Path, project: str, number: int, head: str) -> Iterator[None]:
    """While the block runs, the text a person released for the pull request at this head passes check; a release at
    another head lets nothing through."""
    found = entry(records, project, number) or {}
    ok = {found["released"]} if found.get("released") and found.get("head") == head else set()
    token = _RELEASED.set(frozenset(ok))
    try:
        yield
    finally:
        _RELEASED.reset(token)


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


def holding(records: Path, project: str, number: int, head: str) -> Optional[str]:
    """Why a text hold stands on the pull request, or None: the text part of its pr-watch hold, else a held text at the
    head no person released. ValueError or OSError when a file cannot be read, which a caller treats as held."""
    holds = records / HOLDS
    data = json.loads(holds.read_bytes().decode("utf-8")) if holds.is_file() else {}
    if not isinstance(data, dict) or not isinstance(data.get(project, {}), dict):
        raise ValueError(f"{HOLDS} is not an object of projects, each an object of pull requests")
    why = str(data.get(project, {}).get(str(number)) or "")
    if TEXT in why:
        return why[why.find(TEXT):]
    found = load(records).get(project, {}).get(str(number))
    if found and found.get("head") == head and found.get("released") != found.get("digest"):
        return f"{TEXT}{found.get('what')} held for a person at {head[:12]}"
    return None
