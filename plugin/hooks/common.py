"""What the coordination hooks share: their arguments, the project's coordination rule and stdin."""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

from plugin.hooks import notice_cmd
from tasks import projects
from tasks.projects import CoordinationRule, ProjectError


class NoCoordinationBlock(ProjectError):
    """The project entry has no coordination block: its hooks have nothing to enforce."""


def parse(argv: Optional[List[str]], flags: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="An LLM Orchestrator coordination hook; the harness runs it")
    p.add_argument("--project", required=True, help="the project's name in projects.json")
    p.add_argument("--projects-file", type=Path, help="the projects.json to read (default: the checkout's)")
    for flag in flags or []:
        p.add_argument(flag, action="store_true")
    return p.parse_args(argv)


def projects_file(ns: argparse.Namespace) -> Path:
    return Path(ns.projects_file or projects.projects_path())


def load(ns: argparse.Namespace) -> CoordinationRule:
    """The project's coordination rule; raises ProjectError naming the fix."""
    try:
        project = projects.load_project(ns.project, projects_file(ns))
    except Exception as exc:
        raise ProjectError(f"cannot read {projects_file(ns)}: {exc}") from None
    if project.coordination is None:
        raise NoCoordinationBlock(f"project {ns.project!r} has no coordination block: add one to "
                                  f"{projects_file(ns).name} (lane_prefix, coordinator, state_dir) or uninstall "
                                  "the hooks with python plugin hooks <repo> --uninstall --apply")
    return project.coordination


def start_name(message: str, rule: CoordinationRule) -> Optional[str]:
    """The lane a message starts ("You are lane2 ..."), or None for any other message."""
    found = re.match(rf"\s*You are ({re.escape(rule.lane_prefix)}-?\d+)\b", message)
    return found.group(1).replace("-", "") if found else None


def tool_input(data: dict) -> dict:
    """The call's tool_input when it is an object, else an empty one."""
    found = data.get("tool_input")
    return found if isinstance(found, dict) else {}


def text(value) -> str:
    return value if isinstance(value, str) else ""


GATE_SECS = 90
GATE_REFUSED = 2


def lane_gate(ns: argparse.Namespace, gate: str, lane: str, message: str = "") -> Optional[str]:
    """The refusal `agent_tools lane-gate start|clear` gives for the lane, None when it passes; None too when the project's lanes cannot be read or the check does not answer in GATE_SECS, so a broken lanes file never blocks the board."""
    argv = [sys.executable, "-m", "agent_tools", "lane-gate", gate, "--lane", lane, "--project", ns.project,
            "--projects-file", str(projects_file(ns))]
    try:
        done = subprocess.run(argv, input=message, capture_output=True, text=True, timeout=GATE_SECS,
                              cwd=Path(__file__).resolve().parents[2], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    if done.returncode != GATE_REFUSED:
        return None
    return (done.stderr or "").strip() or f"denied: {lane} fails the {gate} gate"


TOAST = ("[void][Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime];"
         "$x=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent('ToastText02');"
         "$n=$x.GetElementsByTagName('text');"
         "[void]$n.Item(0).AppendChild($x.CreateTextNode($env:LLMORC_NOTICE_TITLE));"
         "[void]$n.Item(1).AppendChild($x.CreateTextNode($env:LLMORC_NOTICE_TEXT));"
         "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
         "'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe')"
         ".Show([Windows.UI.Notifications.ToastNotification]::new($x))")


NOTICE_SECONDS = 10


def desktop_notice(title: str, message: str) -> None:
    """Raises a desktop notice so the owner sees a waiting session without the coordinator: a hidden toast on Windows, notify-send on Linux, osascript on macOS; a no-op where the tool is missing or when LLMORCH_NO_DESKTOP_NOTICE is set, bounded to NOTICE_SECONDS, and it never raises: a failure is one stderr line."""
    if os.environ.get("LLMORCH_NO_DESKTOP_NOTICE"):
        return
    env = {**os.environ, "LLMORC_NOTICE_TITLE": title, "LLMORC_NOTICE_TEXT": message}
    if sys.platform == "win32":
        argv = ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", TOAST]
    else:
        argv = notice_cmd.argv(title, message, sys.platform)
        if argv is None:
            return
    try:
        done = subprocess.run(argv,
                              env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=NOTICE_SECONDS,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        why = f"no answer in {NOTICE_SECONDS} seconds"
    except (OSError, ValueError) as exc:
        why = str(exc)
    else:
        if done.returncode == 0:
            return
        why = " ".join((done.stderr or "").split())[:120] or f"{argv[0]} exited {done.returncode}"
    print(f"desktop notice: not shown: {why}", file=sys.stderr)


def stdin_call() -> dict:
    """The call on stdin; raises ValueError saying why when it is not a JSON object."""
    data = json.load(sys.stdin)
    if not isinstance(data, dict):
        raise ValueError(f"the call is a JSON {type(data).__name__}, not an object")
    return data


def stdin_json() -> dict:
    try:
        return stdin_call()
    except ValueError:
        return {}
