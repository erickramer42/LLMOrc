"""Holds a project's tribunal worker task off while a measurement has the GPU and restores it on any exit (ADR-0088); the task's name is project config."""

import contextlib
import csv
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable, Iterator, Optional

from agent_tools import schedule_os
from tasks import profile_pin

ENV = "LLMORCH_TAKE_GPU"
KEY = "tribunal_task"
TIMEOUT_S = 60
WINDOWS = os.name == "nt"
PROJECTS_FILE = Path(__file__).resolve().parent.parent / "projects.json"


def task_name(project: str, path: Optional[Path] = None) -> Optional[str]:
    """The project's tribunal_task in projects.json, or None."""
    path = Path(path or os.environ.get("LLMORCH_PROJECTS_FILE") or PROJECTS_FILE)
    try:
        name = json.loads(profile_pin.read_path(path).read_text(encoding="utf-8"))["projects"][project].get(KEY)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return name.strip() if isinstance(name, str) and name.strip() else None


def _schtasks(run: Callable, name: str, *verb: str) -> tuple:
    try:
        done = run(["schtasks", *verb[:1], "/TN", name, *verb[1:]], capture_output=True, text=True, timeout=TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, type(exc).__name__
    return done.returncode == 0, (done.stdout if done.returncode == 0 else done.stderr or done.stdout).strip()[:200]


def _is_disabled(listing: str) -> bool:
    rows = list(csv.reader(io.StringIO(listing)))
    return bool(rows and rows[0] and rows[0][-1].strip().lower() == "disabled")


def _say(text: str) -> None:
    print("gpu-hold: " + text, file=sys.stderr)


def _posix_hold(scheduler: schedule_os.Scheduler, name: str) -> bool:
    try:
        if not scheduler.tasks().get(name, False):
            _say(f"scheduled job {name!r} is disabled or not registered; left alone")
            return False
        scheduler.set_enabled(name, False)
    except schedule_os.ScheduleError as exc:
        _say(f"could not disable scheduled job {name!r} ({exc}); nothing held")
        return False
    return True


def _posix_release(scheduler: schedule_os.Scheduler, name: str) -> None:
    try:
        scheduler.set_enabled(name, True)
        scheduler.rerun(name)
    except schedule_os.ScheduleError as exc:
        return _say(f"scheduled job {name!r} NOT restored ({exc}); enable it and run it by hand")
    _say(f"scheduled job {name!r} enabled and started")


@contextlib.contextmanager
def hold(project: Optional[str], run: Optional[Callable] = None, path: Optional[Path] = None,
         scheduler: Optional[schedule_os.Scheduler] = None) -> Iterator[None]:
    """Disables the project's tribunal task for the block; at exit, on success, error or Ctrl-C, enables and starts it and logs one line. A task already disabled is left alone. Off Windows the task is a schedule_os job (systemd timer, crontab line, launch agent)."""
    run = run or subprocess.run
    name = task_name(project, path) if project else None
    if project and name is None:
        _say(f"project {project!r} has no {KEY}; nothing held")
    if name and not WINDOWS:
        scheduler = scheduler or schedule_os.default_scheduler(run=run)
        held = _posix_hold(scheduler, name)
        try:
            yield
        finally:
            if held:
                _posix_release(scheduler, name)
        return
    held = False
    if name:
        seen, listing = _schtasks(run, name, "/Query", "/FO", "CSV", "/NH")
        if not seen:
            _say(f"cannot read scheduled task {name!r} ({listing}); nothing held")
        elif _is_disabled(listing):
            _say(f"scheduled task {name!r} is already disabled; left alone")
        else:
            held, why = _schtasks(run, name, "/Change", "/DISABLE")
            if not held:
                _say(f"could not disable scheduled task {name!r} ({why}); nothing held")
    try:
        yield
    finally:
        if held:
            started, why = _schtasks(run, name, "/Change", "/ENABLE")
            if started:
                started, why = _schtasks(run, name, "/Run")
            _say(f"scheduled task {name!r} enabled and started" if started
                 else f"scheduled task {name!r} NOT restored ({why}); enable it and run it by hand")
