"""The ready check's build steps on the Linux host's ssh slot when its one place is free at that moment: the merged tree copied there and each step's host command run there under the host's lock on its copy, holding no build slot on this machine; any failure of the host's path leaves the step to the slot on this machine as before (ADR-0168, ADR-0193); no model."""

import os
import shlex
import tempfile
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from agent_tools import build_lock, build_slots, preland, remote_slot, test_lock, turn

TAKEN = "ready check on "
KILL_S = 30
CHECK_S = 30
JOBS = "{jobs}"


class Host:
    """One ready check's use of the ssh slot. At its first host step it asks the host for `true`, takes the slot's
    place only when it is free now (`take_now`, never waited for, no memory floor), runs the setting's host check,
    asks for the host's lock on its tree and copies the merged tree there; the place is then held until `drop`. `off`
    says why the host takes no more steps, and once it is set the place is given back: the caller runs the step on
    its own slot."""

    def __init__(self, rule, lock, environ: Dict[str, str], env: Dict[str, str], sync: List[str], src_env: str,
                 check: str, tree: str, run=None, sync_run=None, say=build_lock.say_stderr,
                 clock: Callable[[], float] = time.time):
        self.rule, self.lock, self.environ, self.env = rule, lock, environ, env
        self.sync, self.src_env, self.check, self.tree = sync, src_env, check, tree
        self.run_ssh, self.sync_run = run or remote_slot.run_ssh, sync_run or preland.run_step
        self.say, self.clock = say, clock
        self.where = remote_slot.host(rule, environ)
        self.off, self.held, self.opened, self.lost = "", False, False, False

    def label(self) -> str:
        return self.rule.label()

    def free_now(self) -> bool:
        """Whether the host may take a step now as far as this machine can tell without asking it: its variable set,
        nothing ruled it out and the slot's place free."""
        return bool(self.where) and not self.off and (self.held or self.lock.free_now())

    def open(self, left: int) -> bool:
        """Whether the host holds the merged tree and takes steps; asked once, within `left` seconds."""
        if not self.opened:
            self.opened = True
            try:
                why = self._open(left)
            except OSError as exc:
                why = f"the {self.rule.label()} cannot run ({exc})"
            self._stop(why)
        return not self.off

    def _open(self, left: int) -> str:
        rule, where = self.rule, self.where
        if not where:
            return f"{rule.host_env} is not set"
        if not rule.host_lock:
            return (f"turn.slots.{rule.name} has no lock_env, and without a lock on the host's tree a step this "
                    f"machine lost could go on under the next build")
        why = remote_slot.probe(rule, where, self.run_ssh)
        if why:
            return why
        if not self.lock.take_now(False, f"{TAKEN}{rule.name}", self.say):
            return f"the {rule.label()} is busy with another run"
        self.held = True
        if self.check and self.run_ssh(remote_slot.ssh(rule, where, "bash -lc " + shlex.quote(self.check)), None,
                                       rule.connect_timeout_s + CHECK_S):
            return f"the host check failed on {where}"
        why = remote_slot.tree_free(rule, where, self.run_ssh)
        if why:
            return why
        env = {**self.env, **rule.build_env(self.clock()), rule.host_env: where, self.src_env: rule.src}
        code, text = self.sync_run(self.sync, self.tree, env, max(left, 1))
        if code:
            tail = " | ".join(ln.strip() for ln in text.splitlines() if ln.strip())[-300:]
            return f"the copy to {where} failed: {tail}"
        return ""

    def run(self, name: str, body: str, left: int) -> Optional[Tuple[int, str]]:
        """(exit, output) of the step's host command run in the host's copy within `left` seconds, judged as a step on
        this machine is; None when the host did not run it to an end (ssh's 255, or the host's lock taken first),
        with why in `off`."""
        if not self.open(left):
            return None
        rule, where = self.rule, self.where
        script = f'cd "{rule.src}" && ( {body.replace(JOBS, str(rule.jobs or "$(nproc)"))} )'
        command = remote_slot.locked(rule, f"timeout -k {KILL_S} {left} bash -lc " + shlex.quote(script))
        try:
            with tempfile.TemporaryDirectory(prefix="ready_host_", ignore_cleanup_errors=True) as tmp:
                log = Path(tmp) / "step.log"
                with log.open("wb") as handle:
                    code = self.run_ssh(remote_slot.ssh(rule, where, command), handle,
                                        left + KILL_S + rule.connect_timeout_s)
                text = log.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            self._stop(f"the {rule.label()} cannot run {name} ({exc})")
            return None
        if code == remote_slot.LOST:
            self.lost = not self.off
            self._stop(f"{where} went quiet over ssh during {name}")
            return None
        if code == remote_slot.BUSY:
            self._stop(f"a run on {where} took {rule.host_lock} before {name}")
            return None
        if code == 124:
            text += f"\n{name} on {where}: no answer in {left} s\n"
        return code, text

    def _stop(self, why: str) -> None:
        if why and not self.off:
            self.off = why
        if self.off:
            self.drop()

    def drop(self) -> None:
        if self.held:
            self.held = False
            self.lock.drop()


def of(proj, tree: Path, cfg, env: Dict[str, str], places: Dict[str, str],
       environ: Optional[Dict[str, str]] = None) -> Optional[Host]:
    """The ssh slot that falls back to the ready check's build slot, for a setting with a `host` section and a step
    with a host command; None without one of them or when lanes.json's turn section does not load, so every build step
    takes the slot on this machine as before."""
    if cfg.host is None or not any(s.host for s in cfg.steps):
        return None
    try:
        root, plan = turn.load(proj, None)
    except turn.TurnError:
        return None
    rule = build_slots.remote_for(plan.rules, cfg.slot or build_slots.DEFAULT)
    if rule is None:
        return None
    environ = dict(os.environ) if environ is None else environ
    lock = build_lock.BuildLock.of(test_lock.Queue(root, rule.name, test_lock.who(str(tree), plan.stale_hours),
                                                   environ=environ), 0.0, environ, rule)
    return Host(rule, lock, environ, env, preland.expand(cfg.host.sync, places), cfg.host.src_env, cfg.host.check,
                str(tree))
