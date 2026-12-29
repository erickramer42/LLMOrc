"""The weekly scheduled run of outcome-report as each OS schedules it, printed for the owner and registered only with --apply (ADR-0174)."""

import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

from agent_tools import schedule_os

REPO = Path(__file__).resolve().parent.parent
AT = "07:30"
WEEKDAY = "MON"
SINCE = "7d"


def task_name(project: str) -> str:
    return f"llmorch outcome {project}"


def argv_for(project: str, python: str) -> List[str]:
    return [python, "-m", "agent_tools", "outcome-report", "--project", project, "--since", SINCE]


def plans(project: str, python: Optional[str] = None, folder: Path = REPO, os_name: Optional[str] = None) -> list:
    """The weekly task's schedule_os plan for one OS: each Monday at 07:30, the last seven days, the row stored."""
    target = os_name or schedule_os.current_os()
    return [schedule_os.plan(target, task_name(project), argv_for(project, python or schedule_os.python_for(target)),
                             AT, folder, weekday=WEEKDAY)]


def describe(project: str, python: Optional[str] = None, folder: Path = REPO, os_name: Optional[str] = None) -> List[str]:
    """The files and commands that schedule the weekly run on one OS; nothing is registered."""
    return schedule_os.describe(plans(project, python, folder, os_name))


def register(project: str, os_name: Optional[str] = None, run=subprocess.run, home: Optional[Path] = None,
             which=shutil.which, python: Optional[str] = None) -> List[str]:
    """Registers the weekly task on this machine (schedule_os.register); raises ScheduleError for another OS."""
    target = os_name or schedule_os.current_os()
    schedule_os.check_apply(target)
    return schedule_os.register(plans(project, python or sys.executable, os_name=target), target, run, home, which)
