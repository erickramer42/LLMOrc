"""dispatch.light_start (ADR-0216): which new jobs start light, and what their settings file then takes out of the first turn."""

import hashlib
from typing import Optional

from tasks.dispatch_config import Config

FIELD = "light_start"
SETTINGS = {"includeGitInstructions": False, "outputStyle": "default"}


def drawn(item: str, one_in: int) -> bool:
    """Whether the item is one of the `one_in`: the SHA-256 of `light-start:<item>` mod `one_in` is 0, so anyone can check
    the draw."""
    return int(hashlib.sha256(f"light-start:{item}".encode()).hexdigest(), 16) % one_in == 0


def arm(cfg: Config, rec: dict) -> Optional[bool]:
    """The job's arm, drawn into a new job's record (round 0) when the key is on and the record has none yet: True (light)
    or False (as before). A later round keeps the arm, or its absence, that dispatch_state.carry copied from the round
    before, so a lineage is never split when the key or one_in changes. None, and nothing written, with the key off. Under
    dispatch.run_in too: the clone's client is started with a settings file in the clone that holds SETTINGS
    (tasks/dispatch_clone_aids.py)."""
    key = getattr(cfg, FIELD, None)
    if FIELD not in rec and rec.get("round") == 0 and key is not None:
        rec[FIELD] = drawn(rec["item"], key.one_in)
    return rec.get(FIELD)


def settings(light: Optional[bool]) -> dict:
    """What the job's settings file gains in the light arm: the client's commit and pull request instructions and its git
    status snapshot left out (the brief and the deny hooks say how a job commits, pushes and opens its pull request) and the
    default output style over the user's; the hooks, the env and the permissions are not touched."""
    return dict(SETTINGS) if light else {}
