"""dispatch.multi_read (ADR-0219): which new jobs get the one-call search and read command named in their brief and the hint after a run of single search or read turns."""

import hashlib
from typing import Optional

from agent_tools import where_multi
from tasks import job_guard
from tasks.dispatch_config import Config

FIELD = "multi_read"
ENV = job_guard.MULTI_READ_ENV
NOTE = ("To search or read in one call, run `{python} {root}/agent_tools where [<symbol> ...] --grep <regex> [--grep <regex> ...] "
        "--read <path>:<first>-<last> [--read <path> ...]`: it prints each symbol's definitions, callers and tests, read at HEAD, "
        "and each search's matching lines (`--in <path>` limits the searches) and each file range from your working tree, in at most {cap} lines "
        "(`--cap <n>` changes that), and names what it cut. Use it in place of a run of single searches and reads.")


def drawn(item: str, one_in: int) -> bool:
    """Whether the item is one of the `one_in`: the SHA-256 of `multi-read:<item>` mod `one_in` is 0, so anyone can check
    the draw, and it does not follow dispatch.light_start's draw."""
    return int(hashlib.sha256(f"multi-read:{item}".encode()).hexdigest(), 16) % one_in == 0


def arm(cfg: Config, rec: dict) -> Optional[bool]:
    """The job's arm, drawn into a new job's record (round 0) when the key is on and the record has none yet: True (the
    command in the brief and the hint) or False (as before). A later round keeps the arm, or its absence, that
    dispatch_state.carry copied from the round before, so a lineage is never split when the key or one_in changes. None, and
    nothing written, with the key off. Under dispatch.run_in too: the clone gets the command and the hint's hook
    (tasks/dispatch_clone_aids.py)."""
    key = getattr(cfg, FIELD, None)
    if FIELD not in rec and rec.get("round") == 0 and key is not None:
        rec[FIELD] = drawn(rec["item"], key.one_in)
    return rec.get(FIELD)


def env(armed: Optional[bool]) -> dict:
    """What the job's settings env gains in the armed arm: the switch the hint hook reads."""
    return {ENV: "1"} if armed else {}


def note(rec: dict, root: str, python: str = "python") -> str:
    """The brief's line naming the command run by `python` (a run_in clone's python3), for an armed job; none for any other."""
    return NOTE.format(python=python, root=root, cap=where_multi.DEFAULT_CAP) if rec.get(FIELD) else ""
