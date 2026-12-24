"""The pull request actions the dispatcher and pr-watch take under the user's own login, so a reader tells them from a person's."""

import contextlib
import json
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator, List, Optional

from tasks import dispatch_config, pool_live
from tasks.dispatch_config import NoDispatch

FILE = "own-actions.jsonl"
LOCK = "own-actions.lock"
ARM, DISARM, VOID, READY, CREATE, LABEL, CLOSE, EDIT = "arm", "disarm", "void", "ready", "create", "label", "close", "edit"
BEGIN = "begin"
ACTIONS = (ARM, DISARM, VOID, READY, CREATE, LABEL, CLOSE, EDIT, BEGIN)
SKEW_S = 300.0
LOCK_WAIT_S = 10.0
STAMP = "%Y-%m-%dT%H:%M:%SZ"
OURS, UNKNOWN = "dispatcher", "unknown"
PR_FIELD = re.compile(r'"pr"\s*:\s*(\d+)')


class Acts(list):
    """The readable records, oldest first; bad holds the pull requests an unreadable line names, and bad_any says a line
    names none, so it could be any pull request's. since is when the record began: an arm before it is not covered."""

    def __init__(self, records: Iterable[dict] = (), bad: Iterable[int] = (), bad_any: bool = False,
                 since: Optional[datetime] = None):
        super().__init__(records)
        self.bad, self.bad_any, self.since = set(bad), bad_any, since

    def unreadable(self, number: int) -> bool:
        return self.bad_any or number in self.bad


def path(state_dir: Path) -> Path:
    return Path(state_dir) / FILE


@contextlib.contextmanager
def _locked(state_dir: Path) -> Iterator[None]:
    deadline = time.monotonic() + LOCK_WAIT_S
    Path(state_dir).mkdir(parents=True, exist_ok=True)
    with open(Path(state_dir) / LOCK, "a+", encoding="utf-8") as handle:
        while True:
            try:
                pool_live.flock(handle, True)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
        try:
            yield
        finally:
            pool_live.flock(handle, False)


def _line(number: int, head: Optional[str], action: str, when: datetime, ref: Optional[str]) -> dict:
    entry = {"pr": int(number), "head": head, "action": action, "utc": when.astimezone(timezone.utc).strftime(STAMP),
             "id": secrets.token_hex(8)}
    if ref is not None:
        entry["ref"] = ref
    return entry


def record(state_dir: Path, number: int, head: Optional[str], action: str, now: Optional[datetime] = None,
           ref: Optional[str] = None) -> str:
    """Appends the action with its pull request, head and time under the record's lock, a begin line first when the record
    is new; the line's id, which a disarm or void names as ref. An OSError propagates, so the caller does not take an
    action it could not record."""
    when = now or datetime.now(timezone.utc)
    entry = _line(number, head, action, when, ref)
    with _locked(state_dir):
        target = path(state_dir)
        lines = [] if target.is_file() else [_line(0, None, BEGIN, when, None)]
        with open(target, "a", encoding="utf-8", newline="\n") as out:
            out.write("".join(json.dumps(e) + "\n" for e in [*lines, entry]))
    return entry["id"]


def begin(state_dir: Path) -> None:
    """Starts the record with a begin line when it does not exist, so a missing one reads as unknown, never as empty."""
    with _locked(state_dir):
        if not path(state_dir).is_file():
            with open(path(state_dir), "a", encoding="utf-8", newline="\n") as out:
                out.write(json.dumps(_line(0, None, BEGIN, datetime.now(timezone.utc), None)) + "\n")


def _entry(line: str) -> Optional[dict]:
    try:
        entry = json.loads(line)
    except ValueError:
        return None
    ok = (isinstance(entry, dict) and isinstance(entry.get("pr"), int) and not isinstance(entry.get("pr"), bool)
          and entry.get("action") in ACTIONS and isinstance(entry.get("utc"), str) and _at(entry["utc"]) is not None)
    return entry if ok else None


def read(state_dir: Path) -> Acts:
    """Every readable action, oldest first. A line that is not a record is skipped and counted against the pull request it
    names, or against every one when it names none. FileNotFoundError for a missing record, which reads as unknown."""
    text = path(state_dir).read_text(encoding="utf-8")
    good, bad, bad_any = [], set(), False
    for line in text.splitlines():
        if not line.strip():
            continue
        entry = _entry(line)
        if entry is not None:
            good.append(entry)
            continue
        named = PR_FIELD.findall(line)
        bad.update(int(n) for n in named)
        bad_any = bad_any or not named
    starts = [_at(e["utc"]) for e in good if e["action"] == BEGIN] or [_at(e["utc"]) for e in good[:1]]
    return Acts([e for e in good if e["action"] != BEGIN], bad, bad_any, starts[-1] if starts else None)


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


def live_arms(acts: List[dict], number: int) -> List[dict]:
    """The pull request's recorded arms that no void names, oldest first."""
    voided = {r.get("ref") for r in acts if r["pr"] == number and r["action"] == VOID}
    return [r for r in acts if r["pr"] == number and r["action"] == ARM and r.get("id") not in voided]


def _moved_last(acts: List[dict], number: int) -> bool:
    """With no arm time from GitHub: whether the newest of the live arms and the disarms that name the arm before them, at
    its head, is an arm. A disarm line naming no recorded arm does not count, so a written line cannot unmark an arm."""
    live = {r.get("id") for r in live_arms(acts, number)}
    last = None
    for r in acts:
        if r["pr"] != number:
            continue
        if r["action"] == ARM and r.get("id") in live:
            last = r
        elif r["action"] == DISARM and last is not None and r.get("ref") == last.get("id") and r.get("head") == last.get("head"):
            last = None
    return last is not None


def who_armed(acts: Acts, number: int, enabled_at: Optional[str] = None) -> str:
    """OURS when the pull request's auto-merge is the dispatcher's own arm, UNKNOWN when the record cannot say, "" when it
    is not the dispatcher's. With GitHub's arm time, a live arm on record within SKEW_S of it is the dispatcher's, and an
    arm from before the record began is unknown; disarms do not decide, so an arm by hand after a disarm or a failed arm
    is never the dispatcher's. With no arm time, the newest recorded move decides."""
    if acts.unreadable(number):
        return UNKNOWN
    when = _at(enabled_at) if enabled_at else None
    if when is None:
        return OURS if _moved_last(acts, number) else ""
    for r in live_arms(acts, number):
        if abs((_at(r["utc"]) - when).total_seconds()) <= SKEW_S:
            return OURS
    if acts.since is None or (acts.since - when).total_seconds() > SKEW_S:
        return UNKNOWN
    return ""


def readied(records: List[dict], number: int, at: Optional[str]) -> bool:
    """Whether a ready event of the pull request is one on record: a recorded ready within SKEW_S of the event's time, or
    any recorded ready of it when the event names no readable time."""
    mine = [_at(r["utc"]) for r in records if r["pr"] == number and r["action"] == READY]
    when = _at(at) if at else None
    if when is None:
        return bool(mine)
    return any(t is not None and abs((t - when).total_seconds()) <= SKEW_S for t in mine)


def opened(records: List[dict], number: int) -> bool:
    """Whether the dispatcher opened the pull request, so its author login is the dispatcher's, not a job agent's."""
    return any(r["pr"] == number and r["action"] == CREATE for r in records)
