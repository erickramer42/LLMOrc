"""A queue's split run built and tested on the Linux host of the ssh slot that falls back to the queue's slot, when that slot has no free place at that moment and the ssh slot's place is free now: the tree copied there under the slot's lock, then the host's build and its tests run there as the ready check's host steps are (`tasks/pr_ready_host.Host`); a host that cannot take the run leaves it to the queue's own slot with one line, and a red there is the run's red (ADR-0168); no model."""

import re
import shlex
import sys
import tempfile
from dataclasses import dataclass, field

from agent_tools import build_lock, build_slots, host_place, turn
from tasks import pr_ready_host

REQUIRED = ("sync", "src_env", "build", "test")
KEYS = REQUIRED + ("check", "list", "local_tests", "timeout_s")
COMMANDS = ("build", "test", "check", "list")
HOST_PLACES = ("jobs",)
NAMED = re.compile(r"^\s*Test\s+#\d+:\s+(\S+)")
SELECTS = ("-R", "--tests-regex")
TIMEOUT_S = 3600


@dataclass
class Section:
    sync: list
    src_env: str
    build: str
    test: str
    check: str = ""
    list: str = ""
    local_tests: list = field(default_factory=list)
    timeout_s: int = TIMEOUT_S


def parse(section, queue: str) -> Section:
    """A queue's host section, checked; TurnError names the key and the fix."""
    at = f"turn.queues.{queue}.host"
    if not isinstance(section, dict):
        raise turn.TurnError(f"{at} is an object with {', '.join(REQUIRED)}")
    missing = [k for k in REQUIRED if k not in section]
    if missing:
        raise turn.TurnError(f"{at} lacks {', '.join(missing)}")
    unknown = sorted(set(section) - set(KEYS))
    if unknown:
        raise turn.TurnError(f"{at} has {unknown[0]}; it takes {', '.join(KEYS)}")
    if not turn._argv(section["sync"]):
        raise turn.TurnError(f"{at}.sync is a non-empty list of strings: the command that copies the tree to the host")
    if not (isinstance(section["src_env"], str) and build_slots.VARIABLE.match(section["src_env"])):
        raise turn.TurnError(f"{at}.src_env is the name of the variable the sync reads the host's copy of the tree from")
    for key in COMMANDS:
        value = section.get(key, "")
        if not isinstance(value, str) or (key in REQUIRED and not value.strip()):
            raise turn.TurnError(f"{at}.{key} is a bash command run in the host's copy of the tree")
        bad = [p for p in turn.PLACE.findall(value) if p not in HOST_PLACES]
        if bad:
            raise turn.TurnError(f"{at}.{key} names {{{bad[0]}}}; the one placeholder there is {{jobs}}")
    if "sudo" in re.findall(r"[\w-]+", " ".join(section.get(k, "") for k in COMMANDS)):
        raise turn.TurnError(f"{at} runs sudo, which an ssh slot never does")
    local = section.get("local_tests", [])
    if not isinstance(local, list) or not all(isinstance(p, str) and p for p in local):
        raise turn.TurnError(f"{at}.local_tests is a list of regexes: the tests that need a device or a Windows path")
    for pattern in local:
        try:
            re.compile(pattern)
        except re.error as exc:
            raise turn.TurnError(f"{at}.local_tests has a bad regex: {exc}") from None
    if local and not section.get("list", "").strip():
        raise turn.TurnError(f"{at}.list is needed by local_tests: the command that prints the tests a run's "
                             f"arguments select, as ctest -N does")
    wait = section.get("timeout_s", TIMEOUT_S)
    if isinstance(wait, bool) or not isinstance(wait, int) or wait < 1:
        raise turn.TurnError(f"{at}.timeout_s is a whole number of seconds, 1 or more: the bound on each step there")
    return Section(**section)


def _busy(slot: build_lock.BuildLock) -> bool:
    """Whether the queue's own build would wait now for a place: in its slot, or in the pool the slot counts in."""
    return not slot.free_now() or (slot.pool is not None and not slot.pool.free_now())


def _local(cfg: Section, text: str) -> str:
    """The first test the listing names that local_tests keeps on this machine; empty for none."""
    names = [m.group(1) for m in map(NAMED.match, text.splitlines()) if m]
    return next((n for n in names if any(re.search(p, n) for p in cfg.local_tests)), "")


def _unwrap(arg: str) -> str:
    """The argument without one matching pair of single or double quotes around it: a queue script that passes its
    arguments through a shell unquoted documents a regex with ( | ) in a second pair, which the host's bash command
    quotes itself."""
    return arg[1:-1] if len(arg) >= 2 and arg[0] == arg[-1] and arg[0] in "'\"" else arg


def _show(text: str) -> None:
    sys.stdout.write(text)
    sys.stdout.flush()


def serve(proj, q, plan: turn.Plan, mode: str, extra: list, top: str, branch: str, env: dict,
          slot: build_lock.BuildLock, say=build_lock.say_stderr, run=None, sync_run=None, show=_show,
          lock=None) -> turn.Run | None:
    """The run when the host built and tested it, its steps and exit as the queue's own run would read; None when the
    run is the queue's own: no host section, not a split run, a nested run, the queue's slot free now, or the host
    could not take the run to an end (one line says why)."""
    if mode != "split" or plan.host is None:
        return None
    cfg = parse(plan.host, plan.queue)
    rule = build_slots.remote_for(plan.rules, plan.rule.name)
    project = getattr(proj, "name", "") or ""
    placement = host_place.rule_targets("verify", plan, env, rule, plan.rule.name, project, say)
    if rule is None and not placement.filed:
        raise turn.TurnError(f"turn.queues.{plan.queue}.host needs an ssh slot whose fallback is "
                             f"{plan.rule.name}, the queue's slot")
    remote_first = placement.spec is not None and placement.spec.prefer == "remote"
    if not placement.targets or slot.q.held is not None or slot.passes_through() or not (remote_first or _busy(slot)):
        return None
    back = f": this run goes back to the {slot.rule.label()}"
    if cfg.local_tests and not any(a in SELECTS or a.startswith(("-R", "--tests-regex=")) for a in extra):
        say(f"turn: it names no tests with -R, so it runs tests turn.queues.{plan.queue}.host.local_tests keeps "
            f"here{back}")
        return None
    where = turn.places(top, turn.main_tree(top), tempfile.gettempdir())

    def attempt(target) -> host_place.Outcome:
        held = (lock if target.host is None else None) or build_lock.BuildLock.of(q, 0.0, target.env, target.rule)
        host = pr_ready_host.Host(target.rule, held, target.env, target.env, [turn.expand(w, where) for w in cfg.sync],
                                  cfg.src_env, cfg.check, top, run=run, sync_run=sync_run, say=say)
        try:
            got = _on_host(cfg, plan, host, extra, show)
        finally:
            host.drop()
        if isinstance(got, str):
            return host_place.Outcome(None, got, host.lost)
        return host_place.Outcome((got, target.rule.label()))

    try:
        got = host_place.serve(placement, attempt, say, project, top)
    except host_place.Red as exc:
        say(f"turn: {exc}")
        return turn.Run("split", [str(exc)], rc=1)
    if got.why:
        say(f"turn: {got.why}{back}")
        return None
    run_, label = got.value
    say(f"turn: the {slot.rule.label()} had no free place: this run was built and tested on the {label}'s host")
    return run_


def _on_host(cfg: Section, plan: turn.Plan, host, extra: list, show) -> turn.Run | str:
    """The run, or why the host did not take it to an end. The output is shown once the run's exit is known, so a run
    that goes back shows only its own."""
    args = "".join(f" {shlex.quote(_unwrap(a))}" for a in extra)
    if not host.open(cfg.timeout_s):
        return host.off
    run = turn.Run("split")
    built = host.run("the build", cfg.build, cfg.timeout_s)
    if built is None:
        return host.off
    run.steps.append(f"{turn._text(plan.commands.get('build') or [cfg.build])} rc={built[0]}")
    if built[0]:
        show(built[1])
        run.rc = built[0]
        return run
    if cfg.local_tests:
        listed = host.run("the test list", cfg.list + args, cfg.timeout_s)
        if listed is None:
            return host.off
        if listed[0]:
            return f"the test list on the {host.label()}'s host exited {listed[0]}"
        if not any(map(NAMED.match, listed[1].splitlines())):
            return f"the test list on the {host.label()}'s host names no test these arguments select"
        kept = _local(cfg, listed[1])
        if kept:
            return f"{kept} runs here only (turn.queues.{plan.queue}.host.local_tests)"
    tested = host.run("the tests", cfg.test + args, cfg.timeout_s)
    if tested is None:
        return host.off
    show(built[1] + tested[1])
    run.steps.append(f"{turn._text(plan.commands['test'] + list(extra))} rc={tested[0]}")
    run.rc = tested[0]
    return run
