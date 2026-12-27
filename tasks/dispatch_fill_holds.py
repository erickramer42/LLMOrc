"""What stops a fill without a word: a batch pull request the text check refuses and a prepare canary that blocks fills, kept in one file of the state folder, listed by `dispatch status` and told once, when it is new, to the project's coordinator."""

import json
import os
from pathlib import Path
from typing import Callable, List, Optional

from tasks import dispatch_state
from tasks.dispatch_config import Config

FILE = "fill-holds.json"
CANARY = "canary"
BATCH = "batch:"
BLOCKING = ("lost", "failed")
Notify = Callable[[str, str], str]


def path(cfg: Config) -> Path:
    return cfg.state_dir / FILE


def read(cfg: Config) -> dict:
    """The holds by key, each {"why", "since"}; none when the file is absent or cannot be read."""
    try:
        data = json.loads(path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, dict) and v.get("why")} if isinstance(data, dict) else {}


def _write(cfg: Config, holds: dict) -> None:
    target = path(cfg)
    if not holds:
        target.unlink(missing_ok=True)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(holds, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, target)


def put(cfg: Config, key: str, why: str, notify: Optional[Notify] = None) -> bool:
    """Records the hold and, when the key is new, tells the coordinator once; a hold already on record only has its reason
    brought up to date, and nothing is sent. Whether a message went out."""
    holds = read(cfg)
    new = key not in holds
    holds[key] = {"why": why, "since": holds[key]["since"] if not new and holds[key].get("since") else dispatch_state.stamp()}
    try:
        _write(cfg, holds)
    except OSError:
        return False
    if new and notify:
        notify(f"dispatch:fill-hold:{key}", f"{cfg.project}: {_what(key)}: {why}")
    return new and notify is not None


def clear(cfg: Config, key: str) -> None:
    holds = read(cfg)
    if holds.pop(key, None) is not None:
        try:
            _write(cfg, holds)
        except OSError:
            pass


def clear_batches(cfg: Config, keep: frozenset = frozenset()) -> None:
    """Drops each batch hold whose batch is not one of those still closing (keep): its pull request opened or the batch is gone."""
    for key in read(cfg):
        if key.startswith(BATCH) and key[len(BATCH):] not in keep:
            clear(cfg, key)


def canary(cfg: Config, held: Optional[str], state: dict, notify: Optional[Notify]) -> None:
    """A fill's canary gate answer (held), with the canary's recorded state: a lost or failed canary that keeps fills held
    is a hold, told once; any other answer, a pass or a canary at work, ends it."""
    if held and state.get("state") in BLOCKING:
        put(cfg, CANARY, held, notify)
    else:
        clear(cfg, CANARY)


def _what(key: str) -> str:
    if key.startswith(BATCH):
        return f"fills never close batch {key[len(BATCH):]}: its pull request is held by the text check"
    return "fills are blocked by the prepare canary"


def lines(cfg: Config) -> List[str]:
    """One status line for each hold: what stops, since when and why."""
    return [f"fill hold since {v.get('since')}: {_what(k)}: {v['why']}" for k, v in sorted(read(cfg).items())]
