"""`gpu-stop`: who holds the GPU now (each run marker in `<temp>/gpu-run` with its pid, start time and process tree, and each Ollama model loaded) and, with `--apply --reason`, the end of each live run's whole process tree and the unload of each model. The pid's start time is matched against the marker's first, so a pid another process took is never ended, and a marker is kept, so the run's holder can start it again."""

import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

from agent_tools import gpu_level, lane_status, reap_table, recovery_log
from tasks import job_guard

LIVE, GONE, REUSED, UNVERIFIED, UNREADABLE = "live", "gone", "reused", "unverified", "unreadable"
COMMAND = "gpu-stop"
END_WAIT_S = 5.0
POLL_S = 0.25
RUN_TIMEOUT_S = 30


@dataclass(frozen=True)
class Holder:
    """One run marker: the run's label and pid, the start time the marker recorded, what the OS says of that pid now and the
    pids below it."""
    marker: Path
    label: str
    pid: Optional[int]
    began: Optional[str]
    state: str
    why: str
    tree: tuple = ()

    def line(self) -> str:
        who = f"{self.label or 'a run'} (pid {self.pid}, started {self.began or 'unrecorded'})"
        kids = f", {len(self.tree)} more in its tree: {', '.join(map(str, self.tree[:8]))}" if self.tree else ""
        return f"{self.marker.name}: {who}: {self.state}, {self.why}{kids}"


def descendants(pid: int, table: Callable[[], list]) -> tuple:
    """The pids below `pid`, deepest last-listed first, from the process table; none when the table cannot be read."""
    try:
        procs = reap_table.parse(table())
    except (reap_table.ReapError, OSError, subprocess.SubprocessError):
        return ()
    kids: dict = {}
    for proc in procs:
        kids.setdefault(proc.ppid, []).append(proc.pid)
    out, todo = [], [pid]
    while todo:
        for child in kids.get(todo.pop(), []):
            if child not in out and child != pid:
                out.append(child)
                todo.append(child)
    return tuple(out)


def read_holder(path: Path, is_alive: Callable, start_of: Callable, table: Callable) -> Optional[Holder]:
    """The run a marker names and its state: live when the pid runs with the start time the marker recorded, gone when it
    does not run, reused when another process holds the pid, unverified when the start time of the marker or the pid cannot
    be read (it is never ended then), unreadable for a marker that cannot be read. None for a marker gone meanwhile."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        return Holder(path, "", None, None, UNREADABLE, f"the marker cannot be read ({type(exc).__name__})")
    parts = lines[0].split() if lines else []
    label = lines[1].strip() if len(lines) > 1 else ""
    if not parts or not parts[0].isdigit():
        return Holder(path, label, None, None, UNREADABLE, "the marker names no pid")
    pid, began = int(parts[0]), parts[1] if len(parts) > 1 else None
    if not is_alive(pid):
        return Holder(path, label, pid, began, GONE, "its process is gone: nothing to end")
    now = start_of(pid)
    if began is None or now is None:
        return Holder(path, label, pid, began, UNVERIFIED, "its start time cannot be matched, so a reused pid cannot be "
                      "told from the run: not ended", descendants(pid, table))
    if str(now) != began:
        return Holder(path, label, pid, began, REUSED, f"another process holds pid {pid} now (started {now}): not ended")
    return Holder(path, label, pid, began, LIVE, "its process runs", descendants(pid, table))


def holders(where: Optional[Path] = None, is_alive: Callable = lane_status.alive, start_of: Callable = lane_status.start_time,
            table: Callable = reap_table.read_table) -> List[Holder]:
    """Each run marker's holder, in marker order; gpu_level.GpuUnread when the marker folder cannot be read."""
    found = (read_holder(p, is_alive, start_of, table) for p in gpu_level._markers(gpu_level.folder() if where is None else where))
    return [h for h in found if h is not None]


def end_tree(pid: int, run: Callable = subprocess.run, kill: Callable = os.kill, getpgid: Callable = getattr(os, "getpgid", None),
             killpg: Callable = getattr(os, "killpg", None), getpgrp: Callable = getattr(os, "getpgrp", lambda: -1),
             windows: bool = sys.platform == "win32", table: Callable = reap_table.read_table) -> Optional[str]:
    """The process and everything it started ended now: `taskkill /F /T` on Windows; elsewhere its process group when it
    leads one of its own (never this process's group), each process below it, then it. What the OS said when it refused,
    else None."""
    if windows:
        out = run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, text=True, check=False,
                  timeout=RUN_TIMEOUT_S)
        return None if out.returncode == 0 else " ".join(((out.stderr or "") + (out.stdout or "")).split())[:200] or \
            f"taskkill exited {out.returncode}"
    below, sig = descendants(pid, table), getattr(signal, "SIGKILL", signal.SIGTERM)
    try:
        if killpg and getpgid and getpgid(pid) == pid != getpgrp():
            killpg(pid, sig)
    except OSError:
        pass
    refused = []
    for target in (*reversed(below), pid):
        try:
            kill(target, sig)
        except ProcessLookupError:
            continue
        except OSError as exc:
            refused.append(f"{target}: {exc}")
    return "; ".join(refused) or None


def unload(names: List[str], run: Callable = subprocess.run) -> List[str]:
    """`ollama stop` for each model: one line each, naming what ollama said when it refused."""
    out = []
    for name in names:
        try:
            done = run(["ollama", "stop", name], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       check=False, timeout=RUN_TIMEOUT_S)
            said = " ".join(((done.stderr or "") + (done.stdout or "")).split())[:200]
            out.append(f"unloaded {name}" if done.returncode == 0 else f"could not unload {name}: {said or done.returncode}")
        except (OSError, subprocess.SubprocessError) as exc:
            out.append(f"could not unload {name}: {type(exc).__name__}")
    return out


@dataclass
class Probes:
    """What the command reads and does, each replaceable: the process checks, the process table, the ending of a tree, the
    `ollama ps` listing and `ollama stop`, the wait between checks."""
    is_alive: Callable = lane_status.alive
    start_of: Callable = lane_status.start_time
    table: Callable = reap_table.read_table
    end: Optional[Callable] = None
    listing: Callable = gpu_level.listing
    unload: Callable = unload
    sleep: Callable = time.sleep


def _now(h: Holder, p: Probes) -> str:
    """GONE when the pid does not run or runs with another start time than the read's, LIVE when the start time is the same,
    UNVERIFIED when the pid runs and its start time cannot be read (never taken for ended)."""
    if not p.is_alive(h.pid):
        return GONE
    began = p.start_of(h.pid)
    return UNVERIFIED if began is None else LIVE if str(began) == h.began else GONE


def end_holder(h: Holder, p: Probes) -> tuple:
    """(line, ended): the live run's tree ended after its start time is matched once more, then waited on until the pid
    is gone or END_WAIT_S passes; any other state, a pid that changed since the read, or a start time that cannot be read now
    is left alone (and not counted as ended)."""
    if h.state != LIVE:
        return f"left {h.label or 'a run'} (pid {h.pid}): {h.state}, {h.why}", h.state in (GONE, REUSED)
    before = _now(h, p)
    if before == GONE:
        return f"left {h.label or 'a run'} (pid {h.pid}): it ended or the pid changed since the read", True
    if before == UNVERIFIED:
        return f"left {h.label or 'a run'} (pid {h.pid}): its start time cannot be read now, so a reused pid cannot be told " \
               "from the run: not ended", False
    said = (p.end or (lambda pid: end_tree(pid, table=p.table)))(h.pid)
    for _ in range(int(END_WAIT_S / POLL_S)):
        if _now(h, p) == GONE:
            break
        p.sleep(POLL_S)
    if _now(h, p) != GONE:
        return f"could not end {h.label or 'a run'} (pid {h.pid}): still running" + (f", the OS said: {said}" if said else ""), False
    tree = f" and {len(h.tree)} more in its tree" if h.tree else ""
    return f"ended {h.label or 'a run'} (pid {h.pid}){tree}; its marker {h.marker.name} is kept", True


def _models(p: Probes, say: Callable) -> Optional[List[str]]:
    try:
        return gpu_level.model_names(p.listing())
    except gpu_level.GpuUnread as exc:
        say(f"ollama: models not read: {exc}")
        return None


def stop(apply: bool, reason: str, say: Callable = print, where: Optional[Path] = None, probes: Optional[Probes] = None,
         records: Optional[Path] = None, who: Optional[str] = None) -> int:
    """The holders and loaded models said; with `apply` and a reason, each live run's tree ended and each model unloaded, logged
    before and after in the recovery log. 0 when each live run ended and each model unloaded, 1 when one did not or the GPU
    state or the log could not be read or written, 2 for `apply` with no reason."""
    p = probes or Probes()
    if apply and not reason.strip():
        say("gpu-stop: --apply needs --reason \"<why>\", which the recovery log keeps")
        return 2
    try:
        found = holders(where, p.is_alive, p.start_of, p.table)
    except gpu_level.GpuUnread as exc:
        say(f"gpu-stop: the run markers cannot be read, so no run was ended: {exc}")
        return 1
    for h in found:
        say(h.line())
    if not found:
        say("no run marker: no run holds the GPU through gpu_level.hold")
    names = _models(p, say)
    say("ollama: " + ("models not read" if names is None else ", ".join(names) + " loaded" if names else "no model loaded"))
    if not apply:
        say("dry run: nothing ended or unloaded; `gpu-stop --apply --reason \"<why>\"` ends each live run's process tree and "
            "unloads each loaded model; a run's marker is kept, so its holder can start it again")
        return 0
    detail = {"runs": [{"label": h.label, "pid": h.pid, "start": h.began, "state": h.state} for h in found],
              "models": names or []}
    try:
        recovery_log.append(COMMAND, "begin", reason.strip(), detail, records, who_=who)
    except OSError as exc:
        say(f"gpu-stop: the recovery log cannot be written ({type(exc).__name__}), so nothing was ended")
        return 1
    lines, bad, held = [], 0, 0
    for h in found:
        line, ok = end_holder(h, p)
        lines.append(line)
        bad += not ok
        held += not ok
    if names and held:
        lines.append("models left loaded: a run that was not ended may still hold the GPU and would load them again")
    elif names:
        freed = p.unload(names)
        bad += sum(line.startswith("could not") for line in freed)
        lines += freed
    for line in lines:
        say(line)
    try:
        recovery_log.append(COMMAND, "end", reason.strip(), {**detail, "result": lines, "failed": bad}, records, who_=who)
    except OSError as exc:
        say(f"gpu-stop: the recovery log's closing line could not be written ({type(exc).__name__})")
        bad += 1
    return 1 if bad else 0


def main(args, say: Callable = print) -> int:
    try:
        job_guard.refuse("`gpu-stop`")
    except job_guard.JobRefused as exc:
        print(f"gpu-stop: {exc}", file=sys.stderr)
        return 2
    return stop(args.apply, args.reason or "", say, who=recovery_log.who(caller=getattr(args, "caller", None)))
