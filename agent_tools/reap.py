"""Processes a session left behind when it ended: each parentless family judged against the guards and kept at any doubt, and on --apply stopped one checked pid at a time (ADR-0156)."""

import json
import os
import re
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field

from agent_tools import reap_guards, review
from agent_tools.reap_table import Family, Proc, ReapError, families, parse, read_msys, read_table
from tasks import run_queue
from tasks.board import records_dir

STOP_TIMEOUT_S = 30
JOB = re.compile(r"(?i)\bdispatch\s+job\s+(\S+)")
CANARY = re.compile(r"(?i)\bdispatch\s+canary\b")
QUEUE_EXEC = re.compile(r"(?i)\brun-queue\s+exec\b")
COORD_RESTART = re.compile(r"(?i)\bcoord\s+restart\b.*--run\b")
QUEUE_EARLY_S = 5.0
SPARED = frozenset({"conhost.exe", "openconsole.exe"})
COMMAND_CHARS = 160
NO_MSYS = "the MSYS process table cannot be read, so a pipeline's peers cannot be told apart"


@dataclass
class Plan:
    families: list[Family] = field(default_factory=list)
    grace_s: float = 600.0
    notes: list[str] = field(default_factory=list)

    @property
    def reaped(self) -> list[Family]:
        return [f for f in self.families if f.reap]


def is_client(proc: Proc, guards: reap_guards.Guards) -> bool:
    name = proc.name.lower()
    script = guards.script.search(proc.command or "") if guards.script else None
    return name in guards.clients or (name in guards.hosts and bool(script))


def guarded(proc: Proc, guards: reap_guards.Guards) -> str | None:
    """Why this one process keeps its family, or None."""
    if proc.command is None or proc.started is None:
        return "has a command line or start time that cannot be read"
    if is_client(proc, guards):
        return "is a coding-agent client"
    if proc.pid in guards.pids:
        return guards.pids[proc.pid]
    if CANARY.search(proc.command) and not guards.canary_known:
        return "is a prepare canary and the canary files cannot all be read"
    queued = guards.queued.get(proc.pid)
    if queued and queued[1] - QUEUE_EARLY_S <= proc.started <= queued[1] + run_queue.GRACE_S:
        return queued[0]
    if QUEUE_EXEC.search(proc.command) and not guards.queue_known:
        return "is a run-queue run and the run records cannot all be read"
    if COORD_RESTART.search(proc.command) and not guards.restart_known:
        return "is a coord restart and the request files cannot all be read"
    job = JOB.search(proc.command)
    if job and not guards.jobs_known:
        return "is a dispatch job runner and the job records cannot all be read"
    if job and job.group(1) in guards.jobs:
        return f"runs the live dispatch job {job.group(1)}"
    return next((f"is {label}" for label, pattern in guards.keep if pattern.search(proc.command)), None)


def judge(family: Family, guards: reap_guards.Guards, now: float) -> Family:
    """Reap only when every root is a kind reap stops, nothing in the family is guarded and every root is past grace."""
    for root in family.roots:
        if root.name.lower() not in guards.names:
            family.reason = f"pid {root.pid} {root.name or '(no name)'} is no kind reap stops"
            return family
    for proc in family.members:
        why = guarded(proc, guards)
        if why:
            family.reason = f"pid {proc.pid} {proc.name} {why}"
            return family
    young = min(now - root.started for root in family.roots)
    if young < guards.grace_s:
        family.reason = f"started {young / 60:.0f} min ago, under the {guards.grace_s / 60:.0f} min grace"
        return family
    family.reap = True
    gone = ", ".join(str(p) for p in family.ppids)
    family.reason = f"parent {gone} gone, no coding-agent client, live job, lock or service in its tree, {young / 3600:.1f} h old"
    return family


def plan(guards: reap_guards.Guards, rows: list, msys: dict | None, now: float | None = None) -> Plan:
    """Every parentless family judged; with no MSYS table every family stays."""
    now = time.time() if now is None else now
    found = [judge(f, guards, now) for f in families(parse(rows), msys)]
    notes = list(guards.notes)
    if msys is None:
        notes.append(f"{NO_MSYS}: nothing is reaped")
        for family in (f for f in found if f.reap):
            family.reap, family.reason = False, NO_MSYS
    return Plan(sorted(found, key=lambda f: (not f.reap, -f.mb, f.ppids)), guards.grace_s, notes)


def _age(proc: Proc, now: float) -> str:
    if proc.started is None:
        return "age unknown"
    hours = (now - proc.started) / 3600
    return f"{hours * 60:.0f} min" if hours < 1 else f"{hours:.1f} h"


def _short(proc: Proc) -> str:
    command = (proc.command or "(unreadable)").replace("\n", " ")
    return command if len(command) <= COMMAND_CHARS else command[:COMMAND_CHARS - 3] + "..."


def describe(answer: Plan, apply: bool = False, verbose: bool = False, now: float | None = None) -> list[str]:
    now = time.time() if now is None else now
    gone = answer.reaped
    count = sum(len(f.members) for f in gone)
    head = (f"reap: {len(gone)} orphaned trees ({count} processes, {sum(f.mb for f in gone):.0f} MB), "
            f"{len(answer.families) - len(gone)} parentless trees kept; grace {answer.grace_s / 60:.0f} min "
            f"({'stopping' if apply else 'dry run, --apply stops them'})")
    lines = [head] + [f"note: {n}" for n in answer.notes]
    for family in gone:
        lines += [f"reap {p.pid} {p.name} {p.mb:.0f} MB {_age(p, now)}: "
                  f"{family.reason if p in family.roots else f'under {family.roots[0].pid}'}: {_short(p)}"
                  for p in family.members]
    if verbose:
        lines += [f"keep {', '.join(f'{r.pid} {r.name}' for r in f.roots)} ({len(f.members)} processes, "
                  f"{f.mb:.0f} MB): {f.reason}" for f in answer.families if not f.reap]
    return lines


def stop_pid(pid: int) -> str | None:
    """One process stopped by its pid alone, never its tree by parent pid, which a reused pid would widen; the error or None."""
    if os.name != "nt":
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError as exc:
            return str(exc)
        return None
    try:
        done = subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, check=False,
                              timeout=STOP_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return str(exc)
    return None if done.returncode == 0 else (done.stderr or done.stdout or b"").decode("utf-8", "replace").strip()


def _stop_one(proc: Proc, now_by: dict, stop) -> tuple[str, bool]:
    fresh = now_by.get(proc.pid)
    if proc.name.lower() in SPARED:
        return f"left {proc.pid} {proc.name}: it ends with its console's last client", False
    if fresh is None:
        return f"gone {proc.pid} {proc.name}: it ended before the stop", False
    if fresh.started != proc.started or fresh.name != proc.name:
        return f"skipped {proc.pid} {proc.name}: the pid now runs another process", False
    error = stop(proc.pid)
    if error:
        return f"failed {proc.pid} {proc.name}: {error}", True
    return f"stopped {proc.pid} {proc.name} {proc.mb:.0f} MB: {_short(proc)}", False


def apply(answer: Plan, rows: list, stop=stop_pid) -> tuple[list[str], int]:
    """Stops each reaped family's processes, roots first, each only while the table read again holds it unchanged."""
    now_by = {p.pid: p for p in parse(rows)}
    done, failed = [], 0
    for family in answer.reaped:
        for proc in family.members:
            line, bad = _stop_one(proc, now_by, stop)
            done.append(line)
            failed += bad
    return done, failed


def log(project: str, lines: list[str], when: float | None = None) -> None:
    """Appends each applied line, stamped with the local time, to reap/<project>.log under the records."""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() if when is None else when))
    path = records_dir() / "reap" / f"{project}.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.writelines(f"{stamp} {text}\n" for text in lines)
    except OSError:
        return


def run(proj, do_apply: bool, verbose: bool = False, reader=None, msys_reader=None, stop=None) -> tuple[list[str], int]:
    """The dry run's lines, then with do_apply each stop, logged; raises ReapError when the table or config cannot be read."""
    reader, stop = reader or read_table, stop or stop_pid
    msys = (msys_reader or read_msys)()
    try:
        guards = reap_guards.gather(proj, table=lambda: {row[0]: win for win, row in (msys or {}).items()})
    except reap_guards.GuardError as exc:
        raise ReapError(str(exc)) from None
    answer = plan(guards, reader(), msys)
    lines = describe(answer, do_apply, verbose)
    if not do_apply or not answer.reaped:
        return lines, 0
    done, failed = apply(answer, reader(), stop)
    log(proj.name, done)
    return lines + done, failed


def main(args) -> int:
    try:
        proj = review.project(args.project, github=False)
        lines, failed = run(proj, args.apply, args.verbose)
    except (ReapError, review.ReviewError) as exc:
        print(f"cannot reap: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"project": proj.name, "lines": lines, "failed": failed}, indent=1))
    else:
        print("\n".join(lines))
    return 1 if failed else 0
