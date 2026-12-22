"""The wait that runs fill again when a start held for the build slot can go (ADR-0143)."""

import json
import os
import subprocess
import time
from typing import Callable, List

from agent_tools import lane_status
from tasks import dispatch_gate, dispatch_queue, dispatch_run, dispatch_state
from tasks.dispatch_config import Config

POLL_S = 20.0
LIMIT_S = 6 * 3600.0
MARK = "fill-wait.json"
LOG = "fill-wait.log"


def waiting(cfg: Config, alive: Callable[[int], bool] = dispatch_state.alive_pid) -> bool:
    """Whether a waiter that runs fill when the slot frees is alive now."""
    try:
        return dispatch_state.runner_alive(json.loads((cfg.state_dir / MARK).read_text(encoding="utf-8")), alive)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def start(cfg: Config, entries: List[dispatch_queue.Entry], popen: Callable = subprocess.Popen,
          alive: Callable[[int], bool] = dispatch_state.alive_pid) -> bool:
    """Under the start lock: spawns the waiter when an item is held for the build slot and none waits; True when it spawned."""
    if not any(dispatch_gate.slot_blocked(e.blocker) for e in entries) or waiting(cfg, alive):
        return False
    try:
        pid = dispatch_run.detach(cfg, ["wait"], cfg.state_dir / "logs" / LOG, popen)
    except OSError:
        return False
    (cfg.state_dir / MARK).write_text(json.dumps({"runner_pid": pid, "runner_start": lane_status.start_time(pid)}), encoding="utf-8")
    return True


def _clear(cfg: Config) -> None:
    try:
        if json.loads((cfg.state_dir / MARK).read_text(encoding="utf-8")).get("runner_pid") == os.getpid():
            (cfg.state_dir / MARK).unlink()
    except (OSError, ValueError, AttributeError):
        return


def wait(cfg: Config, fill: Callable[[], object], sleep: Callable[[float], None] = time.sleep,
         clock: Callable[[], float] = time.monotonic) -> bool:
    """Waits until the build slot is free, then ends as the waiter and runs fill; False when the slot is still held at the limit."""
    began = clock()
    while dispatch_gate.slot_holder(cfg):
        if clock() - began >= LIMIT_S:
            _clear(cfg)
            return False
        sleep(POLL_S)
    _clear(cfg)
    fill()
    return True
