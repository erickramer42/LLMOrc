"""The owner's switch that skips precheck's build and test steps until a set time: one state file in the git common directory, set only from a console, read fail closed."""

import json
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, NamedTuple, Optional

from agent_tools import precheck

FILE = "precheck-owner-skip.json"
CLOCK = re.compile(r"^(\d{1,2}):(\d{2})$")
CONFIRM = "yes"
NAME = "owner-skip"


class SkipError(Exception):
    """A switch that cannot be set or cleared; the message says why."""


class Skip(NamedTuple):
    until: datetime
    why: str


def console() -> bool:
    """Whether stdin is a terminal a person types at; on Windows a console handle, since NUL also reads as a tty."""
    try:
        if not sys.stdin or not sys.stdin.isatty():
            return False
        if os.name != "nt":
            return True
        import ctypes
        import msvcrt
        mode = ctypes.c_uint32()
        return bool(ctypes.windll.kernel32.GetConsoleMode(msvcrt.get_osfhandle(sys.stdin.fileno()), ctypes.byref(mode)))
    except (OSError, ValueError, AttributeError):
        return False


def common_dir(repo: str, run: precheck.Runner = precheck.run_process) -> Path:
    code, out = run(["git", "--no-optional-locks", "-C", repo, "rev-parse", "--path-format=absolute",
                     "--git-common-dir"], repo, None)
    if code != 0 or not out.strip():
        raise SkipError(f"{repo} is not a git repository: pass the project's checkout with --repo")
    return Path(out.strip())


def path(common: Path) -> Path:
    return Path(common) / FILE


def until_time(text: str, now: datetime) -> datetime:
    """The expiry HH:MM (its next time after now, local) or an ISO time (local when it names no offset) means."""
    match = CLOCK.match(text.strip())
    try:
        if match:
            when = now.replace(hour=int(match.group(1)), minute=int(match.group(2)), second=0, microsecond=0)
            when = when if when > now else when + timedelta(days=1)
        else:
            when = datetime.fromisoformat(text.strip())
            when = when if when.tzinfo else when.astimezone()
    except ValueError:
        raise SkipError(f"--owner-skip takes HH:MM or an ISO time, not {text!r}") from None
    if when <= now:
        raise SkipError(f"{when.isoformat(timespec='minutes')} is not after now: name a later time")
    return when


def read(common: Path, now: datetime) -> Optional[Skip]:
    """The live switch; None when the file is missing, unreadable, malformed, off or past its expiry."""
    try:
        data = json.loads(path(common).read_text(encoding="utf-8"))
        until = datetime.fromisoformat(data["until"])
        why = data["why"]
    except (OSError, ValueError, TypeError, KeyError):
        return None
    if data.get("on") is not True or until.tzinfo is None or not isinstance(why, str) or not why.strip():
        return None
    return Skip(until, why.strip()) if now < until else None


def read_repo(repo: str, now: Optional[datetime] = None) -> Optional[Skip]:
    try:
        return read(common_dir(repo), now or datetime.now().astimezone())
    except (SkipError, OSError):
        return None


def note(skip: Skip) -> precheck.Result:
    """The line every precheck run prints while the switch holds; 'not checked' keeps the pass store from storing it."""
    return precheck.Result(NAME, "note", [f"build and test steps not checked: the owner skipped them until "
                                          f"{skip.until.isoformat(timespec='minutes')} ({skip.why}); CI is the gate"])


def set_skip(common: Path, until: datetime, why: str, now: datetime, tty: bool,
             ask: Callable[[str], str] = input) -> Skip:
    """Writes the switch after a typed yes on a console; refused without a console, a why, or a later expiry."""
    if not tty:
        raise SkipError("--owner-skip needs a person at a console: stdin is not a terminal, so nothing was set")
    if not why.strip():
        raise SkipError("--owner-skip needs --why with a reason")
    if until <= now:
        raise SkipError("the expiry is not after now: name a later time")
    shown = until.isoformat(timespec="minutes")
    try:
        answer = ask(f"skip the local build and test steps of every push until {shown} ({why.strip()})? type yes: ")
    except EOFError:
        answer = ""
    if answer.strip() != CONFIRM:
        raise SkipError("not confirmed: nothing was set")
    body = {"on": True, "until": until.isoformat(timespec="seconds"), "why": why.strip(),
            "set": now.isoformat(timespec="seconds")}
    _write(path(common), json.dumps(body, indent=2) + "\n")
    return Skip(until, why.strip())


def clear(common: Path) -> bool:
    """Removes the switch; True when there was one."""
    target = path(common)
    try:
        target.unlink()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise SkipError(f"cannot remove {target}: {exc}") from None
    return True


def _write(target: Path, text: str) -> None:
    try:
        handle, temp = tempfile.mkstemp(dir=target.parent, prefix=".tmp.")
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(temp, target)
    except OSError as exc:
        raise SkipError(f"cannot write {target}: {exc}") from None


def command(repo: str, until: Optional[str], why: str, cleared: bool, now: Optional[datetime] = None,
            tty: Optional[bool] = None, ask: Callable[[str], str] = input) -> int:
    """precheck --owner-skip and --owner-skip-clear: 0 done, 1 refused."""
    now = now or datetime.now().astimezone()
    try:
        common = common_dir(repo)
        if cleared:
            print(f"owner skip cleared: {path(common)}" if clear(common) else "no owner skip was set")
            return 0
        tty = console() if tty is None else tty
        skip = set_skip(common, until_time(until or "", now), why, now, tty, ask)
    except (SkipError, OSError) as exc:
        print(f"owner skip refused: {exc}", file=sys.stderr)
        return 1
    print(f"owner skip set in {path(common)}: {note(skip).detail[0]}")
    return 0
