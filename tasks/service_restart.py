"""`service-restart --project P --service S`: a service of a project started again through its own scheduled task (the task's run ended, if any, and run again), and a read of whether the service answers after it. A dry run unless `--apply --reason`; refused to a dispatcher job; logged with who, when and why."""

import json
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional

from agent_tools import health, recovery_log, schedule_os
from agent_tools.health import Row
from tasks import job_guard, profile_pin
from tasks.board import TaskError, records_dir
from tasks.projects import ProjectError, projects_path

COMMAND = "service-restart"
DISPATCH_FILL = "dispatch-fill"
NAMES = (*health.SERVICES, DISPATCH_FILL)
WAIT_S = 90.0
POLL_S = 5.0
TASKS = "python -m tasks"
INSTALL = {
    health.PR_WATCH: TASKS + " pr-watch-service --project {p} --install --apply",
    health.POOL: TASKS + " worker-pool --project {p} --install --apply",
    health.TRIBUNAL: TASKS + " tribunal-worker --project {p} --install --apply",
    health.CI_WATCH: TASKS + " ci-watch --project {p} --install --apply",
    health.WEBHOOK: TASKS + " gh-webhook-service --project {p} --install --apply",
    health.KEEPER: TASKS + " services-install --apply",
    health.MCP: TASKS + " services-install --apply",
    DISPATCH_FILL: TASKS + " services-install --apply",
}


class RestartError(TaskError):
    """The service cannot be restarted from here; the message says why and names the fix."""


@dataclass(frozen=True)
class Answer:
    """Whether a service answers: True or False, or None when nothing the service writes can say."""
    ok: Optional[bool]
    text: str


APPLY = '--apply --reason "<why>"'
OWN_KEY = {health.PR_WATCH: "watch_task", health.TRIBUNAL: "tribunal_task"}


def command_line(service: str, project: str) -> str:
    """The command that restarts a service, `--apply --reason` included (without them it is a dry run that starts nothing);
    what a health fix line names."""
    return f"{TASKS} {COMMAND} --project {project} --service {service} {APPLY}"


def install_fix(service: str, project: str, entry: dict) -> str:
    """What registers the task that starts the service: its installer, or, when the project's entry names its own task that the
    installer does not register, that task (or dropping the key, so the installer's task is the one read)."""
    line = INSTALL[service].format(p=project)
    key = OWN_KEY.get(service, "")
    own = entry.get(key)
    if not (isinstance(own, str) and own) or own.lower() in (n.lower() for n in health.task_names(service, project, {})):
        return line
    return f"register the scheduled task {own!r} (the {key} of the project's entry), or drop {key} from the entry and run {line}"


def entry_of(project: str, path: Optional[Path] = None) -> dict:
    """The project's projects.json entry; RestartError when the file or the project is not there."""
    where = Path(path or projects_path())
    try:
        entry = json.loads(profile_pin.read_path(where).read_text(encoding="utf-8"))["projects"][project]
    except (OSError, ValueError, KeyError, TypeError):
        raise RestartError(f"no project {project!r} in {where}") from None
    if not isinstance(entry, dict):
        raise RestartError(f"project {project!r} in {where} is not an object")
    return entry


def task_names(service: str, project: str, entry: dict) -> List[str]:
    """The scheduled task names that start the service, the first registered one taken."""
    if service == DISPATCH_FILL:
        return [f"{health.PREFIX}dispatch-fill {project}"]
    return health.task_names(service, project, entry)


def plan(service: str, project: str, entry: dict, tasks: Dict[str, bool]) -> str:
    """The first registered, enabled scheduled task that starts the service; RestartError for an unknown service, a service none
    of whose task names is registered or one whose registered tasks are all disabled (running it again would start nothing)."""
    if service not in NAMES:
        raise RestartError(f"unknown service {service!r}: one of {', '.join(NAMES)}")
    names = task_names(service, project, entry)
    lower = {name.lower(): name for name in tasks}
    registered = [lower[n.lower()] for n in names if n.lower() in lower]
    if not registered:
        raise RestartError(f"no scheduled task starts {service} of {project}: none of {', '.join(map(repr, names))} is "
                           f"registered; register it: {install_fix(service, project, entry)}")
    found = next((name for name in registered if tasks[name]), None)
    if found is None:
        raise RestartError(f"scheduled task {registered[0]!r} is disabled, so running it again starts nothing: enable it in "
                           "the scheduler first")
    return found


def _clock(when: Optional[datetime]) -> str:
    return when.astimezone().strftime("%H:%M:%S") if when else "never"


def judge(service: str, project: str, row: Optional[Row], since: datetime) -> Answer:
    """Whether the service answers, from its health row: a pass or heartbeat after `since` (mcp-http: its /healthz); idle, off
    or no row says nothing can tell, and a stale or absent row says it does not answer."""
    if service == DISPATCH_FILL:
        return Answer(None, "a fill leaves no heartbeat to read; "
                            f"`{TASKS} dispatch fill --project {project} --dry-run` shows it reads the queue")
    if row is None:
        return Answer(None, "health lists no row for it in this project, so nothing can tell")
    why = row.detail or row.result
    if row.state in (health.STATE_OFF, health.STATE_IDLE):
        return Answer(None, f"health reads it as {row.state}{f' ({why})' if why else ''}: it writes nothing until it has "
                            "work, so nothing can tell")
    if row.state != health.STATE_OK:
        return Answer(False, f"does not answer: health reads it as {row.state}{f' ({why})' if why else ''}"
                             f", last pass {_clock(row.last)}")
    if service == health.MCP:
        return Answer(True, "answers /healthz")
    if row.last is not None and row.last >= since:
        return Answer(True, f"answers: its last pass or heartbeat was at {_clock(row.last)}, after the restart")
    return Answer(False, f"does not answer yet: its last pass or heartbeat was at {_clock(row.last)}, before the restart")


def answer_row(project: str, service: str, records: Optional[Path] = None, projects_file: Optional[Path] = None) -> Optional[Row]:
    """The service's health row now, None when health lists none for the project."""
    report = health.build(project, records or records_dir(), projects_file)
    return next((r for r in report.rows if r.service == service), None)


def wait_answer(service: str, project: str, read: Callable[[], Optional[Row]], since: datetime, wait_s: float = WAIT_S,
                sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> Answer:
    """The service's answer, read every POLL_S seconds until it answers, nothing can tell, or `wait_s` passes."""
    end = clock() + wait_s
    while True:
        try:
            found = judge(service, project, read(), since)
        except (ProjectError, TaskError, OSError, ValueError, KeyError) as exc:
            found = Answer(False, f"its health cannot be read: {exc}")
        if found.ok is not False or clock() >= end:
            return found
        sleep(POLL_S)


def restart(project: str, service: str, apply: bool, reason: str, say: Callable = print,
            scheduler: Optional[schedule_os.Scheduler] = None, entry: Optional[dict] = None,
            read: Optional[Callable[[], Optional[Row]]] = None, wait_s: float = WAIT_S,
            sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
            now: Callable[[], datetime] = lambda: datetime.now().astimezone(), records: Optional[Path] = None,
            who: Optional[str] = None) -> int:
    """The service's scheduled task run again and the answer read; dry run unless `apply` with a reason. 0 when the service
    answers or nothing can tell, 1 when it does not or the task could not be run, 2 for a name, a project, a task or a
    reason that cannot be used."""
    scheduler = scheduler or schedule_os.default_scheduler()
    try:
        if service not in NAMES:
            raise RestartError(f"unknown service {service!r}: one of {', '.join(NAMES)}")
        task = plan(service, project, entry if entry is not None else entry_of(project), scheduler.tasks())
    except (RestartError, schedule_os.ScheduleError) as exc:
        say(f"{COMMAND}: {exc}")
        return 2
    say(f"{service} of {project}: scheduled task {task!r} is registered and enabled")
    if not apply:
        say("dry run: nothing restarted; add `--apply --reason \"<why>\"` to end the task's run, if any, run it again and "
            "read whether the service answers")
        return 0
    if not reason.strip():
        say(f"{COMMAND}: --apply needs --reason \"<why>\", which the recovery log keeps")
        return 2
    detail = {"project": project, "service": service, "task": task}
    try:
        recovery_log.append(COMMAND, "begin", reason.strip(), detail, records, who_=who)
    except OSError as exc:
        say(f"{COMMAND}: the recovery log cannot be written ({type(exc).__name__}), so nothing was restarted")
        return 1
    since = now()
    try:
        scheduler.rerun(task)
    except schedule_os.ScheduleError as exc:
        done, code = f"could not run {task!r}: {exc}", 1
    else:
        say(f"restarted {task!r}; reading whether {service} answers (up to {wait_s:g} s)")
        found = wait_answer(service, project, read or (lambda: answer_row(project, service, records)), since, wait_s, sleep, clock)
        done, code = f"{service}: {found.text}", 1 if found.ok is False else 0
    say(done)
    try:
        recovery_log.append(COMMAND, "end", reason.strip(), {**detail, "result": done, "code": code}, records, who_=who)
    except OSError as exc:
        say(f"{COMMAND}: the recovery log's closing line could not be written ({type(exc).__name__})")
        code = 1
    return code


def command(args, say: Callable = print) -> int:
    try:
        job_guard.refuse(f"`{COMMAND}`")
    except job_guard.JobRefused as exc:
        print(f"{COMMAND}: {exc}", file=sys.stderr)
        return 2
    return restart(args.project, args.service, args.apply, args.reason or "", say,
                   who=recovery_log.who(caller=getattr(args, "caller", None)))
