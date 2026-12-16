"""A per-machine queue, test lock and build slots, shared with the shell turn scripts through one state folder."""

import os
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from agent_tools import lane_status

POLL_S = 5.0
WINDOWS = os.name == "nt"
WINPID = re.compile(r"-w(\d+)-")
TICKET = re.compile(r"^(0?)(\d+)-(?:w\d+-)?(\d+)$")


@dataclass
class Who:
    """This run: the pid the shell scripts check (the wrapper's own, else ours) and the Windows pid this tool checks."""
    pid: int
    winpid: int
    tree: str
    stale_s: float = 6 * 3600.0


def who(tree: str, stale_hours: float = 6.0, env: dict | None = None) -> Who:
    env = os.environ if env is None else env
    shell = env.get("AGENT_TOOLS_TURN_SHELL_PID", "")
    own = os.getpid()
    return Who(int(shell) if shell.isdigit() else own, own, tree, stale_hours * 3600.0)


def _read_int(path: Path) -> int | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None


def holder_alive(folder: Path, me: Who, now: float, is_alive=lane_status.alive, windows: bool = WINDOWS) -> bool:
    """Whether the lock or slot folder's holder runs: its winpid when this tool wrote one, its pid off Windows."""
    winpid = _read_int(folder / "winpid")
    if winpid is not None:
        return is_alive(winpid)
    pid = _read_int(folder / "pid")
    if pid is None:
        return _young(folder, me, now)
    if not windows:
        return is_alive(pid)
    # trap: a shell script's Windows pid is an MSYS pid no native call checks: alive until stale_s
    return _young(folder, me, now)


def _young(path: Path, me: Who, now: float) -> bool:
    try:
        return now - path.stat().st_mtime < me.stale_s
    except OSError:
        return False


def ticket_alive(path: Path, me: Who, now: float, is_alive=lane_status.alive, windows: bool = WINDOWS) -> bool:
    found = WINPID.search(path.name)
    if found:
        return is_alive(int(found.group(1)))
    parsed = TICKET.match(path.name)
    if parsed and not windows:
        return is_alive(int(parsed.group(3)))
    return _young(path, me, now)


@dataclass
class Queue:
    """One named queue's folders: `<name>.lock`, `<name>.queue`, `<name>.build`, `<name>.priority` and `<name>.hold`."""
    root: Path
    name: str
    me: Who
    is_alive: object = lane_status.alive
    clock: object = time.time
    sleep: object = None
    windows: bool = WINDOWS
    ticket: Path | None = None
    held: Path | None = None
    slot: Path | None = None
    said: list = field(default_factory=list)

    @property
    def lock(self) -> Path:
        return self.root / f"{self.name}.lock"

    @property
    def queue(self) -> Path:
        return self.root / f"{self.name}.queue"

    @property
    def slots(self) -> Path:
        return self.root / f"{self.name}.build"

    @property
    def hold(self) -> Path:
        return self.root / f"{self.name}.hold"

    def priority_rule(self) -> str:
        try:
            return (self.root / f"{self.name}.priority").read_text(encoding="utf-8").splitlines()[0].strip()
        except (OSError, IndexError):
            return ""

    def first_ticket(self) -> Path | None:
        """The oldest live ticket, a priority one (leading 0) first; a dead one is removed on the way."""
        try:
            names = sorted(p.name for p in self.queue.iterdir() if p.is_file())
        except OSError:
            return None
        now = self.clock()
        for name in names:
            path = self.queue / name
            if path == self.ticket or ticket_alive(path, self.me, now, self.is_alive, self.windows):
                return path
            path.unlink(missing_ok=True)
        return None

    def _take(self, folder: Path, label: str) -> bool:
        if folder.is_dir() and not holder_alive(folder, self.me, self.clock(), self.is_alive, self.windows):
            shutil.rmtree(folder, ignore_errors=True)
        try:
            folder.mkdir(parents=True)
        except FileExistsError:
            return False
        (folder / "pid").write_text(f"{self.me.pid}\n", encoding="utf-8")
        (folder / "winpid").write_text(f"{self.me.winpid}\n", encoding="utf-8")
        (folder / "tree").write_text(f"{self.me.tree}{label}\n", encoding="utf-8")
        return True

    def take_lock(self, priority: bool, label: str = "", say=print) -> None:
        """Waits for the ticket's turn and the lock, held runs out first unless this run is a priority one."""
        self.queue.mkdir(parents=True, exist_ok=True)
        stamp = time.time_ns()
        self.ticket = self.queue / f"{'0' if priority else ''}{stamp}-w{self.me.winpid}-{self.me.pid}"
        self.ticket.write_text(f"{self.me.tree}\n", encoding="utf-8")
        while True:
            os.utime(self.ticket)
            if not priority and self.hold.exists():
                self._say(say, "hold", f"held for a priority run ({_text(self.hold)})")
            elif self.first_ticket() == self.ticket and self._take(self.lock, label):
                self.held = self.lock
                self.ticket.unlink(missing_ok=True)
                self.ticket = None
                return
            else:
                line = len(list(self.queue.iterdir())) if self.queue.is_dir() else 0
                self._say(say, "lock", f"waiting for the test lock ({line} in line, held by "
                                       f"{_text(self.lock / 'tree') or 'nobody'})")
            (self.sleep or time.sleep)(POLL_S)

    def take_slot(self, priority: bool, say=print) -> None:
        names = ("0", "1") if priority else ("1",)
        while True:
            for name in names:
                if self._take(self.slots / name, ""):
                    self.slot = self.slots / name
                    return
            self._say(say, "slot", "waiting for a build slot")
            (self.sleep or time.sleep)(POLL_S)

    def mark(self, pid: int | None) -> None:
        """The running child's pid as the holder's winpid while it runs, ours again after."""
        for folder in (self.held, self.slot):
            if folder is not None:
                (folder / "winpid").write_text(f"{pid or self.me.winpid}\n", encoding="utf-8")

    def drop_lock(self) -> None:
        if self.held is not None:
            shutil.rmtree(self.held, ignore_errors=True)
            self.held = None

    def drop_slot(self) -> None:
        if self.slot is not None:
            shutil.rmtree(self.slot, ignore_errors=True)
            self.slot = None

    def release(self) -> None:
        if self.ticket is not None:
            self.ticket.unlink(missing_ok=True)
            self.ticket = None
        self.drop_lock()
        self.drop_slot()

    def _say(self, say, key: str, text: str) -> None:
        if key not in self.said:
            self.said.append(key)
            say(f"turn: {text}")


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
