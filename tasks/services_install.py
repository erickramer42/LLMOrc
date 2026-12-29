"""Scheduled-task definitions for the services that run with no session: the Lumo keeper, the MCP HTTP server and each dispatch project's fill and nightly report (ADR-0089, ADR-0143)."""

import getpass
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape

from agent_tools import schedule_os
from tasks.board import TaskError
from tasks.projects import projects_path

NO_KEEPER = "lumo-keeper is not planned here: it is Windows only; run it on a Windows machine"
REPO = Path(__file__).resolve().parent.parent
RUN_TASKS = REPO / "scripts" / "run_tasks.py"
WINDOWS = os.name == "nt"
REPEAT_MINUTES = 5
FILL_MINUTES = 10
REPEAT = f"PT{REPEAT_MINUTES}M"
FILL_REPEAT = f"PT{FILL_MINUTES}M"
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

DAILY_TRIGGER = """    <CalendarTrigger>
      <StartBoundary>2026-01-01T{at}:00</StartBoundary>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
      <Enabled>true</Enabled>
    </CalendarTrigger>"""

WEEKLY_TRIGGER = """    <CalendarTrigger>
      <StartBoundary>2026-01-01T{at}:00</StartBoundary>
      <ScheduleByWeek><DaysOfWeek><{day} /></DaysOfWeek><WeeksInterval>1</WeeksInterval></ScheduleByWeek>
      <Enabled>true</Enabled>
    </CalendarTrigger>"""

LOGON_ONCE = """    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{user}</UserId>
      <Delay>{delay}</Delay>
    </LogonTrigger>"""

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
             daily_at: Optional[str] = None, start: Optional[str] = None, weekday: Optional[str] = None,
             logon_delay: Optional[int] = None) -> str:
    """One task: at logon of one user and from `start` (the install time), both repeating with no end so a stopped
    or exited service starts again even when the task is installed after logon (a logon trigger alone never fires
    then), one instance, restarted on failure, no window; with `daily_at`, once a day at that time (with `weekday`,
    a schedule_os.WEEKDAYS key, that day each week), or with `logon_delay`, once that many minutes after each logon
    of the user, either restarted three times at most. A logon trigger with no user needs an administrator to
    register."""
    from agent_tools import schedule_os
    arguments = subprocess.list2cmdline(["--headless"] + argv)
    who = escape(user or current_user())
    if daily_at and weekday:
        trigger = WEEKLY_TRIGGER.format(at=daily_at, day=schedule_os.WEEKDAYS[weekday][0])
    elif daily_at:
        trigger = DAILY_TRIGGER.format(at=daily_at)
    elif logon_delay is not None:
        trigger = LOGON_ONCE.format(user=who, delay=f"PT{logon_delay}M")
    else:
        trigger = "\n".join([LOGON_TRIGGER.format(user=who, repeat=repeat),
                             TIME_TRIGGER.format(start=start or start_boundary(), repeat=repeat)])
    once = daily_at or logon_delay is not None
    return TEMPLATE.format(trigger=trigger, restart=RESTART, restarts=NIGHTLY_RESTARTS if once else RESTARTS,
                           arguments=escape(arguments), folder=escape(str(folder)), user=who)


def dispatch_projects(path: Optional[Path] = None) -> List[str]:
    """The projects whose entry has a `dispatch` block, in file order; none when the projects file cannot be read."""
    try:
        entries = json.loads(Path(path or projects_path()).read_text(encoding="utf-8"))["projects"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [name for name, entry in entries.items() if isinstance(entry, dict) and entry.get("dispatch") is not None]


def jobs(python: str = sys.executable, config: Optional[str] = None,
         projects: Optional[List[str]] = None,
         keeper_on: bool = True) -> List[Tuple[str, List[str], Optional[int], Optional[str]]]:
    """Each job as (name, argv, repeat minutes, daily time), one of the last two set: the keeper and the MCP server
    every 5 minutes and, for each project with a dispatch block, `dispatch fill` every 10 minutes and `dispatch
    nightly` at 06:00; with keeper_on false the keeper is left out (it is Windows only)."""
    keeper = [python, str(RUN_TASKS), "lumo-keeper", "watch"] + (["--config", config] if config else [])
    out = [("llmorch lumo-keeper", keeper, REPEAT_MINUTES, None)] if keeper_on else []
    out.append(("llmorch mcp-http", [python, "-m", "mcp_server", "--http"], REPEAT_MINUTES, None))
    for name in dispatch_projects() if projects is None else projects:
        out.append((f"llmorch dispatch-fill {name}",
                    [python, str(RUN_TASKS), "dispatch", "fill", "--project", name, "--scheduled"], FILL_MINUTES, None))
        out.append((f"llmorch dispatch-nightly {name}",
                    [python, str(RUN_TASKS), "dispatch", "nightly", "--project", name, "--send"], None, NIGHTLY_AT))
    return out


def definitions(python: str = sys.executable, config: Optional[str] = None, user: Optional[str] = None,
                projects: Optional[List[str]] = None, start: Optional[str] = None) -> Dict[str, str]:
    """Task name to its Windows XML for each job; the repeating tasks start at `start` (default now)."""
    start = start or start_boundary()
    return {name: task_xml(argv, user=user, daily_at=at) if at else
            task_xml(argv, user=user, repeat=f"PT{every}M", start=start)
            for name, argv, every, at in jobs(python, config, projects)}


def install(apply: bool, python: Optional[str] = None, config: Optional[str] = None,
            run: Callable = subprocess.run, folder: Optional[Path] = None, projects: Optional[List[str]] = None,
            os_name: Optional[str] = None, home: Optional[Path] = None, which: Callable = shutil.which) -> List[str]:
    """The jobs for `os_name` (default this OS) as lines, registering nothing; with apply, registers them here (on
    Windows each XML written as UTF-16 and created by schtasks; elsewhere through schedule_os.register), raising after
    the rest ran when one failed."""
    os_name = os_name or schedule_os.current_os()
    python = python or schedule_os.python_for(os_name)
    if os_name != "windows":
        plans = [schedule_os.plan(os_name, name, argv, at, REPO, every=every)
                 for name, argv, every, at in jobs(python, config, projects, keeper_on=False)]
        lines = [NO_KEEPER] + schedule_os.describe(plans)
        if apply:
            try:
                schedule_os.check_apply(os_name)
                lines += schedule_os.register(plans, os_name, run, home, which)
            except schedule_os.ScheduleError as exc:
                raise TaskError(str(exc)) from None
        return lines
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


def command(config: Optional[str], apply: bool, os_name: Optional[str] = None) -> int:
    print("\n".join(install(apply, config=config, os_name=os_name)))
    return 0
