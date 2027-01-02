"""A project's verify commands run through its per-machine test lock, as lanes.json's turn section names them; no model."""

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from agent_tools import (
    VERSION,
    build_home,
    build_lock,
    build_paths,
    build_slots,
    lane_config,
    lane_status,
    mutants,
    precheck_hook,
    precheck_pass,
    proc_tree,
    quiet_hold,
    test_lock,
    test_places,
    turn_locks,
    turn_programs,
    turn_touched,
)

KEYS = ("build", "test", "whole", "before_test", "list")
PLACE = re.compile(r"\{(\w+)\}")
DEFAULTED = re.compile(r"\$\{(\w+):-([^}]*)\}")
KNOWN = ("main", "tree", "tmp")
STEP_CHARS = 100
SKIPPABLE = ("split", "build")
WATCH_S = 0.25
LENT_WATCH_S = 0.02
PLAIN_S = 300.0
ALWAYS_BUILD = "AGENT_TOOLS_TURN_ALWAYS_BUILD"
GIT_VALUED = ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--exec-path")
PUSH_STEP = "no lock taken: a push's pre-push precheck takes the build slot and the test lock for a step that needs them"


TurnError = build_lock.TurnError


@dataclass
class Plan:
    queue: str
    commands: dict
    build_passes: tuple | None = None
    env: dict = field(default_factory=dict)
    stale_hours: float = 6.0
    min_free_gb: float = 0.0
    min_free_wait_s: float = build_lock.DEFAULT_MEMORY_WAIT_S
    per_build_gb: float = build_lock.PER_BUILD_GB
    ramp_min: float = build_lock.RAMP_MIN
    rule: build_slots.Rule = field(default_factory=build_slots.Rule)
    rules: dict = field(default_factory=dict)
    route: dict | None = None
    build_paths: tuple | None = None
    pass_s: float = float(precheck_pass.WINDOW)
    guard_paths: tuple = ()
    overflow: dict | None = None
    source: Path | None = None
    host: dict | None = None
    touched: turn_touched.Config | None = None
    programs: turn_programs.Config | None = None


def guard_paths(section: dict) -> tuple:
    """turn.batch_guard: the repository paths (a folder ends in `/`) a batch member may not change besides the verify
    scripts' own, since a change there can mask another member's failure; none when unset."""
    paths = section.get("batch_guard")
    if paths is None:
        return ()
    if not (isinstance(paths, list) and all(isinstance(p, str) and p for p in paths)):
        raise TurnError("turn.batch_guard is a list of repository paths (a folder ends in /): what a batch member may "
                        "not change")
    return tuple(paths)


def load(proj, queue: str | None) -> tuple[Path, Plan]:
    """The state folder and the named queue's commands (the first queue when none is named), checked."""
    root, plan = parse(proj, queue)
    if root is None:
        raise TurnError("lanes.json has no status.verify_dir: set the state folder the lock lives in")
    return root, plan


def parse(proj, queue: str | None) -> tuple[Path | None, Plan]:
    """`load` for a reader that can do without the state folder: the folder is None where lanes.json names no status.verify_dir."""
    path = None if proj.profile is None else proj.profile / "lanes.json"
    try:
        section = json.loads(path.read_text(encoding="utf-8")).get("turn") if path else None
    except (OSError, ValueError) as exc:
        raise TurnError(f"cannot read lanes.json: {exc}") from None
    if not isinstance(section, dict) or not isinstance(section.get("queues"), dict) or not section["queues"]:
        raise TurnError("lanes.json has no turn.queues: add one queue with a test command (and build, whole, "
                        "before_test as needed)")
    queues = section["queues"]
    name = queue or next(iter(queues))
    if name not in queues:
        raise TurnError(f"no queue {name!r} in turn.queues: the queues are {', '.join(queues)}")
    entry = queues[name]
    if not isinstance(entry, dict) or not _argv(entry.get("test")):
        raise TurnError(f"turn.queues.{name}.test is a non-empty list of strings: the locked command")
    commands = {}
    for key in KEYS:
        if key in entry:
            if not _argv(entry[key]):
                raise TurnError(f"turn.queues.{name}.{key} is a non-empty list of strings")
            commands[key] = list(entry[key])
    passes = entry.get("build_passes")
    if passes is not None and not (isinstance(passes, list) and all(isinstance(p, str) for p in passes)):
        raise TurnError(f"turn.queues.{name}.build_passes is a list of strings")
    env = entry.get("env", {})
    if not isinstance(env, dict) or not all(isinstance(v, str) for v in env.values()):
        raise TurnError(f"turn.queues.{name}.env is an object of strings")
    for text in [w for argv in commands.values() for w in argv] + list(env.values()):
        unknown = [p for p in PLACE.findall(text) if p not in KNOWN]
        if unknown:
            raise TurnError(f"turn.queues.{name} names {{{unknown[0]}}}; the placeholders are "
                            f"{', '.join('{' + k + '}' for k in KNOWN)}")
    stale = section.get("stale_hours", 6)
    if isinstance(stale, bool) or not isinstance(stale, (int, float)) or stale <= 0:
        raise TurnError("turn.stale_hours is a number above 0")
    floor = section.get("min_free_gb", 0)
    if isinstance(floor, bool) or not isinstance(floor, (int, float)) or floor < 0:
        raise TurnError("turn.min_free_gb is a number of GB, 0 or more: the free memory a build waits for")
    wait = section.get("min_free_wait_s", build_lock.DEFAULT_MEMORY_WAIT_S)
    if isinstance(wait, bool) or not isinstance(wait, (int, float)) or wait < 0:
        raise TurnError("turn.min_free_wait_s is a number of seconds, 0 or more: how long a build waits for "
                        "free memory before the build is refused")
    per_build = section.get("per_build_gb", build_lock.PER_BUILD_GB)
    if isinstance(per_build, bool) or not isinstance(per_build, (int, float)) or per_build < 0:
        raise TurnError("turn.per_build_gb is a number of GB, 0 or more: the memory a build admitted in the last "
                        "ramp_min minutes is counted as still taking")
    ramp = section.get("ramp_min", build_lock.RAMP_MIN)
    if isinstance(ramp, bool) or not isinstance(ramp, (int, float)) or ramp < 0:
        raise TurnError("turn.ramp_min is a number of minutes, 0 or more: how long after it is admitted a build "
                        "counts as ramping up its memory")
    try:
        rules = build_slots.parse(section.get("slots"), queues)
        globs = build_paths.parse(section.get("build_paths"))
        test_places.rule_of(queues, name)
        touched = turn_touched.parse(entry.get("touched"), name)
        programs = turn_programs.parse(entry.get("programs"), name)
    except (build_slots.SlotError, build_paths.PathsError, turn_touched.TouchedError,
            turn_programs.ProgramsError) as exc:
        raise TurnError(str(exc)) from None
    kept = section.get("batch_pass_s", precheck_pass.WINDOW)
    if isinstance(kept, bool) or not isinstance(kept, (int, float)) or kept <= 0:
        raise TurnError("turn.batch_pass_s is a number of seconds above 0: how long a batch verify's pass holds")
    root = lane_status.configured_dir(proj, "verify_dir")
    return root, Plan(name, commands, None if passes is None else tuple(passes), dict(env), float(stale), float(floor),
                      float(wait), float(per_build), float(ramp), rules[entry.get("slot", build_slots.DEFAULT)], rules,
                      entry.get("route"), globs, float(kept), guard_paths(section), entry.get("overflow"), path,
                      entry.get("host"), touched, programs)


def slot_rules(proj) -> dict:
    """Each build slot's rule by name, the one default slot when the project's turn section cannot be read."""
    try:
        return load(proj, None)[1].rules
    except (TurnError, lane_config.LaneConfigError, AttributeError):
        return {build_slots.DEFAULT: build_slots.Rule()}


def slot_lock(q: test_lock.Queue, plan: Plan, env: dict, rule: build_slots.Rule | None = None,
              **readers) -> build_lock.BuildLock:
    """The build line of the plan's slot (or the rule given) beside the queue, with the pool's line when the slot counts
    in one (`turn.slots.<name>.counts_in`). The queue is given the lanes.json its test places are read from
    (`test_places.Gate`), which the build line carries for a test lock it lends."""
    rule = rule or plan.rule
    if q.seed is None and plan.source is not None:
        q.seed = test_places.Gate(plan.source, plan.queue, q.clock)
    return build_lock.BuildLock.of(q, plan.min_free_gb, env, rule, plan.rules.get(rule.counts_in),
                                   max_wait_s=plan.min_free_wait_s, per_build_gb=plan.per_build_gb,
                                   ramp_s=plan.ramp_min * 60.0, **readers)


def _argv(value) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(w, str) and w for w in value)


def expand(text: str, places: dict) -> str:
    """The text with `${NAME:-default}` read from the environment (the default when NAME is unset or empty) and each {place} filled."""
    text = DEFAULTED.sub(lambda m: os.environ.get(m.group(1)) or m.group(2), text)
    return PLACE.sub(lambda m: places.get(m.group(1), m.group(0)), text)


def places(tree: str, main: str, tmp: str) -> dict:
    return {"main": main, "tree": Path(tree).name, "tmp": tmp}


@dataclass
class Run:
    """One turn's steps, each command's line and exit, for the result file."""
    mode: str
    steps: list = field(default_factory=list)
    rc: int = 0
    skip: object = None
    batch: dict = field(default_factory=dict)


def pushes(argv: list[str]) -> bool:
    """Whether the command is a `git push` (git's own options before the subcommand skipped): its pre-push precheck
    decides which steps run and each turn among them takes its own locks, so the push itself waits on none."""
    if not argv or re.split(r"[\\/]", argv[0])[-1].lower() not in ("git", "git.exe"):
        return False
    words = iter(argv[1:])
    for word in words:
        if word in GIT_VALUED:
            next(words, None)
        elif not word.startswith("-"):
            return word == "push"
    return False


def build_args(extra: list[str], passes: tuple | None) -> list[str]:
    return list(extra) if passes is None else [a for a in extra if a in passes]


def _priority(q: test_lock.Queue, branch: str, env: dict) -> bool:
    forced = env.get("AGENT_TOOLS_TURN_PRIORITY", "")
    if forced in ("0", "1"):
        return forced == "1"
    rule = q.priority_rule()
    try:
        return bool(rule and branch and re.search(rule, branch))
    except re.error:
        return False


class Watch(threading.Thread):
    """Stops the command once the test lock it runs under was lent to a build nested in it that is gone without taking
    it back, so the command's next step (its tests) runs at most a poll (LENT_WATCH_S while lent) beside another
    run's."""

    def __init__(self, tree: proc_tree.Tree, lock: test_lock.Queue):
        super().__init__(daemon=True)
        self.tree, self.lock, self.done, self.stopped = tree, lock, threading.Event(), False

    def run(self) -> None:
        pause = WATCH_S
        while not self.done.wait(pause):
            own = self.lock.held is not None and self.lock.owns(self.lock.held)
            if not own and self.lock.lend_lost():
                self.stopped = True
                self.tree.stop()
                return
            pause = WATCH_S if own else LENT_WATCH_S


def execute(q: test_lock.Queue, argv: list[str], cwd: str, env: dict, run: Run, popen=proc_tree.popen,
            also: tuple = (), watch: bool = False) -> int:
    """The command run with the locks marked as its pid, its line and exit added to the run's steps; with `watch`,
    stopped as soon as the test lock `q` holds is lent to a nested build that is gone without taking it back. A stop
    (an interrupt, a stop signal, this process ending) ends the command's whole tree, a wsl.exe script's Linux
    processes too (`proc_tree`). A run whose `skip` finds a batch verify's pass for the tree runs no command from then on."""
    if run.skip is not None:
        run.batch = run.batch or run.skip()
        if run.batch:
            run.steps.append(f"{' '.join(argv)[:STEP_CHARS]} not run: {run.batch['text']}")
            return 0
    try:
        tree = proc_tree.start(mutants.with_git_bash(argv), cwd, env, popen)
    except (OSError, mutants.PlanError) as exc:
        print(f"turn: {argv[0]} could not start: {exc}", file=sys.stderr)
        run.steps.append(f"{' '.join(argv)[:STEP_CHARS]} rc=127")
        return 127
    child = tree.child
    for held in (q, *also):
        held.mark(child.pid)
    watcher = Watch(tree, q) if watch and q.held is not None else None
    if watcher is not None:
        watcher.start()
    try:
        with proc_tree.stop_signals():
            rc = child.wait()
    except BaseException:
        tree.stop()
        child.wait()
        raise
    finally:
        if watcher is not None:
            watcher.done.set()
            watcher.join()
        tree.close()
        for held in (q, *also):
            held.mark(None)
    run.steps.append(f"{' '.join(argv)[:STEP_CHARS]} rc={rc}")
    if watcher is not None and watcher.stopped:
        raise TurnError(f"the test lock was lent to a build nested in `{_text(argv)}` that never took it back (it was "
                        f"stopped?): the turn stopped the command so it would not go on without the lock beside "
                        f"another run's tests (its exit was {rc}): rerun the turn")
    return rc


def _text(argv: list[str]) -> str:
    return " ".join(argv)[:STEP_CHARS]


def turn(q: test_lock.Queue, plan: Plan, mode: str, extra: list[str], cwd: str, branch: str, env: dict,
         popen=proc_tree.popen, say=print, build: build_lock.BuildLock | None = None,
         with_build: bool = False, skip=None) -> Run:
    """The mode's steps: split (build in the build slot, then the test command locked), whole (the slot, its memory
    floor and the test lock together), build, tests, run (with_build: the slot too; a `git push` takes neither,
    `pushes`) or build-lock (extra alone in the build slot). The slot is the queue's own; a step that needs both
    takes them together, so it never holds one while it waits on the other. `skip` (batch_skip's) is asked as each
    step starts, once its locks are held."""
    cmd = plan.commands
    run = Run(mode, skip=skip)
    prio = _priority(q, branch, env)
    slot = build or slot_lock(q, plan, env)
    if q.gate is None and q.seed is not None:
        q.gate = q.seed.armed(q.name, mode, q.me.winpid)
        q.room = q.gate.room
    if prio:
        say(f"turn: priority ({branch})")
    elif q.for_release:
        say(f"turn: release {env.get(test_lock.RELEASE_ENV, '').strip()} goes ahead of later work in line")
    elif q.for_fix:
        say("turn: a fix round goes ahead of later new work in line, after release runs")

    def locked(argv: list[str], label: str = "", building: bool = False) -> int:
        while True:
            outer = test_lock.lent(env, q)
            if outer is not None and turn_locks.same_line(outer, q):
                return turn_locks.inside(slot, building, prio, _text(argv), env, lambda c, a: tested(argv, c, a), say)
            if slot.passes_through():
                raise TurnError("the test lock cannot be taken inside a command that holds the build slot (this run "
                                "would wait on a run that waits for the slot): run the test step outside `turn "
                                "--build-lock`, so the slot is held for the build alone")
            with turn_locks.lent_out(outer, say):
                rc = _taken(q, slot, prio, env, say, lambda c, a: tested(argv, c, a), label, _text(argv), building)
            if rc is not None:
                return rc

    def tested(argv: list[str], child: dict, also: tuple) -> int:
        with test_places.temp(q, env) as own:
            for before in ([cmd["before_test"]] if "before_test" in cmd and mode != "run" else []):
                rc = kept(before, execute(q, before, cwd, q.child_env({**env, **own}), run, popen, watch=True))
                if rc:
                    return rc
            return kept(argv, execute(q, argv, cwd, q.child_env({**child, **own}), run, popen, also, watch=True))

    def kept(argv: list[str], rc: int) -> int:
        """The command's exit while the test lock it ran under is still this run's; a refusal when a build nested in
        it was given the lock and never took it back (stopped), so the command went on without the lock. The watch
        in `execute` stops such a command as soon as the loan is lost; this check catches a command that exited
        first."""
        if q.held is not None and not q.owns(q.held):
            raise TurnError(f"the test lock was lent to a build nested in `{_text(argv)}` that never took it back "
                            f"(it was stopped?), so the command went on without the lock, maybe beside another "
                            f"run's tests (its exit was {rc}): rerun the turn")
        return rc

    def slotted(argv: list[str]) -> int:
        with slot.held(prio, _text(argv), say):
            return execute(slot.q, argv, cwd, slot.child_env(env), run, popen, slot.pool_queues())

    if mode == "run" and not with_build and pushes(extra):
        run.steps.append(PUSH_STEP)
        run.rc = execute(q, extra, cwd, env, run, popen)
    elif mode == "run":
        run.rc = locked(extra, " (run)", with_build)
    elif mode == "whole":
        run.rc = locked(cmd.get("whole", cmd["test"]) + extra, " (whole)", True)
    elif mode == "build-lock":
        run.rc = slotted(extra)
    elif mode == "build":
        run.rc = slotted(cmd["build"] + build_args(extra, plan.build_passes)) if "build" in cmd else _none("build", run)
    elif mode == "tests":
        run.rc = locked(cmd["test"] + extra)
    else:
        built = slotted(cmd["build"] + build_args(extra, plan.build_passes)) if "build" in cmd else 0
        run.rc = built or (0 if run.batch else locked(cmd["test"] + extra))
    return run


def _taken(q: test_lock.Queue, slot: build_lock.BuildLock, prio: bool, env: dict, say, tested, label: str,
           command: str, building: bool) -> int | None:
    """The step run under the test lock, with the build slot for a step that builds; None, nothing run or held, once a
    command this run sits inside holds this queue's lock again while the run waits (`turn_locks.held_around`)."""
    def around() -> bool:
        return turn_locks.held_around(env, q)

    if building:
        try:
            if not turn_locks.take_both(slot, q, prio, label, command, say, until=around):
                return None
            return tested(slot.child_env(env), (slot.q, *slot.pool_queues()))
        finally:
            q.drop_lock()
            slot.drop()
    if not q.take_lock(prio, label, say, until=around):
        return None
    try:
        return tested(env, ())
    finally:
        q.drop_lock()


def _none(key: str, run: Run) -> int:
    run.steps.append(f"no {key} command in the queue")
    return 2


def _plain(argv: list[str], cwd: str, env: dict | None = None) -> tuple[int, str]:
    """precheck's runner bounded by a timer that stops the command and its whole process tree after PLAIN_S, not by a timed wait: a POSIX wait with
    a timeout polls time.sleep, which a wait for the lock owns."""
    tree = proc_tree.start(argv, cwd, env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    child = tree.child
    timer = threading.Timer(PLAIN_S, tree.stop)
    timer.start()
    try:
        out, err = child.communicate()
    finally:
        timer.cancel()
        tree.close()
    return child.returncode, (out + err).decode("utf-8", "replace")


def _try_git(cwd: str, *args: str) -> Optional[str]:
    done = subprocess.run(["git", "--no-optional-locks", "-C", cwd, *args], capture_output=True, check=False)
    return done.stdout.decode("utf-8", "replace").strip() if done.returncode == 0 else None


def _git(cwd: str, *args: str) -> str:
    return _try_git(cwd, *args) or ""


def write_result(path: str, cwd: str, run: Run) -> None:
    """sha, tree, dirty, mode, status, rc and each step, one key=value a line, written whole or not at all."""
    status = _try_git(cwd, "status", "--porcelain", "-uno")
    dirty = "unknown" if status is None else "1" if status else "0"
    lines = [f"sha={_git(cwd, 'rev-parse', 'HEAD')}", f"tree={_git(cwd, 'write-tree')}", f"dirty={dirty}",
             f"mode={'batch' if run.batch else run.mode}", f"status={'ok' if run.rc == 0 else 'fail'}", f"rc={run.rc}"]
    lines += [f"{key}={run.batch[key]}" for key in BATCH_KEYS if run.batch]
    lines += [f"step={s}" for s in run.steps]
    target = Path(path)
    tmp = target.with_name(target.name + ".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.replace(tmp, target)
    except OSError as exc:
        print(f"turn: the result file {path} could not be written: {exc}", file=sys.stderr)


def main_tree(cwd: str) -> str:
    listed = _git(cwd, "worktree", "list", "--porcelain")
    return next((ln[len("worktree "):] for ln in listed.splitlines() if ln.startswith("worktree ")), cwd)


def project_build_lock(proj, tree: str, branch: str | None = None, environ: dict | None = None, slot: str | None = None):
    """The project's build slot (the default one, or the one named) with the priority its branch earns, None when
    lanes.json has no turn section or state folder: a run that is not a turn (a pre-land rebuild, a repro's build)
    takes the slot through it."""
    try:
        root, plan = load(proj, None)
    except TurnError:
        return None
    if slot and slot not in plan.rules:
        raise TurnError(f"no build slot {slot!r}: the slots lanes.json's turn queues name are {', '.join(sorted(plan.rules))}")
    if slot and plan.rules[slot].remote:
        raise TurnError(f"build slot {slot!r} is an ssh slot, which takes only the parity build and the mutation run (ADR-0168): name a slot "
                        f"on this machine")
    env = dict(os.environ) if environ is None else environ
    q = test_lock.Queue(root, plan.queue, test_lock.who(tree, plan.stale_hours), **test_lock.line_of(env),
                        environ=env)
    found = _git(tree, "rev-parse", "--abbrev-ref", "HEAD") if branch is None else branch
    lock = slot_lock(q, plan, env, plan.rules[slot or build_slots.DEFAULT], priority=_priority(q, found, env))
    build_home.attach(lock, proj, tree, build_lock.say_stderr)
    lock.quiet = quiet_hold.of(proj, env)
    return lock


def unbuilt(q: test_lock.Queue, plan: Plan, mode: str, extra: list[str], cwd: str, branch: str, env: dict,
            slot: build_lock.BuildLock, popen=proc_tree.popen, skip=None, programs: list = (),
            store: Path | None = None) -> Run:
    """A split or build-only turn whose diff needs no build (`build_paths.skip_line`): the build step and its slot left
    out, and a split turn's test command run under the test lock alone, after each program its cases need
    (`turn_programs.provide`) is reused or built alone in the slot."""
    pre = Run(mode)
    if mode == "split" and programs and store is not None:
        def built(argv: list[str]) -> int:
            with slot.held(_priority(q, branch, env), _text(argv), build_lock.say_stderr):
                return execute(slot.q, argv, cwd, slot.child_env(env), pre, popen, slot.pool_queues())

        rc, lines = turn_programs.provide(plan.programs, programs, cwd, store, built, build_lock.say_stderr)
        pre.steps += lines
        if rc:
            pre.rc = rc
            pre.steps.insert(0, build_paths.STEP)
            return pre
    run = turn(q, plan, "tests", extra, cwd, branch, env, popen, build_lock.say_stderr, slot, skip=skip) \
        if mode == "split" else Run(mode)
    run.mode = mode
    run.steps[:0] = [build_paths.STEP] + pre.steps
    return run


BATCH_MODES = ("split",)
BATCH_KEYS = ("source", "batch", "trunk", "members", "until")


def batch_scope(project: str, plan: Plan, mode: str, extra: list[str]) -> dict:
    """The scope a batch verify's pass is keyed by: the queue's commands and environment as lanes.json holds them,
    before any placeholder is filled, so the integration tree and a member's tree read the same."""
    return precheck_pass.verify_scope(project, plan.queue, mode, extra, {"commands": plan.commands, "env": plan.env},
                                      precheck_hook.own_root())


def batch_skip(project: str, plan: Plan, mode: str, extra: list[str], top: str, clock=time.time):
    """A check that finds the fresh batch verify pass holding the tree's HEAD under this run's scope (a full run's
    holds a `--changed` run too): its batch, trunk, members and end of hold as the result file's keys, with a `text`;
    an empty dict when none holds; None for a mode no batch runs."""
    if mode not in BATCH_MODES:
        return None
    scopes = [batch_scope(project, plan, mode, given) for given in ([extra, []] if extra == ["--changed"] else [extra])]

    def held() -> dict:
        head = _git(top, "rev-parse", "HEAD")
        for scope in scopes:
            path = precheck_pass.verified(top, scope, head, _plain) if head else None
            when = precheck_pass.stamp(path) if path is not None else None
            got = precheck_pass.detail(path) if when is not None else {}
            if got.get("batch") and got.get("trunk") and precheck_pass.fresh(path, clock(), int(plan.pass_s)):
                return {"source": "batch", "batch": got["batch"], "trunk": got["trunk"],
                        "members": ",".join(got.get("members") or []), "until": int(when + plan.pass_s),
                        "text": f"batch {got['batch']} passed {head[:12]} merged onto trunk {got['trunk'][:12]} "
                                f"{int(clock() - when)} s ago"}
        return {}

    return held


def command(args, proj, route=None) -> int:
    """Exit: the last command's status; 2 when the config or the checkout cannot be used; 130 when interrupted. `route`
    may serve the run from another queue's slot and return its Run, or None for the queue's own steps."""
    root, plan = load(proj, args.queue)
    cwd = str(Path(args.repo or ".").resolve())
    top = _git(cwd, "rev-parse", "--show-toplevel")
    if not top:
        raise TurnError(f"{cwd} is not a git checkout: run turn from the tree to verify, or pass --repo")
    mode = args.mode or "split"
    extra = list(args.extra or [])
    extra = extra[1:] if extra[:1] == ["--"] else extra
    if mode in ("run", "build-lock") and not extra:
        raise TurnError(f"--{'run' if mode == 'run' else 'build-lock'} needs a command after --")
    batch = batch_skip(getattr(proj, "name", ""), plan, mode, extra, top)
    where = places(top, main_tree(top), tempfile.gettempdir())
    plan.commands = {k: [expand(w, where) for w in v] for k, v in plan.commands.items()}
    env = {**os.environ, **{k: expand(v, where) for k, v in plan.env.items()}}
    narrowed = turn_touched.narrow(plan.touched, mode, extra, top, env, plan.build_paths, say=build_lock.say_stderr)
    if narrowed is not None:
        plan.commands = {k: v + ((narrowed.build or extra) if k == "build" else narrowed.test if k == "test" else [])
                         for k, v in plan.commands.items()}
        extra = []
    branch = _git(top, "rev-parse", "--abbrev-ref", "HEAD")
    q = test_lock.Queue(root, plan.queue, test_lock.who(top, plan.stale_hours), **test_lock.line_of(env),
                        environ=env)
    slot = slot_lock(q, plan, env)
    build_home.attach(slot, proj, top, build_lock.say_stderr)
    slot.quiet = quiet_hold.of(proj, env)
    if args.result:
        Path(args.result).unlink(missing_ok=True)
    run = Run(mode)
    skip = build_paths.skip_line(top, plan.build_paths) \
        if mode in SKIPPABLE and "build" in plan.commands and os.environ.get(ALWAYS_BUILD) != "1" else ""
    programs = []
    if skip and mode == "split" and "list" in plan.commands:
        selected = narrowed.test if narrowed else extra
        again = build_paths.holds(top, plan.commands["list"], selected)
        if again:
            build_lock.say_stderr(again)
            skip = ""
        elif plan.programs is not None:
            programs = turn_programs.needed(plan.programs, turn_programs.cases(top, plan.commands["list"], selected))
    try:
        found = batch() if batch else {}
        if narrowed is not None and not found:
            build_lock.say_stderr(narrowed.plan)
            build_lock.say_stderr(narrowed.left)
        if found:
            run = Run(mode, steps=[f"not run: {found['text']}"], batch=found)
        elif skip:
            build_lock.say_stderr(skip)
            run = unbuilt(q, plan, mode, extra, top, branch, env, slot, skip=batch, programs=programs,
                          store=root / turn_programs.STORE)
        else:
            routed = route(proj, q, plan, mode, extra, top, branch, env, slot) if route and narrowed is None else None
            run = routed or turn(q, plan, mode, extra, top, branch, env, say=build_lock.say_stderr, build=slot,
                                 skip=batch)
    except KeyboardInterrupt:
        run.rc = 130
    except Exception:
        run.rc = 2
        raise
    finally:
        q.release()
        slot.drop()
        if args.result:
            write_result(args.result, top, run)
        if narrowed is not None and not run.batch:
            build_lock.say_stderr(narrowed.left)
    shown = "batch" if run.batch else run.mode
    if args.json:
        print(json.dumps({"queue": plan.queue, "mode": shown, "rc": run.rc, "steps": run.steps, "version": VERSION}
                         | {key: run.batch[key] for key in BATCH_KEYS if run.batch}, indent=1))
    else:
        print(f"turn: {plan.queue} {shown}, exit {run.rc}")
    return run.rc
