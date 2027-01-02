"""A plain git project's trunk tip checked against its landed change records and a person's accepted tips; an unknown tip stops writes (plain-git design item 9)."""

import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, NamedTuple, Optional, Set

from tasks import change_record as cr
from tasks import job_guard, stop_writes
from tasks.projects import ProjectError, load_project

COMMANDS = ("git-trunk-accept",)
FILE = "trunk_watch.json"
SITE = "trunk-watch"
UNSENT = "notify:"
RECORDED, UNKNOWN, UNREADABLE, BUSY = "recorded", "unknown", "unreadable", "busy"

Notify = Callable[[str, str], str]


class WatchError(cr.RecordError):
    """The watch's own file, a change record or the change folder cannot be read; the message names it."""


class Verdict(NamedTuple):
    kind: str
    tip: str
    text: str


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def state_path(records: Path, project: str) -> Path:
    return cr.folder(records, project) / FILE


def read_state(records: Path, project: str) -> dict:
    """{"accepted": [{tip, by, at, note}], "told": the unknown tip last told or ""}; empty only when the file is missing.
    A file that cannot be read or is of the wrong shape raises WatchError, so no accepted tip is lost by a write over it."""
    where = state_path(records, project)
    try:
        got = json.loads(where.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"accepted": [], "told": ""}
    except (OSError, ValueError) as exc:
        raise WatchError(f"{where} cannot be read ({exc}); left as it is") from None
    accepted = got.get("accepted") if isinstance(got, dict) else None
    if not isinstance(accepted, list) or not all(isinstance(a, dict) and cr.FULL_SHA.fullmatch(str(a.get("tip", "")))
                                                 for a in accepted) or not isinstance(got.get("told", ""), str):
        raise WatchError(f"{where} does not hold a trunk watch's accepted tips; left as it is")
    return {"accepted": accepted, "told": got.get("told", "")}


def _write_state(records: Path, project: str, state: dict) -> None:
    where = state_path(records, project)
    where.parent.mkdir(parents=True, exist_ok=True)
    part = where.with_name(f"{where.stem}.{os.getpid()}.tmp")
    part.write_text(json.dumps(state, indent=1), encoding="utf-8")
    os.replace(part, where)


def landed_commits(records: Path, project: str) -> Set[str]:
    """The commits change-land put on the trunk, from every landed record; WatchError for any record that cannot be read,
    since the one it hides may be the landing of the tip read."""
    try:
        numbers = cr.numbers(records, project)
    except OSError as exc:
        raise WatchError(f"the change folder {cr.folder(records, project)} cannot be read ({exc})") from None
    got = set()
    for number in numbers:
        try:
            rec = cr.read(records, project, number)
        except cr.RecordError as exc:
            raise WatchError(str(exc)) from None
        if rec["state"] == cr.LANDED:
            got.add(rec["landed"]["commit"])
    return got


def known_tips(records: Path, project: str) -> Set[str]:
    return landed_commits(records, project) | {a["tip"] for a in read_state(records, project)["accepted"]}


def stop(project: str, tip: str, trunk: str, stop_dir: Optional[Path]) -> None:
    """The project's switch on, its text naming the tip; an owner's switch already on is left with its own text."""
    if not stop_writes.project_set(project, stop_dir):
        stop_writes.set_switch(True, project=project, text=f"{SITE}: origin's {trunk} is at {tip}, which no landing "
                               "recorded and no person accepted", records=stop_dir)


def tell_once(records: Path, project: str, tip: str, state: dict, notify: Notify, text: str) -> None:
    """report_to told of the unknown tip once: the tip is kept as told only when the send went through."""
    if state["told"] == tip:
        return
    said = notify(f"{SITE}:{project}:unknown:{tip}", text)
    if not str(said or "").startswith(UNSENT):
        _write_state(records, project, {**state, "told": tip})


def read_tip(root: Path, trunk: str, run: Callable) -> str:
    """origin's trunk tip by one bounded ls-remote; WatchError when it cannot be read as one full commit id."""
    tip = cr.remote_head(root, trunk, run)
    if not tip:
        raise WatchError(f"cannot read origin's {trunk} as one commit")
    return tip


def _tell(notify: Notify, key: str, text: str) -> None:
    """An unreadable remote or record told once a day for as long as it lasts: the notifier sends a key once."""
    notify(f"{SITE}:{key}:{_now()[:10]}", text)


def watch(records: Path, project: str, root: Path, trunk: str, notify: Notify, run: Callable = subprocess.run,
          stop_dir: Optional[Path] = None) -> Verdict:
    """One pass over the plain git project's trunk, under the land queue's lock so a landing in progress is waited out; the
    verdict, and for an unknown tip the switch on and report_to told once."""
    try:
        with cr.locked(records, project):
            try:
                tip = read_tip(root, trunk, run)
            except WatchError as exc:
                text = f"{project}: the trunk watch {exc}, so the trunk is not known to be unchanged; a person checks the remote"
                _tell(notify, f"{project}:remote:{trunk}", text)
                return Verdict(UNREADABLE, "", text)
            try:
                known, state = known_tips(records, project), read_state(records, project)
            except WatchError as exc:
                text = (f"{project}: the trunk watch cannot tell whether origin's {trunk} at {tip} was landed: {exc}; "
                        "the trunk is not known to be unchanged, so a person fixes the record")
                _tell(notify, f"{project}:record:{exc}", text)
                return Verdict(UNREADABLE, tip, text)
            if tip in known:
                return Verdict(RECORDED, tip, f"{project}: origin's {trunk} is at {tip}, a recorded tip")
            text = (f"{project}: origin's {trunk} is at {tip}, which no landing recorded and no person accepted; "
                    f"stop-writes is on for {project}. A person checks the trunk, then accepts a tip they landed by hand "
                    f"with `python -m tasks git-trunk-accept --project {project} --tip {tip}` and turns writes back on")
            stop(project, tip, trunk, stop_dir)
            tell_once(records, project, tip, state, notify, text)
            return Verdict(UNKNOWN, tip, text)
    except TimeoutError:
        return Verdict(BUSY, "", f"{project}: the trunk watch waited for a landing in progress past the lock's wait; the "
                                 "next pass reads the trunk")


def accept(records: Path, project: str, tip: str, note: str = "") -> dict:
    """A person's acceptance of a trunk tip (the starting tip, or one they landed by hand); refused for a dispatcher job."""
    job_guard.refuse("a trunk tip's acceptance")
    cr.full_sha(tip, "--tip")
    with cr.locked(records, project):
        state = read_state(records, project)
        if any(a["tip"] == tip for a in state["accepted"]):
            return state
        state["accepted"].append({"tip": tip, "by": cr._person(), "at": _now(), "note": note})
        _write_state(records, project, state)
    return state


def add_parser(sub) -> None:
    p = sub.add_parser("git-trunk-accept", help="Accept a plain git project's trunk tip a person landed by hand (or the "
                                                "starting tip), so the trunk watch reads it as recorded")
    p.add_argument("--project", required=True)
    p.add_argument("--tip", required=True, help="the full 40-character commit id")
    p.add_argument("--note", default="", help="why the tip is accepted")


def command(board, args) -> int:
    """git-trunk-accept; 1 with the reason for a refusal."""
    records = board.dir.parent
    try:
        proj = load_project(args.project, board.projects_file)
        if proj.host.kind != "git":
            raise WatchError(f"project {proj.name} is a {proj.host.kind} project; its trunk is not watched")
        accept(records, proj.name, args.tip, args.note)
    except (cr.RecordError, job_guard.JobRefused, ProjectError, OSError) as exc:
        print(f"refused: {exc}")
        return 1
    print(f"{args.project}: trunk tip {args.tip} accepted; stop-writes stays as it is until a person turns it off")
    return 0


def pass_lines(cfg, notify: Notify, run: Callable = subprocess.run) -> List[str]:
    """The scheduled pass for a dispatch Config: nothing for a project that is not plain git (a GitHub one is never read)."""
    if cfg.host_kind != "git" or cfg.records is None:
        return []
    got = watch(cfg.records, cfg.project, cfg.repo, cfg.trunk, notify, run)
    return [] if got.kind == RECORDED else [got.text]
