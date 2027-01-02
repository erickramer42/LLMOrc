"""An ssh build slot: the parity build on a Linux host over ssh, back to this machine's slot when the host does not answer."""

import re
import shlex
import subprocess
import time
from pathlib import Path

from agent_tools import build_lock, mutate_changed, precheck, test_lock

LOST = 255
BUSY = 75
ALIVE_S = 15
ALIVE_COUNT = 4
REPORT = ".llmorch-parity-report.json"
MUTATION = "mutation on "


class Fallback(Exception):
    """The host cannot take the build; the message says why, and the slot on this machine takes it. `lost` marks a
    build the host started and did not bring to an end, which the placer tries once more on another host (ADR-0242)."""

    def __init__(self, why: str, lost: bool = False):
        super().__init__(why)
        self.lost = lost


class Lost(str):
    """Why a run the host started did not come to an end (ssh's 255 in mid-run): a plain reason that the placer reads
    as a lost run."""


def host(rule, env: dict) -> str:
    """The user@host the slot's variable holds, empty when it is unset."""
    return (env.get(rule.host_env) or "").strip()


def ssh(rule, where: str, command: str, stdin: bool = False) -> list:
    """ssh with stdin from /dev/null (-n; passed on with `stdin`, for a file sent to the host), a key and never a
    password prompt, a bound on the connect and on a host that goes quiet (ServerAlive), so a host switched off ends
    the call instead of holding it."""
    return ["ssh", *([] if stdin else ["-n"]), "-o", "BatchMode=yes", "-o", f"ConnectTimeout={rule.connect_timeout_s}",
            "-o", f"ServerAliveInterval={ALIVE_S}", "-o", f"ServerAliveCountMax={ALIVE_COUNT}", where, command]


def run_ssh(argv: list, out=None, timeout: float | None = None, given=None) -> int:
    """The exit of argv run with stdin from `given` (an open file; /dev/null without one) and its output to `out` (an
    open file; dropped without one); 124 on a timeout, 127 when there is no ssh."""
    try:
        return subprocess.run(argv, stdin=given or subprocess.DEVNULL, stdout=out or subprocess.DEVNULL,
                              stderr=subprocess.STDOUT, timeout=timeout, check=False).returncode
    except FileNotFoundError:
        return 127
    except subprocess.TimeoutExpired:
        return 124


def probe(rule, where: str, run=None) -> str:
    """Empty when the host answers a `true` over ssh within the connect bound, else why it is taken as off."""
    code = (run or run_ssh)(ssh(rule, where, "true"), None, rule.connect_timeout_s + 5)
    if code == 0:
        return ""
    if code in (124, LOST):
        return f"{where} did not answer over ssh within {rule.connect_timeout_s} s, so it is taken as off"
    return f"ssh to {where} exited {code}" + (": no ssh on this machine" if code == 127 else "")


def locked(rule, command: str) -> str:
    """`command` run on the host under the slot's lock on its copy of the tree (`host_lock`), taken at once or not at
    all (exit BUSY). Every process the command starts holds that lock until it ends, so a run this machine lost
    (a timeout here, ssh gone, this process ended) still keeps the next copy and build off the tree; as is without a
    lock."""
    lock = rule.host_lock
    return f'flock -n -E {BUSY} "{lock}" {command}' if lock else command


def tree_free(rule, where: str, run) -> str:
    """Empty when no run on the host holds the slot's lock on its tree now (or the slot names none), else why the host
    is not used. Asked before the copy, whose sync would otherwise wait for that lock."""
    if not rule.host_lock:
        return ""
    code = run(ssh(rule, where, locked(rule, "true")), None, rule.connect_timeout_s + 5)
    if code == BUSY:
        return f"a run on {where} still holds {rule.host_lock}, the lock on its copy of the tree"
    if code in (124, LOST):
        return f"{where} went quiet over ssh before the copy"
    return f"the lock check on {where} exited {code}" if code else ""


def mutating(lock) -> bool:
    """Whether a live holder of the slot's place is a mutation run (its command starts with MUTATION)."""
    return any(test_lock.file_text(f / "cmd").startswith(MUTATION) and lock.q.alive(f) for f in lock.q.locks())


def build(rule, env: dict, sync: list, src_env: str, body: str, repo: str, log: Path, report: Path, lock,
          run=None, sync_run=None, say=build_lock.say_stderr, clock=time.time) -> int:
    """The parity build's exit on the host, its output in `log` and the coverage report it wrote (`REPORT`, beside the
    tree) copied to `report`. Raises Fallback, before any wait for the slot's place, when the variable is unset, the
    command runs sudo or the host does not answer; while it waits, once a mutation run holds the place (that run may
    hold it for `mutate.stop_after` plus half an hour, and a busy host never holds a push back); and after, when a run
    on the host still holds its tree's lock, the copy fails or the host goes quiet. The slot's place is taken with no
    memory floor: the build runs on the host, so nothing here reads this machine's free memory. It waits in line behind
    another parity build as before."""
    run, sync_run = run or run_ssh, sync_run or precheck.run_process
    where = host(rule, env)
    if not where:
        raise Fallback(f"{rule.host_env} is not set")
    if "sudo" in re.findall(r"[\w-]+", body):
        raise Fallback("parity.build runs sudo, which an ssh slot never does")
    why = probe(rule, where, run)
    if why:
        raise Fallback(why)
    if not lock.take(False, f"parity build on {rule.name}", say, until=lambda: mutating(lock)):
        raise Fallback(f"a mutation run holds the {rule.label()}")
    try:
        return _build(rule, env, sync, src_env, body, repo, log, report, run, sync_run, clock, where)
    finally:
        lock.drop()


def _build(rule, env: dict, sync: list, src_env: str, body: str, repo: str, log: Path, report: Path, run, sync_run,
           clock, where: str) -> int:
    why = tree_free(rule, where, run)
    if why:
        raise Fallback(why)
    senv = {**env, **rule.build_env(clock()), rule.host_env: where, src_env: rule.src}
    code, out = sync_run(sync, repo, senv)
    if code:
        raise Fallback(f"the copy to {where} failed: {mutate_changed._tail(out)}")
    script = f'cd "{rule.src}" && ( {body} )'
    with log.open("wb") as handle:
        code = run(ssh(rule, where, locked(rule, "bash -lc " + shlex.quote(script))), handle)
    if code == LOST:
        raise Fallback(f"{where} went quiet over ssh during the build", lost=True)
    if code == BUSY and rule.host_lock:
        raise Fallback(f"a run on {where} took {rule.host_lock} before the build")
    if code:
        return code
    with report.open("wb") as handle:
        got = run(ssh(rule, where, f'cat "{rule.src}/{REPORT}"'), handle)
    if got:
        report.unlink(missing_ok=True)
    if got == LOST:
        raise Fallback(f"{where} went quiet over ssh before the coverage report came back", lost=True)
    return 0
