"""The machine's processes for reap: one Win32_Process table from PowerShell, the MSYS listing that links a pipeline's peers, and the parentless families they form (ADR-0156)."""

import json
import os
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime

from agent_tools import posix_ps, test_lock

QUERY = ("Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,CommandLine,CreationDate,"
         "WorkingSetSize | ConvertTo-Json -Compress")
READ_TIMEOUT_S = 120
DATE = re.compile(r"/Date\((-?\d+)\)/")
PS_ROW = re.compile(r"^\s*[A-Za-z]?\s*(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s")
MB = 1048576
WINDOWS = os.name == "nt"


class ReapError(Exception):
    """The process table or the reap config cannot be read; the message names the fix."""


@dataclass(frozen=True)
class Proc:
    pid: int
    ppid: int | None
    name: str
    command: str | None
    started: float | None
    mb: float


@dataclass
class Family:
    """Parentless processes with everything below them, joined when they share an MSYS process group or parent (a
    pipeline's peers), with the gone parent pids and the verdict."""
    ppids: list[int]
    roots: list[Proc]
    members: list[Proc]
    reap: bool = False
    reason: str = ""

    @property
    def mb(self) -> float:
        return sum(p.mb for p in self.members)


def read_table(run=subprocess.run) -> list:
    """Every process's row: off Windows from ps (posix_ps.detail), else from one PowerShell Get-CimInstance call, parsed from its JSON."""
    if not WINDOWS:
        rows = posix_ps.detail(run)
        if not rows:
            raise ReapError("cannot read the process table: ps -axo printed no rows; install ps (procps)")
        return rows
    try:
        done = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", QUERY], capture_output=True,
                   check=False, timeout=READ_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ReapError(f"cannot read the process table: {exc}; reap runs on Windows with PowerShell") from None
    if done.returncode != 0:
        text = (done.stderr or b"").decode("utf-8", "replace").strip()[:300]
        raise ReapError(f"Get-CimInstance Win32_Process failed: {text}")
    try:
        rows = json.loads((done.stdout or b"").decode("utf-8", "replace"))
    except ValueError as exc:
        raise ReapError(f"the process table is not JSON: {exc}") from None
    rows = [rows] if isinstance(rows, dict) else rows
    if not isinstance(rows, list) or not rows:
        raise ReapError("the process table is empty")
    return rows


def read_msys(output=test_lock._ps_output) -> dict[int, tuple[int, int, int]] | None:
    """{Windows pid: (MSYS pid, MSYS parent pid, process group)} from the MSYS `ps` listing; None with no listing."""
    text = output()
    if not text:
        return None
    rows = (PS_ROW.match(line) for line in text.splitlines())
    return {int(m.group(4)): (int(m.group(1)), int(m.group(2)), int(m.group(3))) for m in rows if m} or None


def _started(value) -> float | None:
    if not isinstance(value, str):
        return None
    found = DATE.search(value)
    if found:
        return int(found.group(1)) / 1000
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return None


def _int(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def parse(rows: list) -> list[Proc]:
    """One Proc per row with a pid; a field that cannot be read is None, which keeps the process's family."""
    procs = []
    for row in rows:
        if not isinstance(row, dict) or _int(row.get("ProcessId")) is None:
            continue
        name, command = row.get("Name"), row.get("CommandLine")
        procs.append(Proc(row["ProcessId"], _int(row.get("ParentProcessId")), name if isinstance(name, str) else "",
                          command if isinstance(command, str) and command.strip() else None,
                          _started(row.get("CreationDate")), (_int(row.get("WorkingSetSize")) or 0) / MB))
    return procs


def real_parent(proc: Proc, by: dict) -> Proc | None:
    """The parent, or None when the parent pid runs no process or, both start times known, one started after this
    one (a reused pid); with a start time unknown the pid's process counts as the parent, which keeps the family."""
    parent = by.get(proc.ppid) if proc.ppid is not None else None
    if parent is None or parent.pid == proc.pid:
        return None
    if proc.started is not None and parent.started is not None and parent.started > proc.started:
        return None
    return parent


def _below(roots: list[Proc], kids: dict) -> list[Proc]:
    found, todo, seen = [], list(roots), set()
    while todo:
        proc = todo.pop(0)
        if proc.pid not in seen:
            seen.add(proc.pid)
            found.append(proc)
            todo += kids.get(proc.pid, [])
    return found


def _find(links: list[int], i: int) -> int:
    while links[i] != i:
        links[i] = links[links[i]]
        i = links[i]
    return i


def _joined(groups: list[tuple[int, list[Proc], list[Proc]]], msys: dict) -> list[list[int]]:
    """The group indexes joined: two groups whose members share an MSYS pid, parent pid or process group (pid 1,
    the MSYS init, aside) are one family."""
    links = list(range(len(groups)))
    owner: dict[int, int] = {}
    for i, (_, _, members) in enumerate(groups):
        for proc in members:
            for key in (k for k in msys.get(proc.pid, ()) if k > 1):
                if key in owner:
                    links[_find(links, i)] = _find(links, owner[key])
                else:
                    owner[key] = i
    joined: dict[int, list[int]] = {}
    for i in range(len(groups)):
        joined.setdefault(_find(links, i), []).append(i)
    return list(joined.values())


def families(procs: list[Proc], msys: dict | None = None) -> list[Family]:
    """Every process with no real parent starts a group, one per gone parent pid; the groups an MSYS link joins are
    one family, its roots first, then everything below them."""
    by = {p.pid: p for p in procs}
    kids: dict[int, list[Proc]] = {}
    gone: dict[int | None, list[Proc]] = {}
    for proc in procs:
        parent = real_parent(proc, by)
        if parent is None:
            gone.setdefault(proc.ppid, []).append(proc)
        else:
            kids.setdefault(parent.pid, []).append(proc)
    groups = [(ppid, roots, _below(roots, kids)) for ppid, roots in sorted(gone.items(), key=lambda kv: kv[0] or 0)]
    found = []
    for indexes in _joined(groups, msys or {}):
        roots = [r for i in indexes for r in groups[i][1]]
        below = [m for i in indexes for m in groups[i][2] if m not in roots]
        found.append(Family([groups[i][0] for i in indexes], roots, roots + below))
    return found
