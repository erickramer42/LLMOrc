"""What stops a fill without a word: a batch pull request the text check refuses, a prepare canary that blocks fills and a queued item the premise check holds, kept in one file of the state folder, listed by `dispatch status` and told once, when it is new, to the project's coordinator."""

import contextlib
import json
import os
from pathlib import Path
from typing import Callable, Iterator, List, Mapping, Optional

from tasks import dispatch_state, replace_retry
from tasks.dispatch_config import Config

FILE = "fill-holds.json"
CANARY = "canary"
BATCH = "batch:"
PREMISE = "premise:"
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
    replace_retry.replace(tmp, target)


@contextlib.contextmanager
def locked(target: Path) -> Iterator[None]:
    """A read, change and write of a state file (fill-holds.json, fill-hold-text.json) held against another one's, by an
    operating-system lock on a file beside it, so a fill and a person's command never write over what the other just
    wrote; TimeoutError, an OSError, past the wait."""
    with dispatch_state.os_lock(target.with_suffix(".lock"), dispatch_state.LOCK_WAIT_S,
                                f"another update of {target.name} is running; run again in a minute"):
        yield


def put(cfg: Config, key: str, why: str, notify: Optional[Notify] = None) -> bool:
    """Records the hold and, when the key is new, tells the coordinator once; a hold already on record only has its reason
    brought up to date, and nothing is sent. Whether a message went out."""
    try:
        with locked(path(cfg)):
            holds = read(cfg)
            new = key not in holds
            holds[key] = {"why": why, "since": holds[key]["since"] if not new and holds[key].get("since") else dispatch_state.stamp()}
            _write(cfg, holds)
    except OSError:
        return False
    if new and notify:
        notify(f"dispatch:fill-hold:{key}", f"{cfg.project}: {_what(key)}: {why}")
    return new and notify is not None


def _drop(cfg: Config, gone: Callable[[str], bool]) -> None:
    """Drops each hold whose key `gone` names, under the lock."""
    with contextlib.suppress(OSError), locked(path(cfg)):
        holds = read(cfg)
        left = {k: v for k, v in holds.items() if not gone(k)}
        if left != holds:
            _write(cfg, left)


def clear(cfg: Config, key: str) -> None:
    _drop(cfg, lambda k: k == key)


def clear_batches(cfg: Config, keep: frozenset = frozenset()) -> None:
    """Drops each batch hold whose batch is not one of those still closing (keep): its pull request opened or the batch is gone."""
    _drop(cfg, lambda k: k.startswith(BATCH) and k[len(BATCH):] not in keep)


def canary(cfg: Config, held: Optional[str], state: dict, notify: Optional[Notify]) -> None:
    """A fill's canary gate answer (held), with the canary's recorded state: a lost or failed canary that keeps fills held
    is a hold, told once; any other answer, a pass or a canary at work, ends it."""
    if held and state.get("state") in BLOCKING:
        put(cfg, CANARY, held, notify)
    else:
        clear(cfg, CANARY)


def premise(cfg: Config, held: Mapping[str, str], notify: Optional[Notify] = None, unasked: frozenset = frozenset()) -> None:
    """The items the plan holds on their premise (item id to the reason): each is a hold, told once when new. A premise hold
    ends when its item is not held on it now, unless the item is still queued and the plan did not ask its premise this
    fill (`unasked`: stopped first by slots, memory, an area or a wait), which leaves its hold as it was."""
    for item, why in held.items():
        put(cfg, f"{PREMISE}{item}", why, notify)

    def ended(k: str) -> bool:
        return k.startswith(PREMISE) and k[len(PREMISE):] not in held and k[len(PREMISE):] not in unasked
    if any(ended(k) for k in read(cfg)):
        _drop(cfg, ended)


def _what(key: str) -> str:
    if key.startswith(PREMISE):
        return f"fills start no job for {key[len(PREMISE):]}: its premise check holds it"
    if key.startswith(BATCH):
        return f"fills never close batch {key[len(BATCH):]}: its pull request is held by the text check"
    return "fills are blocked by the prepare canary"


def lines(cfg: Config) -> List[str]:
    """One status line for each hold: what stops, since when and why."""
    return [f"fill hold since {v.get('since')}: {_what(k)}: {v['why']}" for k, v in sorted(read(cfg).items())]
