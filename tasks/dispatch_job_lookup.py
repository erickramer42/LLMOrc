"""dispatch.job_lookup (ADR-0220): which new jobs get, in their brief, the files and symbols their item names, looked up with `where`'s index at the job's base commit before the client starts."""

import hashlib
from pathlib import Path
from typing import Optional

from agent_tools import where_pack
from tasks.dispatch_config import Config

FIELD = "job_lookup"
STATS = "job_lookup_pack"


def drawn(item: str, one_in: int) -> bool:
    """Whether the item is one of the `one_in`: the SHA-256 of `job-lookup:<item>` mod `one_in` is 0, a draw of its own,
    not dispatch.light_start's or dispatch.multi_read's."""
    return int(hashlib.sha256(f"job-lookup:{item}".encode()).hexdigest(), 16) % one_in == 0


def arm(cfg: Config, rec: dict) -> Optional[bool]:
    """The job's arm, drawn into a new job's record (round 0) when the key is on and the record has none yet; a later round
    keeps the arm, or its absence, that dispatch_state.carry copied. None, and nothing written, with the key off. Under
    dispatch.run_in too: the pack is read on the host, in the host tree at the job's start head, and ends the relay's brief."""
    key = getattr(cfg, FIELD, None)
    if FIELD not in rec and rec.get("round") == 0 and key is not None:
        rec[FIELD] = drawn(rec["item"], key.one_in)
    return rec.get(FIELD)


def note(rec: dict, tree: Path) -> str:
    """The pack for an armed task round, read at the worktree's HEAD (a new job's base commit), its counts kept in the record
    under STATS; empty for a fix round, an unarmed job, an item that names nothing that resolves, or any error in the lookup,
    a tree git cannot read or a bug in where_pack alike, whose type and text go under STATS (the job starts as it would
    without the key: the lookup is optional and must not fail the round)."""
    if not rec.get(FIELD) or rec.get("kind") == "fix" or not rec.get("text"):
        return ""
    try:
        pack = where_pack.build(str(tree), rec["text"])
    except Exception as exc:  # noqa: BLE001 - any lookup error leaves the job without a pack, never fails the round
        rec[STATS] = {"error": f"{type(exc).__name__}: {exc}"[:200]}
        return ""
    rec[STATS] = pack.stats()
    return pack.text()
