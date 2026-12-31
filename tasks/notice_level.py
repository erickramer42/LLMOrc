"""Which inbox lines a project's notify level lets through to its coordinator, and the kept log of those it drops (ADR-0191)."""

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

ALL, LOW = "all", "low"
SENT, KEPT, HELD = "sent", "kept", "held"
BATCH, NOW = "batch_min", "batch_now"
ROUND_DONE = re.compile(r"(?m)^done: ")
DRAFT_PLAIN = re.compile(r"#\d+ draft$|^batch \S+ #\d+ draft: [\w./-]+(?:, [\w./-]+)*$")
HOLDS = ("drafted", "merged", "drafted-repeat", "merged-repeat", "clean-comment", "round-done")
FOR_LANE = re.compile(r"^for \S+ \([^)]*\): ")

ALWAYS = (
    ("question", re.compile(r"\bquestion\b|dispatch answer\b|\basked\b", re.I)),
    ("failure", re.compile(r"\b(?:fail(?:ed|ure|s)?|red|errors?|blocked|stopped|lost|stale|refused|denied|down|unsent|"
                           r"unfinished|conflict|timed out|no cold read)\b", re.I)),
    ("decision", re.compile(r"\bdecid\w*|\bby hand\b|\ba person\b|merge-ready|\bmerge it\b|\barm it\b|\bcheck it\b|"
                            r"\bhand check\b|\brelease the hold\b|\bmark it ready\b|\bremove the refused text\b", re.I)),
    ("push", re.compile(r"\bCI \d+ \S+@[0-9a-f]{7,}: green\b")),
)
WAITS = (
    ("fix-round-wait", re.compile(r"\bwait for the fix round's push\b")),
    ("job-running", re.compile(r"\bits job is still running\b")),
)
REPEATS = (
    ("drafted", re.compile(r"#(\d+) draft\b")),
    ("merged", re.compile(r"#(\d+) merged\b|\bmerged:? #(\d+)\b")),
)
CLEAN_COMMENT = ("answer the COMMENT", "wait for #")


def level(entry: Optional[dict]) -> str:
    """The notify entry's level: `low` when it says so, else the default, which sends every line (an unknown value too)."""
    return LOW if isinstance(entry, dict) and entry.get("level") == LOW else ALL


def mark(kind: str, number: str, where: str) -> str:
    """The noted-store key that says a line of the kind for the pull request went to that inbox."""
    return f"level {kind} #{number} to {where}"


def judge(text: str, sent: Sequence[str], where: str, item: Optional[dict] = None) -> Tuple[str, str, List[str]]:
    """(kind, SENT or KEPT, the marks to keep when it is sent) for one line at the low level; item is the action-list
    entry the line was made from, when it was. ALWAYS is checked first, so a question, failure, decision or finished
    push is sent whatever else the line says; a line no kind names is sent. A drafted or merged line is a repeat when
    one of its kind for the same pull request went to the same inbox before."""
    body = FOR_LANE.sub("", text)
    for kind, pattern in ALWAYS:
        if pattern.search(body):
            return kind, SENT, []
    if item and item.get("clean") and str(item.get("need", "")).startswith(CLEAN_COMMENT):
        return "clean-comment", KEPT, []
    for kind, pattern in WAITS:
        if pattern.search(body):
            return kind, KEPT, []
    for kind, pattern in REPEATS:
        found = pattern.search(body)
        if found:
            key = mark(kind, next(g for g in found.groups() if g), where)
            return (f"{kind}-repeat", KEPT, []) if key in sent else (kind, SENT, [key])
    return "unclassified", SENT, []


def batch_min(entry: Optional[dict]) -> Optional[int]:
    """The minutes the oldest held line may wait alone (`batch_min` beside `level`, ADR-0191), or None when the entry has
    none, or one that is not a whole number above zero: absent means off."""
    value = entry.get(BATCH) if isinstance(entry, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def batch_now(entry: Optional[dict]) -> Tuple[str, ...]:
    """The kinds the entry's `batch_now` (beside `batch_min`, ADR-0191) sends at once: the kinds of HOLDS in its list. An
    unknown kind, or a value that is not a list of strings, is ignored, so absent means none."""
    value = entry.get(NOW) if isinstance(entry, dict) else None
    return tuple(k for k in dict.fromkeys(value) if k in HOLDS) if isinstance(value, list) and all(isinstance(k, str) for k in value) else ()


def decide(text: str, sent: Sequence[str], where: str, item: Optional[dict], low: bool, batch: bool,
           now: Sequence[str] = ()) -> Tuple[str, str, List[str]]:
    """(kind, SENT, HELD or KEPT, the marks to keep when it is sent or held) for one line. low is the low level, which
    drops what judge keeps; batch is the batch setting, which holds each kind in HOLDS instead of sending it, except a
    kind in now (the batch_now kinds), which is sent. Without either the verdict is SENT. A question, failure or decision
    is never held, as judge checks them first, and a drafted line with anything after the word draft is sent, since what
    follows may be a problem."""
    kind, verdict, marks = judge(text, sent, where, item)
    body = FOR_LANE.sub("", text)
    if kind == "unclassified" and ROUND_DONE.search(body):
        kind = "round-done"
    if low and verdict == KEPT:
        return kind, KEPT, []
    if batch and kind in HOLDS and kind not in now and (not kind.startswith("drafted") or DRAFT_PLAIN.search(body)):
        return kind, HELD, marks
    return kind, SENT, marks if low or (batch and kind in now) else []


def keep(log: Path, kind: str, key: str, text: str, what: str = "kept") -> None:
    """Appends a line to the kept log, so the log still holds it (what: kept when dropped, held when held, released when
    a held line was sent); a log that cannot be written is let go."""
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as out:
            out.write(f"{stamp} {what} ({kind}) [{key}]: {text}\n")
    except OSError:
        pass
