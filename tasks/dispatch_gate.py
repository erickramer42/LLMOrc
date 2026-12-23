"""What holds a dispatch job back on this machine: the build slots, the GPU, and the build line a running job's call waits in (ADR-0143, ADR-0168)."""

import time
from pathlib import Path
from typing import Callable, Optional

from agent_tools import build_lock, lane_config, lane_status, turn
from tasks.dispatch_config import Config
from tasks.projects import ProjectError, load_project

SLOT_HELD = "the build slot is held by "


def _project(cfg: Config):
    try:
        return load_project(cfg.project, cfg.projects_file)
    except (ProjectError, OSError, ValueError):
        return None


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


def gpu_holder() -> str:
    """The Ollama model loaded on the GPU now, as `ollama <name> <size>`, empty when none is."""
    return build_lock.loaded_model()


def slot_holder(cfg: Config, proj=None, now: Optional[float] = None) -> str:
    """The trees holding the build slots and for how long, with a widened slot's fallback time, when every slot runs as
    many builds as it has places; empty while one has room or none is configured."""
    proj = proj or _project(cfg)
    root = state_folder(proj)
    if not root:
        return ""
    now = time.time() if now is None else now
    found, rules = build_lock.live_holders(root, now), turn.slot_rules(proj)
    return build_lock.describe(found, rules, now) if build_lock.full(found, rules, now) else ""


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


def slot_blocked(reason: Optional[str]) -> bool:
    """Whether a start's blocker is the held build slot."""
    return bool(reason) and reason.startswith(SLOT_HELD)


def machine_wait(cfg: Config, proj=None, now: Optional[float] = None, gpu: Callable[[], str] = gpu_holder) -> Optional[str]:
    """Why a start waits for the machine (every build slot full, the GPU loaded), or None; memory is the caller's own check."""
    held = slot_holder(cfg, proj, now)
    if held:
        return f"{SLOT_HELD}{held}"
    loaded = gpu() if cfg.wait_gpu else ""
    return f"the GPU holds {loaded}" if loaded else None
