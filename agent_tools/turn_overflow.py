"""A scoped verify run served by a Windows laptop over ssh while this machine's free memory is under the build floor: one job, core only, the laptop's copy of the tree set to the committed head, and this machine's own build when the laptop cannot take it; no model."""

import base64
import re
import shlex
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from agent_tools import (
    build_lock,
    build_paths,
    build_slots,
    doc_claims,
    host_place,
    mutate_changed,
    precheck,
    remote_slot,
    turn,
)
from tasks import stop_writes

REQUIRED = ("host_env", "src_env", "args", "run", "never_paths")
STRINGS = ("host_env", "src_env", "run", "base", "slot", "log")
KEYS = REQUIRED + ("base", "env", "jobs", "slot", "connect_timeout_s", "timeout_s", "log")
UNSAFE = re.compile(r'["`$;&|<>\n\r]')
TAIL = 15
REF = "refs/llmorch/overflow-"


@dataclass
class Overflow:
    host_env: str
    args: list
    src_env: str
    run: str
    never_paths: list
    base: str = "origin/main"
    env: dict = field(default_factory=dict)
    jobs: int = 1
    slot: str = "laptop"
    connect_timeout_s: int = build_slots.CONNECT_S
    timeout_s: int = 3600
    log: str = "{tmp}/turn-overflow-{tree}.log"


def _whole(value, low: int, high: int | None = None) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= low and (high is None or value <= high)


def parse(section, queue: str) -> Overflow:
    """A queue's overflow section, checked; TurnError names the key and the fix."""
    at = f"turn.queues.{queue}.overflow"
    if not isinstance(section, dict):
        raise turn.TurnError(f"{at} is an object with {', '.join(REQUIRED)}")
    missing = [k for k in REQUIRED if k not in section]
    if missing:
        raise turn.TurnError(f"{at} lacks {', '.join(missing)}")
    unknown = sorted(set(section) - set(KEYS))
    if unknown:
        raise turn.TurnError(f"{at} has {unknown[0]}; it takes {', '.join(KEYS)}")
    for key in STRINGS:
        if key in section and not (isinstance(section[key], str) and section[key].strip()):
            raise turn.TurnError(f"{at}.{key} is a non-empty string")
    for key, like in (("host_env", "the laptop (user@host), like HAVNE_LAPTOP_HOST"),
                      ("src_env", "the laptop's copy of the tree as a plain absolute path, like HAVNE_LAPTOP_SRC")):
        if not build_slots.VARIABLE.match(section[key]):
            raise turn.TurnError(f"{at}.{key} is the name of the variable that holds {like}: neither is written in "
                                 f"lanes.json")
    for key in ("args", "never_paths"):
        value = section[key]
        if not isinstance(value, list) or not value or not all(isinstance(w, str) and w.strip() for w in value):
            raise turn.TurnError(f"{at}.{key} is a non-empty list of strings"
                                 + (": the one run that overflows" if key == "args" else
                                    ": path globs the laptop never builds (the app, third party code)"))
    if "sudo" in re.findall(r"[\w-]+", " ".join([section["run"], *section.get("env", {}).values()])):
        raise turn.TurnError(f"{at} runs sudo: an overflow run never does")
    env = section.get("env", {})
    if not isinstance(env, dict) or not all(build_slots.VARIABLE.match(k) and isinstance(v, str) for k, v in env.items()):
        raise turn.TurnError(f"{at}.env is an object of strings keyed by variable names, `{{jobs}}` filled")
    if not _whole(section.get("jobs", 1), 1):
        raise turn.TurnError(f"{at}.jobs is a whole number, 1 or more")
    if not _whole(section.get("connect_timeout_s", build_slots.CONNECT_S), 1, 60):
        raise turn.TurnError(f"{at}.connect_timeout_s is a whole number of seconds from 1 to 60")
    if not _whole(section.get("timeout_s", 3600), 1):
        raise turn.TurnError(f"{at}.timeout_s is a whole number of seconds, 1 or more")
    if not build_slots.NAME.match(section.get("slot", "laptop")):
        raise turn.TurnError(f"{at}.slot is a lock name in lowercase letters and digits: the one place the laptop runs a job in")
    return Overflow(**section)


def stays(cfg: Overflow, files: list | None) -> str:
    """Why the run stays on this machine for its changed files, empty when none of them is one the laptop never builds."""
    if files is None:
        return f"no merge base with {cfg.base}"
    hit = next((p for p in files if doc_claims.matches(p, cfg.never_paths)), "")
    return f"{hit} is built here only, never on the laptop" if hit else ""


def remote_script(cfg: Overflow, src: str, ref: str) -> str:
    """What runs on the laptop: its copy set to the pushed head, the job count in the environment, then the run."""
    jobs = str(cfg.jobs)
    exports = " ".join(f"export {k}={shlex.quote(v.replace(build_slots.JOBS, jobs))};" for k, v in cfg.env.items())
    return f'cd "{src}" && git checkout -q -f --detach {ref} && git clean -fdq && {exports} ( {cfg.run} )'


def remote_command(script: str) -> str:
    """The script as one ssh command any default shell of the laptop passes on unchanged: base64 inside double quotes."""
    return 'bash -lc "echo ' + base64.b64encode(script.encode("utf-8")).decode("ascii") + ' | base64 -d | bash"'


def _tail(log: Path) -> list:
    try:
        lines = [ln.rstrip() for ln in log.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    except OSError:
        return ["no log"]
    return lines[-TAIL:]


def _tree_name(top: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "-", Path(top).name)


def _ready(cfg: Overflow, where: str, src: str, top: str, env: dict, run_process, run, ref: str, project) -> str:
    """Empty when the laptop answers and holds the committed head, else why the run stays here."""
    code, out = run_process(["git", "-C", top, "status", "--porcelain"], top, env)
    if code or out.strip():
        return "the tree has uncommitted or untracked files the laptop would not hold" if not code else "git status failed"
    why = remote_slot.probe(cfg, where, run)
    if why:
        return why
    ssh = f"ssh -o BatchMode=yes -o ConnectTimeout={cfg.connect_timeout_s}"
    try:
        stop_writes.check("overflow copy to the laptop", getattr(project, "name", None))
    except stop_writes.WritesStopped as exc:
        return str(exc)
    code, out = run_process(["git", "-C", top, "push", "--force", f"ssh://{where}/{src}", f"HEAD:{ref}"], top,
                            {**env, "GIT_SSH_COMMAND": ssh})
    return f"the copy to {where} failed: {mutate_changed._tail(out)}" if code else ""


def serve(proj, q, plan: turn.Plan, mode: str, extra: list, top: str, branch: str, env: dict, slot: build_lock.BuildLock,
          say=build_lock.say_stderr, run_process=precheck.run_process, paths=build_paths.changed,
          run=remote_slot.run_ssh) -> turn.Run | None:
    """The run when the laptop served it; None when it is the queue's own: no overflow section, other arguments, the
    laptop's variable unset, a run nested in a held place, free memory at the floor, a changed file the laptop never
    builds, a tree the laptop would not hold, a laptop that does not answer or is busy, or one that went quiet."""
    if mode != "split" or plan.overflow is None:
        return None
    cfg = parse(plan.overflow, plan.queue)
    if list(extra) != cfg.args or slot.q.held is not None or slot.passes_through():
        return None
    project = getattr(proj, "name", "") or ""
    placement = host_place.overflow_targets(plan, cfg, env, project, say)
    placement.targets = [t for t in placement.targets if t.host is not None or _set(cfg, t.env)]
    if not placement.targets:
        return None
    need = slot.memory_low()
    if not need and (placement.spec is None or placement.spec.prefer == "local"):
        return None
    need = need or "hosts.steps.overflow prefers a host"
    stay = f"turn: this run stays on the {slot.rule.label()}: "
    why = stays(cfg, paths(top, cfg.base))
    if why:
        say(stay + why)
        return None
    ref = REF + _tree_name(top)

    def attempt(target) -> host_place.Outcome:
        return _attempt(proj, q, target, env, top, branch, need, say, run_process, run, ref)

    try:
        got = host_place.serve(placement, attempt, say, project, top)
    except host_place.Red as exc:
        say(f"turn: {exc}")
        return turn.Run("split", [str(exc)], rc=1)
    if got.why:
        say(stay + got.why)
        return None
    return got.value


def _set(cfg: Overflow, env: dict) -> bool:
    return bool(remote_slot.host(cfg, env) and (env.get(cfg.src_env) or "").strip())


def _attempt(proj, q, target, env: dict, top: str, branch: str, need: str, say, run_process, run,
             ref: str) -> host_place.Outcome:
    """One host's try at the run: its place on this machine taken only when free now, the head pushed to its copy,
    then the run; why not, when it cannot take it or went quiet in mid-run."""
    cfg, name = target.rule, target.label or target.name
    where, src = remote_slot.host(cfg, target.env), (target.env.get(cfg.src_env) or "").strip()
    if UNSAFE.search(src):
        return host_place.Outcome(why=f"{cfg.src_env} is no plain absolute path")
    lock = build_lock.BuildLock.of(q, 0.0, env, build_slots.Rule(cfg.slot))
    if not lock.free_now():
        return host_place.Outcome(why=f"{name} is busy with another run ({need} here)")
    try:
        lock.take(turn._priority(q, branch, env), f"{' '.join(cfg.args)} on {name}"[:turn.STEP_CHARS], say)
        why = _ready(cfg, where, src, top, target.env, run_process, run, ref, proj)
        if why:
            return host_place.Outcome(why=why)
        say(f"turn: {need}: this run goes to {name}, one job, core only")
        return _run(cfg, where, src, ref, top, say, run, name)
    finally:
        lock.drop()


def _run(cfg: Overflow, where: str, src: str, ref: str, top: str, say, run, name: str) -> host_place.Outcome:
    where_map = turn.places(top, turn.main_tree(top), tempfile.gettempdir())
    log = Path(turn.expand(cfg.log, where_map))
    log.parent.mkdir(parents=True, exist_ok=True)
    result = turn.Run("split", [f"on {name}: {' '.join(cfg.args)}"])
    with log.open("wb") as handle:
        code = run(remote_slot.ssh(cfg, where, remote_command(remote_script(cfg, src, ref))), handle, cfg.timeout_s)
    if code == remote_slot.LOST:
        return host_place.Outcome(why=f"{where} went quiet over ssh during the run, so it is run here", lost=True)
    result.rc = code
    if code:
        say("\n".join([f"turn: the {name.removeprefix('the ')} run failed, exit {code}; log {log.as_posix()}", *_tail(log)]))
    else:
        say(f"turn: passed on {name}: {' '.join(cfg.args)}; log {log.as_posix()}")
    return host_place.Outcome(result)
