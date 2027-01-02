"""A mutation run on the Linux host's ssh slot when its one place is free at that moment: the tree copied there, the plan sent over ssh's stdin, mut_lines run there and its verdicts copied back, holding no build slot and no test lock on this machine; any answer short of verdicts for the same commit and plan leaves the run to WSL (ADR-0168); no model."""

import hashlib
import re
import shlex
import time
from pathlib import Path
from typing import Callable

from agent_tools import build_lock, mutate_changed, precheck, remote_slot, test_lock

PLAN = ".llmorch-mutate-plan.json"
OUT = ".llmorch-mutate-out.json"
SLACK_S = 1800
KILL_S = 60
DEVICE_S = 30
FETCH_S = 60


def script(cfg, rule) -> str:
    """What runs on the host: the last run's verdicts removed, the plan read from stdin and its sha256 printed, then
    mut_lines on the host's copy with the slot's jobs (mutate.jobs without them)."""
    return (f'cd "{rule.src}" && rm -f {OUT} && cat > {PLAN} && sha256sum {PLAN} && '
            f"{cfg.python} {cfg.scripts}/mut_lines.py run --tree . --plan {PLAN} --out {OUT} "
            f"--timeout {cfg.timeout} --jobs {rule.jobs or cfg.jobs} --stop-after {cfg.stop_after}")


def command(cfg, rule) -> str:
    """The run as the host starts it: under the slot's lock on its tree for as long as any of its processes lives,
    and bounded there (`timeout`, then a kill `KILL_S` later), so a run this machine lost still ends on the host and
    keeps the next copy and build off the tree until it does (mut_lines edits the sources in place)."""
    return remote_slot.locked(rule, f"timeout -k {KILL_S} {bound(cfg)} bash -lc " + shlex.quote(script(cfg, rule)))


def bound(cfg) -> int:
    return cfg.stop_after + SLACK_S


def serve(cfg, rule, root: Path, tplan, top: str, sync: list, env: dict, plan: Path, out: Path, log: Path,
          planned: str, state: Callable[[], str], say=build_lock.say_stderr, run=None, sync_run=None,
          clock=time.time) -> str:
    """Empty when the host ran the plan and `out` holds its verdicts; else why not, with nothing held and no `out`
    left, so WSL takes the run. The host is asked before the place is taken, so a host that is off holds it for
    nothing; the place is taken only when it is free now (`take_now`), never waited for, with no memory floor. The
    slot must name its host's lock on the tree (`lock_env`). `state()` (HEAD and the tree's status) must read
    `planned`, what it read when the plan was made, before the copy and after the run, so the verdicts are for the
    plan's commit."""
    run, sync_run = run or remote_slot.run_ssh, sync_run or precheck.run_process
    where = remote_slot.host(rule, env)
    if not where:
        return f"{rule.host_env} is not set"
    if "sudo" in re.findall(r"[\w-]+", cfg.vcan_check):
        return "mutate.vcan_check runs sudo, which an ssh slot never does"
    if not rule.host_lock:
        return (f"turn.slots.{rule.name} has no lock_env, and without a lock on the host's tree a run this machine "
                f"lost could go on editing it under the next build")
    why = remote_slot.probe(rule, where, run)
    if why:
        return why
    lock = build_lock.BuildLock.of(test_lock.Queue(root, rule.name, test_lock.who(top, tplan.stale_hours), environ=env),
                                   0.0, env, rule)
    if not lock.take_now(False, f"{remote_slot.MUTATION}{rule.name}", say):
        return f"the {rule.label()} is busy with another run"
    try:
        why = _on_host(cfg, rule, where, top, sync, env, plan, out, log, run, sync_run, clock, lambda: state() == planned)
    finally:
        lock.drop()
    if why:
        out.unlink(missing_ok=True)
    return why


def _on_host(cfg, rule, where: str, top: str, sync: list, env: dict, plan: Path, out: Path, log: Path, run, sync_run,
             clock, same: Callable[[], bool]) -> str:
    if run(remote_slot.ssh(rule, where, "bash -lc " + shlex.quote(cfg.vcan_check)), None,
           rule.connect_timeout_s + DEVICE_S):
        return f"{cfg.device} is not up on {where}"
    moved = "the tree changed since the plan was made, so the host's verdicts would not be for the plan's commit"
    if not same():
        return moved
    why = remote_slot.tree_free(rule, where, run)
    if why:
        return why
    code, text = sync_run(sync, top, {**env, **rule.build_env(clock()), rule.host_env: where, cfg.src_env: rule.src})
    if code:
        return f"the copy to {where} failed: {mutate_changed._tail(text)}"
    with plan.open("rb") as given, log.open("wb") as handle:
        code = run(remote_slot.ssh(rule, where, command(cfg, rule), stdin=True), handle,
                   bound(cfg) + KILL_S + rule.connect_timeout_s, given)
    if code == remote_slot.LOST:
        return remote_slot.Lost(f"{where} went quiet over ssh during the run")
    if code == 124:
        return f"the run on {where} did not end inside {bound(cfg)} s"
    if code == remote_slot.BUSY:
        return f"a run on {where} took {rule.host_lock} before this one"
    said = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
    if code:
        return f"mut_lines exited {code} on {where}: {mutate_changed._tail(said)}"
    if f"{hashlib.sha256(plan.read_bytes()).hexdigest()}  {PLAN}" not in said.splitlines():
        return f"{where} did not run this plan"
    with out.open("wb") as handle:
        got = run(remote_slot.ssh(rule, where, f'cat "{rule.src}/{OUT}"'), handle, rule.connect_timeout_s + FETCH_S)
    if got:
        return f"the verdicts did not come back from {where} (ssh exit {got})"
    return "" if same() else moved
