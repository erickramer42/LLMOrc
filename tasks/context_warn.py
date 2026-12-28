"""The long-context warning: how many turns a context has run, how many cache-read tokens they read and how large its last message was, from a session transcript or a job's stream log, no model."""

import json
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

DEFAULT_TURNS = (150, 300)
DEFAULT_SIZES = (100_000, 160_000)
SIZE_KEY = "context_size_warn"


def _tokens(use: dict, key: str) -> int:
    value = use.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def message_size(use: dict) -> int:
    """One message's context: its own input, cache-creation and cache-read tokens."""
    return sum(_tokens(use, k) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))


def advance(path: Path, state: Optional[dict] = None) -> Tuple[int, int, dict]:
    """(turns, cache-read tokens, the state to hand back next time, whose "size" is the last message's context): reads only the complete lines appended since state's byte offset, and starts over when the file got shorter; a read that fails hands the given state back unchanged. A turn is one API message however many rows repeat it, a helper's rows are not the context's."""
    state = state if isinstance(state, dict) else {}
    seen = state.get("seen") if isinstance(state.get("seen"), dict) else {}
    offset = state.get("offset") if isinstance(state.get("offset"), int) else 0
    last = state.get("size") if isinstance(state.get("size"), int) else 0
    kept = (len(seen), sum(seen.values()), {"offset": offset, "seen": dict(seen), "size": last})
    try:
        size = path.stat().st_size
        if size < offset or offset < 0:
            seen, offset, last = {}, 0, 0
        with path.open("rb") as handle:
            handle.seek(offset)
            chunk = handle.read()
    except OSError:
        return kept  # trap: a failed read is not a fall in size; a reset here would say the size marks again
    end = chunk.rfind(b"\n") + 1  # trap: a half-written last line waits for the next call
    seen = dict(seen)
    for raw in chunk[:end].splitlines():
        try:
            row = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            continue
        message = row.get("message") if isinstance(row, dict) else None
        if not isinstance(message, dict) or row.get("type") != "assistant" or row.get("isSidechain"):
            continue
        use = message.get("usage") if isinstance(message.get("usage"), dict) else {}
        key = str(message.get("id") or row.get("uuid") or len(seen))
        seen[key] = max(seen.get(key, 0), _tokens(use, "cache_read_input_tokens"))
        last = message_size(use) or last
    return len(seen), sum(seen.values()), {"offset": offset + end, "seen": seen, "size": last}


def size_marks(profile: Optional[Path]) -> Tuple[int, ...]:
    """The context sizes, in tokens, at which an interactive session is told to write its notes and clear: the profile's lanes.json
    context_size_warn, a rising list of whole numbers or true for DEFAULT_SIZES; none when the profile, the file or the key is absent,
    or the key is false or []. Raises ValueError naming the fix for any other value."""
    if profile is None:
        return ()
    try:
        config = json.loads((Path(profile) / "lanes.json").read_text(encoding="utf-8"))
    except OSError:
        return ()
    if not isinstance(config, dict):
        raise ValueError("lanes.json is an object")
    found = config.get(SIZE_KEY, False)
    if found is True:
        return DEFAULT_SIZES
    if found is False:
        return ()
    if (not isinstance(found, list) or not all(isinstance(n, int) and not isinstance(n, bool) and n >= 1 for n in found)
            or found != sorted(set(found))):
        raise ValueError(f"lanes.json: {SIZE_KEY} takes true (marks {', '.join(str(n) for n in DEFAULT_SIZES)}), false, or a rising "
                         "list of context sizes in tokens, whole numbers 1 or more; [] turns it off")
    return tuple(found)


def size_due(size: int, marks: Iterable[int], said: Iterable[int] = ()) -> Tuple[Optional[int], List[int]]:
    """(the highest mark the size has reached that is not said yet, else None; the marks said after this call). A mark said
    that the size has fallen below again, as after a compaction, counts again."""
    marks = list(marks)
    kept = [m for m in said if m <= size]
    due = crossed(size, marks, kept)
    if due is not None:
        kept = sorted(set(kept) | set(lower(due, marks)))
    return due, sorted(set(kept))


def size_line(size: int, mark: int) -> str:
    return (f"context: {size:,} tokens in this context (past {mark:,}); write the notes and clear at the next idle point "
            "(a warning only: nothing is refused)")


def turns_of(path: Path) -> Tuple[int, int]:
    """(the assistant turns, their cache-read tokens) over the whole file."""
    turns, cache, _ = advance(path)
    return turns, cache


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
