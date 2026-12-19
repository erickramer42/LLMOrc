"""The GPU quiet-window guard (ADR-0088): reads a profile's gpu_quiet block and decides whether a daytime live-model run may start, run on and keep running; standard library only."""

import json
import os
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional, Tuple

ENV_OFF = "LLMORCH_GPU_GUARD"
BLOCK = "gpu_quiet"

_CLOSED: Optional[str] = None


class NotQuiet(RuntimeError):
    """The GPU is busy, or stayed busy through the wait; the message says what."""


@dataclass(frozen=True)
class Guard:
    night: Optional[Tuple[int, int]]
    quiet_s: float
    max_run_s: float
    wait_s: float
    poll_s: float
    lock: Optional[Path]
    queues: Tuple[Path, ...]
    processes: Tuple[str, ...]


def _minutes(text: str) -> int:
    hour, minute = text.split(":")
    return int(hour) * 60 + int(minute)


def _path(text: str) -> Path:
    return Path(os.path.expandvars(text.replace("{temp}", tempfile.gettempdir())))


def parse(spec: dict) -> Guard:
    """The guard a gpu_quiet block describes; ValueError when a field is unusable."""
    try:
        night = spec.get("night")
        return Guard(
            night=(_minutes(night[0]), _minutes(night[1])) if night else None,
            quiet_s=float(spec.get("quiet_seconds", 120)),
            max_run_s=float(spec.get("max_run_minutes", 30)) * 60,
            wait_s=float(spec.get("wait_minutes", 60)) * 60,
            poll_s=float(spec.get("poll_seconds", 10)),
            lock=_path(spec["lock"]) if spec.get("lock") else None,
            queues=tuple(_path(p) for p in spec.get("queues") or ()),
            processes=tuple(str(p).lower() for p in spec.get("processes") or ()))
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
        raise ValueError(f"{BLOCK}: {type(exc).__name__}: {exc}") from None


def load(folder: Optional[Path] = None) -> Optional[Guard]:
    """The guard in the profile folder's profile.json (profiles/havne by
    default); None when the block is absent or LLMORCH_GPU_GUARD is off."""
    if os.environ.get(ENV_OFF, "").lower() in ("off", "0", "no"):
        return None
    from llmorch import profiles
    path = Path(folder or profiles.DEFAULT) / "profile.json"
    try:
        spec = json.loads(path.read_text(encoding="utf-8")).get(BLOCK)
    except (OSError, ValueError) as exc:
        raise ValueError(f"cannot read {path}: {exc}") from None
    return parse(spec) if spec else None


def is_night(guard: Guard, now: datetime) -> bool:
    """Whether now is inside the guard's night window, which may cross midnight."""
    if guard.night is None:
        return False
    start, end = guard.night
    minute = now.hour * 60 + now.minute
    return start <= minute < end if start < end else minute >= start or minute < end


def running_processes() -> List[str]:
    """Lowercased names of the running processes."""
    if os.name == "nt":
        cmd, column = ["tasklist", "/FO", "CSV", "/NH"], 0
    else:
        cmd, column = ["ps", "-A", "-o", "comm="], None
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    names = []
    for line in out.splitlines():
        line = line.strip()
        if column is not None:
            line = line.split('","')[column].strip('"') if line else ""
        if line:
            names.append(os.path.basename(line).lower())
    return names


def _entries(folder: Path) -> int:
    try:
        return sum(1 for _ in folder.iterdir())
    except OSError:
        return 0


def queued(guard: Guard) -> Optional[str]:
    """The first queue folder that holds an entry, as text, else None."""
    for folder in guard.queues:
        if _entries(folder):
            return f"{folder} holds {_entries(folder)} entries"
    return None


def busy(guard: Guard, processes: Callable[[], List[str]] = running_processes) -> Optional[str]:
    """Why the GPU is not quiet now, or None."""
    if guard.lock is not None and guard.lock.exists():
        return f"{guard.lock} exists"
    why = queued(guard)
    if why:
        return why
    if guard.processes:
        found = sorted(set(guard.processes) & {p.lower() for p in processes()})
        if found:
            return f"running: {', '.join(found)}"
    return None


def wait_quiet(guard: Guard, patient: bool, clock: Callable[[], float] = time.monotonic,
               sleep: Callable[[float], None] = time.sleep,
               processes: Callable[[], List[str]] = running_processes) -> None:
    """Returns once the GPU has stayed quiet for guard.quiet_s. A busy sample
    restarts that streak; an impatient call raises NotQuiet on the first, a
    patient one after guard.wait_s without a full streak."""
    begin, streak = clock(), None
    while True:
        why = busy(guard, processes)
        now = clock()
        if why is None:
            streak = now if streak is None else streak
            if now - streak >= guard.quiet_s:
                return
        else:
            streak = None
            if not patient or now - begin >= guard.wait_s:
                raise NotQuiet(why)
        sleep(guard.poll_s)


def closed() -> Optional[str]:
    """Why the running window closed, or None while it is open."""
    return _CLOSED


def close(why: str) -> None:
    global _CLOSED
    _CLOSED = _CLOSED or why


def reset() -> None:
    global _CLOSED
    _CLOSED = None


def window_check(guard: Guard, started: float, now: float) -> Optional[str]:
    """Why a run begun at started must stop at now, or None."""
    if now - started >= guard.max_run_s:
        return f"the run reached its {guard.max_run_s / 60:g} minute limit"
    why = queued(guard)
    return f"a build was queued: {why}" if why else None


def watch(guard: Guard, stop: threading.Event, clock: Callable[[], float] = time.monotonic
          ) -> threading.Thread:
    """A thread that closes the window when window_check says so, until stop is set."""
    started = clock()

    def loop() -> None:
        while not stop.wait(guard.poll_s):
            why = window_check(guard, started, clock())
            if why:
                close(why)
                return

    thread = threading.Thread(target=loop, name="gpu-guard", daemon=True)
    thread.start()
    return thread
