"""`service-restart --project P --service S`: a service of a project started again through its own scheduled task, and a read of whether the service answers after it. The service's old process is ended first by the pid and start time it recorded (mcp-http through mcp_server.lifecycle), since `schtasks /End` ends the task's run but leaves its python child running; then the task's run is ended, if any, and run again, and only an answer from a new process counts. A dry run unless `--apply --reason`; refused to a dispatcher job; logged with who, when and why."""

import json
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from agent_tools import gpu_stop, health, lane_status, recovery_log, schedule_os
from agent_tools.health import Row
from tasks import gh_webhook_service, job_guard, pr_ci, pr_service, profile_pin, worker_pool
from tasks.board import Board, TaskError, records_dir
from tasks.projects import ProjectError, projects_path

COMMAND = "service-restart"
DISPATCH_FILL = "dispatch-fill"
NAMES = (*health.SERVICES, DISPATCH_FILL)
WAIT_S = 90.0
POLL_S = 5.0
END_WAIT_S = 10.0
END_POLL_S = 0.5
SLACK = timedelta(seconds=1)
OWN_PID = (health.PR_WATCH, health.WEBHOOK)
BEGUN = (health.PR_WATCH, health.POOL, health.WEBHOOK)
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


@dataclass(frozen=True)
class Own:
    """The process a service recorded as its own: its pid (None when the record names none now), the time it wrote as it
    began (a process that took the pid later began after it) and the file that says so."""
    pid: Optional[int]
    began: Optional[datetime]
    where: Path


@dataclass
class Probes:
    """What the restart reads of the service's old process and does to it, each replaceable: whether a pid runs, when its
    process began, the end of its tree, mcp-http's stop by its pid file (mcp_server.lifecycle), and whether Windows refuses
    this caller the pid's process (another session's, such as a scheduled task's python in session 0), which `is_alive`
    reads as gone though the process runs."""
    is_alive: Callable[[int], bool] = lane_status.alive
    began: Callable[[int], Optional[datetime]] = gh_webhook_service.process_started
    end: Callable[[int], Optional[str]] = gpu_stop.end_tree
    mcp_stop: Optional[Callable[[], Tuple[int, str]]] = None
    is_denied: Callable[[int], bool] = lane_status.denied


def _when(text) -> Optional[datetime]:
    try:
        when = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return when if when.tzinfo else when.astimezone()


def _record(path: Path, key: Optional[str] = None) -> dict:
    got = pr_ci.read_json(path)
    got = got.get(key) if key else got
    return got if isinstance(got, dict) else {}


def own(service: str, project: str, records: Path) -> Optional[Own]:
    """The process the service recorded as its own now: pr-watch's pass in progress (`running` in its health file), the
    webhook's supervisor (its state file); None for a service that records no pid."""
    board = Board(records / "tasks")
    if service == health.PR_WATCH:
        where, got = pr_service.paths(board, project).health, "running"
    elif service == health.WEBHOOK:
        where, got = gh_webhook_service.state_path(board, project), None
    else:
        return None
    found = _record(where, got)
    pid = found.get("pid")
    return Own(pid if type(pid) is int and pid > 0 else None, _when(found.get("started")), where)


def began_of(service: str, project: str, records: Path) -> Optional[datetime]:
    """When the pass or process behind the service's last answer began, by its own record: pr-watch's and the pool's last
    pass, the webhook supervisor's start; None when the record says nothing."""
    board = Board(records / "tasks")
    if service in (health.PR_WATCH, health.POOL):
        where = (pr_service.paths if service == health.PR_WATCH else worker_pool.paths)(board, project).health
        return _when(_record(where, "last_pass").get("started"))
    if service == health.WEBHOOK:
        return _when(_record(gh_webhook_service.state_path(board, project)).get("started"))
    return None


def _same(old: Own, p: Probes) -> Optional[bool]:
    """True when the pid runs the process the record names (it began no later than the time that process wrote), False
    when the pid does not run or runs a process that began after it, None when a start time cannot be read. A pid whose
    process Windows refuses this caller runs some process, so it is never read as gone."""
    if not p.is_alive(old.pid) and not p.is_denied(old.pid):
        return False
    now = p.began(old.pid)
    if now is None or old.began is None:
        return None
    return now <= old.began + SLACK


def _mcp_stop(records: Optional[Path]) -> Tuple[int, str]:
    from mcp_server import lifecycle
    try:
        return lifecycle.stop(lifecycle.pid_path(records))
    except (OSError, ValueError, KeyError) as exc:
        return 1, f"the server's pid file cannot be read ({type(exc).__name__}: {exc}), so the old server may still run"


def end_old(service: str, project: str, records: Optional[Path], p: Probes,
            sleep: Callable[[float], None] = time.sleep) -> Tuple[str, bool]:
    """(line, go): the service's old process tree ended before its task runs again, since `schtasks /End` ends the task's run
    but leaves its python child running (mcp_server/lifecycle.py), which keeps the lock or port the new run needs. The pid
    is ended only when its process began no later than the time it recorded, so a pid another process took is never
    ended. `go` is False only when that process was found and could not be ended; a service that records no pid, or a pid
    whose start time cannot be matched, is said to maybe still run."""
    if service == health.MCP:
        code, said = (p.mcp_stop or (lambda: _mcp_stop(records)))()
        return f"{service}: {said}", code == 0
    if service not in OWN_PID:
        return (f"{service} records no pid, so an old run of it may still run: schtasks /End leaves its python child "
                "running, and the new run then meets its lock and exits"), True
    old = own(service, project, records or records_dir())
    if old.pid is None:
        return f"{service}: {old.where.name} names no running process: nothing to end", True
    return end_recorded(service, old, p, sleep)


def end_recorded(service: str, old: Own, p: Probes, sleep: Callable[[float], None] = time.sleep) -> Tuple[str, bool]:
    """(line, go) for the process tree a service recorded as its own (end_old, and the pr-watch stall watchdog): ended only
    when its pid's process began no later than the time it recorded, and said to have ended only once the pid is seen
    gone; `go` is False only when that process was found and could not be ended."""
    line, go, _ = end_recorded_unread(service, old, p, sleep)
    return line, go


def end_recorded_unread(service: str, old: Own, p: Probes,
                        sleep: Callable[[float], None] = time.sleep) -> Tuple[str, bool, bool]:
    """end_recorded's (line, go) and whether the pid is one Windows refuses this caller whose process could not be told
    from another, so it was not ended and may still run (and hold the lock a new run needs)."""
    who = f"{service} pid {old.pid} ({old.where.name}, began {_clock(old.began) if old.began else 'unrecorded'})"
    same = _same(old, p)
    if same is False:
        return f"{who}: it has ended, or another process took its pid since: nothing to end", True, False
    if same is None:
        denied = p.is_denied(old.pid)
        why = ("Windows refuses this caller its process (another session's, such as a scheduled task's in session 0), and "
               if denied else "")
        return (f"{who}: {why}its start time cannot be matched, so a pid another process took cannot be told from it: not "
                "ended, and the old process may still run"), True, denied
    try:
        said = p.end(old.pid)
    except (OSError, subprocess.SubprocessError) as exc:
        said = type(exc).__name__
    for _ in range(int(END_WAIT_S / END_POLL_S)):
        if _same(old, p) is False:
            return f"ended {who} and its tree", True, False
        sleep(END_POLL_S)
    return (f"could not end {who}: still running" + (f", the OS said: {said}" if said else "") +
            "; its task was not run again, since the new run would meet its lock or port"), False, False


def judge(service: str, project: str, row: Optional[Row], since: datetime, began: Optional[datetime] = None) -> Answer:
    """Whether the service answers, from its health row: a pass or heartbeat after `since` (mcp-http: its /healthz), and for
    pr-watch, the pool and the webhook one whose pass or process `began` after it too, so an old process's answer is not
    the restart's; idle, off or no row says nothing can tell, and a stale or absent row says it does not answer."""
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
    if row.last is None or row.last < since:
        return Answer(False, f"does not answer yet: its last pass or heartbeat was at {_clock(row.last)}, before the restart")
    if service in BEGUN and (began is None or began < since.replace(microsecond=0)):
        run = f"begun {_clock(began)}, before the restart" if began else "that recorded no start"
        return Answer(False, f"does not answer yet: its last pass or heartbeat, at {_clock(row.last)}, came from a run {run}, "
                             "not from the new one")
    return Answer(True, f"answers: its last pass or heartbeat was at {_clock(row.last)}, after the restart")


def answer_row(project: str, service: str, records: Optional[Path] = None, projects_file: Optional[Path] = None) -> Optional[Row]:
    """The service's health row now, None when health lists none for the project."""
    report = health.build(project, records or records_dir(), projects_file)
    return next((r for r in report.rows if r.service == service), None)


def wait_answer(service: str, project: str, read: Callable[[], Optional[Row]], since: datetime, wait_s: float = WAIT_S,
                sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                began: Callable[[], Optional[datetime]] = lambda: None) -> Answer:
    """The service's answer, read every POLL_S seconds until it answers, nothing can tell, or `wait_s` passes; `began` reads
    when the run behind the answer began (began_of)."""
    end = clock() + wait_s
    while True:
        try:
            found = judge(service, project, read(), since, began())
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
            who: Optional[str] = None, probes: Optional[Probes] = None) -> int:
    """The service's old process ended (end_old), its scheduled task run again and the answer read; dry run unless `apply`
    with a reason. 0 when the service answers or nothing can tell, 1 when it does not, its old process could not be ended
    or the task could not be run, 2 for a name, a project, a task or a reason that cannot be used."""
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
        say("dry run: nothing restarted; add `--apply --reason \"<why>\"` to end the service's old process by the pid it "
            "recorded, end the task's run, if any, run it again and read whether a new process answers")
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
    old, go = end_old(service, project, records, probes or Probes(), sleep)
    say(old)
    since = now()
    if not go:
        done, code = old, 1
    else:
        try:
            scheduler.rerun(task)
        except schedule_os.ScheduleError as exc:
            done, code = f"could not run {task!r}: {exc}", 1
        else:
            say(f"restarted {task!r}; reading whether {service} answers (up to {wait_s:g} s)")
            found = wait_answer(service, project, read or (lambda: answer_row(project, service, records)), since, wait_s, sleep,
                                clock, lambda: began_of(service, project, records or records_dir()))
            done, code = f"{service}: {found.text}", 1 if found.ok is False else 0
        say(done)
    try:
        recovery_log.append(COMMAND, "end", reason.strip(), {**detail, "old": old, "result": done, "code": code}, records,
                            who_=who)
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
