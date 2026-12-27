"""The one inbox line a lane gets when the push command that ran its pre-push precheck was gone before the precheck ended."""

import ctypes
import os
import re
import subprocess
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from agent_tools import lane_status, posix_ps, precheck
from tasks import pipe_inbox, pr_notify
from tasks.board import Board, records_dir

FAILED = re.compile(r"^(\S+): fail$")
Sender = Callable[..., str]
Table = Dict[int, Tuple[int, str]]
MAX_DEPTH = 64
SNAPSHOT_PROCESSES = 0x2


class _Entry(ctypes.Structure):
    _fields_ = [("size", ctypes.c_ulong), ("usage", ctypes.c_ulong), ("pid", ctypes.c_ulong),
                ("heap", ctypes.c_size_t), ("module", ctypes.c_ulong), ("threads", ctypes.c_ulong),
                ("ppid", ctypes.c_ulong), ("priority", ctypes.c_long), ("flags", ctypes.c_ulong),
                ("exe", ctypes.c_wchar * 260)]


def _windows_table() -> Table:
    kernel = ctypes.windll.kernel32
    kernel.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel.CreateToolhelp32Snapshot.argtypes = [ctypes.c_ulong, ctypes.c_ulong]
    kernel.Process32FirstW.argtypes = kernel.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Entry)]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.CreateToolhelp32Snapshot(SNAPSHOT_PROCESSES, 0)
    if handle in (None, ctypes.c_void_p(-1).value):
        return {}
    table: Table = {}
    try:
        entry = _Entry()
        entry.size = ctypes.sizeof(_Entry)
        more = kernel.Process32FirstW(handle, ctypes.byref(entry))
        while more:
            table[entry.pid] = (entry.ppid, entry.exe)
            more = kernel.Process32NextW(handle, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(handle)
    return table


def _proc_table(proc: Path = Path("/proc")) -> Table:
    table: Table = {}
    for folder in proc.iterdir():
        if not folder.name.isdigit():
            continue
        try:
            text = (folder / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        name, _, rest = text.partition(" (")[2].rpartition(") ")
        fields = rest.split()
        if len(fields) >= 2 and fields[1].isdigit():
            table[int(folder.name)] = (int(fields[1]), name)
    return table


def process_table(proc: Path = Path("/proc"), run: Callable = subprocess.run) -> Table:
    """{pid: (parent pid, program name)} of the running processes, from /proc, else (macOS, the BSDs) from ps; empty where
    neither can be read."""
    if os.name == "nt":
        return _windows_table()
    if posix_ps.has_proc(proc):
        return _proc_table(proc)
    return posix_ps.table(run)


def is_git(name: str) -> bool:
    base = name.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return base in ("git", "git.exe")


def client_pid(table: Optional[Table] = None, start: Optional[int] = None) -> int:
    """The pid of the nearest git process above `start` (this process), or 0 when the table has none: with no
    reliable pid the notice is never sent. Read it while the push command is alive; a dead parent leaves no name."""
    known = process_table() if table is None else table
    pid = os.getpid() if start is None else start
    for _ in range(MAX_DEPTH):
        parent = known.get(pid, (0, ""))[0]
        if not parent or parent == pid:
            return 0
        if is_git(known.get(parent, (0, ""))[1]):
            return parent
        pid = parent
    return 0


def verdict(status: int, lines: List[str]) -> str:
    if not status:
        return "precheck passed, but the push command was gone, so nothing was pushed: run git push again"
    failed = [m.group(1) for m in map(FAILED.match, lines) if m]
    return f"precheck refused ({', '.join(failed) or 'see the checks'}), and the push command was gone; nothing was pushed"


def head_of(repo: str, run: precheck.Runner = precheck.run_process) -> str:
    """branch@sha12 of the checkout's HEAD, or an empty string when git cannot say."""
    code, out = run(["git", "--no-optional-locks", "-C", repo, "rev-parse", "--abbrev-ref", "HEAD", "HEAD"], repo, None)
    parts = out.split()
    return f"{parts[0]}@{parts[1][:12]}" if code == 0 and len(parts) == 2 else ""


def after(project: str, repo: str, status: int, lines: List[str], client: int,
          alive: Callable[[int], bool] = lane_status.alive, send: Sender = pr_notify.note,
          home: Optional[Path] = None, board: Optional[Board] = None, run: precheck.Runner = precheck.run_process) -> str:
    """Tells the lane's inbox the result when the push command `client` is gone; returns the line sent or why none
    was, "" when it still runs or no pid was found. A lane file that cannot be read sends the line to the project's
    inbox with the lane named."""
    if not client or alive(client):
        return ""
    where = head_of(repo, run)
    if not where:
        return ""
    board = board or Board(records_dir() / "tasks")
    lane = pipe_inbox.lane_name(Path(repo))
    key = f"push-notice {where} pid {client}"
    text = f"pre-push {where}: {verdict(status, lines)}"
    if lane:
        said = send(board, project, key, text, to=lambda _board, name: pipe_inbox.lane_inbox(name, lane, home or Path.home()))
        if not said.startswith("notify:"):
            return said
        text = f"for {lane} (its inbox is gone): {text}"
    return send(board, project, key, text)
