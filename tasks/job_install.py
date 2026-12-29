"""Each timed command's scheduled job, printed for one OS and registered on --apply through schedule_os (ADR-0174)."""

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from agent_tools import schedule_os

REPO = Path(__file__).resolve().parent.parent
RUN_TASKS = REPO / "scripts" / "run_tasks.py"
ALERT = REPO / "scripts" / "pr_watch_alert.ps1"
ALERT_PY = REPO / "scripts" / "pr_watch_alert.py"
LOGGED_OFF = ('to run it while logged off on Windows, give the task your password once: schtasks /Change /TN '
              '"{name}" /RU <user> /RP *')


@dataclass(frozen=True)
class Job:
    """One job: its name and the runner's arguments ({project} filled in), and one schedule: every N minutes, a
    daily time (with a weekday, weekly) or a delay after logon. module runs python -m that package instead of
    scripts/run_tasks.py."""
    name: str
    args: Tuple[str, ...]
    every: Optional[int] = None
    at: Optional[str] = None
    weekday: Optional[str] = None
    logon: Optional[int] = None
    module: str = ""
    note: str = ""


def _job(name: str, *args: str, **when) -> Job:
    return Job(f"llmorch {name} {{project}}", args, **when)


P = "{project}"
JOBS: Dict[str, Job] = {
    "pr-watch-service": _job("pr-watch", "pr-watch-service", "--project", P, "--drafts", every=5, note=LOGGED_OFF),
    "pr-watch-health": _job("pr-watch-health", "pr-watch-health", "--project", P, every=15),
    "worker-pool": _job("worker-pool", "worker-pool", "--project", P, every=2),
    "worker-pool-health": _job("worker-pool-health", "worker-pool-health", "--project", P, every=15),
    "tribunal-worker": _job("tribunal-worker", "tribunal-worker", "--project", P, every=30),
    "merge-review": _job("merge-review", "merge-review", "--project", P, at="02:30"),
    "ci-watch": _job("ci-watch", "ci-watch", "--project", P, every=1),
    "escape-loop nightly": _job("escape-loop nightly", "escape-loop", "nightly", "--project", P, at="03:30"),
    "escape-loop weekly": _job("escape-loop weekly", "escape-loop", "weekly", "--project", P, at="04:00",
                               weekday="SUN"),
    "dispatch resume-lost": _job("dispatch-resume", "dispatch", "resume-lost", "--project", P, logon=2),
    "state-backup": _job("state-backup", "state-backup", "--project", P, "--apply", at="01:15", module="agent_tools"),
    "weekly-cleanup": _job("drift-prs", "weekly-cleanup", P, "--days", "1", "--pr", at="02:00",
                           module="agent_tools"),
    "coord restart": _job("coord-restart", "coord", "restart", "--project", P, every=10, module="agent_tools"),
}
COMMANDS = ("pr-watch-service", "pr-watch-health", "worker-pool", "worker-pool-health", "tribunal-worker",
            "merge-review", "ci-watch", "escape-loop")


def argv_of(job: Job, project: str, os_name: str, python: str) -> List[str]:
    """The job's command line on one OS; pr-watch-health runs through pr_watch_alert.ps1 on Windows and
    pr_watch_alert.py elsewhere, which show its problems as a notification (notify-send, osascript, else stderr)."""
    args = [a.replace(P, project) for a in job.args]
    if os_name == "windows" and job.args[0] == "pr-watch-health":
        return ["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass", "-File",
                str(ALERT), "-Project", project, "-Python", python]
    if job.args[0] == "pr-watch-health":
        return [python, str(ALERT_PY), "--project", project, "--python", python]
    return [python, "-m", job.module, *args] if job.module else [python, str(RUN_TASKS), *args]


def plans(key: str, project: str, os_name: Optional[str] = None, python: Optional[str] = None) -> list:
    """The schedule_os plan of one job for one OS (default this one); registers nothing."""
    os_name = os_name or schedule_os.current_os()
    job = JOBS[key]
    name = job.name.replace(P, project)
    found = schedule_os.plan(os_name, name, argv_of(job, project, os_name, python or schedule_os.python_for(os_name)),
                             job.at, REPO, every=job.every, weekday=job.weekday, logon=job.logon, oneshot=True)
    if job.note:
        found.notes.append(job.note.format(name=name))
    return [found]


def install(key: str, project: str, apply: bool = False, os_name: Optional[str] = None, run: Callable = subprocess.run,
            home: Optional[Path] = None, which: Callable = shutil.which) -> List[str]:
    """The job's files, commands and notes as lines; with apply, registered here too (schedule_os.register), raising
    ScheduleError when it cannot be."""
    os_name = os_name or schedule_os.current_os()
    found = plans(key, project, os_name)
    lines = schedule_os.describe(found)
    if apply:
        schedule_os.check_apply(os_name)
        lines += schedule_os.register(found, os_name, run, home, which)
    return lines


def command(key: str, project: str, apply: bool = False, os_name: Optional[str] = None,
            say: Callable[[str], None] = print, **kw) -> int:
    """Prints the job's lines; exit 1 with the error as JSON when it cannot be registered."""
    try:
        lines = install(key, project, apply, os_name, **kw)
    except (schedule_os.ScheduleError, OSError) as exc:
        say(json.dumps({"error": str(exc)}))
        return 1
    say(chr(10).join(lines))
    return 0
