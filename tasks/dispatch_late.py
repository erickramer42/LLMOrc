"""A note that waits for a round: a running job's late fact, or a note whose fix round the start gate refused (KEPT, and FIRST for a first start's failing jobs)."""

import re
from typing import Callable, List, Optional

from tasks import dispatch_state
from tasks.dispatch_config import Config

KEPT = "fix_due_note"
FIRST = "fix_due_first"
GATED = "kept, fill starts it when the gate opens"
WAITS = "the note waits for its next round"
STARTED = re.compile(r"\bfix job \d+ for #\d+ started")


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
    return f"{rec['item']}: still running, {WAITS} ({len(now['late_notes'])} pending)"


def pending(rec: dict) -> str:
    """The status suffix of a running job's waiting notes, or of a fix round the start gate refused, with its kept note."""
    count = len(rec.get("late_notes") or [])
    out = f"; {count} note{'s' if count != 1 else ''} pending for its next round" if count else ""
    if rec.get("fix_due"):
        kept = rec.get(KEPT) or {}
        n = kept.get("notes", 0)
        out += f"; its fix round waits for the start gate: {rec['fix_due']}" + (
            f", with {n} kept note{'s' if n != 1 else ''}" + (f" on {', '.join(kept['only'])}" if kept.get("only") else "")
            + (f" from the {kept['by']}" if kept.get("by") else "") if kept else "")
    return out


def taken(said: str) -> bool:
    """Whether `dispatch fix --note` took the note: a round started on it, the start gate kept it, or a running job holds it."""
    return bool(STARTED.search(said)) or GATED in said or WAITS in said


def gated(rec: dict, extra: Optional[dict]) -> Optional[dict]:
    """The round's extra (only, note, by): the note kept on the record (KEPT) with this call's added after it, never written
    over it; this call's alone when none is kept. Notes join with a blank line and the --only items join; `by` (the
    pre-read) stays only when every note was its, and `asked` when any was a person's `dispatch fix`."""
    old = rec.get(KEPT)
    if not old:
        return extra
    if not extra:
        return {"only": list(old["only"]), "note": old["note"], "notes": old["notes"], "asked": old.get("asked", False),
                **({"by": old["by"]} if old.get("by") else {})}
    by = old.get("by") if old.get("by") and old.get("by") == extra.get("by") else None
    return {"only": [*old["only"], *(n for n in extra["only"] if n not in old["only"])],
            "note": "\n\n".join(n for n in (old["note"], extra["note"]) if n), "notes": old["notes"] + 1,
            "asked": old.get("asked", False), **({"by": by} if by else {})}


def keep(rec: dict, extra: dict, asked: bool) -> None:
    """The round's note, items and who asked put on the record beside `fix_due` (KEPT); the caller writes it."""
    rec[KEPT] = {"note": extra["note"], "only": list(extra["only"]), "notes": extra.get("notes", 1),
                 "asked": bool(asked or extra.get("asked")), **({"by": extra["by"]} if extra.get("by") else {})}


def due_taken(cfg: Config, rec: dict, problem: str, first: Optional[List[dict]]) -> dict:
    """The round's held start (what the gate kept: the problem due, asked or not, the first failures) as `due`, taken off the
    record, which is written back when it held one."""
    due = {k: rec[k] for k in ("fix_due", "fix_due_asked", FIRST) if k in rec}
    if not due.get("fix_due"):
        due["fix_due"] = problem
    if first is not None:
        due.setdefault(FIRST, first)
    if rec.pop("fix_due", None) is not None or rec.pop(KEPT, None) is not None:
        rec.pop("fix_due_asked", None)
        rec.pop(FIRST, None)
        rec.pop(KEPT, None)
        dispatch_state.write(cfg.state_dir, rec)
    return due


def stale(records: List[dict]) -> List[tuple]:
    """Each record with a kept note that no round will start, and why: its pull request merged or closed (or the job was
    dropped), or a newer round of the item started meanwhile without it."""
    latest = {id(r) for r in dispatch_state.latest_per_item(records)}
    out = []
    for r in records:
        if not r.get(KEPT):
            continue
        if r["state"] in ("merged", "closed", "dropped"):
            out.append((r, f"its pull request #{r.get('pr')} is {r['state']}" if r["state"] != "dropped" else "its job was dropped"))
        elif id(r) not in latest:
            newer = dispatch_state.latest(records, r["item"])
            out.append((r, f"round {newer['round']} of {r['item']} started meanwhile without it"))
    return out


def drop(cfg: Config, rec: dict, why: str, notify: Callable[[str, str], object]) -> str:
    """The kept note and its fix round taken off the record, written, and report_to told once; the line that says so."""
    kept = rec.pop(KEPT, None) or {}
    for mark in ("fix_due", "fix_due_asked", FIRST):
        rec.pop(mark, None)
    dispatch_state.write(cfg.state_dir, rec)
    n = kept.get("notes", 1)
    line = (f"#{rec.get('pr')}: {n} note{'s' if n != 1 else ''} kept for a fix round the start gate refused "
            f"{'are' if n != 1 else 'is'} dropped, no round starts: {why}")
    notify(f"dispatch:{rec['item']}:{rec['round']}:kept-note-dropped", f"{rec['item']} {line}")
    return line
