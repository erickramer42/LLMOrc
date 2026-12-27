"""A late fact for a job that still runs: kept on its record, in the brief of its next round once."""

from typing import List

from tasks import dispatch_state
from tasks.dispatch_config import Config

TOLD = "A person added this while the last round ran:\n{notes}"


def add(cfg: Config, rec: dict, text: str) -> str:
    """The text kept with the running job's record, under the start lock so a close does not write over it; empty when the
    job is no longer running."""
    with dispatch_state.start_lock(cfg.state_dir):
        now = dispatch_state.on_disk(cfg.state_dir, rec) or rec
        if now["state"] != "running":
            return ""
        now["late_notes"] = [*now.get("late_notes", []), text.strip()]
        dispatch_state.write(cfg.state_dir, now)
        rec["late_notes"] = now["late_notes"]
    return f"{rec['item']}: still running, the note waits for its next round ({len(now['late_notes'])} pending)"


def brief(rec: dict) -> str:
    """What the round's brief says of the notes the earlier round held; empty when none."""
    notes: List[str] = rec.get("told_notes") or []
    return TOLD.format(notes="\n".join(f"- {n}" for n in notes)) if notes else ""


def pending(rec: dict) -> str:
    """The status suffix of a running job's waiting notes."""
    count = len(rec.get("late_notes") or [])
    return f"; {count} note{'s' if count != 1 else ''} pending for its next round" if count else ""
