"""The long-context warning: how many turns a context has run and how many cache-read tokens they read, from a session transcript or a job's stream log, no model."""

import json
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

DEFAULT_TURNS = (150, 300)


def turns_of(path: Path) -> Tuple[int, int]:
    """(the assistant turns, their cache-read tokens): a turn is one API message however many rows repeat it, a helper's rows are not the context's."""
    seen: dict = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return 0, 0
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        message = row.get("message") if isinstance(row, dict) else None
        if not isinstance(message, dict) or row.get("type") != "assistant" or row.get("isSidechain"):
            continue
        use = message.get("usage") or {}
        key = str(message.get("id") or row.get("uuid") or len(seen))
        seen[key] = max(seen.get(key, 0), int(use.get("cache_read_input_tokens") or 0))
    return len(seen), sum(seen.values())


def crossed(turns: int, thresholds: Iterable[int], said: Iterable[int] = ()) -> Optional[int]:
    """The highest threshold the turns have reached that has not been said yet, else None: one line per threshold, a jump past two says the higher and counts the lower said."""
    told = set(said)
    due = [t for t in thresholds if t <= turns and t not in told]
    return max(due) if due else None


def lower(threshold: int, thresholds: Iterable[int]) -> List[int]:
    """The thresholds up to and including this one, which a line for it settles."""
    return [t for t in thresholds if t <= threshold]


def line(turns: int, cache_read: int, threshold: int) -> str:
    return (f"context: {turns} turns in this context (past {threshold}), {cache_read:,} cache-read tokens so far; "
            "split now: report what is done, clear, and start the rest fresh")
