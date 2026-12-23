"""Scheduled-task definitions for the services that run with no session: the Lumo keeper, the MCP HTTP server and each dispatch project's fill and nightly report (ADR-0089, ADR-0143)."""

import getpass
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional
from xml.sax.saxutils import escape

from tasks.board import TaskError
from tasks.projects import projects_path

REPO = Path(__file__).resolve().parent.parent
RUN_TASKS = REPO / "scripts" / "run_tasks.py"
WINDOWS = os.name == "nt"
REPEAT = "PT5M"
FILL_REPEAT = "PT10M"
RESTART = "PT1M"
RESTARTS = 999
NIGHTLY_AT = "06:00"
NIGHTLY_RESTARTS = 3

LOGON_TRIGGER = """    <LogonTrigger>
      <UserId>{user}</UserId>
      <Repetition><Interval>{repeat}</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
      <Enabled>true</Enabled>
    </LogonTrigger>"""

TIME_TRIGGER = """    <TimeTrigger>
      <StartBoundary>{start}</StartBoundary>
      <Repetition><Interval>{repeat}</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
      <Enabled>true</Enabled>
    </TimeTrigger>"""

DAILY_TRIGGER ="""    <CalendarTrigger>
      <StartBoundary>2026-01-01T{at}:00</StartBoundary>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
      <Enabled>true</Enabled>
    </CalendarTrigger>"""

TEMPLATE = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
{trigger}
  </Triggers>
  <Principals>
    <Principal id="Author"><UserId>{user}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <Hidden>true</Hidden>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure><Interval>{restart}</Interval><Count>{restarts}</Count></RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>conhost.exe</Command>
      <Arguments>{arguments}</Arguments>
      <WorkingDirectory>{folder}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def current_user() -> str:
    """The account the tasks run as, prefixed by the Windows domain when one is set."""
    domain = os.environ.get("USERDOMAIN", "")
    return "\\".join([domain, getpass.getuser()]) if domain else getpass.getuser()


def start_boundary(now: Optional[datetime] = None) -> str:
    """The local time a time trigger starts, to the second, in the task XML's form."""
    return (now or datetime.now()).replace(microsecond=0).isoformat()


def task_xml(argv: List[str], folder: Path = REPO, user: Optional[str] = None, repeat: str = REPEAT,
             daily_at: Optional[str] = None, start: Optional[str] = None) -> str:
    """One task: at logon of one user and from `start` (the install time), both repeating with no end so a stopped
    or exited service starts again even when the task is installed after logon (a logon trigger alone never fires
    then), one instance, restarted on failure, no window; with `daily_at`, once a day at that time and restarted
    three times at most. A logon trigger with no user needs an administrator to register."""
    arguments = subprocess.list2cmdline(["--headless"] + argv)
    who = escape(user or current_user())
    if daily_at:
        trigger = DAILY_TRIGGER.format(at=daily_at)
    else:
        trigger = "\n".join([LOGON_TRIGGER.format(user=who, repeat=repeat),
                             TIME_TRIGGER.format(start=start or start_boundary(), repeat=repeat)])
    return TEMPLATE.format(trigger=trigger, restart=RESTART, restarts=NIGHTLY_RESTARTS if daily_at else RESTARTS,
                           arguments=escape(arguments), folder=escape(str(folder)), user=who)


def dispatch_projects(path: Optional[Path] = None) -> List[str]:
    """The projects whose entry has a `dispatch` block, in file order; none when the projects file cannot be read."""
    try:
        entries = json.loads(Path(path or projects_path()).read_text(encoding="utf-8"))["projects"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [name for name, entry in entries.items() if isinstance(entry, dict) and entry.get("dispatch") is not None]


def definitions(python: str = sys.executable, config: Optional[str] = None, user: Optional[str] = None,
                projects: Optional[List[str]] = None, start: Optional[str] = None) -> Dict[str, str]:
    """Task name to its XML: the keeper, the MCP server and, for each project with a dispatch block, `dispatch fill` every 10 minutes and `dispatch nightly` at 06:00; the repeating tasks start at `start` (default now)."""
    start = start or start_boundary()
    keeper = [python, str(RUN_TASKS), "lumo-keeper", "watch"] + (["--config", config] if config else [])
    out = {"llmorch lumo-keeper": task_xml(keeper, user=user, start=start),
           "llmorch mcp-http": task_xml([python, "-m", "mcp_server", "--http"], user=user, start=start)}
    for name in dispatch_projects() if projects is None else projects:
        fill = [python, str(RUN_TASKS), "dispatch", "fill", "--project", name, "--scheduled"]
        out[f"llmorch dispatch-fill {name}"] = task_xml(fill, user=user, repeat=FILL_REPEAT, start=start)
        nightly = [python, str(RUN_TASKS), "dispatch", "nightly", "--project", name, "--send"]
        out[f"llmorch dispatch-nightly {name}"] = task_xml(nightly, user=user, daily_at=NIGHTLY_AT)
    return out


def install(apply: bool, python: str = sys.executable, config: Optional[str] = None,
            run: Callable = subprocess.run, folder: Optional[Path] = None, projects: Optional[List[str]] = None) -> List[str]:
    """The schtasks commands and each task's XML as lines; with apply, writes each XML (UTF-16) and runs its command, raising after the rest ran when one failed."""
    lines, failed = [], []
    with tempfile.TemporaryDirectory(dir=folder) as scratch:
        for name, xml in definitions(python, config, projects=projects).items():
            path = Path(scratch) / (name.replace(" ", "_") + ".xml")
            argv = ["schtasks", "/Create", "/F", "/TN", name, "/XML", str(path)]
            lines += [subprocess.list2cmdline(argv), xml]
            if not apply:
                continue
            if not WINDOWS:
                raise TaskError("--apply runs schtasks, which is Windows only")
            path.write_text(xml, encoding="utf-16")
            got = run(argv, capture_output=True, text=True)
            lines += (got.stdout or "").strip().splitlines()
            if got.returncode:
                failed.append(f"{name}: {(got.stderr or got.stdout).strip()}")
    if failed:
        raise TaskError("schtasks failed for " + "; ".join(failed))
    return lines


def command(config: Optional[str], apply: bool) -> int:
    print("\n".join(install(apply, config=config)))
    return 0
