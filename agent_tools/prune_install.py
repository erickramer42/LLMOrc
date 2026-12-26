"""The nightly scheduled task that runs tidy --scheduled --apply and the one-line hook for a land script, printed for the owner to register (ADR-0104)."""

import shutil
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape

from agent_tools import schedule_os

REPO = Path(__file__).resolve().parent.parent
AT = "05:15:00"
FIRST_DAY = "2026-12-16"
TEMPLATE = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>{day}T{at}</StartBoundary>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
      <Enabled>true</Enabled>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <Hidden>true</Hidden>
    <ExecutionTimeLimit>PT1H</ExecutionTimeLimit>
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


def task_name(project: str) -> str:
    return f"llmorch prune {project}"


def task_xml(project: str, python: str = sys.executable, folder: Path = REPO) -> str:
    """One daily task, one instance, no window, an hour at most, running the apply for the project."""
    argv = ["--headless", python, "-m", "agent_tools", "tidy", "--scheduled", "--project", project, "--apply"]
    return TEMPLATE.format(day=FIRST_DAY, at=AT, arguments=escape(subprocess.list2cmdline(argv)),
                           folder=escape(str(folder)))


def hook_line(project: str, folder: Path = REPO) -> str:
    """A shell line for a land script, run after its merge: this branch only, failures never stop the script."""
    where = '"${LLMORC_DIR:-' + folder.as_posix() + '}"'
    return (f'(cd {where} && python -m agent_tools tidy --prune --project {project} --branch "$branch" --apply '
            f'>/dev/null 2>&1 || true)')


def plans(project: str, python: str | None = None, folder: Path = REPO, os_name: str | None = None) -> list:
    """The nightly task's schedule_os plan for one OS: on Windows the task XML above, elsewhere the daily unit or plist."""
    target = os_name or schedule_os.current_os()
    if target == "windows":
        return [schedule_os.windows(task_name(project), [], AT[:5], folder,
                                    xml=task_xml(project, python or sys.executable, folder))]
    argv = [python or schedule_os.python_for(target), "-m", "agent_tools", "tidy", "--scheduled", "--project", project,
            "--apply"]
    return [schedule_os.plan(target, task_name(project), argv, AT[:5], folder)]


def register(project: str, os_name: str | None = None, run=subprocess.run, home: Path | None = None,
             which=shutil.which) -> list[str]:
    """Registers the nightly task on this machine (schedule_os.register); raises ScheduleError for another OS."""
    target = os_name or schedule_os.current_os()
    schedule_os.check_apply(target)
    return schedule_os.register(plans(project, os_name=target), target, run, home, which)


def describe(project: str, python: str = sys.executable, folder: Path = REPO, os_name: str | None = None) -> list[str]:
    """The schtasks command, the task's XML and the hook line, or on Linux and macOS the units and plist from schedule_os; nothing is registered."""
    name = task_name(project)
    target = os_name or schedule_os.current_os()
    if target != "windows":
        argv = [schedule_os.python_for(target), "-m", "agent_tools", "tidy", "--scheduled", "--project", project, "--apply"]
        plan = schedule_os.plan(target, name, argv, AT[:5], folder)
        return schedule_os.describe([plan]) + ["land script hook, after its merge ($branch is the merged branch):",
                                                 hook_line(project, folder)]
    argv = ["schtasks", "/Create", "/F", "/TN", name, "/XML", f"{name.replace(' ', '_')}.xml"]
    return [f"save the XML below as {argv[-1]} (UTF-16 LE with a BOM; text after the closing Task tag fails to register), then run:", subprocess.list2cmdline(argv),
            task_xml(project, python, folder), "land script hook, after its merge ($branch is the merged branch):",
            hook_line(project, folder)]
