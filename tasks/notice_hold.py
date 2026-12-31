"""The lines a project's notify batch holds until the next line that needs a decision, or until the oldest has waited batch_min minutes (ADR-0191): a file kept beside the noted store, and the lock that lets two senders share it."""

import contextlib
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, List, Optional

from tasks import pool_live

STAMP = "%Y-%m-%dT%H:%M:%SZ"
LOCK_WAIT_S = 30.0


def now() -> datetime:
    return datetime.now(timezone.utc)


def stamp(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime(STAMP)


def age_s(entry: dict, when: datetime) -> float:
    """Seconds the held line has waited; a stamp that cannot be read counts as long enough, so the line is not stuck."""
    try:
        since = datetime.strptime(entry["at"], STAMP).replace(tzinfo=timezone.utc)
    except (KeyError, TypeError, ValueError):
        return float("inf")
    return (when - since).total_seconds()


def read(where: Path) -> List[dict]:
    """The held lines in the order they were held; none when the file is missing or cannot be read."""
    try:
        found = json.loads(where.read_text(encoding="utf-8"))["held"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [e for e in found if isinstance(e, dict) and isinstance(e.get("to"), str) and isinstance(e.get("text"), str)]


def write(where: Path, entries: List[dict]) -> None:
    """Replaces the file whole, so a sender that dies mid-write leaves the old list."""
    where.parent.mkdir(parents=True, exist_ok=True)
    part = where.with_name(where.name + ".part")
    part.write_text(json.dumps({"held": entries}, indent=2), encoding="utf-8")
    os.replace(part, where)


def due(entries: List[dict], to: str, minutes: int, when: datetime) -> List[dict]:
    """The held lines for the inbox `to` when the oldest of them has waited minutes, else none."""
    mine = [e for e in entries if e["to"] == to]
    return mine if mine and max(age_s(e, when) for e in mine) >= minutes * 60 else []


@contextlib.contextmanager
def locked(path: Path, wait_s: Optional[float] = None) -> Iterator[None]:
    """The operating-system lock on `path` for the read, send and write of the held lines, which the system frees when a
    sender ends; TimeoutError while another sender holds it past wait_s (LOCK_WAIT_S by default). Not to be taken twice
    in one call chain."""
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + (LOCK_WAIT_S if wait_s is None else wait_s)
    with open(path, "a+b") as handle:
        while True:
            try:
                pool_live.flock(handle, True)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise TimeoutError(f"{path} is held by another sender") from None
                time.sleep(0.02)
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                pool_live.flock(handle, False)
