"""What keeps a parentless process from reap: the pids in each project's lock and ticket folders, the runners of live dispatch job records, the running prepare canary, the live run-queue runs and coord restart runners, and the allowlist of long-lived services (ADR-0181)."""

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from agent_tools import lane_config, lane_status, test_lock
from tasks import dispatch_canary, dispatch_config, dispatch_state, run_queue, services_install
from tasks.board import records_dir
from tasks.projects import ProjectError, load_project, projects_path

DEFAULTS = Path(__file__).with_name("reap.json")
LOCK_FILES = ("pid", "winpid", "turnpid", "winstart", "place")
LINE_FOLDERS = (".queue", ".yield", ".priority", ".hold")
TICKET_PIDS = re.compile(r"-w(\d+)-(\d+)$")
LEAD = re.compile(r"^\s*(\d+)\b")


class GuardError(Exception):
    """The reap config cannot be read; the message names the fix."""


@dataclass
class Guards:
    """The pids that stay with why, the live jobs' items, whether the job records and the canary files could all be read, the service
    patterns, the process names reap may stop and the grace in seconds."""
    pids: dict[int, str] = field(default_factory=dict)
    jobs: set[str] = field(default_factory=set)
    jobs_known: bool = True
    canary_known: bool = True
    queued: dict[int, tuple[str, float]] = field(default_factory=dict)
    queue_known: bool = True
    restart_known: bool = True
    keep: list[tuple[str, re.Pattern]] = field(default_factory=list)
    names: frozenset[str] = frozenset()
    grace_s: float = 600.0
    notes: list[str] = field(default_factory=list)
    clients: frozenset[str] = frozenset()
    hosts: frozenset[str] = frozenset()
    script: re.Pattern | None = None


def config(proj, defaults: Path = DEFAULTS) -> dict:
    """keep, the service patterns (the defaults, then lanes.json reap.keep); names (reap.names in place of the
    defaults); grace_s (reap.grace_min, else the default); and the coding-agent client: its process names, and the
    script pattern that marks a client run by a script host such as node."""
    try:
        base = json.loads(defaults.read_text(encoding="utf-8"))
        section = lane_config.reap(proj) if proj is not None else {}
        pairs = list(base["keep"].items()) + [(f"a service matching {p!r}", p) for p in section.get("keep", [])]
        return {"keep": [(label, re.compile(pattern, re.I)) for label, pattern in pairs],
                "names": frozenset(n.lower() for n in section.get("names", base["names"])),
                "grace_s": float(section.get("grace_min", base["grace_min"])) * 60,
                "clients": frozenset(n.lower() for n in base["clients"]),
                "hosts": frozenset(n.lower() for n in base["client_scripts"]["names"]),
                "script": re.compile(base["client_scripts"]["pattern"], re.I)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, re.error, lane_config.LaneConfigError) as exc:
        raise GuardError(f"cannot read the reap config: {exc}; fix {defaults.name} or lanes.json reap") from None


def _numbers(text: str) -> list[int]:
    found = [int(m.group(1)) for line in text.splitlines() if (m := LEAD.match(line))]
    ticket = TICKET_PIDS.search(text.strip())
    return found + ([int(ticket.group(1)), int(ticket.group(2))] if ticket else [])


def _lock_numbers(folder: Path) -> list[int]:
    found = []
    for name in LOCK_FILES:
        try:
            found += _numbers((folder / name).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
    return found


def lock_pids(root: Path) -> dict[int, str]:
    """Each pid a lock folder's holder files name, and each a ticket in a line's folder names, with why it stays."""
    found: dict[int, str] = {}
    try:
        folders = sorted(p for p in root.iterdir() if p.is_dir())
    except OSError:
        return found
    for folder in folders:
        if folder.name.endswith(".lock"):
            for pid in _lock_numbers(folder):
                found.setdefault(pid, f"holds the {folder.name} lock")
        elif folder.name.endswith(LINE_FOLDERS):
            for name in test_lock.Queue.listed(folder):
                for pid in _numbers(name):
                    found.setdefault(pid, f"waits in {folder.name}")
    return found


def with_windows_pids(found: dict[int, str], table) -> dict[int, str]:
    """The pids with the Windows pid of each MSYS pid among them added, the MSYS table read only when there is a pid."""
    known = (table() or {}) if found else {}
    return found | {known[pid]: why for pid, why in found.items() if pid in known and known[pid] not in found}


def _project_names(path: Path) -> list[str]:
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))["projects"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [name for name, entry in entries.items() if isinstance(entry, dict)] if isinstance(entries, dict) else []


def all_locks(path: Path, notes: list[str]) -> dict[int, str]:
    """The lock and ticket pids of every project's verify state folder in projects.json."""
    found: dict[int, str] = {}
    for name in _project_names(path):
        try:
            root = lane_status.verify_dir(load_project(name, path))
        except (ProjectError, lane_config.LaneConfigError, OSError, ValueError) as exc:
            notes.append(f"project {name}: its verify state folder cannot be read ({exc})")
            continue
        if root is not None:
            found |= {pid: why for pid, why in lock_pids(root).items() if pid not in found}
    return found


def live_jobs(path: Path, notes: list[str]) -> tuple[dict[int, str], set[str], bool]:
    """The runner and client pids and the items of every running dispatch job record, and whether every dispatch
    project's records could be read."""
    pids: dict[int, str] = {}
    items: set[str] = set()
    known = True
    for name in services_install.dispatch_projects(path):
        try:
            state = dispatch_config.load(name, path).state_dir
        except dispatch_config.DispatchError as exc:
            notes.append(f"project {name}: its dispatch config cannot be read ({exc})")
            known = False
            continue
        if not dispatch_state.jobs_dir(state).is_dir():
            notes.append(f"project {name}: no job records at {dispatch_state.jobs_dir(state)}")
            known = False
            continue
        for rec in dispatch_state.read_all(state):
            if rec.get("state") == "running":
                items.add(str(rec["item"]))
                for key in ("runner_pid", "client_pid"):
                    if isinstance(rec.get(key), int):
                        pids.setdefault(rec[key], f"runs the live dispatch job {rec['item']}")
    return pids, items, known


def canary_pids(path: Path) -> tuple[dict[int, str], bool]:
    """The pid of every running prepare canary whose start time still matches, and whether every dispatch project's
    canary file could be read; a running canary with no pid or start recorded yet is a doubt."""
    pids: dict[int, str] = {}
    known = True
    for name in services_install.dispatch_projects(path):
        try:
            file = dispatch_canary.path(dispatch_config.load(name, path))
            state = json.loads(file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except (dispatch_config.DispatchError, OSError, ValueError):
            known = False
            continue
        if not isinstance(state, dict):
            known = False
        elif state.get("state") == "running":
            pid = state.get("pid")
            if not isinstance(pid, int) or not state.get("start"):
                known = False
            elif dispatch_state.alive_pid(pid) and lane_status.start_time(pid) == state["start"]:
                pids[pid] = f"runs the prepare canary of project {name}"
    return pids, known


def queue_runs(records: Path, now: datetime | None = None, alive=None, denied=None) -> tuple[dict[int, tuple[str, float]], bool]:
    """Each live run-queue run of every project: its pid with why it stays and the epoch second its start record was written
    (reap keeps the pid only for a process started near then, so a reused pid goes), and whether every record could be read.
    An unreadable start record, a bad start time, or a run with no pid yet is a doubt."""
    now = now or datetime.now(timezone.utc)
    alive, denied = alive or lane_status.alive, denied or lane_status.denied
    runs: dict[int, tuple[str, float]] = {}
    try:
        atts, unreadable = run_queue.latest(Path(records) / "run_queue")
    except OSError:
        return runs, False
    known = not unreadable
    for att in atts:
        try:
            if run_queue.outcome(att, now, alive, denied) != run_queue.RUNNING:
                continue
            began = run_queue._moment(att["started_utc"]).timestamp()
        except (KeyError, ValueError, TypeError):
            known = False
            continue
        if isinstance(att.get("pid"), int):
            runs[att["pid"]] = (f"runs the live run-queue run {att.get('item', att['path'].name)} of project {att['project']}", began)
        else:
            known = False
    return runs, known


def restart_pids(records: Path) -> tuple[dict[int, str], bool]:
    """The pid of every `coord restart --run` whose request file names it and whose start time still matches, and whether
    every request file could be read."""
    pids: dict[int, str] = {}
    known = True
    for file in sorted((Path(records) / "coord").glob("*-restart.json")):
        try:
            request = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            known = False
            continue
        if not isinstance(request, dict):
            known = False
        elif isinstance(request.get("run_pid"), int):
            pid = request["run_pid"]
            if lane_status.alive(pid) and request.get("run_start") and lane_status.start_time(pid) == request["run_start"]:
                pids[pid] = f"runs the coord restart of {file.name.removesuffix('-restart.json')}"
    return pids, known


def gather(proj, path: Path | None = None, table=test_lock.msys_table, records: Path | None = None) -> Guards:
    """Every guard for one reap: the project's config, and the locks, job records, run-queue runs and coord restarts of every project."""
    path = Path(path or projects_path())
    records = Path(records or records_dir())
    answer = Guards(**config(proj))
    locks = with_windows_pids(all_locks(path, answer.notes), table)
    runners, answer.jobs, answer.jobs_known = live_jobs(path, answer.notes)
    canary, answer.canary_known = canary_pids(path)
    answer.queued, answer.queue_known = queue_runs(records)
    restarts, answer.restart_known = restart_pids(records)
    kept = runners | canary | restarts
    answer.pids = ({os.getpid(): "is this reap"} | kept | {pid: why for pid, why in locks.items() if pid not in kept})
    return answer
