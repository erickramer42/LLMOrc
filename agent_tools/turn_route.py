"""A turn served by the first free build slot that can run it: a queue's route names a second queue whose slot may take a scoped run, the project's own scope command decides which runs, and the routed run builds and tests in that queue's copy of the tree; no model."""

import re
import shlex
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from agent_tools import build_lock, mutate_changed, precheck, proc_tree, test_lock, turn

ENV = "AGENT_TOOLS_TURN_ROUTE"
REQUIRED = ("queue", "args", "scope", "plans", "src_env", "sync", "wsl", "run")
STRINGS = ("queue", "src_env", "run", "base", "never", "ready", "log")
LISTS = ("scope", "sync", "wsl")
KEYS = REQUIRED + ("base", "never", "ready", "log", "jobs")
PLACE = re.compile(r"\{(\w+)\}")
KNOWN = turn.KNOWN + ("ctest", "jobs")
SCOPE_TIMEOUT_S = 120
TAIL = 15


@dataclass
class Route:
    queue: str
    args: list
    scope: list
    plans: dict
    src_env: str
    sync: list
    wsl: list
    run: str
    base: str = "origin/main"
    never: str = ""
    ready: str = "true"
    log: str = "{tmp}/turn-route-{tree}.log"
    jobs: int = 4


def parse(section, queue: str) -> Route:
    """A queue's route, checked; TurnError names the key and the fix."""
    at = f"turn.queues.{queue}.route"
    if not isinstance(section, dict):
        raise turn.TurnError(f"{at} is an object with {', '.join(REQUIRED)}")
    missing = [k for k in REQUIRED if k not in section]
    if missing:
        raise turn.TurnError(f"{at} lacks {', '.join(missing)}")
    unknown = sorted(set(section) - set(KEYS))
    if unknown:
        raise turn.TurnError(f"{at} has {unknown[0]}; it takes {', '.join(KEYS)}")
    for key, value in section.items():
        if key in STRINGS and not (isinstance(value, str) and value.strip()):
            raise turn.TurnError(f"{at}.{key} is a non-empty string")
        if key in LISTS and not turn._argv(value):
            raise turn.TurnError(f"{at}.{key} is a non-empty list of strings")
    if not isinstance(section["args"], list) or not all(isinstance(w, str) and w for w in section["args"]):
        raise turn.TurnError(f"{at}.args is a list of strings: the arguments of the one run that is routed")
    plans = section["plans"]
    if not isinstance(plans, dict) or not plans or not all(isinstance(v, str) for v in plans.values()):
        raise turn.TurnError(f"{at}.plans is an object: each plan the second slot may serve, and the test regex it "
                             f"runs when the scope names none (empty for none)")
    jobs = section.get("jobs", 4)
    if isinstance(jobs, bool) or not isinstance(jobs, int) or jobs < 1:
        raise turn.TurnError(f"{at}.jobs is a whole number, 1 or more")
    try:
        re.compile(section.get("never", ""))
    except re.error as exc:
        raise turn.TurnError(f"{at}.never is a bad regex: {exc}") from None
    words = section["sync"] + [section["run"], section.get("log", "")]
    bad = [p for w in words for p in PLACE.findall(w) if p not in KNOWN]
    if bad:
        raise turn.TurnError(f"{at} names {{{bad[0]}}}; the placeholders are {', '.join('{' + k + '}' for k in KNOWN)}")
    if section["queue"] == queue:
        raise turn.TurnError(f"{at}.queue is another queue: the one whose slot may serve the run")
    return Route(**section)


def _git(top: str, *args: str) -> str | None:
    done = subprocess.run(["git", "--no-optional-locks", "-c", "core.quotepath=off", "-C", top, *args],
                          capture_output=True, check=False)
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None


def changed(top: str, base: str) -> list | None:
    """The paths changed since the merge base with `base`, uncommitted and untracked ones included; None when git cannot say."""
    fork = _git(top, "merge-base", "HEAD", base)
    tracked = _git(top, "diff", "--name-only", "--no-renames", fork.strip(), "--") if fork and fork.strip() else None
    untracked = _git(top, "ls-files", "--others", "--exclude-standard")
    if tracked is None or untracked is None:
        return None
    return [p for p in (tracked + untracked).splitlines() if p.strip()]


def classify(argv: list, top: str, paths: list) -> dict | None:
    """The scope command's `key=value` lines for the paths, given one a line on its stdin; None when it fails."""
    words = [sys.executable if w == "python3" else w for w in argv]
    try:
        done = subprocess.run(words, cwd=top, input="\n".join(paths).encode("utf-8"), capture_output=True, check=False,
                              timeout=SCOPE_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    pairs = [ln.split("=", 1) for ln in done.stdout.decode("utf-8", "replace").splitlines() if "=" in ln]
    return {k.strip(): v.strip() for k, v in pairs}


def served(cfg: Route, found: dict | None) -> tuple[str, str]:
    """(the test regex, "") when the second slot may serve the scope, else ("", why it stays): the plan must be listed,
    no cross step may apply, a regex must be named and the never pattern must not match it."""
    if found is None:
        return "", "the scope command failed"
    plan = found.get("plan", "")
    if plan not in cfg.plans:
        return "", f"plan {plan or 'unknown'} is not one the {cfg.queue} queue serves"
    if found.get("cross") == "yes":
        return "", "the change takes the cross steps"
    regex = found.get("regex") or cfg.plans[plan]
    if not regex:
        return "", f"plan {plan} names no test"
    if cfg.never and re.search(cfg.never, regex):
        return "", f"its tests include {re.search(cfg.never, regex).group(0)}, which the {cfg.queue} queue never serves"
    return regex, ""


def _expand(text: str, where: dict) -> str:
    return PLACE.sub(lambda m: where.get(m.group(1), m.group(0)), text)


def _tail(log: Path) -> list:
    try:
        lines = [ln.rstrip() for ln in log.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    except OSError:
        return ["no log"]
    return lines[-TAIL:]


def _routed(cfg: Route, other, alt, alt_q, regex: str, top: str, branch: str, env: dict, where: dict, say, popen,
            run_process) -> turn.Run:
    run = turn.Run("split", [f"routed to the {alt.rule.label()}: ctest -R '{regex}'"])
    code, out = run_process([turn.expand(w, where) for w in cfg.sync], top, env)
    run.steps.append(f"{' '.join(cfg.sync)[:turn.STEP_CHARS]} rc={code}")
    if code:
        run.rc = code
        say(f"turn: the copy to the {cfg.queue} tree failed: {mutate_changed._tail(out)}")
        return run
    log = Path(_expand(cfg.log, where))
    log.parent.mkdir(parents=True, exist_ok=True)
    body = _expand(cfg.run, {**where, "ctest": shlex.quote(regex), "jobs": str(cfg.jobs)})
    src = turn.expand(other.env[cfg.src_env], where)
    script = f'cd "{src}" && ( {body} ) > {shlex.quote(mutate_changed.wsl_path(log))} 2>&1'
    done = turn.turn(alt_q, other, "run", cfg.wsl + [script], top, branch, env, popen=popen, say=say, build=alt,
                     with_build=True)
    run.steps += done.steps
    run.rc = done.rc
    if run.rc:
        say("\n".join([f"turn: the {cfg.queue} run failed, exit {run.rc}; log {log.as_posix()}", *_tail(log)]))
    else:
        say(f"turn: passed on the {alt.rule.label()}: ctest -R '{regex}'; log {log.as_posix()}")
    return run


def serve(proj, q: test_lock.Queue, plan: turn.Plan, mode: str, extra: list, top: str, branch: str, env: dict,
          slot: build_lock.BuildLock, say=build_lock.say_stderr, popen=proc_tree.popen,
          run_process=precheck.run_process, paths=changed, scope=classify) -> turn.Run | None:
    """The routed run when the second slot served it; None when the run is the queue's own (no route, not opted in, other
    arguments, its own slot free at once so the second queue is never asked, a scope the second slot may not serve, or
    the queue's own slot free first, its place then held)."""
    if mode != "split" or plan.route is None or env.get(ENV) != "1":
        return None
    cfg = parse(plan.route, plan.queue)
    if list(extra) != cfg.args or slot.q.held is not None or slot.passes_through() or slot.free_now():
        return None
    files = paths(top, cfg.base)
    regex, why = ("", f"no merge base with {cfg.base}") if files is None else served(cfg, scope(cfg.scope, top, files))
    if why:
        say(f"turn: this run stays on the {slot.rule.label()}: {why}")
        return None
    _, other = turn.load(proj, cfg.queue)
    if cfg.src_env not in other.env:
        raise turn.TurnError(f"turn.queues.{cfg.queue}.env has no {cfg.src_env}: the path of that queue's copy of the tree")
    if other.rule.name == plan.rule.name:
        return None
    if other.rule.counts_in == plan.rule.name:
        say(f"turn: this run stays on the {slot.rule.label()}: the {other.rule.label()} counts in it "
            f"(turn.slots.{other.rule.name}.counts_in), so it frees no sooner")
        return None
    where = turn.places(top, turn.main_tree(top), tempfile.gettempdir())
    alt_env = {**env, **{k: turn.expand(v, where) for k, v in other.env.items()}}
    code, out = run_process(cfg.wsl + [cfg.ready], top, alt_env)
    if code:
        say(f"turn: this run stays on the {slot.rule.label()}: the {cfg.queue} queue is not ready "
            f"({mutate_changed._tail(out)})")
        return None
    alt_q = test_lock.Queue(q.root, other.queue, q.me, is_alive=q.is_alive, clock=q.clock, sleep=q.sleep,
                            windows=q.windows, table=q.table)
    alt = build_lock.BuildLock.of(alt_q, plan.min_free_gb, alt_env, other.rule, other.rules.get(other.rule.counts_in),
                                  max_wait_s=plan.min_free_wait_s)
    try:
        won = build_lock.first_free([slot, alt], turn._priority(q, branch, env), f"ctest -R {regex}"[:turn.STEP_CHARS], say)
        if won is slot:
            return None
        return _routed(cfg, other, alt, alt_q, regex, top, branch, alt_env, where, say, popen, run_process)
    finally:
        alt_q.release()
        alt.drop()


def command(args, proj) -> int:
    """The turn command, a routed run served by the first free slot."""
    return turn.command(args, proj, serve)
