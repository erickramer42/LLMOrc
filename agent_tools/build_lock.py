"""The machine-wide build slot: one build at a time, first come first served, in the test lock's state folder."""

import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from agent_tools import test_lock

MARKER = "AGENT_TOOLS_BUILD_LOCK"
NAME = "build"
GIB = 1024 ** 3
OLLAMA_ROW = re.compile(r"^(\S+)\s+\S+\s+(\d+(?:\.\d+)?)\s*(GB|MB)\b")
READ_TIMEOUT_S = 10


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


def biggest_holder(run: Callable[[list[str]], str] = _run, windows: bool = os.name == "nt") -> str:
    """An Ollama model from `ollama ps` when one is loaded, else the largest process; `unknown` when neither reads."""
    model = ollama_model(run(["ollama", "ps"]))
    if model:
        return model
    listing = run(["tasklist", "/fo", "csv", "/nh"] if windows else ["ps", "-eo", "rss=,comm=", "--sort=-rss"])
    return biggest_process(listing, windows) or "unknown"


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

    @classmethod
    def of(cls, tests: test_lock.Queue, min_free_gb: float = 0.0, environ: dict | None = None, **readers):
        """The build line beside a test queue: its folder, identity and fakes."""
        q = test_lock.Queue(tests.root, NAME, tests.me, is_alive=tests.is_alive, clock=tests.clock,
                            sleep=tests.sleep, windows=tests.windows)
        return cls(q, min_free_gb, dict(os.environ) if environ is None else environ, **readers)

    def passes_through(self) -> bool:
        """Whether this run sits inside a command that holds the slot: its marker names a lock folder still there."""
        return self.environ.get(MARKER) == str(self.q.lock) and self.q.lock.is_dir()

    def child_env(self, env: dict) -> dict:
        return {**env, MARKER: str(self.q.lock)}

    def take(self, priority: bool, command: str, say=print) -> None:
        """Waits in line for the slot, then for the floor of free memory; a nested run takes nothing."""
        if self.passes_through():
            self.nested = True
            return
        self.nested = False
        self.q.take_lock(priority or self.priority, "", say, "build lock", command)
        self._wait_for_memory(say)

    def _wait_for_memory(self, say) -> None:
        while self.min_free_gb > 0:
            free = self.free_gb()
            if free is None or free >= self.min_free_gb:
                return
            holder = self.biggest()
            self.q.say_once(say, f"memory {holder}", f"waiting for memory ({free:.1f} GB free, "
                                                      f"{self.min_free_gb:g} needed; biggest holder: {holder})")
            (self.q.sleep or time.sleep)(test_lock.POLL_S)

    def drop(self) -> None:
        self.q.release()

    @contextmanager
    def held(self, priority: bool, command: str, say=print):
        try:
            self.take(priority, command, say)
            yield self
        finally:
            self.drop()
