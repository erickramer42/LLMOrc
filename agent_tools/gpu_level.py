"""Whether a GPU run is on now, which picks the load level of a build slot or test line whose lanes.json entry has a `gpu_idle` object: a run is on while an Ollama model is loaded or a run marker in the machine's state folder names a live process, and a GPU state that cannot be read counts as a run (ADR-0168, ADR-0188)."""

import os
import re
import subprocess
import tempfile
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from agent_tools import lane_status

KEY = "gpu_idle"
FOLDER = "gpu-run"
SUFFIX = ".run"
CACHE_S = 5.0
READ_TIMEOUT_S = 10
NO_SERVER = "could not connect"
OLLAMA_ROW = re.compile(r"^(\S+)\s+\S+\s+(\d+(?:\.\d+)?)\s*(GB|MB)\b")
_cache: dict = {}


class GpuUnread(OSError):
    """The GPU state gave no answer that can be read; the message says what it gave."""


@dataclass(frozen=True)
class Level:
    """The load level in force: `idle` when no GPU run is on, so each `gpu_idle` value replaces the plain one; `why`
    says what was read."""
    idle: bool
    why: str

    @property
    def name(self) -> str:
        return KEY if self.idle else "plain"

    def text(self) -> str:
        return f"{self.name} level: {self.why}"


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


def model_names(listing: str) -> list[str]:
    """The name of each model an `ollama ps` listing shows, in listing order."""
    rows = (OLLAMA_ROW.match(line.strip()) for line in listing.splitlines()[1:])
    return [found.group(1) for found in rows if found]


def holder(run=subprocess.run) -> str:
    """The Ollama model loaded on the GPU now, as `ollama <name> <size>`, empty when none is or no Ollama server runs
    to hold one; GpuUnread when `ollama ps` cannot run, times out, fails another way or answers with no table."""
    return ollama_model(listing(run))


def listing(run=subprocess.run) -> str:
    """What `ollama ps` lists, empty when no Ollama server runs to hold a model; GpuUnread when `ollama ps` cannot run,
    times out, fails another way, answers with no table or lists a row that cannot be read."""
    try:
        out = run(["ollama", "ps"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
                  timeout=READ_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        raise GpuUnread(f"`ollama ps` could not run ({type(exc).__name__})") from None
    said = " ".join((out.stderr or "").split())
    if out.returncode != 0:
        if NO_SERVER in said.lower():
            return ""
        raise GpuUnread(f"`ollama ps` exited {out.returncode}: {said[:200] or 'no message'}")
    if not (out.stdout or "").lstrip().upper().startswith("NAME"):
        raise GpuUnread("`ollama ps` answered with no table")
    rows = [r.strip() for r in out.stdout.splitlines()[1:] if r.strip()]
    bad = next((r for r in rows if not OLLAMA_ROW.match(r)), None)
    if bad is not None:
        raise GpuUnread("`ollama ps` listed a row the gate cannot read: " + bad[:80])
    return out.stdout


def loaded(clock=time.time, read=holder) -> str:
    """`read`'s answer, kept CACHE_S seconds for each reader so a run that asks at every poll runs `ollama ps` once in
    that time; an answer that cannot be read is kept the same way and raised again as GpuUnread."""
    now = clock()
    kept = _cache.get(read)
    if kept is None or not 0 <= now - kept[0] < CACHE_S:
        try:
            kept = (now, read(), None)
        except OSError as exc:
            kept = (now, "", exc if isinstance(exc, GpuUnread) else GpuUnread(str(exc)))
        _cache[read] = kept
    if kept[2] is not None:
        raise kept[2]
    return kept[1]


def folder() -> Path:
    """The machine's run marker folder, `<temp>/gpu-run`, the same for every project and turn on this machine."""
    return Path(tempfile.gettempdir()) / FOLDER


def _marker_run(path: Path, is_alive, start_of) -> str:
    """The run a marker names while its process runs, as `<label> (pid <n>)`; empty for a marker gone meanwhile, a
    process that is gone, or a pid that another process holds now. GpuUnread for a marker that cannot be read."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeDecodeError) as exc:
        raise GpuUnread(f"the run marker {path.name} cannot be read ({type(exc).__name__})") from None
    parts = lines[0].split() if lines else []
    if not parts or not parts[0].isdigit():
        raise GpuUnread(f"the run marker {path.name} names no pid")
    pid = int(parts[0])
    if not is_alive(pid):
        return ""
    began = start_of(pid) if len(parts) > 1 else None
    if began is not None and str(began) != parts[1]:
        return ""
    label = lines[1].strip() if len(lines) > 1 else ""
    return f"{label or 'a run'} (pid {pid})"


def _markers(where: Path) -> list[Path]:
    try:
        return sorted(p for p in where.iterdir() if p.name.endswith(SUFFIX) and not p.name.startswith("."))
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise GpuUnread(f"the run marker folder {where} cannot be read ({type(exc).__name__})") from None


def marked(where: Path | None = None, is_alive=lane_status.alive, start_of=lane_status.start_time) -> str:
    """The first live run the markers name, empty when none does or there is no marker folder; GpuUnread when the
    folder or a marker cannot be read. A marker whose process is gone counts for nothing."""
    for path in _markers(folder() if where is None else where):
        found = _marker_run(path, is_alive, start_of)
        if found:
            return found
    return ""


def level(where: Path | None = None, clock=time.time, read=holder, is_alive=lane_status.alive,
          start_of=lane_status.start_time) -> Level:
    """The level in force now: plain while a marker names a live run or an Ollama model is loaded (`ollama ps` kept
    CACHE_S seconds), and while either cannot be read; `gpu_idle` otherwise."""
    try:
        run = marked(where, is_alive, start_of)
        model = "" if run else loaded(clock, read)
    except GpuUnread as exc:
        return Level(False, f"the GPU state cannot be read, so it counts as a run: {exc}")
    if run:
        return Level(False, f"GPU run on: {run}")
    if model:
        return Level(False, f"GPU run on: {model} loaded")
    return Level(True, "no GPU run")


def _sweep(where: Path, is_alive, start_of) -> None:
    """Each marker whose process is gone, removed; one that cannot be read is left. Nothing raises."""
    try:
        paths = _markers(where)
    except GpuUnread:
        return
    for path in paths:
        try:
            if not _marker_run(path, is_alive, start_of):
                path.unlink()
        except OSError:
            pass


@contextmanager
def hold(label: str, where: Path | None = None, pid: int | None = None, is_alive=lane_status.alive,
         start_of=lane_status.start_time):
    """Marks a GPU run for as long as the block runs, so no build slot or test line takes its `gpu_idle` level
    meanwhile, the gaps with no model loaded included. Hold it before the first model loads: a run about to start
    stops new wide builds. The marker, `<pid> <start time>` then the label, is written whole before the block and
    removed after it, a failure included; one a killed run left names a process that is gone and counts for nothing,
    and the next hold removes it."""
    pid = os.getpid() if pid is None else pid
    where = folder() if where is None else where
    where.mkdir(parents=True, exist_ok=True)
    _sweep(where, is_alive, start_of)
    began = start_of(pid)
    name = f"{pid}-{uuid.uuid4().hex[:8]}{SUFFIX}"
    part = where / f".{name}"
    part.write_text(f"{pid}{'' if began is None else f' {began}'}\n{' '.join(label.split()) or 'a run'}\n",
                    encoding="utf-8")
    os.replace(part, where / name)
    try:
        yield where / name
    finally:
        try:
            (where / name).unlink()
        except OSError:
            pass
