"""`dispatch stop`: a running job's runner, its recorded pid and start time checked, ended by a stop request it polls, else by the OS, and the record set `stopped` with the reason; `--all` does so for every running job of one project or of every one."""

import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional

from agent_tools import lane_status, posix_ps
from tasks import dispatch_budget, dispatch_job, dispatch_state
from tasks.dispatch_config import Config, DispatchError

STOP = dispatch_budget.PERSON
ASK_WAIT_S = 10.0
END_WAIT_S = 15.0
POLL_S = 0.25
HONOR_POLL_S = 1.0
HONORED_EXIT = 3
OURS = ("running", "lost")


def request_path(state_dir: Path, item_id: str, rnd: int) -> Path:
    """The stop request of one job round, in the dispatch state folder."""
    return state_dir / "stops" / f"{item_id}-{rnd}.json"


def asked(state_dir: Path, item_id: str, rnd: int, pid: int, start: Optional[int]) -> Optional[str]:
    """The reason of a stop request for this round that names this runner's pid and start time, else None."""
    try:
        data = json.loads(request_path(state_dir, item_id, rnd).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("pid") != pid or data.get("start") != start:
        return None
    return str(data.get("why") or "")


def watch(state_dir: Path, item_id: str, rnd: int, pid: int, start: Optional[int],
          leave: Callable[[int], None] = os._exit, sleep: Callable[[float], None] = time.sleep,
          poll_s: float = HONOR_POLL_S) -> None:
    """Polls for a stop request naming this runner and ends the process when one comes; on Windows its job object then
    ends the client run it holds. The stopper records the job."""
    while True:
        why = asked(state_dir, item_id, rnd, pid, start)
        if why is not None:
            print(f"dispatch: {item_id} ended at its stop request: {why}", file=sys.stderr, flush=True)
            leave(HONORED_EXIT)
            return
        sleep(poll_s)


def honor(cfg: Config, rec: dict) -> threading.Thread:
    """The runner's watcher for its own stop request, a daemon thread."""
    pid = os.getpid()
    args = (cfg.state_dir, rec["item"], rec["round"], pid, lane_status.start_time(pid))
    thread = threading.Thread(target=watch, args=args, daemon=True)
    thread.start()
    return thread


def end_pid(pid: int) -> Optional[str]:
    """The one process with this pid ended now, no other; what the OS said when it refused, else None. On Windows the
    runner's job object then ends the client run it holds."""
    if sys.platform == "win32":
        out = subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, text=True, check=False)
        return None if out.returncode == 0 else (out.stderr or out.stdout).strip() or f"taskkill exited {out.returncode}"
    try:
        os.kill(pid, dispatch_budget.KILL)
    except OSError as exc:
        return str(exc)
    return None


def end_group(pid: int) -> Optional[str]:
    """The client with this pid and everything it started ended now: off Windows the client leads its own session
    (dispatch_budget.own_session), so its whole group gets SIGKILL; a pid that leads no group of its own is ended alone,
    so this process's own group is never sent a signal. What the OS said when it refused, else None."""
    if sys.platform == "win32":
        return end_pid(pid)
    try:
        if os.getpgid(pid) == pid != os.getpgrp():
            os.killpg(pid, dispatch_budget.KILL)
            return None
    except OSError as exc:
        return str(exc)
    return end_pid(pid)


def client_of(rec: dict, proc: Path = Path("/proc"), run: Callable = subprocess.run) -> Optional[int]:
    """The record's client pid while the OS names the runner as its parent, where no job object ends it with the runner; None
    on Windows. The parent is read from /proc, else (macOS, the BSDs) from ps."""
    pid = rec.get("client_pid")
    if sys.platform == "win32" or not pid:
        return None
    if not posix_ps.has_proc(proc):
        return pid if posix_ps.parent_of(pid, run) == rec["runner_pid"] else None
    try:
        fields = (proc / str(pid) / "stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
        return pid if int(fields[1]) == rec["runner_pid"] else None
    except (OSError, IndexError, ValueError):
        return None


def _ended(rec: dict, alive: Callable[[int], bool], start_of: Optional[Callable], sleep: Callable[[float], None],
           wait_s: float = END_WAIT_S) -> bool:
    for _ in range(int(wait_s / POLL_S)):
        if not dispatch_state.runner_alive(rec, alive, start_of):
            return True
        sleep(POLL_S)
    return not dispatch_state.runner_alive(rec, alive, start_of)


def _end_runner(cfg: Config, rec: dict, why: str, end: Callable[[int], Optional[str]], alive: Callable[[int], bool],
                start_of: Optional[Callable], sleep: Callable[[float], None]) -> str:
    """The runner ended through its stop request, else by the OS while its pid still has the recorded start time; how,
    or a DispatchError naming both tries."""
    pid, path = rec["runner_pid"], request_path(cfg.state_dir, rec["item"], rec["round"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pid": pid, "start": rec.get("runner_start"), "why": why}), encoding="utf-8")
    try:
        if _ended(rec, alive, start_of, sleep, ASK_WAIT_S):
            return "ended at its stop request"
        said = end(pid)
        if _ended(rec, alive, start_of, sleep):
            return f"ended by the OS after no answer to its stop request in {ASK_WAIT_S:g} s"
    finally:
        path.unlink(missing_ok=True)
    told = f"the OS refused: {said}" if said else f"it still ran {END_WAIT_S:g} s after the OS was asked to end it"
    raise DispatchError(f"{rec['item']}: runner pid {pid} did not answer its stop request within {ASK_WAIT_S:g} s and "
                        f"{told}; its record is unchanged and it still runs")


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


def stop(cfg: Config, item_id: str, why: str, say: Callable[[str], None], end: Callable[[int], Optional[str]] = end_pid,
         alive: Callable[[int], bool] = dispatch_state.alive_pid, start_of: Optional[Callable] = None,
         client: Callable[[dict], Optional[int]] = client_of, sleep: Callable[[float], None] = time.sleep,
         run: Callable = subprocess.run, end_client: Optional[Callable[[int], Optional[str]]] = None) -> None:
    """Ends the runner of the item's running job and records it `stopped` with the reason, under the start lock so no fill
    retries it meanwhile. The runner is asked first through a stop request it polls, which works across sessions, and the
    OS ends it only when it does not answer; the only pid ever ended is the one the record holds, and only while its start
    time is the recorded one. A runner already gone, or a pid another process took, is left alone and the record still
    ends `stopped`."""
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
            how = _end_runner(cfg, rec, why.strip(), end, alive, start_of, sleep)
            if child:
                (end_client or (end_group if end is end_pid else end))(child)
        now = dispatch_state.latest(dispatch_state.read_all(cfg.state_dir), item_id)
        if now is None or now["round"] != rec["round"] or now["state"] not in OURS:
            say(f"{item_id} ended by itself as {now['state'] if now else 'no record'} before the stop: its record is kept")
            return
        note = f"stopped by a person: {why.strip()}" + _kept(cfg, now, run)
        now.update(state="stopped", stop=STOP, stopped_why=why.strip(), note=note, fault=None, ended=dispatch_state.stamp(),
                   wall_min=_minutes(now))
        dispatch_state.write(cfg.state_dir, now)
    said = f"runner pid {pid} {how}" if ours else f"its runner pid {pid} was already gone, no process touched"
    say(f"{item_id} {now['kind']}{now['round']} stopped ({said}): {why.strip()}")


def running(cfg: Config) -> List[dict]:
    """The latest round of each item of the project while it is running."""
    return [r for r in dispatch_state.latest_per_item(dispatch_state.read_all(cfg.state_dir)) if r["state"] == "running"]


def stop_all(names: List[str], load: Callable[[str], Config], why: str, say: Callable[[str], None], dry: bool = False,
             one: Callable = stop) -> int:
    """`dispatch stop --all`: each running job of each named project ended as `dispatch stop <id>` ends one, every line led
    by its project; dry names each job it would end and ends none. 1 when a project would not load or a job was not
    ended, each named; the others are still stopped."""
    if not why.strip():
        raise DispatchError('stop needs --why "<text>"')
    failed = 0
    for name in names:
        try:
            cfg = load(name)
            jobs = running(cfg)
        except (DispatchError, OSError) as exc:
            failed += 1
            say(f"{name}: not read: {exc}")
            continue
        if not jobs:
            say(f"{name}: no running job")
        for rec in jobs:
            if dry:
                say(f"{name}: would stop {rec['item']} {rec['kind']}{rec['round']} (runner pid {rec.get('runner_pid')})")
                continue
            try:
                one(cfg, rec["item"], why, lambda line, name=name: say(f"{name}: {line}"))
            except DispatchError as exc:
                failed += 1
                say(f"{name}: not stopped: {exc}")
    if dry:
        say("dry run: no job ended")
    return 1 if failed else 0
