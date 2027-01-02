"""A project's mutation gate run on a branch's changed lines before a push: its own scripts, the mutation under WSL and the test lock; no model."""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from agent_tools import (
    VERSION,
    build_home,
    build_lock,
    build_slots,
    host_place,
    lane_config,
    mutate_host,
    precheck,
    quiet_hold,
    remote_slot,
    test_lock,
    turn,
)

REQUIRED = ("queue", "src_env", "sync", "wsl", "vcan_check", "vcan_fix")
STRINGS = ("queue", "src_env", "vcan_check", "vcan_fix", "python", "base", "scripts", "device")
LISTS = ("sync", "wsl")
NUMBERS = ("jobs", "cap", "timeout", "stop_after")
PATTERNS = ("device_tests",)
SURVIVED = re.compile(r"^SURVIVED (.+?):(\d+): (.*)$")
WARNING = re.compile(r"^::warning file=(.+?),line=(\d+)::")
VERDICT = re.compile(r"^\d+ lines planned, ")
DRIVE = re.compile(r"^([A-Za-z]):/(.*)$")
TAIL = 6
INCOMPLETE = 3


class MutateError(Exception):
    """The run cannot be made; the message names the reason and the fix."""


@dataclass
class Config:
    queue: str
    src_env: str
    sync: list
    wsl: list
    vcan_check: str
    vcan_fix: str
    python: str = "python3"
    base: str = "origin/main"
    scripts: str = "scripts"
    jobs: int = 4
    cap: int = 40
    timeout: int = 120
    stop_after: int = 4800
    device: str = "the test device"
    device_tests: list = field(default_factory=list)


@dataclass
class Report:
    planned: int
    lines: list
    survivors: list
    verdict: str
    rc: int
    unjudged: list
    skipped: list = field(default_factory=list)


def load_config(proj) -> Config:
    """lanes.json's mutate section, checked."""
    path = None if proj.profile is None else proj.profile / "lanes.json"
    try:
        section = json.loads(path.read_text(encoding="utf-8")).get("mutate") if path else None
    except (OSError, ValueError) as exc:
        raise MutateError(f"cannot read lanes.json: {exc}") from None
    if not isinstance(section, dict):
        raise MutateError(f"lanes.json has no mutate section: add {', '.join(REQUIRED)}")
    missing = [k for k in REQUIRED if k not in section]
    if missing:
        raise MutateError(f"lanes.json mutate lacks {', '.join(missing)}")
    unknown = sorted(set(section) - set(STRINGS) - set(LISTS) - set(NUMBERS) - set(PATTERNS))
    if unknown:
        raise MutateError(f"lanes.json mutate has {unknown[0]}; it takes "
                          f"{', '.join(STRINGS + LISTS + NUMBERS + PATTERNS)}")
    for key, value in section.items():
        if key in STRINGS and not (isinstance(value, str) and value.strip()):
            raise MutateError(f"lanes.json mutate.{key} is a non-empty string")
        if key in LISTS and not (isinstance(value, list) and value and all(isinstance(w, str) and w for w in value)):
            raise MutateError(f"lanes.json mutate.{key} is a non-empty list of strings")
        if key in NUMBERS and (isinstance(value, bool) or not isinstance(value, int) or value < 1):
            raise MutateError(f"lanes.json mutate.{key} is a whole number, 1 or more")
        if key in PATTERNS:
            _patterns(key, value)
    words = [w for k in LISTS for w in section[k]] + [section["vcan_fix"]]
    bad = [p for w in words for p in turn.PLACE.findall(w) if p not in turn.KNOWN]
    if bad:
        raise MutateError(f"lanes.json mutate names {{{bad[0]}}}; the placeholders are "
                          f"{', '.join('{' + k + '}' for k in turn.KNOWN)}")
    return Config(**section)


def _patterns(key: str, value) -> None:
    if not (isinstance(value, list) and value and all(isinstance(w, str) and w for w in value)):
        raise MutateError(f"lanes.json mutate.{key} is a non-empty list of regexes")
    for word in value:
        try:
            re.compile(word)
        except re.error as exc:
            raise MutateError(f"lanes.json mutate.{key} has a bad regex {word!r}: {exc}") from None


def wsl_path(path) -> str:
    """A Windows path as WSL mounts it: E:/x is /mnt/e/x; any other path as it is."""
    text = Path(path).as_posix()
    drive = DRIVE.match(text)
    return f"/mnt/{drive.group(1).lower()}/{drive.group(2)}" if drive else text


def _tail(out: str) -> str:
    lines = [x.strip() for x in out.splitlines() if x.strip()]
    return " | ".join(lines[-TAIL:]) or "no output"


def _git(top: str, *args: str) -> tuple[int, str]:
    done = subprocess.run(["git", "--no-optional-locks", "-C", top, *args], capture_output=True, check=False)
    return done.returncode, done.stdout.decode("utf-8", "replace").strip()


def _scripts(cfg: Config, top: str, name: str, *args: str) -> tuple[int, str]:
    return precheck.run_process([sys.executable, "-P", f"{cfg.scripts}/{name}.py", *args], top)


def _range(top: str, base: str) -> str:
    code, dirty = _git(top, "status", "--porcelain", "-uno")
    if code or dirty:
        raise MutateError(f"{top} has uncommitted tracked changes: commit or stash them; the plan reads HEAD "
                          f"and the Linux copy is the working tree")
    code, merge_base = _git(top, "merge-base", base, "HEAD")
    if code or not merge_base:
        raise MutateError(f"no merge base of {base} and HEAD: fetch {base} or pass --base")
    return merge_base


def _plan(cfg: Config, top: str, merge_base: str, plan: Path) -> tuple[int, list]:
    code, out = _scripts(cfg, top, "mut_gate", "selftest")
    if code:
        raise MutateError(f"mut_gate selftest failed: {_tail(out)}")
    code, out = _scripts(cfg, top, "mut_gate", "plan", merge_base, "HEAD", str(plan), "--cap", str(cfg.cap))
    if code:
        raise MutateError(f"mut_gate plan failed: {_tail(out)}")
    try:
        count = len(json.loads(plan.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        raise MutateError("mut_gate plan wrote no plan file") from None
    over = [f"not mutated, past the cap of {cfg.cap}: {m.group(1)}:{m.group(2)}"
            for m in map(WARNING.match, out.splitlines()) if m]
    return count, over


def _vcan(cfg: Config, top: str, where: dict, env: dict) -> bool:
    """True when the device is up; False when it is down and mutate.device_tests names the tests that need it."""
    code, out = precheck.run_process(cfg.wsl + [cfg.vcan_check], top, env)
    if code in (124, 127):
        raise MutateError(f"WSL did not answer: {_tail(out)}")
    if code and not cfg.device_tests:
        raise MutateError(f"{cfg.device} is down in WSL: run `{turn.expand(cfg.vcan_fix, where)}` (it needs sudo, "
                          f"run it yourself) and run this again")
    return code == 0


def without_device(cfg: Config, plan: Path) -> list:
    """Removes from the plan file each line with a candidate test mutate.device_tests matches; those lines, each with
    its matched tests."""
    try:
        entries = json.loads(plan.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise MutateError("mut_gate plan wrote no plan file") from None
    patterns = [re.compile(p) for p in cfg.device_tests]
    kept, skipped = [], []
    for entry in entries:
        named = [entry.get(k) for k in ("cands", "remaining")] if isinstance(entry, dict) else []
        needs = [c for found in named if isinstance(found, list) for c in found
                 if isinstance(c, str) and any(p.search(c) for p in patterns)]
        if needs:
            skipped.append({"file": entry.get("file", ""), "line": entry.get("line", 0), "tests": needs})
        else:
            kept.append(entry)
    plan.write_text(json.dumps(kept, indent=1), encoding="utf-8")
    return skipped


def _with_skipped(report: Report, cfg: Config, skipped: list, fix: str) -> Report:
    if not skipped:
        return report
    lines = report.lines + [f"skipped, {cfg.device} is down: {s['file']}:{s['line']} (needs {', '.join(s['tests'])})"
                            for s in skipped]
    rc = report.rc
    if rc == 0:
        lines.append(f"incomplete: {len(skipped)} of {report.planned} lines skipped; run `{fix}` (it needs sudo, "
                     f"run it yourself) and run this again")
        rc = INCOMPLETE
    return Report(report.planned, lines, report.survivors, report.verdict, rc, report.unjudged, skipped)


def _sync(cfg: Config, top: str, where: dict, env: dict) -> None:
    code, out = precheck.run_process([turn.expand(w, where) for w in cfg.sync], top, env)
    if code:
        raise MutateError(f"the copy to WSL failed: {_tail(out)}")


def _mutation(cfg: Config, src: str, plan: Path, out: Path, log: Path) -> list:
    script = (f'cd "{src}" && {cfg.python} {cfg.scripts}/mut_lines.py run --tree . '
              f"--plan {shlex.quote(wsl_path(plan))} --out {shlex.quote(wsl_path(out))} "
              f"--timeout {cfg.timeout} --jobs {cfg.jobs} --stop-after {cfg.stop_after} "
              f"> {shlex.quote(wsl_path(log))} 2>&1")
    return cfg.wsl + [script]


def _locked(root: Path, tplan, top: str, env: dict, argv: list, proj) -> int:
    branch = _git(top, "rev-parse", "--abbrev-ref", "HEAD")[1]
    q = test_lock.Queue(root, tplan.queue, test_lock.who(top, tplan.stale_hours), environ=env)
    try:
        slot = turn.slot_lock(q, tplan, env)
        build_home.attach(slot, proj, top, build_lock.say_stderr)
        slot.quiet = quiet_hold.of(proj, env)
        return turn.turn(q, tplan, "run", argv, top, branch, env, say=build_lock.say_stderr, build=slot, with_build=True).rc
    finally:
        q.release()


def _judge(cfg: Config, top: str, plan: Path, out: Path, planned: int, over: list) -> Report:
    try:
        res = json.loads(out.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MutateError(f"the verdicts file cannot be read: {exc}") from None
    code, text = _scripts(cfg, top, "mut_gate", "judge", str(plan), str(out))
    if code not in (0, 1) or not isinstance(res, dict):
        raise MutateError(f"mut_gate judge failed: {_tail(text)}")
    lines, survivors, unjudged, verdict = list(over), [], [], ""
    for line in text.splitlines():
        hit, warn = SURVIVED.match(line), WARNING.match(line)
        if hit:
            cases = res.get(f"{hit.group(1)}:{hit.group(2)}", {}).get("cases_run", 0)
            survivors.append({"file": hit.group(1), "line": int(hit.group(2)), "mutant": hit.group(3),
                              "cases_run": cases})
            lines.append(f"survived {hit.group(1)}:{hit.group(2)}: {hit.group(3)} ({cases} cases ran)")
        elif warn and "not judged" in line:
            unjudged.append(f"{warn.group(1)}:{warn.group(2)}")
            lines.append(f"not judged inside the time cap: {unjudged[-1]}")
        elif VERDICT.match(line):
            verdict = line.strip()
    if code == 1 and not survivors:
        raise MutateError(f"mut_gate judge exited 1 without naming a survivor: {_tail(text)}")
    if code == 0 and unjudged:
        lines.append(f"incomplete: {len(unjudged)} of {planned} lines not judged; raise mutate.stop_after or run again")
        code = INCOMPLETE
    return Report(planned, lines, survivors, verdict, code, unjudged)


def _state(top: str) -> str:
    """HEAD and the tracked files' status: what a plan was made from."""
    return "\n".join(_git(top, *args)[1] for args in (("rev-parse", "HEAD"), ("status", "--porcelain", "-uno")))


def _on_host(cfg: Config, root: Path, tplan, top: str, where: dict, env: dict, plan: Path, out: Path, log: Path,
             planned: str, project: str = "") -> bool:
    """Whether a host ran the plan, its verdicts in `out`: hosts.json's for the step, then the ssh slot that falls back
    to the queue's slot (ADR-0168, ADR-0242); False, with one line on stderr when the project has such a host, so WSL
    runs it as before. MutateError when two hosts lost the run in mid-run."""
    placement = host_place.rule_targets("mutation", tplan, env, build_slots.plan_remote(tplan), tplan.rule.name, project)
    if not placement.targets:
        return False

    def attempt(target) -> host_place.Outcome:
        rule = target.rule
        try:
            why = mutate_host.serve(cfg, rule, root, tplan, top, [turn.expand(w, where) for w in cfg.sync], target.env,
                                    plan, out, log, planned, lambda: _state(top))
        except (turn.TurnError, OSError) as exc:
            out.unlink(missing_ok=True)
            why = f"the {rule.label()} cannot run ({exc})"
        return host_place.Outcome(rule, why, isinstance(why, remote_slot.Lost))

    try:
        got = host_place.serve(placement, attempt, build_lock.say_stderr, project, top)
    except host_place.Red as exc:
        raise MutateError(str(exc)) from None
    if got.why:
        build_lock.say_stderr(f"mutate: {got.why}: the run goes to WSL on the {tplan.rule.label()} instead")
        return False
    build_lock.say_stderr(f"mutate: ran on the {got.value.label()}")
    return True


def _run(args, proj, cfg: Config, top: str, work: Path) -> Report:
    base = args.base or cfg.base
    plan, out, log = work / "plan.json", work / "mut-gate.json", work / "mut-lines.log"
    merge_base = _range(top, base)
    planned = _state(top)
    count, over = _plan(cfg, top, merge_base, plan)
    if count == 0:
        return Report(0, over, [], "", 0, [])
    root, tplan = turn.load(proj, cfg.queue)
    where = turn.places(top, turn.main_tree(top), tempfile.gettempdir())
    env = {**os.environ, **{k: turn.expand(v, where) for k, v in tplan.env.items()}}
    if cfg.src_env not in tplan.env:
        raise MutateError(f"turn.queues.{cfg.queue}.env has no {cfg.src_env}: the WSL tree's path")
    if _on_host(cfg, root, tplan, top, where, env, plan, out, log, planned, getattr(proj, "name", "")):
        return _judge(cfg, top, plan, out, count, over)
    env = {**env, **build_slots.local_env(tplan)}
    skipped = [] if _vcan(cfg, top, where, env) else without_device(cfg, plan)
    fix = turn.expand(cfg.vcan_fix, where)
    if len(skipped) == count:
        return _with_skipped(Report(count, over, [], "", 0, []), cfg, skipped, fix)
    _sync(cfg, top, where, env)
    src = turn.expand(tplan.env[cfg.src_env], where)
    code = _locked(root, tplan, top, env, _mutation(cfg, src, plan, out, log), proj)
    if code:
        tail = _tail(log.read_text(encoding="utf-8", errors="replace")) if log.is_file() else "no log"
        raise MutateError(f"mut_lines exited {code}: {tail}")
    if not out.is_file():
        raise MutateError("mut_lines wrote no verdicts, so nothing is judged clean")
    return _with_skipped(_judge(cfg, top, plan, out, count, over), cfg, skipped, fix)


def show(report: Report) -> str:
    verdict = report.verdict or {0: "clean", 1: "a mutant survived", INCOMPLETE: "incomplete"}[report.rc]
    return "\n".join([f"plan: {report.planned} lines", *report.lines, *([verdict] if report.planned else [])])


def command(args, proj) -> int:
    """Exit 0 when every planned line is judged and none survives, 1 a judged survivor, 2 (raised) the run cannot be made, 3 a planned line is not judged or is skipped for a down device, 130 interrupted."""
    cfg = load_config(proj)
    repo = args.repo or precheck.checkout_here(proj.root, proj.github or "")
    code, top = _git(repo, "rev-parse", "--show-toplevel")
    if code or not top:
        raise MutateError(f"{repo} is not a git checkout: pass --repo")
    work = Path(tempfile.mkdtemp(prefix="mutate-changed-")).resolve()
    try:
        report = _run(args, proj, cfg, top, work)
    except KeyboardInterrupt:
        print("mutate-changed: interrupted", file=sys.stderr)
        return 130
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if args.json:
        print(json.dumps({"version": VERSION, "planned": report.planned, "survivors": report.survivors,
                          "unjudged": report.unjudged, "skipped": report.skipped, "lines": report.lines, "verdict": report.verdict, "rc": report.rc}, indent=1))
    else:
        print(show(report))
    return report.rc


def main(args, project) -> int:
    """The command, the project found by `project(name)`; 2 with the reason when the run cannot be made."""
    try:
        return command(args, project(args.project))
    except (MutateError, turn.TurnError, lane_config.LaneConfigError, OSError) as exc:
        print(f"cannot mutate: {exc}", file=sys.stderr)
        return 2
