"""PostToolUse hook: one line to a session whose context has run past a turn threshold, once per threshold, read from the transcript with no model."""

import json
import re
import sys
import tempfile
from pathlib import Path
from typing import List

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin.hooks import common  # noqa: E402
from tasks import context_warn  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402


def marker(data: dict) -> Path:
    raw = common.text(data.get("session_id")) or Path(common.text(data.get("transcript_path"))).stem
    return Path(tempfile.gettempdir()) / f"context_warn-{re.sub(r'[^A-Za-z0-9_-]', '', raw)}.json"


def state_of(path: Path) -> dict:
    """The marker: the thresholds said, and the byte offset and per-message cache reads read so far (an old bare list is the said part)."""
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if isinstance(found, list):
        found = {"said": found}
    return found if isinstance(found, dict) else {}


def said_of(state: dict) -> List[int]:
    said = state.get("said")
    return [n for n in said if isinstance(n, int)] if isinstance(said, list) else []


def main(argv=None) -> int:
    ns = common.parse(argv)
    data = common.stdin_json()
    transcript = common.text(data.get("transcript_path"))
    if not transcript:
        return 0
    try:
        rule = common.load(ns)
    except ProjectError:
        return 0
    if not rule.context_warn:
        return 0
    done = marker(data)
    state = state_of(done)
    said = said_of(state)
    turns, cache_read, read = context_warn.advance(Path(transcript), state)
    due = context_warn.crossed(turns, rule.context_warn, said)
    if due is not None:
        said = sorted(set(said) | set(context_warn.lower(due, rule.context_warn)))
    fresh = {"said": said, **read}
    if due is not None or fresh != state:
        try:
            done.write_text(json.dumps(fresh), encoding="utf-8")
        except OSError:
            if due is not None:
                return 0  # trap: a line that cannot be marked said would repeat on every call
    if due is None:
        return 0
    text = context_warn.line(turns, cache_read, due)
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
