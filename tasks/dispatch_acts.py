"""The pull request actions the dispatcher and pr-watch take under the user's own login, so a reader tells them from a person's."""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from tasks import dispatch_config
from tasks.dispatch_config import NoDispatch

FILE = "own-actions.jsonl"
ARM, DISARM, READY, CREATE, LABEL, CLOSE, EDIT = "arm", "disarm", "ready", "create", "label", "close", "edit"
ACTIONS = (ARM, DISARM, READY, CREATE, LABEL, CLOSE, EDIT)
SKEW_S = 300.0
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def path(state_dir: Path) -> Path:
    return Path(state_dir) / FILE


def record(state_dir: Path, number: int, head: Optional[str], action: str, now: Optional[datetime] = None) -> None:
    """Appends the action with its pull request, head and time; an OSError propagates, so the caller does not take an
    action it could not record."""
    when = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime(STAMP)
    target = path(state_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "a", encoding="utf-8", newline="\n") as out:
        out.write(json.dumps({"pr": int(number), "head": head, "action": action, "utc": when}) + "\n")


def read(state_dir: Path) -> List[dict]:
    """Every recorded action, oldest first; none for a missing file. ValueError for a line that is not a record, since a
    lost line would read an action of the dispatcher's as a person's."""
    where = path(state_dir)
    try:
        text = where.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            entry = None
        if (not isinstance(entry, dict) or not isinstance(entry.get("pr"), int) or entry.get("action") not in ACTIONS
                or not isinstance(entry.get("utc"), str)):
            raise ValueError(f"{where} line {n} is not an action record: fix or remove the line")
        out.append(entry)
    return out


def state_dir(project: str, projects_file: Optional[Path]) -> Optional[Path]:
    """The project's dispatcher state folder, or None for a project with no dispatch block; DispatchError for a block that
    does not load."""
    try:
        return dispatch_config.load(project, projects_file).state_dir
    except NoDispatch:
        return None


def _at(text: object) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def armed(records: List[dict], number: int) -> bool:
    """Whether the auto-merge on the pull request is the dispatcher's own: its newest arm or confirmed disarm on record is an
    arm. GitHub keeps one arm across pushes and names no time for it, so neither the head nor the time decides."""
    moves = [r for r in records if r["pr"] == number and r["action"] in (ARM, DISARM)]
    return bool(moves) and moves[-1]["action"] == ARM


def readied(records: List[dict], number: int, at: Optional[str]) -> bool:
    """Whether a ready event of the pull request is one on record: a recorded ready within SKEW_S of the event's time, or
    any recorded ready of it when the event names no readable time."""
    mine = [_at(r["utc"]) for r in records if r["pr"] == number and r["action"] == READY]
    when = _at(at) if at else None
    if when is None:
        return bool(mine)
    return any(t is None or abs((t - when).total_seconds()) <= SKEW_S for t in mine)


def opened(records: List[dict], number: int) -> bool:
    """Whether the dispatcher opened the pull request, so its author login is the dispatcher's, not a job agent's."""
    return any(r["pr"] == number and r["action"] == CREATE for r in records)
