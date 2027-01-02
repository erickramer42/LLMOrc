"""The capacity line of `agent_tools round` and the two numbers `dispatch nightly` adds: build slots in use, free memory against the floor, CPU idle, hosts.json's places in use, running dispatch jobs and the wait of queued CI runs; read only, each reader injected."""

import json
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from agent_tools import build_busy, build_lock, ci, hosts, hosts_state, lane_config, posix_ps, turn
from tasks import dispatch_config, dispatch_state
from tasks.projects import ProjectError, load_project, projects_path

CPU_SPAN_S = 0.25
RUNS_PER_PAGE = 100
STALE_QUEUED_H = 24
UNREAD = "unread"
READ_FAILS = (turn.TurnError, lane_config.LaneConfigError, ci.CiError, dispatch_config.DispatchError, OSError, ValueError, KeyError,
              TypeError, json.JSONDecodeError)


@dataclass(frozen=True)
class Machine:
    """This project's build slots and the machine's memory and CPU; a number that could not be read is None."""
    used: Optional[int] = None
    count: Optional[int] = None
    free_gb: Optional[float] = None
    floor_gb: Optional[float] = None
    cpu_idle: Optional[float] = None


@dataclass
class Readers:
    """What the line reads: the machine, each project's running jobs, each repository's queued-run wait in minutes (None for one not read), and
    the hosts' part (`hosts linux1 1/1, laptop1 drained`, empty with no hosts.json)."""
    machine: Callable[[], Machine]
    jobs: Callable[[], dict]
    queue: Callable[[], dict]
    hosts: Callable[[], str] = lambda: ""


def machine_text(m: Machine) -> list[str]:
    slots = UNREAD if m.used is None or m.count is None else f"{m.used} of {m.count}"
    floor = "" if m.floor_gb is None else f" (floor {m.floor_gb:g} GB)"
    free = UNREAD if m.free_gb is None else f"{m.free_gb:.1f} GB"
    idle = UNREAD if m.cpu_idle is None else f"{m.cpu_idle:.0f}%"
    return [f"build slots {slots}", f"free RAM {free}{floor}", f"cpu idle {idle}"]


def _each(label: str, found: dict, unit: str = "") -> str:
    if not found:
        return f"{label} none"
    return f"{label} " + ", ".join(f"{k} {UNREAD if v is None else format(v, 'g') + unit}" for k, v in sorted(found.items()))


def line(m: Machine, jobs: dict, queue: dict, hosts: str = "") -> str:
    """One line: `build slots 1 of 2; free RAM 14.2 GB (floor 8 GB); cpu idle 63%; hosts linux1 1/1, laptop1 drained; jobs havne 1, llmorch 0;
    ci queue o/havne 12 min`, the hosts' part only with a hosts.json."""
    queue = {k: None if v is None else round(v) for k, v in queue.items()}
    return "; ".join([*machine_text(m), *filter(None, [hosts]), _each("jobs", jobs), _each("ci queue", queue, " min")])


def lines(readers: Readers) -> list[str]:
    return [line(readers.machine(), readers.jobs(), readers.queue(), readers.hosts())]


def host_part(path: Optional[Path] = None, folder: Optional[Path] = None, now: Optional[float] = None) -> str:
    """The hosts' part from hosts.json and the places folder, no network call; `hosts unread` for a hosts.json that cannot be used."""
    try:
        return hosts_state.capacity(hosts.load(path or hosts.hosts_path()), folder, now)
    except hosts.HostsError:
        return f"hosts {UNREAD}"


def places(rules: dict, now: float) -> dict:
    """The builds each slot on this machine runs at once, leaving out a slot that counts in a pool (its builds hold a
    place in the pool too) and an ssh slot (its builds run on another host)."""
    return {name: rule.room(now) for name, rule in rules.items() if rule.counts_in is None and not rule.remote}


def slot_use(proj, now: float) -> tuple[Optional[int], Optional[int], Optional[float]]:
    """(builds holding a place, places, the memory floor in GB) of a project's slots, or Nones where its turn section cannot be
    read; with no status.verify_dir no build holds a place (the lock lives there), and the floor is kept."""
    try:
        root, plan = turn.parse(proj, None)
    except (turn.TurnError, lane_config.LaneConfigError, AttributeError):
        return None, None, None
    room = places(plan.rules, now)
    held = [] if root is None else [h for h in build_lock.live_holders(root, now) if h.slot in room]
    return len(held), sum(room.values()), plan.min_free_gb


def _cpu_times_windows() -> Optional[tuple[int, int]]:
    import ctypes

    class FileTime(ctypes.Structure):
        _fields_ = [("low", ctypes.c_ulong), ("high", ctypes.c_ulong)]

    idle, kernel, user = FileTime(), FileTime(), FileTime()
    if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        return None

    def whole(t: FileTime) -> int:
        return (t.high << 32) | t.low
    return whole(idle), whole(kernel) + whole(user)


def _cpu_times_linux() -> Optional[tuple[int, int]]:
    try:
        row = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0].split()
        ticks = [int(x) for x in row[1:9]]
    except (OSError, ValueError, IndexError):
        return None
    return ticks[3] + ticks[4], sum(ticks)


def cpu_times() -> Optional[tuple[int, int]]:
    """(idle, total) CPU time since boot, in the platform's unit; None where this platform has no reader."""
    if sys.platform.startswith("linux"):
        return _cpu_times_linux()
    if sys.platform == "darwin":
        return posix_ps.cpu_times()
    return _cpu_times_windows() if os.name == "nt" else None


def cpu_idle(read: Callable[[], Optional[tuple[int, int]]] = cpu_times, sleep: Callable[[float], None] = time.sleep) -> Optional[float]:
    """The percent of CPU time idle across a short sample, None when the two reads are missing or no time passed."""
    first = read()
    if first is None:
        return None
    sleep(CPU_SPAN_S)
    second = read()
    if second is None or second[1] <= first[1]:
        return None
    return max(0.0, min(100.0, 100.0 * (second[0] - first[0]) / (second[1] - first[1])))


def _stamp(text) -> Optional[float]:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def queued_wait(runs: list[dict], now: float) -> float:
    """The minutes the queued runs have waited so far, added up; a run queued longer than STALE_QUEUED_H is a ghost and adds nothing."""
    total = 0.0
    for run in runs:
        made = _stamp(run.get("created_at"))
        if run.get("status") in ("queued", "waiting", "pending") and made is not None and now - made <= STALE_QUEUED_H * 3600:
            total += max(0.0, now - made)
    return total / 60.0


def ci_queue(gh: ci.Gh, now: float) -> Optional[float]:
    """One repository's queued-run wait in minutes, None when GitHub did not answer."""
    try:
        runs = (gh.json(f"actions/runs?status=queued&per_page={RUNS_PER_PAGE}") or {}).get("workflow_runs") or []
    except READ_FAILS:
        return None
    return queued_wait(runs, now)


def day_wait(runs: list[dict], now: float) -> float:
    """The minutes the runs created in the window spent before they started (a run still queued, up to now), added up."""
    total = 0.0
    for run in runs:
        made = _stamp(run.get("created_at"))
        if made is None:
            continue
        began = _stamp(run.get("run_started_at"))
        queued = run.get("status") in ("queued", "waiting", "pending")
        if queued and now - made > STALE_QUEUED_H * 3600:
            continue
        end = now if queued else began
        if end is not None:
            total += max(0.0, end - made)
    return total / 60.0


def ci_day_wait(gh: ci.Gh, since: float, now: float) -> Optional[float]:
    """One repository's CI wait minutes for the runs created since `since`, None when GitHub did not answer."""
    day = datetime.fromtimestamp(since, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        runs = (gh.json(f"actions/runs?created=>={day}&per_page={RUNS_PER_PAGE}") or {}).get("workflow_runs") or []
    except READ_FAILS:
        return None
    return day_wait(runs, now)


def running_jobs(name: str) -> Optional[int]:
    """The dispatch jobs of a project running now (live runner), None for a project with no dispatcher."""
    try:
        cfg = dispatch_config.load(name)
    except dispatch_config.DispatchError:
        return None
    return sum(1 for r in dispatch_state.latest_per_item(dispatch_state.read_all(cfg.state_dir)) if dispatch_state.live(r))


def repos(file: Optional[Path] = None) -> dict:
    """{project: github repository} for each projects.json project that names one."""
    try:
        entries = json.loads((file or projects_path()).read_text(encoding="utf-8"))["projects"]
    except (OSError, ValueError, KeyError):
        return {}
    return {n: e["github"] for n, e in entries.items() if isinstance(e, dict) and e.get("github")}


def live_readers(proj, run=None, clock: Callable[[], float] = time.time) -> Readers:
    """The real readers for `agent_tools round`: this project's slots and the machine, every project's jobs and CI queue."""
    def machine() -> Machine:
        used, count, floor = slot_use(proj, clock())
        return Machine(used, count, build_lock.system_free_gb(), floor, cpu_idle())

    def jobs() -> dict:
        found = {n: running_jobs(n) for n in repos()}
        return {n: v for n, v in found.items() if v is not None}

    def queue() -> dict:
        return {repo: ci_queue(ci.Gh(repo, run), clock()) for repo in dict.fromkeys(repos().values())}
    return Readers(machine, jobs, queue, lambda: host_part(now=clock()))


@dataclass
class Day:
    """What `dispatch nightly` adds: a reader for each of the day's two numbers, in minutes (None for one not read)."""
    idle: Callable[[], Optional[float]]
    wait: Callable[[], Optional[float]]


def day_text(project: str, idle: Optional[float], wait: Optional[float]) -> str:
    return f"capacity {project}: idle build slots {_minutes(idle)}, CI wait {_minutes(wait)}"


def _minutes(value: Optional[float]) -> str:
    return UNREAD if value is None else f"{value:.0f} min"


def day_line(project: str, day: Day) -> str:
    return day_text(project, day.idle(), day.wait())


def live_day(cfg, now: datetime, hours: int, run=None) -> Day:
    """The real readers of a project's day: idle build-slot minutes from the busy file of its build state folder, CI wait from its repository's runs."""
    since = (now - timedelta(hours=hours)).timestamp()
    stamp = now.timestamp()

    def idle() -> Optional[float]:
        try:
            root, plan = turn.load(load_project(cfg.project, cfg.projects_file), None)
        except (turn.TurnError, lane_config.LaneConfigError, ProjectError, AttributeError, OSError, ValueError):
            return None
        return build_busy.idle_minutes(build_busy.read(root), places(plan.rules, stamp), since, stamp)

    def wait() -> Optional[float]:
        try:
            return ci_day_wait(ci.Gh(cfg.github, run, cfg.github_host), since, stamp)
        except ci.CiError:
            return None
    return Day(idle, wait)
