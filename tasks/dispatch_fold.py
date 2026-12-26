"""The fold cap of a batch: its changed files counted against the trunk, and the caps the queue and the close read (ADR-0169)."""

import subprocess
from typing import Callable, List

from tasks import dispatch_batch
from tasks.dispatch_config import Config

DIFF_S = 60.0


def changed(cfg: Config, rows: List[dict], run: Callable = subprocess.run) -> int:
    """The files the done members of a batch changed against the trunk: the diff of the newest member's head from its merge base with the trunk. A head or a
    diff git cannot read counts as the file cap, so the batch takes no more and closes."""
    head = rows[-1].get("head") if rows else None
    if not head:
        return cfg.fold_files
    try:
        out = run(["git", "-C", str(cfg.repo), "diff", "--name-only", f"origin/{cfg.trunk}...{head}"], capture_output=True, text=True,
                  encoding="utf-8", check=False, timeout=DIFF_S)
    except (OSError, subprocess.TimeoutExpired):
        return cfg.fold_files
    if out.returncode != 0:
        return cfg.fold_files
    return len([line for line in (out.stdout or "").splitlines() if line.strip()])


def caps(cfg: Config, run: Callable = subprocess.run) -> dispatch_batch.Caps:
    return dispatch_batch.Caps(cfg.fold_parts, cfg.fold_files, lambda rows: changed(cfg, rows, run))
