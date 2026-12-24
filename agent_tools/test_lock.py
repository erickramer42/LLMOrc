"""A per-machine queue and lock, one pair for the tests and one for the machine-wide build slot, shared with the shell turn scripts through one state folder."""

import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from agent_tools import build_slots, lane_status

POLL_S = 5.0
WINDOWS = os.name == "nt"
WINPID = re.compile(r"-w(\d+)-")
TICKET = re.compile(r"^(0?)(\d+)-(?:w\d+-)?(\d+)$")
PS_ROW = re.compile(r"^\s*[A-Za-z]?\s*(\d+)\s+\d+\s+\d+\s+(\d+)\s")
PS_PROGRAMS = ("ps", "C:/Program Files/Git/usr/bin/ps.exe")
TABLE_TTL_S = 2.0
REMOVE_TRIES = 50
REMOVE_PAUSE_S = 0.02
_memo: list = [0.0, None]
_program: list = []


def _ps_program() -> str | None:
    """The MSYS ps, looked for once, a miss kept."""
    if not _program:
        _program.append(next((found for name in PS_PROGRAMS if (found := shutil.which(name))), None))
    return _program[0]


def _ps_output() -> str | None:
    program = _ps_program()
    if program is None:
        return None
    try:
        done = subprocess.run([program], capture_output=True, check=False, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None


def parse_table(text: str | None) -> dict[int, int] | None:
    """{MSYS pid: Windows pid} from the MSYS `ps` listing; None when there is no listing or no row of it parses, so a
    listing in another shape reads as no table, not as every shell-script holder gone."""
    if not text:
        return None
    return {int(m.group(1)): int(m.group(2)) for m in map(PS_ROW.match, text.splitlines()) if m} or None


def msys_table() -> dict[int, int] | None:
    """The MSYS processes `kill -0` sees, asked of `ps` and kept for a moment; None where there is no MSYS ps."""
    if _memo[1] is not None and time.monotonic() - _memo[0] < TABLE_TTL_S:
        return _memo[1]
    found = parse_table(_ps_output())
    _memo[:] = [time.monotonic(), found]
    return found


@dataclass
class Who:
    """This run: the pid the shell scripts check (the wrapper's own, else ours) and the Windows pid this tool checks."""
    pid: int
    winpid: int
    tree: str
    stale_s: float = 6 * 3600.0


def who(tree: str, stale_hours: float = 6.0, env: dict | None = None, windows: bool = WINDOWS,
        table=msys_table) -> Who:
    """The pid the shell scripts `kill -0` is the wrapper's own, else this process's MSYS pid on Windows (found
    in the MSYS process table by its Windows pid), else the plain pid; the Windows pid is the one this tool checks."""
    env = os.environ if env is None else env
    shell = env.get("AGENT_TOOLS_TURN_SHELL_PID", "")
    own = os.getpid()
    pid = int(shell) if shell.isdigit() else own
    if windows and not shell.isdigit():
        known = table() or {}
        pid = next((m for m, w in known.items() if w == own), own)
    return Who(pid, own, tree, stale_hours * 3600.0)


def _read_int(path: Path) -> int | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None


def write_start(folder: Path, pid: int, start_of=lane_status.start_time) -> None:
    """The holder's `winstart` file, `<pid> <start time>` for the pid now in `winpid`; none when the start cannot be read."""
    began = start_of(pid)
    if began is None:
        (folder / "winstart").unlink(missing_ok=True)
        return
    (folder / "winstart").write_text(f"{pid} {began}\n", encoding="utf-8")


def _same_start(folder: Path, winpid: int, start_of) -> bool:
    try:
        pid, began = (folder / "winstart").read_text(encoding="utf-8").split()
    except (OSError, ValueError):
        return True
    if pid != str(winpid):
        return True
    now = start_of(winpid)
    return now is None or str(now) == began


def holder_alive(folder: Path, me: Who, now: float, is_alive=lane_status.alive, windows: bool = WINDOWS,
                 table=msys_table, start_of=lane_status.start_time) -> bool:
    """Whether the lock folder's holder runs: its `winpid` file first, whoever wrote it, and while `winstart` names that
    pid, only at the start time written there, so a pid another process took is a gone holder; only a holder with no
    `winpid` is judged by its pid, off Windows by the OS and on Windows by a fresh MSYS process table, never by `kill -0`."""
    winpid = _read_int(folder / "winpid")
    if winpid is not None:
        return is_alive(winpid) and _same_start(folder, winpid, start_of)
    pid = _read_int(folder / "pid")
    if pid is None:
        return _young(folder, me, now)
    if not windows:
        return is_alive(pid)
    return _msys_alive(pid, folder, me, now, table)


def _msys_alive(pid: int, path: Path, me: Who, now: float, table) -> bool:
    known = table()
    if known is not None and pid not in known:
        _memo[1] = None
        known = table()
    # trap: with no MSYS ps to ask, a shell script's pid cannot be checked: alive until stale_s
    return _young(path, me, now) if known is None else pid in known


def _young(path: Path, me: Who, now: float) -> bool:
    try:
        return now - path.stat().st_mtime < me.stale_s
    except OSError:
        return False


def ticket_alive(path: Path, me: Who, now: float, is_alive=lane_status.alive, windows: bool = WINDOWS,
                 table=msys_table) -> bool:
    found = WINPID.search(path.name)
    if found:
        return is_alive(int(found.group(1)))
    parsed = TICKET.match(path.name)
    if parsed and not windows:
        return is_alive(int(parsed.group(3)))
    if parsed:
        return _msys_alive(int(parsed.group(3)), path, me, now, table)
    return _young(path, me, now)


@dataclass
class Queue:
    """One named queue's folders: `<name>.lock`, `<name>.queue`, `<name>.priority` and `<name>.hold`."""
    root: Path
    name: str
    me: Who
    is_alive: object = lane_status.alive
    clock: object = time.time
    sleep: object = None
    windows: bool = WINDOWS
    table: object = msys_table
    ticket: Path | None = None
    held: Path | None = None
    last: Path | None = None
    said: list = field(default_factory=list)
    room: object = None
    start_of: object = lane_status.start_time

    @property
    def lock(self) -> Path:
        return self.root / f"{self.name}.lock"

    def places(self) -> int:
        return max(1, self.room()) if self.room else 1

    def lock_at(self, index: int) -> Path:
        return self.root / build_slots.lock_name(self.name, index)

    def locks(self) -> list[Path]:
        """Every lock folder of this line on disk, a place past the room it has now included."""
        stem = re.compile(rf"^{re.escape(self.name)}(?:\.(\d+))?\.lock$")
        try:
            found = [(int(m.group(1) or 1), p) for p in self.root.iterdir() if p.is_dir() and (m := stem.match(p.name))]
        except OSError:
            return []
        return [p for _, p in sorted(found)]

    @property
    def queue(self) -> Path:
        return self.root / f"{self.name}.queue"

    @property
    def hold(self) -> Path:
        return self.root / f"{self.name}.hold"

    def priority_rule(self) -> str:
        try:
            return (self.root / f"{self.name}.priority").read_text(encoding="utf-8").splitlines()[0].strip()
        except (OSError, IndexError):
            return ""

    @property
    def yields(self) -> Path:
        """`<name>.yield`: a file named as a ticket marks a run that waits on another lock and lets the line pass it."""
        return self.root / f"{self.name}.yield"

    def first_ticket(self) -> Path | None:
        """The oldest live ticket, a priority one (leading 0) first, past another run's ticket that lets the line pass
        it; a dead one is removed on the way."""
        try:
            names = sorted(p.name for p in self.queue.iterdir() if p.is_file())
        except OSError:
            return None
        now = self.clock()
        for name in names:
            path = self.queue / name
            if path == self.ticket:
                return path
            if not ticket_alive(path, self.me, now, self.is_alive, self.windows, self.table):
                path.unlink(missing_ok=True)
                (self.yields / name).unlink(missing_ok=True)
            elif not (self.yields / name).exists():
                return path
        return None

    def let_pass(self, on: bool) -> None:
        """This run's ticket keeps its place but lets the runs behind it by (on), or holds the line again (off)."""
        if self.ticket is None:
            return
        mark = self.yields / self.ticket.name
        if not on:
            mark.unlink(missing_ok=True)
        elif not mark.exists():
            self.yields.mkdir(parents=True, exist_ok=True)
            mark.write_text("", encoding="utf-8")

    def ready(self, priority: bool) -> bool:
        """Whether `attempt` would take a place now: first in line and a place free; nothing is taken."""
        if self.ticket is None or self.held_back(priority) or self.first_ticket() != self.ticket:
            return False
        return sum(1 for folder in self.locks() if self.alive(folder)) < self.places()

    def give_back(self) -> None:
        """The place held handed to the next in line, and this run's ticket back where it stood."""
        self.drop_lock()
        if self.ticket is None and self.last is not None:
            self.queue.mkdir(parents=True, exist_ok=True)
            self.ticket = self.last
            self.ticket.write_text(f"{self.me.tree}\n", encoding="utf-8")

    def alive(self, folder: Path) -> bool:
        return holder_alive(folder, self.me, self.clock(), self.is_alive, self.windows, self.table, self.start_of)

    def _take(self, folder: Path, label: str) -> bool:
        if folder.is_dir() and not self.alive(folder):
            shutil.rmtree(folder, ignore_errors=True)
        try:
            folder.mkdir(parents=True)
        except FileExistsError:
            return False
        (folder / "pid").write_text(f"{self.me.pid}\n", encoding="utf-8")
        (folder / "winpid").write_text(f"{self.me.winpid}\n", encoding="utf-8")
        write_start(folder, self.me.winpid, self.start_of)
        (folder / "tree").write_text(f"{self.me.tree}{label}\n", encoding="utf-8")
        return True

    def _take_free(self, label: str) -> Path | None:
        """A free place among those the line has now, taken; None while as many live holders as places hold the
        line's folders, one past the places it has now counted."""
        places, live = self.places(), 0
        for folder in self.locks():
            if self.alive(folder):
                live += 1
            else:
                shutil.rmtree(folder, ignore_errors=True)
        if live >= places:
            return None
        return next((f for f in map(self.lock_at, range(1, places + 1)) if self._take(f, label)), None)

    def enter(self, priority: bool) -> None:
        """This run's ticket, written at the end of the line (a priority one ahead of the plain ones)."""
        self.queue.mkdir(parents=True, exist_ok=True)
        stamp = time.time_ns()
        self.ticket = self.queue / f"{'0' if priority else ''}{stamp}-w{self.me.winpid}-{self.me.pid}"
        self.ticket.write_text(f"{self.me.tree}\n", encoding="utf-8")

    def held_back(self, priority: bool) -> bool:
        return not priority and self.hold.exists()

    def attempt(self, priority: bool, label: str = "", command: str = "") -> bool:
        """One try at the lock for a run that has a ticket: True when it is first in line and took a free place."""
        os.utime(self.ticket)
        if self.held_back(priority) or self.first_ticket() != self.ticket:
            return False
        taken = self._take_free(label)
        if taken is None:
            return False
        if command:
            (taken / "cmd").write_text(f"{command}\n", encoding="utf-8")
        self.held = taken
        self.let_pass(False)
        self.ticket.unlink(missing_ok=True)
        self.last, self.ticket = self.ticket, None
        return True

    def waiting_text(self, detail: bool) -> str:
        line = len(list(self.queue.iterdir())) if self.queue.is_dir() else 0
        return f"{line} in line, held by {self.holder_text(detail)}"

    def take_lock(self, priority: bool, label: str = "", say=print, what: str = "test lock", command: str = "") -> None:
        """Waits for the ticket's turn and the lock, held runs out first unless this run is a priority one. A
        command is recorded with the holder and named in the waiting line, which repeats when the line changes."""
        self.enter(priority)
        while True:
            if self.attempt(priority, label, command):
                return
            if self.held_back(priority):
                self.say_once(say, "hold", f"held for a priority run ({file_text(self.hold)})")
            else:
                text = self.waiting_text(bool(command))
                self.say_once(say, f"lock {text}" if command else "lock", f"waiting for the {what} ({text})")
            (self.sleep or time.sleep)(POLL_S)

    def holder_text(self, detail: bool = False) -> str:
        """The line's holders: each one's tree, and with detail its command and the time it took the lock."""
        found = [text for text in (self._holder(folder, detail) for folder in self.locks()) if text]
        return "; ".join(found) or "nobody"

    def _holder(self, folder: Path, detail: bool) -> str:
        tree = file_text(folder / "tree")
        if not detail or not tree:
            return tree
        command = file_text(folder / "cmd")
        try:
            since = datetime.fromtimestamp((folder / "tree").stat().st_mtime).strftime("%H:%M")
        except OSError:
            return tree
        return f"{tree}{' ' + command if command else ''} since {since}"

    def mark(self, pid: int | None) -> None:
        """The running child's pid as the holder's winpid while it runs, ours again after, each with its start time."""
        if self.held is not None:
            (self.held / "winpid").write_text(f"{pid or self.me.winpid}\n", encoding="utf-8")
            write_start(self.held, pid or self.me.winpid, self.start_of)

    def drop_lock(self) -> None:
        if self.held is not None:
            remove(self.held)
            self.held = None

    def release(self) -> None:
        if self.ticket is not None:
            self.let_pass(False)
            self.ticket.unlink(missing_ok=True)
            self.ticket = None
        self.drop_lock()

    def say_once(self, say, key: str, text: str) -> None:
        if key not in self.said:
            self.said.append(key)
            say(f"turn: {text}")


def remove(folder: Path, tries: int = REMOVE_TRIES) -> None:
    """The lock folder gone, tried again while a file in it is open: on Windows a file another run is reading is not
    deleted, and the folder left with this run's `winpid` in it would read as a live holder until the run ends."""
    for _ in range(tries):
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            return
        time.sleep(REMOVE_PAUSE_S)


def file_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
