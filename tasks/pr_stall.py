"""Tells a healthy, a running and a stalled pr-watch service apart and reruns a stalled scheduled task once, a silent pass's process tree ended first."""

import json
import os
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, Optional

from agent_tools import schedule_os
from tasks import pr_notify, pr_service, profile_pin, service_restart
from tasks.board import Board
from tasks.projects import ProjectError, projects_path

SERVICE = "pr-watch"
OK, RUNNING, SILENT, STALLED, UNKNOWN = "ok", "running", "silent", "stalled", "unknown"
RUNNING_MINUTES = 90
SILENT_MINUTES = 20
STILL_ACTIVE, ACCESS_DENIED, QUERY_LIMITED = 259, 5, 0x1000
OS_NAME = schedule_os.current_os()


def pid_alive(pid) -> bool:
    """Whether a process with this id exists; it never signals the process."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel.OpenProcess(QUERY_LIMITED, False, pid)
        if not handle:
            return ctypes.get_last_error() == ACCESS_DENIED
        code = ctypes.c_ulong()
        got = kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel.CloseHandle(handle)
        return bool(got) and code.value == STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def task_name(board: Board, project: str) -> Optional[str]:
    """The project's watch_task, the scheduled task that runs pr-watch-service,
    or None when the config names none."""
    path = Path(board.projects_file or projects_path())
    try:
        name = json.loads(profile_pin.read_path(path).read_text(encoding="utf-8"))["projects"][project].get("watch_task")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if name is not None and not (isinstance(name, str) and name.strip()):
        raise ProjectError(f"project {project!r}: watch_task takes a scheduled task's name")
    return name.strip() if name else None


def _when(text) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def state_path(board: Board, project: str) -> Path:
    return pr_service.paths(board, project).health.with_name(f"{project}.stall.json")


def _minutes(now: datetime, since: Optional[datetime]) -> Optional[int]:
    return int((now - since).total_seconds() // 60) if since else None


def classify(health: Optional[dict], now: datetime, stale_minutes: float = pr_service.STALE_MINUTES,
             alive: Optional[Callable[[object], bool]] = None,
             silent_minutes: float = SILENT_MINUTES) -> dict:
    """The service's state: running (the marker's process lives and logged a
    step, or started, within silent_minutes), silent (it lives and has not),
    stalled (no live process and the last pass finished over stale_minutes
    ago), ok, or unknown (no pass has ever started). now is timezone-aware."""
    running = (health or {}).get("running")
    if isinstance(running, dict) and (alive or pid_alive)(running.get("pid")):
        started = _when(running.get("started"))
        quiet = _minutes(now, _when(running.get("step_at")) or started)
        out = {"state": RUNNING, "pid": running["pid"], "started": running.get("started"),
               "minutes": _minutes(now, started), "quiet_minutes": quiet}
        return {**out, "state": SILENT} if quiet is not None and quiet > silent_minutes else out
    last = (health or {}).get("last_pass") or {}
    since = last.get("finished") or (running.get("started") if isinstance(running, dict) else None)
    seen = _when(since)
    if seen is None:
        return {"state": UNKNOWN}
    state = STALLED if now - seen > timedelta(minutes=stale_minutes) else OK
    return {"state": state, "since": since}


def _rerun(run, name: str) -> tuple:
    """Ends the job's run, if any, and runs it again through this OS's scheduler (schtasks, a systemd user service,
    a launch agent, a crontab line): whether it started, and why not."""
    try:
        schedule_os.default_scheduler(OS_NAME, run).rerun(name)
    except schedule_os.ScheduleError as exc:
        return False, str(exc)
    return True, ""


def _recorded(board: Board, project: str) -> dict:
    try:
        got = json.loads(state_path(board, project).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _record(board: Board, project: str, since: str, now: datetime, kept: Optional[int] = None,
            unread: Optional[int] = None) -> None:
    path = state_path(board, project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"since": since, "at": now.isoformat(timespec="seconds"),
                                **({"not_ended": kept} if kept else {}),
                                **({"unread": unread} if unread else {})}), encoding="utf-8")


def _unread_line(pid: object, name: str) -> str:
    return (f"{SERVICE} pid {pid} may still run and hold the lock: scheduled task {name!r} was started again "
            "without it being ended")


def _probes() -> service_restart.Probes:
    """How the watchdog reads and ends a pass's process: the ones service-restart uses."""
    return service_restart.Probes()


def _recover(board: Board, project: str, name: str, since: str, now: datetime,
             run, head: str, old: Optional[service_restart.Own] = None,
             probes: Optional[service_restart.Probes] = None,
             sleep: Callable[[float], None] = time.sleep) -> List[str]:
    """Ends the pass's old process tree, when the health file names one (service_restart.end_recorded: `schtasks /End`
    ends the task's run but leaves its python child, which keeps the lock a new run needs), then ends and runs the
    scheduled task once for this stall; a process that could not be ended is named and its task is not run again. A pid
    Windows refuses whose process cannot be told from another is not ended, and the task is run again (the pid may be
    another process's) without claiming the old one ended. Returns the log line and, when the project's session was
    told, that line too."""
    ended, go, unread = ("", True, False) if old is None else service_restart.end_recorded_unread(
        SERVICE, old, probes or _probes(), sleep)
    _record(board, project, since, now, None if go else old.pid, old.pid if unread else None)
    said = f"{head}; {ended}" + ("; " if ended and go else "")
    if go:
        started, why = _rerun(run, name)
        said += (f"could not run scheduled task {name!r}: {why}" if not started
                 else _unread_line(old.pid, name) if unread else f"ended and reran scheduled task {name!r}")
    told = pr_notify.note(board, project, f"stall {since}", f"pr-watch {project}: {said}")
    return [f"stall: {said}"] + ([told] if told else [])


def check(board: Board, project: str, health: Optional[dict], now: datetime,
          stale_minutes: float = pr_service.STALE_MINUTES,
          running_minutes: float = RUNNING_MINUTES, run=subprocess.run,
          alive: Optional[Callable[[object], bool]] = None,
          silent_minutes: float = SILENT_MINUTES, probes: Optional[service_restart.Probes] = None,
          sleep: Callable[[float], None] = time.sleep) -> dict:
    """The state of the service with the problems it adds; a stalled service,
    or a silent pass (ADR-0106), gets its scheduled task ended and run again
    once per stall or pass, a silent pass's process tree ended first, logged
    and told to the project's session. A running pass is only reported."""
    out = classify(health, now, stale_minutes, alive, silent_minutes)
    out["problems"] = []
    if out["state"] == RUNNING:
        if out["minutes"] is not None and out["minutes"] > running_minutes:
            out["problems"].append(f"a pass has run {out['minutes']} minutes (pid {out['pid']}, "
                                   f"started {out['started']}); it is left running")
    elif out["state"] == SILENT:
        head = (f"the pass started {out['started']} (pid {out['pid']}) has logged no step for "
                f"{out['quiet_minutes']} minutes")
        old = service_restart.Own(out["pid"], service_restart._when(out["started"]),
                                  pr_service.paths(board, project).health)
        out["problems"] = _stalled(board, project, f"silent {out['started']}", now, run, head, old, probes, sleep)
    elif out["state"] == STALLED:
        out["problems"] = _stalled(board, project, out["since"], now, run)
    return out


def _stalled(board: Board, project: str, since: str, now: datetime, run,
             head: Optional[str] = None, old: Optional[service_restart.Own] = None,
             probes: Optional[service_restart.Probes] = None,
             sleep: Callable[[float], None] = time.sleep) -> List[str]:
    head = head or f"no pass has finished since {since} and no process runs one"
    try:
        name = task_name(board, project)
    except ProjectError as exc:
        return [f"{head}; {exc}"]
    if name is None:
        return [f"{head}; set watch_task in the project config to the scheduled job's name (a Windows task, "
                "a systemd user timer, a crontab line or a launch agent) to have it rerun"]
    recorded = _recorded(board, project)
    if recorded.get("since") == since:
        if recorded.get("not_ended"):
            return [f"{head}; {SERVICE} pid {recorded['not_ended']} could not be ended for it, so scheduled task "
                    f"{name!r} was not rerun"]
        if recorded.get("unread"):
            return [f"{head}; {_unread_line(recorded['unread'], name)}, and no pass has finished"]
        return [f"{head}; scheduled task {name!r} was rerun for it and no pass has finished"]
    lines = _recover(board, project, name, since, now, run, head, old, probes, sleep)
    stamp = now.isoformat(timespec="seconds")
    pr_service.append_log(pr_service.paths(board, project).log, [f"{stamp} {line}" for line in lines])
    return [lines[0][len("stall: "):]]
