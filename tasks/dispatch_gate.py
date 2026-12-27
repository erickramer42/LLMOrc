"""What holds a dispatch job back on this machine: the project's quiet hours, the GPU, and the build line a running job's call waits in, with the status line of the build slots (ADR-0143, ADR-0168)."""

import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from agent_tools import build_lock, lane_config, lane_status, turn
from tasks import dispatch_quiet
from tasks.dispatch_config import Config
from tasks.projects import ProjectError, load_project

NO_SERVER = "could not connect"


def _project(cfg: Config):
    try:
        return load_project(cfg.project, cfg.projects_file)
    except (ProjectError, OSError, ValueError):
        return None


def project_of(cfg: Config):
    """The dispatcher's project as projects.json gives it, None when it cannot be read."""
    return _project(cfg)


def state_folder(proj) -> Optional[Path]:
    """The folder the build line lives in (the project's verify_dir), None when it is not configured."""
    try:
        return lane_status.verify_dir(proj) if proj else None
    except lane_config.LaneConfigError:
        return None


def waiting(proj, tree: Optional[str], now: Optional[float] = None) -> Optional[build_lock.Wait]:
    """Whether a run in the job's worktree waits on the build slot or the memory floor now."""
    root = state_folder(proj)
    if root is None or not tree:
        return None
    return build_lock.waiting_on(root, str(tree), time.time() if now is None else now)


def reader(cfg: Config) -> Callable[[dict], Optional[build_lock.Wait]]:
    """A job record's wait now, from its worktree; the project is read once, on the first record that has a worktree."""
    box: list = []

    def of(rec: dict) -> Optional[build_lock.Wait]:
        if not rec.get("worktree"):
            return None
        if not box:
            box.append(_project(cfg))
        return waiting(box[0], rec["worktree"])
    return of


def probe(proj, tree: Optional[str]) -> Callable[[], Optional[str]]:
    """The kind of wait (`slot` or `memory`) a job's pending call is in, or None; the monitor's reader."""
    def kind() -> Optional[str]:
        found = waiting(proj, tree)
        return found.kind if found else None
    return kind


class GpuUnread(OSError):
    """`ollama ps` gave no answer the gate can read; the message says what it gave."""


def gpu_holder(run: Callable = subprocess.run) -> str:
    """The Ollama model loaded on the GPU now, as `ollama <name> <size>`, empty when none is or no Ollama server runs to hold
    one; GpuUnread when `ollama ps` cannot run, times out, fails another way or answers with no table."""
    try:
        out = run(["ollama", "ps"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
                  timeout=build_lock.READ_TIMEOUT_S)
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
    if any(not build_lock.OLLAMA_ROW.match(r) for r in rows):
        raise GpuUnread("`ollama ps` listed a row the gate cannot read: " + next(r for r in rows if not build_lock.OLLAMA_ROW.match(r))[:80])
    return build_lock.ollama_model(out.stdout)


def slots_line(cfg: Config, proj=None, now: Optional[float] = None) -> str:
    """Each build slot's holders, or free, and a widened slot's count and fallback time; empty for one plain free slot
    or no state folder."""
    proj = proj or _project(cfg)
    root = state_folder(proj)
    if not root:
        return ""
    now = time.time() if now is None else now
    found, rules = build_lock.live_holders(root, now), turn.slot_rules(proj)
    if not found and len(rules) == 1 and not any(r.note(now) for r in rules.values()):
        return ""
    parts = []
    for name in sorted(rules, key=lambda n: (n != build_lock.NAME, n)):
        held = ", ".join(h.text for h in found if h.slot == name) or "free"
        note = rules[name].note(now)
        parts.append(f"{name}: {held}" + (f" ({note})" if note else ""))
    return "build slots: " + "; ".join(parts)


def machine_wait(cfg: Config, gpu: Callable[[], str] = gpu_holder, now: Optional[datetime] = None) -> Optional[str]:
    """Why a start waits for the machine (inside the project's quiet hours, the GPU loaded, or unreadable), or None; a held build slot holds no start, the job waits at its first build, and memory is the caller's own check."""
    quiet = dispatch_quiet.why(cfg.quiet_hours, now or datetime.now())
    if quiet:
        return f"{quiet}: no job starts"
    if not cfg.wait_gpu:
        return None
    try:
        loaded = gpu()
    except OSError as exc:
        return f"the GPU cannot be read, so wait_gpu holds the start: {exc}; fix Ollama or set dispatch.wait_gpu to false"
    return f"the GPU holds {loaded}" if loaded else None
