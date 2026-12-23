"""Scheduled-task definitions for the services that run with no session: the Lumo keeper, the MCP HTTP server and each dispatch project's fill (ADR-0089, ADR-0143)."""

import getpass
import json
import os
import subprocess
import sys
import tempfile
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

TEMPLATE = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <LogonTrigger>
      <UserId>{user}</UserId>
      <Repetition><Interval>{repeat}</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
      <Enabled>true</Enabled>
    </LogonTrigger>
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


def task_xml(argv: List[str], folder: Path = REPO, user: Optional[str] = None, repeat: str = REPEAT) -> str:
    """One task: at logon of one user, repeating so a stopped or exited service starts again, one instance,
    restarted on failure, no window. A logon trigger with no user needs an administrator to register."""
    arguments = subprocess.list2cmdline(["--headless"] + argv)
    return TEMPLATE.format(repeat=repeat, restart=RESTART, restarts=RESTARTS, arguments=escape(arguments),
                           folder=escape(str(folder)), user=escape(user or current_user()))


def dispatch_projects(path: Optional[Path] = None) -> List[str]:
    """The projects whose entry has a `dispatch` block, in file order; none when the projects file cannot be read."""
    try:
        entries = json.loads(Path(path or projects_path()).read_text(encoding="utf-8"))["projects"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [name for name, entry in entries.items() if isinstance(entry, dict) and entry.get("dispatch") is not None]


def definitions(python: str = sys.executable, config: Optional[str] = None, user: Optional[str] = None,
                projects: Optional[List[str]] = None) -> Dict[str, str]:
    """Task name to its XML: the keeper, the MCP server and, for each project with a dispatch block, `dispatch fill` every 10 minutes."""
    keeper = [python, str(RUN_TASKS), "lumo-keeper", "watch"] + (["--config", config] if config else [])
    out = {"llmorch lumo-keeper": task_xml(keeper, user=user),
           "llmorch mcp-http": task_xml([python, "-m", "mcp_server", "--http"], user=user)}
    for name in dispatch_projects() if projects is None else projects:
        fill = [python, str(RUN_TASKS), "dispatch", "fill", "--project", name, "--scheduled"]
        out[f"llmorch dispatch-fill {name}"] = task_xml(fill, user=user, repeat=FILL_REPEAT)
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
