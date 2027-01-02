"""The hosts today's keys imply (ADR-0242), read with no change to any of them."""

import json
import re
import subprocess
from pathlib import Path
from typing import Callable

from agent_tools import backup_remote, build_slots
from agent_tools.hosts import NAME, Host, merge
from tasks import profile_pin
from tasks.projects import ProjectError, load_project

Git = Callable[[Path, list], str]


def run_git(root: Path, args: list) -> str:
    """A local git read in the project's clone (no network): its output, empty when it fails."""
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def mirror_address(url: str) -> str:
    """The user@host of an ssh remote URL (`ssh://user@host/path` or `user@host:path`), empty for any other."""
    found = re.match(r"^ssh://([^/@]+@[^/:]+)", url) or re.match(r"^([^/@:]+@[^/:]+):", url)
    return found.group(1) if found else ""


def _lanes(proj) -> dict:
    if proj.profile is None:
        return {}
    try:
        data = json.loads((proj.profile / "lanes.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return data if isinstance(data, dict) else {}


def _turn(project: str, turn: dict, notes: list) -> list[Host]:
    from agent_tools import turn as turn_mod
    from agent_tools import turn_overflow
    queues = turn.get("queues") if isinstance(turn.get("queues"), dict) else {}
    out = []
    try:
        rules = build_slots.parse(turn.get("slots"), queues)
    except build_slots.SlotError as exc:
        notes.append(f"{project}: turn.slots not read: {exc}")
        rules = {}
    for rule in rules.values():
        if rule.remote:
            out.append(Host(rule.name, "ssh", "linux", address_env=rule.host_env, roles=("build", "mutation"), src=rule.src,
                            lock=rule.host_lock, connect_timeout_s=rule.connect_timeout_s, max_jobs=rule.count,
                            source=f"{project} turn.slots.{rule.name}", projects=(project,)))
    for queue, entry in queues.items():
        if not (isinstance(entry, dict) and "overflow" in entry):
            continue
        try:
            over = turn_overflow.parse(entry["overflow"], queue)
        except turn_mod.TurnError as exc:
            notes.append(f"{project}: {exc}")
            continue
        out.append(Host(over.slot, "ssh", "windows", address_env=over.host_env, roles=("test",), src_env=over.src_env,
                        connect_timeout_s=over.connect_timeout_s, source=f"{project} turn.queues.{queue}.overflow",
                        projects=(project,)))
    return out


def _resources(project: str, proj) -> list[Host]:
    from agent_tools import roadmap
    from tasks import run_queue
    try:
        items = roadmap.read(roadmap.config(proj).file)
    except (roadmap.RoadmapError, OSError, ValueError):
        return []
    names = dict.fromkeys(s["resource"] for s in map(run_queue.spec, items) if s)
    return [Host(n, "local", roles=("gpu",), source=f"{project} run.resource", projects=(project,)) for n in names if NAME.match(n)]


def _run_in(project: str, block) -> list[Host]:
    from tasks import dispatch_iso
    try:
        run_in = dispatch_iso.parse(block)
    except ValueError:
        return []
    if run_in is None:
        return []
    return [Host("run-in", "wsl" if run_in.mode == "distro" else "docker", "linux", distro=run_in.wsl or "",
                 image=run_in.image or "", roles=("agent",), source=f"{project} dispatch.run_in", projects=(project,))]


def _project(name: str, entry: dict, projects_file: Path, git: Git, notes: list) -> list[Host]:
    try:
        proj = load_project(name, projects_file)
    except ProjectError as exc:
        notes.append(f"{name}: not read: {exc}")
        return []
    try:
        lanes = _lanes(proj)
    except (OSError, ValueError) as exc:
        notes.append(f"{name}: lanes.json not read: {exc}")
        lanes = {}
    out = _turn(name, lanes["turn"], notes) if isinstance(lanes.get("turn"), dict) else []
    copies = lanes.get("copies")
    if isinstance(copies, dict) and isinstance(copies.get("host_env"), str) and build_slots.VARIABLE.match(copies["host_env"]):
        out.append(Host("copies", "ssh", "linux", address_env=copies["host_env"], source=f"{name} copies.host_env",
                        projects=(name,)))
    backup = entry.get("state_backup")
    host = backup.get("host") if isinstance(backup, dict) else None
    if isinstance(host, str) and backup_remote.HOST.fullmatch(host):
        out.append(Host("backup", "ssh", address=host, roles=("backup",), source=f"{name} state_backup.host",
                        projects=(name,)))
    remote = git(proj.root, ["config", "--get", backup_remote.MIRROR_KEY])
    address = mirror_address(git(proj.root, ["remote", "get-url", remote])) if remote else ""
    if address:
        out.append(Host("mirror", "ssh", address=address, roles=("mirror",), source=f"{name} {backup_remote.MIRROR_KEY}",
                        projects=(name,)))
    out += _resources(name, proj)
    dispatch = entry.get("dispatch")
    return out + (_run_in(name, dispatch.get("run_in")) if isinstance(dispatch, dict) else [])


def read(projects_file: Path, git: Git = run_git) -> tuple[list[Host], list[str]]:
    """(the implied hosts, each the same machine once; a note per project or key that could not be read)."""
    notes: list[str] = []
    try:
        data = json.loads(profile_pin.read_path(projects_file).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [], []
    except (OSError, ValueError) as exc:
        return [], [f"projects.json not read: {exc}"]
    projects = data.get("projects") if isinstance(data, dict) else None
    found: list[Host] = []
    for name, entry in (projects.items() if isinstance(projects, dict) else ()):
        if isinstance(entry, dict):
            for host in _project(name, entry, projects_file, git, notes):
                merge(found, host, name)
    return found, notes


def project_names(projects_file: Path) -> tuple:
    try:
        data = json.loads(profile_pin.read_path(projects_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    projects = data.get("projects") if isinstance(data, dict) else None
    return tuple(projects) if isinstance(projects, dict) else ()
