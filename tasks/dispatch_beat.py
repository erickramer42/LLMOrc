"""A runner's sign of life: its round's stream log touched from the claim to the close."""

import contextlib
import os
import threading
from pathlib import Path
from typing import Optional

from tasks import dispatch_state

WAIT_S = 30.0


def touch(log: Path) -> None:
    """The stream log's change time set to now, the log made empty when it is not there yet: the runner's sign of life."""
    with contextlib.suppress(OSError):
        try:
            os.utime(log)
        except FileNotFoundError:
            log.parent.mkdir(parents=True, exist_ok=True)
            log.open("ab").close()


def empty_log(log: Path) -> None:
    """The stream log made empty, its folder made when missing: a new round's log at its claim, so a log of the same name
    that an earlier job of the item left (a requeued item that starts at its round again) is not read as this round's."""
    with contextlib.suppress(OSError):
        log.parent.mkdir(parents=True, exist_ok=True)
        log.open("wb").close()


class Beat:
    """The round's stream log touched at once and every BEAT_S on a thread of its own from the runner's claim of the round
    to its close, whatever the runner does meanwhile: the steps before the client, the client's run, the end check, a
    pre-read of up to its timeout, the arm, and a pass end's whole run, whose log is the lost round's. So
    dispatch_state.runner_alive reads a runner whose pid the caller may not open as live for the whole round (ADR-0143)."""

    def __init__(self, log: Path, period: Optional[float] = None):
        self.log, self.period = log, dispatch_state.BEAT_S if period is None else period
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._done.wait(self.period):
            touch(self.log)

    def __enter__(self) -> "Beat":
        touch(self.log)
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._done.set()
        self._thread.join(timeout=WAIT_S)
