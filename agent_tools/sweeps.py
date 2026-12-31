"""Scheduled headless cleanup sweeps: the run with its skip rules, the pull requests for pushed sweep branches, and the per-OS schedule printout (ADR-0174)."""

import datetime
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from agent_tools import power_status, review, schedule_os
from tasks import github_host, stop_writes
from tasks.sweeps_rule import Sweep, Sweeps

POLL_SECONDS = 300
STALE_HOURS = 4
LOCK_HELD = "a verify lock is held"
TOOLS = "Bash Read Edit Write Glob Grep Agent"
SYSTEM_PROMPT = ("Headless scheduled sweep: nobody answers and the run ends when your turn ends. Follow the "
                 "llmorch-sweep-guardrails skill: builds, gates and tests in the foreground, never end the turn to wait for one.")
REPO = Path(__file__).resolve().parent.parent


class SweepError(Exception):
    """The sweeps block, the sweep name or a command could not be used; the message names the fix."""


def log_folder(project: str) -> Path:
    return Path(tempfile.gettempdir()) / "llmorch-sweep-logs" / project


def sweeps_of(proj) -> Sweeps:
    if proj.sweeps is None:
        raise SweepError(f"project {proj.name!r} has no sweeps block in projects.json: add one (see docs/usage.md, sweeps)")
    return proj.sweeps


def find(rule: Sweeps, name: str) -> Sweep:
    for sweep in rule.entries:
        if sweep.name == name:
            return sweep
    raise SweepError(f"no sweep {name!r}: the project's sweeps are {', '.join(s.name for s in rule.entries)}")


def lock_state(rule, now: float | None = None) -> str | None:
    """A reason when the configured lock path exists, with its age when it is stale, else None."""
    if not rule.skip.lock:
        return None
    path = Path(os.path.expandvars(os.path.expanduser(rule.skip.lock)))
    if not path.exists():
        return None
    age = ((time.time() if now is None else now) - path.stat().st_mtime) / 3600
    return f"{LOCK_HELD}, {int(age)} h old (stale?)" if age >= STALE_HOURS else LOCK_HELD


def skip_reason(rule: Sweeps, os_name: str, battery=power_status.on_battery, now: float | None = None) -> str | None:
    held = lock_state(rule, now)
    if held:
        return held
    if rule.skip.on_battery and battery(os_name):
        return "on battery"
    return None


def wait_and_check(rule: Sweeps, os_name: str, battery=power_status.on_battery, sleep=time.sleep,
                   clock=time.monotonic, poll: int = POLL_SECONDS) -> str | None:
    """The skip reason once a held lock has had skip_if.wait_minutes to clear; only a held lock is waited on."""
    until = clock() + rule.skip.wait_minutes * 60
    reason = skip_reason(rule, os_name, battery)
    while reason and reason.startswith(LOCK_HELD) and clock() < until:
        sleep(poll)
        reason = skip_reason(rule, os_name, battery)
    return reason


def agent_argv(sweep: Sweep, binary: str = "agent") -> list[str]:
    argv = [binary, "-p", sweep.prompt]
    if sweep.model:
        argv += ["--model", sweep.model]
    if sweep.effort:
        argv += ["--effort", sweep.effort]
    return argv + ["--append-system-prompt", SYSTEM_PROMPT, "--max-budget-usd", f"{sweep.budget_usd:g}",
                   "--permission-mode", "acceptEdits", "--allowedTools", TOOLS, "--output-format", "json"]


def _git(root: Path, args: list[str], run) -> str:
    got = run(["git", "-C", str(root)] + args, capture_output=True, text=True)
    return got.stdout if got.returncode == 0 else ""


def unopened(proj, rule: Sweeps, run=subprocess.run) -> list[str]:
    """The pushed branches that match the pattern and have no pull request in any state."""
    pattern = re.compile(rule.branch_pattern)
    _git(proj.root, ["fetch", "-q", "--prune", "origin"], run)
    refs = _git(proj.root, ["for-each-ref", "--format=%(refname:short)", "refs/remotes/origin/"], run).split()
    out = []
    for ref in refs:
        branch = ref.removeprefix("origin/")
        if branch == "HEAD" or not pattern.match(branch):
            continue
        got = run(["gh", "pr", "list", "--state", "all", "--head", branch, "--json", "number", "-q", ".[].number"],
                  capture_output=True, text=True, cwd=str(proj.root), **github_host.gh_kwargs(proj.github_host))
        if got.returncode == 0 and not got.stdout.strip():
            out.append(branch)
    return out


def open_prs(proj, rule: Sweeps, log: Path, run=subprocess.run) -> int:
    """Runs the land command for each unopened sweep branch with commits past the base; the count of failures."""
    if not rule.land:
        raise SweepError("sweeps.land and sweeps.branch_pattern are not set: add them to open pull requests")
    failed = 0
    for branch in unopened(proj, rule, run):
        subjects = _git(proj.root, ["log", "--reverse", "--format=%s", f"{rule.base}..origin/{branch}"], run).splitlines()
        if not subjects:
            continue
        detail = _git(proj.root, ["log", "--reverse", "--format=- %s%n%n%b", f"{rule.base}..origin/{branch}"], run)
        with tempfile.TemporaryDirectory() as scratch:
            body = Path(scratch) / "body.md"
            body.write_text(f"Scheduled sweep branch `{branch}`.\n\n{detail}", encoding="utf-8")
            argv = [part.format(branch=branch, title=subjects[0], body_file=str(body)) for part in rule.land]
            got = run(argv, capture_output=True, text=True, cwd=str(proj.root))
        with log.open("a", encoding="utf-8") as handle:
            handle.write(f"--- {branch}\n{got.stdout or ''}{got.stderr or ''}")
        failed += got.returncode != 0
    return failed


def run_sweep(proj, name: str, os_name: str | None = None, run=subprocess.run, battery=power_status.on_battery,
              sleep=time.sleep, clock=time.monotonic, today: datetime.date | None = None) -> int:
    rule = sweeps_of(proj)
    sweep = find(rule, name)
    stop_writes.check("sweeps run", proj.name)
    os_name = os_name or schedule_os.current_os()
    folder = log_folder(proj.name)
    folder.mkdir(parents=True, exist_ok=True)
    log = folder / f"{today or datetime.date.today()}-{name}.log"
    with log.open("a", encoding="utf-8") as handle:
        handle.write(f"started {time.strftime('%H:%M:%S')}\n")
    reason = wait_and_check(rule, os_name, battery, sleep, clock)
    if reason:
        with log.open("a", encoding="utf-8") as handle:
            handle.write(f"skipped: {reason}\n")
        print(f"sweep {name} skipped: {reason}")
        return 0
    binary = os.environ.get("LLMORCH_SWEEP_AGENT") or rule.client
    got = run(agent_argv(sweep, shutil.which(binary) or binary), capture_output=True, text=True, cwd=str(proj.root))
    with log.open("a", encoding="utf-8") as handle:
        handle.write(f"{got.stdout or ''}{got.stderr or ''}\nexit {got.returncode}\n")
    failed = open_prs(proj, rule, log, run) if rule.land else 0
    print(f"sweep {name} ran, exit {got.returncode}, log {log}" + (f"; {failed} pull request opens failed" if failed else ""))
    return 1 if got.returncode or failed else 0


def install_plans(proj, os_name: str) -> list:
    rule = sweeps_of(proj)
    python = schedule_os.python_for(os_name)
    plans = []
    for sweep in rule.entries:
        argv = [python, "-m", "agent_tools", "sweeps", "run", sweep.name, "--project", proj.name]
        plans.append(schedule_os.plan(os_name, f"llmorch sweep {proj.name} {sweep.name}", argv, sweep.time, REPO))
    if rule.open_prs_at:
        argv = [python, "-m", "agent_tools", "sweeps", "open-prs", "--project", proj.name]
        plans.append(schedule_os.plan(os_name, f"llmorch sweep {proj.name} open-prs", argv, rule.open_prs_at, REPO))
    return plans


def main(args) -> int:
    try:
        proj = review.project(args.project, github=False)
        if args.sweeps_cmd == "run":
            return run_sweep(proj, args.name)
        if args.sweeps_cmd == "open-prs":
            rule = sweeps_of(proj)
            folder = log_folder(proj.name)
            folder.mkdir(parents=True, exist_ok=True)
            failed = open_prs(proj, rule, folder / f"{datetime.date.today()}-open-prs.log")
            print(f"open-prs: {failed} failed")
            return 1 if failed else 0
        os_name = args.os or schedule_os.current_os()
        plans = install_plans(proj, os_name)
        if args.out:
            for path in schedule_os.write(plans, Path(args.out)):
                print(f"wrote {path}")
        print("\n".join(schedule_os.describe(plans)))
        return 0
    except (SweepError, review.ReviewError, stop_writes.WritesStopped, ValueError, OSError) as exc:
        print(f"cannot run sweeps: {exc}", file=sys.stderr)
        return 2
