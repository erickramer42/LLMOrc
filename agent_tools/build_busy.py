"""The time each build held a place in a slot: one line per finished build in the state folder, so a day's idle build-slot minutes can be counted."""

import json
from pathlib import Path

FILE = "build-busy.jsonl"
MINUTE = 60.0


def record(root: Path, slot: str, start: float, end: float) -> None:
    """Appends one finished build's hold, best effort: a state folder that cannot be written loses the line, never the build."""
    if end <= start:
        return
    try:
        with (root / FILE).open("a", encoding="utf-8") as out:
            out.write(json.dumps({"slot": slot, "start": round(start, 1), "end": round(end, 1)}) + "\n")
    except OSError:
        pass


def read(root: Path) -> list[tuple[str, float, float]]:
    """Every (slot, start, end) the file holds; a line that does not parse is skipped, and so is a missing file."""
    try:
        text = (root / FILE).read_text(encoding="utf-8")
    except OSError:
        return []
    out = []
    for row in text.splitlines():
        try:
            got = json.loads(row)
            out.append((str(got["slot"]), float(got["start"]), float(got["end"])))
        except (ValueError, KeyError, TypeError):
            continue
    return out


def busy_minutes(rows: list[tuple[str, float, float]], slots: set[str], since: float, now: float) -> float:
    """The minutes the given slots' builds held a place inside [since, now]: each hold cut to the window, parallel builds added."""
    total = 0.0
    for slot, start, end in rows:
        if slot in slots:
            total += max(0.0, min(end, now) - max(start, since))
    return total / MINUTE


def idle_minutes(rows: list[tuple[str, float, float]], places: dict[str, int], since: float, now: float) -> float:
    """The place-minutes in the window no build held: each slot's places times the window, less its busy minutes, never below 0.
    `places` maps a slot to how many builds it runs at once."""
    window = max(0.0, now - since) / MINUTE
    return sum(max(0.0, n * window - busy_minutes(rows, {slot}, since, now)) for slot, n in places.items())
