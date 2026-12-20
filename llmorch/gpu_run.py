"""A live-model command's frame (ADR-0088): waits for the GPU quiet window by day, watches it while the command runs, and unloads the Ollama models it used when it ends, on success or failure."""

import contextlib
import os
import threading
from datetime import datetime
from typing import Callable, Iterator, Optional

from eval_harness import raw_call
from llmorch import agent_client, gpu_guard, gpu_task


@contextlib.contextmanager
def live_run(folder=None, patient: bool = True, quiet_exit: bool = True,
             now: Callable[[], datetime] = datetime.now, take_for: Optional[str] = None) -> Iterator[Optional[gpu_guard.Guard]]:
    """Frames a run: by day, under a profile's gpu_quiet block, waits for a quiet GPU
    (patient) or raises gpu_guard.NotQuiet at the first busy sample, and closes
    the window when a build is queued or the run limit passes (a busy GPU
    ends the process with a message, or with quiet_exit off raises NotQuiet); at the end,
    unloads every Ollama model the process used, through agent_client and
    eval_harness.raw_call. A command that never starts unloads nothing. With take_for
    (or LLMORCH_TAKE_GPU) naming a project, its tribunal_task is disabled first and
    restored last, after the unload, on any exit."""
    with gpu_task.hold(take_for or os.environ.get(gpu_task.ENV)), _live_run(folder, patient, quiet_exit, now) as guard:
        yield guard


@contextlib.contextmanager
def _live_run(folder, patient: bool, quiet_exit: bool, now: Callable[[], datetime]) -> Iterator[Optional[gpu_guard.Guard]]:
    guard = gpu_guard.load(folder)
    watching = guard is not None and not gpu_guard.is_night(guard, now())
    if watching:
        try:
            gpu_guard.wait_quiet(guard, patient)
        except gpu_guard.NotQuiet as exc:
            if quiet_exit:
                raise SystemExit(f"GPU not quiet: {exc}") from None
            raise
    gpu_guard.reset()
    stop = threading.Event()
    if watching:
        gpu_guard.watch(guard, stop)
    try:
        yield guard
    finally:
        stop.set()
        agent_client.unload_models()
        raw_call.unload()
        gpu_guard.reset()
