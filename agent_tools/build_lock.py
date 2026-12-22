"""The machine-wide build slot: one build at a time, first come first served, in the test lock's state folder."""

import os
import posixpath
import re
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, NamedTuple

from agent_tools import lane_status, test_lock

MARKER = "AGENT_TOOLS_BUILD_LOCK"
NAME = "build"
TEST_NAME = "verify"
MEMORY_MARK = "memory-wait"
GIB = 1024 ** 3
DEFAULT_MEMORY_WAIT_S = 600.0
OLLAMA_ROW = re.compile(r"^(\S+)\s+\S+\s+(\d+(?:\.\d+)?)\s*(GB|MB)\b")
READ_TIMEOUT_S = 10


class TurnError(Exception):
    """The turn section is missing or cannot be used, or the build was refused; the message names the fix."""


class LowMemory(TurnError):
    """Free memory stayed below the floor for the whole wait; the message names the biggest holder and the free memory."""


def say_stderr(text: str) -> None:
    print(text, file=sys.stderr)


def system_free_gb() -> float | None:
    """Available physical memory in GB, None where this platform has no reader."""
    if sys.platform.startswith("linux"):
        try:
            for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024 / GIB
        except (OSError, ValueError, IndexError):
            return None
        return None
    if os.name == "nt":
        return _windows_free_gb()
    return None


def _windows_free_gb() -> float | None:
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                    ("avail", ctypes.c_ulonglong), ("total_page", ctypes.c_ulonglong),
                    ("avail_page", ctypes.c_ulonglong), ("total_virtual", ctypes.c_ulonglong),
                    ("avail_virtual", ctypes.c_ulonglong), ("avail_extended", ctypes.c_ulonglong)]

    status = Status()
    status.length = ctypes.sizeof(Status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return status.avail / GIB


def _run(argv: list[str]) -> str:
    try:
        done = subprocess.run(argv, capture_output=True, check=False, timeout=READ_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else ""


def ollama_model(listing: str) -> str:
    """The largest model `ollama ps` lists, as `ollama <name> <size>`; empty when none is loaded."""
    best = ("", 0.0, "")
    for line in listing.splitlines()[1:]:
        found = OLLAMA_ROW.match(line.strip())
        if found:
            size = float(found.group(2)) * (1 if found.group(3) == "GB" else 1 / 1024)
            if size > best[1]:
                best = (found.group(1), size, f"{found.group(2)} {found.group(3)}")
    return f"ollama {best[0]} {best[2]}" if best[0] else ""


def biggest_process(listing: str, windows: bool) -> str:
    """The largest process of `tasklist /fo csv /nh` or `ps -eo rss=,comm=`, as `<name> <size> GB`."""
    best = ("", 0.0)
    for line in listing.splitlines():
        if windows:
            cells = [c.strip('"') for c in line.split('","')]
            kib = re.sub(r"\D", "", cells[4]) if len(cells) >= 5 else ""
            name = cells[0].lstrip('"')
        else:
            parts = line.split(None, 1)
            kib, name = (parts[0], parts[1].strip()) if len(parts) == 2 else ("", "")
        if kib.isdigit() and int(kib) / 1024 ** 2 > best[1]:
            best = (name, int(kib) / 1024 ** 2)
    return f"{best[0]} {best[1]:.1f} GB" if best[0] else ""


def loaded_model(run: Callable[[list[str]], str] = _run) -> str:
    """The largest model `ollama ps` lists now, as `ollama <name> <size>`; empty when none is loaded or Ollama does not answer."""
    return ollama_model(run(["ollama", "ps"]))


def biggest_holder(run: Callable[[list[str]], str] = _run, windows: bool = os.name == "nt") -> str:
    """An Ollama model from `ollama ps` when one is loaded, else the largest process; `unknown` when neither reads."""
    model = loaded_model(run)
    if model:
        return model
    listing = run(["tasklist", "/fo", "csv", "/nh"] if windows else ["ps", "-eo", "rss=,comm=", "--sort=-rss"])
    return biggest_process(listing, windows) or "unknown"


def normal(path: str) -> str:
    """A path as one spelling: forward slashes, no trailing slash, and on Windows `e:/` for `/e/` and `/cygdrive/e/`, case folded."""
    text = path.replace("\\", "/")
    drive = re.match(r"^/(?:cygdrive/)?([A-Za-z])(?:/|$)", text) if os.name == "nt" else None
    if drive:
        text = f"{drive.group(1)}:/{text[drive.end():]}"
    text = posixpath.normpath(text) if text else text
    return text.lower() if os.name == "nt" else text


class Wait(NamedTuple):
    """A run held back: `slot` queued in the build line behind the holder, `memory` holding the slot under the floor, `test` queued in the test line; `holder` says what it waits on."""
    kind: str
    holder: str


def live_holder(root: Path, now: float, is_alive=lane_status.alive, windows: bool = os.name == "nt",
                table=test_lock.msys_table) -> str:
    """The tree holding the build slot and for how long, empty when the slot is free or its holder is gone."""
    q = test_lock.Queue(root, NAME, test_lock.Who(0, 0, ""), is_alive=is_alive, clock=lambda: now, windows=windows,
                        table=table)
    held = lane_status.build_holder(root, now)
    return held if held and test_lock.holder_alive(q.lock, q.me, now, is_alive, windows, table) else ""


def _queued(q: test_lock.Queue, tree: str, now: float, is_alive, windows: bool, table) -> bool:
    mine = normal(tree)
    try:
        tickets = sorted(p for p in q.queue.iterdir() if p.is_file())
    except OSError:
        return False
    return any(normal(test_lock.file_text(p)) == mine and test_lock.ticket_alive(p, q.me, now, is_alive, windows, table)
               for p in tickets)


def waiting_on(root: Path, tree: str, now: float, is_alive=lane_status.alive, windows: bool = os.name == "nt",
               table=test_lock.msys_table) -> Wait | None:
    """Whether a run for `tree` waits in a line right now, read from the state folder alone: a live ticket in the
    build queue that names the tree is a wait for the slot, a live holder that is the tree with the memory mark is a
    wait for the floor, and a live ticket in the test queue that names it is a wait for the tests. A dead run's ticket
    or lock is no wait."""
    def line(name: str) -> test_lock.Queue:
        return test_lock.Queue(root, name, test_lock.Who(0, 0, tree), is_alive=is_alive, clock=lambda: now,
                               windows=windows, table=table)

    q = line(NAME)
    if _queued(q, tree, now, is_alive, windows, table):
        return Wait("slot", live_holder(root, now, is_alive, windows, table) or "a holder that is gone")
    note = test_lock.file_text(q.lock / MEMORY_MARK)
    if note and normal(test_lock.file_text(q.lock / "tree")) == normal(tree) \
            and test_lock.holder_alive(q.lock, q.me, now, is_alive, windows, table):
        return Wait("memory", note)
    if _queued(line(TEST_NAME), tree, now, is_alive, windows, table):
        held = lane_status.lock_line(root, now)
        return Wait("test", held.removeprefix("test lock: ") if held.startswith("test lock: ") else "a holder that is gone")
    return None


def _write_mark(path: Path, text: str) -> None:
    try:
        path.write_text(text, encoding="utf-8")
    except OSError:
        pass


@dataclass
class BuildLock:
    """One run's place in the build line: the queue named `build`, the free-memory floor and the env marker."""
    q: test_lock.Queue
    min_free_gb: float = 0.0
    environ: dict = field(default_factory=lambda: dict(os.environ))
    free_gb: Callable[[], float | None] = system_free_gb
    biggest: Callable[[], str] = biggest_holder
    nested: bool = False
    priority: bool = False
    max_wait_s: float = DEFAULT_MEMORY_WAIT_S
    marker: str = ""

    @classmethod
    def of(cls, tests: test_lock.Queue, min_free_gb: float = 0.0, environ: dict | None = None, **readers):
        """The build line beside a test queue: its folder, identity and fakes."""
        q = test_lock.Queue(tests.root, NAME, tests.me, is_alive=tests.is_alive, clock=tests.clock,
                            sleep=tests.sleep, windows=tests.windows, table=tests.table)
        return cls(q, min_free_gb, dict(os.environ) if environ is None else environ, **readers)

    def passes_through(self) -> bool:
        """Whether this run sits inside a command that holds the slot: its marker holds the nonce written in the
        lock folder and names that folder, and the holder still runs. Any other marker is ignored."""
        nonce, _, path = self.environ.get(MARKER, "").partition("@")
        held = test_lock.file_text(self.q.lock / "nonce")
        return bool(nonce and nonce == held and normal(path) == normal(str(self.q.lock))
                    and test_lock.holder_alive(self.q.lock, self.q.me, self.q.clock(), self.q.is_alive,
                                               self.q.windows, self.q.table))

    def child_env(self, env: dict) -> dict:
        return {**env, MARKER: self.marker} if self.marker else dict(env)

    def take(self, priority: bool, command: str, say=print) -> None:
        """Waits in line for the slot, then for the floor of free memory; a nested run takes nothing."""
        if self.passes_through():
            self.nested = True
            self.marker = self.environ[MARKER]
            return
        self.nested = False
        self.q.take_lock(priority or self.priority, "", say, "build lock", command)
        nonce = uuid.uuid4().hex
        (self.q.lock / "nonce").write_text(f"{nonce}\n", encoding="utf-8")
        self.marker = f"{nonce}@{self.q.lock}"
        self._wait_for_memory(say, command)

    def _wait_for_memory(self, say, command: str) -> None:
        """Holds the slot, so the line behind waits too, until free memory reaches the floor: one resume line then.
        Past `max_wait_s` the run is refused, naming the biggest holder and the free memory."""
        started = self.q.clock()
        waited = False
        mark = self.q.lock / MEMORY_MARK
        try:
            while self.min_free_gb > 0:
                free = self.free_gb()
                if free is None or free >= self.min_free_gb:
                    if waited:
                        shown = "memory unreadable" if free is None else f"{free:.1f} GB free"
                        say(f"turn: memory freed after {self.q.clock() - started:.0f} s ({shown}); resuming: {command}")
                    return
                holder = self.biggest()
                need = f"{free:.1f} GB free, {self.min_free_gb:g} needed; biggest holder: {holder}"
                if self.q.clock() - started >= self.max_wait_s:
                    raise LowMemory(f"memory still low after {self.max_wait_s:g} s ({need}): free memory or stop the "
                                    f"holder, then rerun, or lower turn.min_free_gb")
                waited = True
                _write_mark(mark, f"{need}\n")
                self.q.say_once(say, f"memory {holder}", f"waiting for memory ({need})")
                (self.q.sleep or time.sleep)(test_lock.POLL_S)
        finally:
            mark.unlink(missing_ok=True)

    def drop(self) -> None:
        self.q.release()
        self.marker = ""

    @contextmanager
    def held(self, priority: bool, command: str, say=print):
        try:
            self.take(priority, command, say)
            yield self
        finally:
            self.drop()
