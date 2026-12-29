"""The hold every road that arms, merges or makes ready reads (ADR-0207): a pull request a person holds, and a sweep's pull request until a hand check is recorded at its head; files only."""

import json
import re
from pathlib import Path

from tasks import post_text, pr_hand_check

OPENING = re.compile(r"\s*(?:Scheduled|Nightly) sweep branch `")
SWEEP = "a sweep's pull request is held until a hand check is recorded at its head (pr-hand-check)"


def is_sweep(pull: dict) -> bool:
    """Whether the pull request's body opens as a sweep's does: `Scheduled sweep branch` (agent_tools sweeps) or `Nightly sweep
    branch` (a project's own sweep task), then the branch in backticks."""
    return bool(OPENING.match(str(pull.get("body") or "")))


def why(records: Path, repo: str, project: str, pull: dict) -> str:
    """Why no road may arm, merge or make the pull request ready now, or "" when none holds it. A hold a person set
    (pr-hold, a label, a held text) is read from the holds file now, not from the start of a pass, so one set meanwhile
    stops the road; a holds file that cannot be read holds every pull request. A sweep's pull request holds until
    pr_hand_check.recorded finds a hand check at the head it has now, so a new head holds again."""
    path = records / post_text.HOLDS
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        said = str(data.get(project, {}).get(str(pull["number"])) or "")
    except (OSError, ValueError, AttributeError) as exc:
        return f"held: {post_text.HOLDS} cannot be read ({type(exc).__name__}), so no pull request is armed or merged"
    if said:
        return f"held: {said}"
    if is_sweep(pull) and not pr_hand_check.recorded(records, repo, pull["number"], pull["head"]):
        return f"held: {SWEEP}"
    return ""
