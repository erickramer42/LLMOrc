"""The pull request actions the dispatcher and pr-watch take under the user's own login, so a reader tells them from a person's."""

import contextlib
import json
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional

from tasks import dispatch_config, pool_live
from tasks.dispatch_config import NoDispatch

FILE = "own-actions.jsonl"
LOCK = "own-actions.lock"
ARM, DISARM, VOID, READY, CREATE, LABEL, CLOSE, EDIT = "arm", "disarm", "void", "ready", "create", "label", "close", "edit"
BEGIN, CONFIRM = "begin", "confirm"
ACTIONS = (ARM, DISARM, VOID, READY, CREATE, LABEL, CLOSE, EDIT, BEGIN, CONFIRM)
SKEW_S = 300.0
LOCK_WAIT_S = 10.0
STAMP = "%Y-%m-%dT%H:%M:%SZ"
OURS, UNKNOWN = "dispatcher", "unknown"
PR_FIELD = re.compile(r'"pr"\s*:\s*(\d+)')
ID = re.compile(r"[0-9a-f]{16}")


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


def _line(number: int, head: Optional[str], action: str, when: datetime, ref: Optional[str],
          at: Optional[str] = None) -> dict:
    entry = {"pr": int(number), "head": head, "action": action, "utc": when.astimezone(timezone.utc).strftime(STAMP),
             "id": secrets.token_hex(8)}
    if ref is not None:
        entry["ref"] = ref
    if at is not None:
        entry["at"] = at
    return entry


def record(state_dir: Path, number: int, head: Optional[str], action: str, now: Optional[datetime] = None,
           ref: Optional[str] = None, at: Optional[str] = None) -> str:
    """Appends the action with its pull request, head and time under the record's lock, a begin line first when the record
    is new; the line's id, which a disarm, void or confirm names as ref. A confirm's at is GitHub's arm time, read back
    after the arm it names. An OSError propagates, so the caller does not take an action it could not record."""
    when = now or datetime.now(timezone.utc)
    entry = _line(number, head, action, when, ref, at)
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
          and entry.get("action") in ACTIONS and isinstance(entry.get("utc"), str) and _at(entry["utc"]) is not None
          and isinstance(entry.get("id"), str) and ID.fullmatch(entry["id"]) is not None
          and (entry["action"] != CONFIRM or (isinstance(entry.get("ref"), str) and _at(entry.get("at")) is not None)))
    return entry if ok else None


def read(state_dir: Path) -> Acts:
    """Every readable action, oldest first. A line that is not a record is skipped and counted against the pull request it
    names, or against every one when it names none or is not UTF-8. since is the time of the begin line only when it is
    the first record and the only begin, so a record with none there or a begin written later reads as unknown.
    FileNotFoundError for a missing record, which reads as unknown."""
    good, bad, bad_any = [], set(), False
    for raw in path(state_dir).read_bytes().split(b"\n"):
        try:
            line = raw.decode("utf-8")
        except UnicodeDecodeError:
            bad_any = True
            continue
        if not line.strip():
            continue
        entry = _entry(line)
        if entry is not None:
            good.append(entry)
            continue
        named = {int(n) for n in PR_FIELD.findall(line)}
        bad.update(named)
        bad_any = bad_any or not named
    begins = [i for i, e in enumerate(good) if e["action"] == BEGIN]
    since = _at(good[0]["utc"]) if begins == [0] else None
    return Acts([e for e in good if e["action"] != BEGIN], bad, bad_any, since)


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


def confirmed(acts: List[dict], number: int) -> Optional[Dict[str, datetime]]:
    """GitHub's arm time read back after each of the pull request's recorded arms that has one, by arm id; None when the
    confirms disagree with the record: one naming no recorded arm of the pull request, two times for one arm, or a
    confirmed arm also recorded void. A stale read-back leaves its arm unconfirmed: a time more than SKEW_S before the
    arm's line, or one an earlier arm was confirmed at with a disarm between them."""
    mine = [r for r in acts if r["pr"] == number]
    arms = {r.get("id"): i for i, r in enumerate(mine) if r["action"] == ARM}
    voided = {r.get("ref") for r in mine if r["action"] == VOID}
    times: Dict[str, datetime] = {}
    for r in mine:
        if r["action"] != CONFIRM:
            continue
        at = _at(r["at"])
        if r["ref"] not in arms or r["ref"] in voided or times.setdefault(r["ref"], at) != at:
            return None
    disarms = [i for i, r in enumerate(mine) if r["action"] == DISARM]
    good: Dict[str, datetime] = {}
    for ref in sorted(times, key=arms.get):
        at, place = times[ref], arms[ref]
        repeated = any(t == at and any(arms[earlier] < d < place for d in disarms) for earlier, t in good.items())
        if (_at(mine[place]["utc"]) - at).total_seconds() <= SKEW_S and not repeated:
            good[ref] = at
    return good


def _standing(acts: List[dict], number: int, times: Dict[str, datetime]) -> bool:
    """Whether a confirmed arm of the pull request has no disarm or void line of it after it, so it may still stand."""
    mine = [r for r in acts if r["pr"] == number]
    ends = [i for i, r in enumerate(mine) if r["action"] in (DISARM, VOID)]
    return any(r["action"] == ARM and r.get("id") in times and not any(e > i for e in ends) for i, r in enumerate(mine))


def who_armed(acts: Acts, number: int, enabled_at: Optional[str] = None) -> str:
    """OURS when the pull request's auto-merge is the dispatcher's own arm, UNKNOWN when the record cannot say, "" when it
    is a person's. Only positive, consistent evidence reads as a person's: GitHub's arm time, a record begun more than
    SKEW_S before it, and every recorded arm of the pull request accounted for. An arm time equal to one read back after
    a recorded arm is the dispatcher's. It is unknown with no arm time, with confirms that disagree with the record, with a
    live arm that has no read-back time (gh failed or timed out and so did the read-back, or the read-back was stale), and
    within SKEW_S of a voided arm with none, measured from the arm line and from its void line; so an arm by hand within
    SKEW_S of a failed dispatcher arm, or at any time after an unconfirmed live one, is unknown, never the owner's. An arm
    time unlike that of a confirmed arm with no disarm or void after it is unknown too, so an owner's re-arm over a
    standing dispatcher arm fails closed."""
    if acts.unreadable(number):
        return UNKNOWN
    when = _at(enabled_at) if enabled_at else None
    times = confirmed(acts, number)
    if when is None or times is None:
        return UNKNOWN
    if when in times.values():
        return OURS
    if acts.since is None or (when - acts.since).total_seconds() <= SKEW_S or _standing(acts, number, times):
        return UNKNOWN
    live = {r.get("id") for r in live_arms(acts, number)}
    for r in acts:
        if r["pr"] != number or r["action"] != ARM or r.get("id") in times:
            continue
        marks = [r] + [v for v in acts if v["pr"] == number and v["action"] == VOID and v.get("ref") == r.get("id")]
        if r.get("id") in live or any(abs((_at(m["utc"]) - when).total_seconds()) <= SKEW_S for m in marks):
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
