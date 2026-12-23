"""`dispatch stop`: a running job's runner ended by its recorded pid, its start time checked first, and the record set to `stopped` with the reason."""

import contextlib
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from tasks import dispatch_job, dispatch_state
from tasks.dispatch_config import Config, DispatchError

STOP = "person"
END_WAIT_S = 15.0
POLL_S = 0.25
OURS = ("running", "lost")


def end_pid(pid: int) -> None:
    """The one process with this pid ended now, no other; on Windows the runner's job object then ends the client run it holds."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, check=False)
        return
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGKILL)


def client_of(rec: dict) -> Optional[int]:
    """The record's client pid while the OS names the runner as its parent, where no job object ends it with the runner; None on Windows."""
    pid = rec.get("client_pid")
    if sys.platform == "win32" or not pid:
        return None
    try:
        fields = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
        return pid if int(fields[1]) == rec["runner_pid"] else None
    except (OSError, IndexError, ValueError):
        return None


def _ended(rec: dict, alive: Callable[[int], bool], start_of: Optional[Callable], sleep: Callable[[float], None]) -> bool:
    for _ in range(int(END_WAIT_S / POLL_S)):
        if not dispatch_state.runner_alive(rec, alive, start_of):
            return True
        sleep(POLL_S)
    return not dispatch_state.runner_alive(rec, alive, start_of)


def _minutes(rec: dict) -> float:
    try:
        return round((datetime.now().astimezone() - datetime.fromisoformat(rec["started"])).total_seconds() / 60, 1)
    except (KeyError, TypeError, ValueError):
        return 0.0


def _kept(cfg: Config, rec: dict, run: Callable) -> str:
    """The worktree as the ended run left it: a planted mutant put back, and uncommitted work locked in place and named."""
    tree = rec.get("worktree")
    if not tree or not Path(tree).is_dir():
        return ""
    dispatch_job.restore_mutants(tree)
    if not dispatch_job.dirty(Path(tree), run):
        return ""
    dispatch_job.keep_worktree(cfg, Path(tree), run)
    return f" (uncommitted work in {tree})"


def stop(cfg: Config, item_id: str, why: str, say: Callable[[str], None], end: Callable[[int], None] = end_pid,
         alive: Callable[[int], bool] = dispatch_state.alive_pid, start_of: Optional[Callable] = None,
         client: Callable[[dict], Optional[int]] = client_of, sleep: Callable[[float], None] = time.sleep,
         run: Callable = subprocess.run) -> None:
    """Ends the runner of the item's running job and records it `stopped` with the reason, under the start lock so no fill
    retries it meanwhile. The only pid ended is the one the record holds, and only while its start time is the recorded one;
    a runner already gone, or a pid another process took, is left alone and the record still ends `stopped`."""
    if not why.strip():
        raise DispatchError('stop needs --why "<text>"')
    with dispatch_state.start_lock(cfg.state_dir):
        rec = dispatch_state.latest(dispatch_state.read_all(cfg.state_dir), item_id)
        if rec is None:
            raise DispatchError(f"no job record for {item_id!r}")
        if rec["state"] != "running":
            raise DispatchError(f"{item_id} is {rec['state']}, not running: nothing to stop")
        pid = rec.get("runner_pid")
        if not pid:
            raise DispatchError(f"{item_id} has no runner pid on record yet: run stop again in a moment")
        ours = dispatch_state.runner_alive(rec, alive, start_of)
        if ours:
            child = client(rec)
            end(pid)
            if not _ended(rec, alive, start_of, sleep):
                raise DispatchError(f"{item_id}: runner pid {pid} did not end within {END_WAIT_S:g} s: its record is unchanged")
            if child:
                end(child)
        now = dispatch_state.latest(dispatch_state.read_all(cfg.state_dir), item_id)
        if now is None or now["round"] != rec["round"] or now["state"] not in OURS:
            say(f"{item_id} ended by itself as {now['state'] if now else 'no record'} before the stop: its record is kept")
            return
        note = f"stopped by a person: {why.strip()}" + _kept(cfg, now, run)
        now.update(state="stopped", stop=STOP, stopped_why=why.strip(), note=note, fault=None, ended=dispatch_state.stamp(),
                   wall_min=_minutes(now))
        dispatch_state.write(cfg.state_dir, now)
    said = f"runner pid {pid} ended" if ours else f"its runner pid {pid} was already gone, no process touched"
    say(f"{item_id} {now['kind']}{now['round']} stopped ({said}): {why.strip()}")
