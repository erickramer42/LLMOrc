"""A project's CI-first checks run before a push: affected suites with coverage, the diff-coverage judge, the mutation gate, a warn-then-block mode and a log of each local result beside CI's."""

import hashlib
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
import time
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from agent_tools import (
    affected,
    build_lock,
    build_slots,
    host_place,
    mutate_changed,
    mutate_skip,
    precheck,
    precheck_hook,
    precheck_pass,
    remote_slot,
    test_lock,
    turn,
)
from agent_tools.parity_config import COMPARED, STEPS, Evidence
from agent_tools.precheck import Result

PLACE = re.compile(r"\{(\w+)\}")
TAIL = 8
Gh = Callable[[List[str]], Tuple[int, str]]


class Row(NamedTuple):
    sha: str
    check: str
    local: str
    ci: str


def _expand(text: str, where: Dict[str, str]) -> str:
    return PLACE.sub(lambda m: where.get(m.group(1), m.group(0)), text)


def _tail(out: str) -> List[str]:
    return [ln.rstrip()[:precheck.LINE_CHARS] for ln in out.splitlines() if ln.strip()][-TAIL:]


def judged_files(files: List[str], paths: List[str]) -> List[str]:
    patterns = [re.compile(p) for p in paths]
    return [f for f in files if any(p.search(f) for p in patterns)]


def coverage_checks(proj, repo: str, base: str, head: str, section: dict, run: precheck.Runner,
                    locked: Optional[Callable] = None) -> List[Result]:
    """affected-suites and diff-coverage: the suites the range names built with coverage under the machine's lock,
    then the project's judge on the changed lines, as CI's diff-coverage job does."""
    files = judged_files(precheck.changed_files(run, repo, base, head), section["paths"])
    if not files:
        return [Result("diff-coverage", "skipped", ["no changed file under the paths CI judges"])]
    names = affected.find(repo, f"{base}..{head}").ctest
    regex = affected.ctest_regex(names)
    if not regex:
        return [Result("diff-coverage", "skipped", ["no ctest suite named by the changed files: run the suite by hand"])]
    try:
        mutate_changed._range(repo, base)
    except mutate_changed.MutateError as exc:
        return [Result("diff-coverage", "warn", [str(exc)])]
    work = Path(tempfile.mkdtemp(prefix="parity-"))
    try:
        built = _build(proj, repo, section, regex, work, locked)
        if built.status != "pass":
            return [built, Result("diff-coverage", "skipped", ["the suites did not run"])]
        return [built, _judge(repo, base, head, section, work / "report.json", run)]
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _build(proj, repo: str, section: dict, regex: str, work: Path, locked: Optional[Callable]) -> Result:
    name = "affected-suites"
    root, plan = turn.load(proj, section["queue"])
    where = turn.places(repo, turn.main_tree(repo), tempfile.gettempdir())
    env = {**os.environ, **{k: turn.expand(v, where) for k, v in plan.env.items()}}
    if section["src_env"] not in plan.env:
        return Result(name, "warn", [f"turn.queues.{section['queue']}.env has no {section['src_env']}: the WSL tree's path"])
    report, log = work / "report.json", work / "build.log"
    placement = host_place.rule_targets("parity", plan, env, build_slots.plan_remote(plan),
                                        getattr(getattr(plan, "rule", None), "name", ""),
                                        getattr(proj, "name", ""))
    if placement.targets:
        got = _on_host(repo, section, regex, root, plan, env, where, placement, report, log, getattr(proj, "name", ""))
        if got is not None:
            return got
        env = {**env, **build_slots.local_env(plan), **{t.rule.host_env: "" for t in placement.targets}}
    code, out = precheck.run_process([turn.expand(w, where) for w in section["sync"]], repo, env)
    if code:
        return Result(name, "warn", [f"the copy to WSL failed: {' | '.join(_tail(out))}"])
    src = turn.expand(plan.env[section["src_env"]], where)
    body = _expand(section["build"], {"ctest": shlex.quote(regex), "report": shlex.quote(mutate_changed.wsl_path(report)),
                                      "main": where["main"], "tree": where["tree"], "tmp": where["tmp"],
                                      "jobs": str(section["jobs"]) if "jobs" in section else "$(nproc)"})
    script = f'cd "{src}" && ( {body} ) > {shlex.quote(mutate_changed.wsl_path(log))} 2>&1'
    try:
        code = (locked or mutate_changed._locked)(root, plan, repo, env, section["wsl"] + [script], proj)
    except (turn.TurnError, OSError) as exc:
        return Result(name, "warn", [f"cannot run: {exc}"])
    return _built(name, code, regex, report, log, "")


def _built(name: str, code: int, regex: str, report: Path, log: Path, where: str) -> Result:
    if code or not report.is_file():
        text = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else "no log"
        return Result(name, "fail", [f"ctest -R '{regex}'{where}" + (f" exit {code}" if code else " wrote no coverage report")]
                      + _tail(text))
    return Result(name, "pass", [f"ctest -R '{regex}'{where}"])


def _on_host(repo: str, section: dict, regex: str, root: Path, plan, env: dict, where: dict, placement, report: Path,
             log: Path, project: str) -> Optional[Result]:
    """The parity build on the first host that takes it: hosts.json's for the step, then the ssh slot that falls back
    to the parity queue's slot (ADR-0168, ADR-0242); None, with one line on stderr, when none can, so the slot on this
    machine runs it at once; a fail when two hosts lost it in mid-run."""

    def attempt(target) -> host_place.Outcome:
        rule = target.rule
        body = _expand(section["build"], {"ctest": shlex.quote(regex), "report": remote_slot.REPORT,
                                          "main": where["main"], "tree": where["tree"], "tmp": where["tmp"],
                                          "jobs": str(rule.jobs or section.get("jobs") or "$(nproc)")})
        lock = build_lock.BuildLock.of(test_lock.Queue(root, rule.name, test_lock.who(repo, plan.stale_hours),
                                                       environ=target.env), 0.0, target.env, rule)
        try:
            code = remote_slot.build(rule, target.env, [turn.expand(w, where) for w in section["sync"]],
                                     section["src_env"], body, repo, log, report, lock)
        except remote_slot.Fallback as exc:
            return host_place.Outcome(why=str(exc), lost=exc.lost)
        except (turn.TurnError, OSError) as exc:
            return host_place.Outcome(why=f"the {rule.label()} cannot run ({exc})")
        return host_place.Outcome(_built("affected-suites", code, regex, report, log, f" on the {rule.label()}"))

    try:
        got = host_place.serve(placement, attempt, build_lock.say_stderr, project, repo)
    except host_place.Red as exc:
        return Result("affected-suites", "fail", [str(exc)])
    if got.why:
        build_lock.say_stderr(f"parity: {got.why}: the build runs on the {plan.rule.label()} instead")
        return None
    return got.value


def _judge(repo: str, base: str, head: str, section: dict, report: Path, run: precheck.Runner) -> Result:
    where = {"base": base, "head": head, "report": str(report)}
    argv = [sys.executable if w == "python3" else _expand(w, where) for w in section["judge"]]
    code, out = run(argv, repo, None)
    if code in (124, 127):
        return Result("diff-coverage", "warn", [f"cannot run {section['judge'][0]}: {(_tail(out) or ['no output'])[0]}"])
    return Result("diff-coverage", "pass" if code == 0 else "fail", _tail(out) if code else [_tail(out)[-1] if out.strip() else "judged"])


def mutate_scope(proj, cfg: mutate_changed.Config, section: dict) -> dict:
    """What a mutation pass depends on besides the tree: the project, a sha256 of its gate settings and safety area, the
    tool's root."""
    text = json.dumps({"mutate": asdict(cfg), "paths": section.get("mutate_paths", section["paths"])}, sort_keys=True)
    return {"project": getattr(proj, "name", ""), "config": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "tool": precheck_hook.own_root()}


def mutate_check(proj, repo: str, base: str, section: dict, head: str = "HEAD", run: precheck.Runner = precheck.run_process,
                 free_gb: Callable[[], Optional[float]] = build_lock.system_free_gb,
                 clock: Callable[[], float] = time.time) -> Result:
    """The project's mutation gate on the range's changed safety-area files (ADR-0136, ADR-0142): skipped with one line
    when none changed or free memory is under the floor, bounded by mutate_stop_after, not run again when this tree and
    merge base passed under the same settings in the last day, nor, with parity.mutate_reuse, when the commits since the
    head last judged at this merge base under the same settings change no code (mutate_skip); a survivor fails, with
    the test to add, and an unjudged or skipped line warns."""
    try:
        cfg = mutate_changed.load_config(proj)
        files = judged_files(precheck.changed_files(run, repo, base, head), section.get("mutate_paths", section["paths"]))
        if not files:
            return Result("mutate", "skipped", ["no changed file in the safety area (parity.mutate_paths)"])
        if "mutate_stop_after" in section:
            cfg = replace(cfg, stop_after=section["mutate_stop_after"])
        checker = mutate_scope(proj, cfg, section)
        kept = precheck_pass.mutation(repo, base, head, checker, run)
        if kept is not None and precheck_pass.fresh(kept, clock(), precheck_pass.KEEP):
            return Result("mutate", "pass", ["this tree and merge base passed in the last day: not run again"])
        reuse = section.get("mutate_reuse")
        line = precheck_pass.judged_line(repo, base, head, {**checker, "reuse": reuse}, run) if reuse else None
        judged = precheck_pass.judged_head(line[0], clock()) if line else ""
        if judged:
            path, why = mutate_skip.code_change(run, repo, judged, line[1], reuse)
            if not path:
                return Result("mutate", "pass", [f"{judged[:12]} was judged at this merge base in the last day and the "
                                                 "commits since change no code (parity.mutate_reuse): not run again"])
        _, plan = turn.load(proj, cfg.queue)
        free = free_gb()
        if plan.min_free_gb > 0 and free is not None and free < plan.min_free_gb:
            return Result("mutate", "skipped", [f"{free:.1f} GB free, {plan.min_free_gb:g} needed (turn.min_free_gb): "
                                                f"run `python -m agent_tools mutate-changed` when memory is free"])
        work = Path(tempfile.mkdtemp(prefix="parity-mut-"))
        try:
            report = mutate_changed._run(SimpleNamespace(base=base), proj, cfg, repo, work)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    except (mutate_changed.MutateError, turn.TurnError, OSError) as exc:
        return Result("mutate", "warn", [f"cannot mutate: {exc}"])
    precheck_pass.drop(line[0] if line and report.rc != 0 else None)
    if report.rc == 0:
        if kept is not None:
            precheck_pass.keep(kept, clock())
        if line:
            precheck_pass.keep(line[0], clock(), {"head": line[1]})
        return Result("mutate", "pass", [f"plan: {report.planned} lines"] if report.planned else ["plan: 0 lines"])
    others = [ln for ln in mutate_changed.show(report).splitlines() if not ln.startswith("survived ")]
    adds = [f"{s['file']}:{s['line']}: {s['mutant']} survived ({s['cases_run']} cases ran): add a test that "
            f"fails with this change, in a suite that runs {s['file']}" for s in report.survivors]
    return Result("mutate", "fail" if report.rc == 1 else "warn", others[:1] + adds + others[1:])


def results(proj, repo: str, base: str, head: str, section: dict, run: precheck.Runner, mode: str, why: str,
            prior: Optional[List[Result]] = None) -> List[Result]:
    """Each parity step's results with the mode applied (a failure warns while the mode warns), each local outcome
    logged beside the earlier checks' (the generated ones in `prior`)."""
    found: List[Result] = []
    steps = section.get("steps", list(STEPS))
    if "coverage" in steps:
        found += coverage_checks(proj, repo, base, head, section, run)
    if "mutate" in steps:
        found.append(mutate_check(proj, repo, base, section, head, run))
    log(section, head, mode, [r for r in (prior or []) if r.name.startswith("generated-")] + found)
    note = Result("parity", "note", [f"mode {mode}" + (f": {why}" if why else "")])
    return [note] + [r._replace(status="warn", detail=[f"would fail ({mode} mode):"] + r.detail)
                     if r.status == "fail" and mode == "warn" else r for r in found]


def for_range(proj, repo: str, spec: str, section: dict, prior: List[Result], mode: str, why: str,
              run: precheck.Runner = precheck.run_process) -> List[Result]:
    """The parity results of base..head, for a project that has the section."""
    base, head, _ = precheck.resolve_range(run, repo, spec)
    return results(proj, repo, base, head, section, run, mode, why, prior)


def log_path(section: dict) -> Path:
    where = {"tmp": tempfile.gettempdir()}
    return Path(_expand(section.get("log", "{tmp}/parity-log.jsonl"), where))


def log(section: dict, sha: str, mode: str, found: List[Result]) -> None:
    """One line per check that ran to a pass or fail: when, the sha, the check, the local outcome, the mode."""
    lines = [json.dumps({"ts": datetime.now().astimezone().isoformat(timespec="seconds"), "sha": sha, "check": r.name,
                         "local": "fail" if _stale(r) else r.status, "mode": mode})
             for r in found if r.status in ("pass", "fail") or _stale(r)]
    if not lines:
        return
    path = log_path(section)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")


def _stale(r: Result) -> bool:
    return r.status == "warn" and r.name.startswith("generated-") and "is stale" in r.detail[0]


def ci_result(gh: Gh, github: str, sha: str, job: str) -> str:
    """pass, fail, or the reason there is none, for the named CI job on the commit."""
    code, out = gh(["gh", "api", f"repos/{github}/commits/{sha}/check-runs?per_page=100"])
    if code:
        return "unread"
    try:
        runs = json.loads(out).get("check_runs", [])
    except (ValueError, AttributeError):
        return "unread"
    hit = [r for r in runs if r.get("name") == job]
    if not hit:
        return "no run"
    conclusion = hit[-1].get("conclusion")
    return {"success": "pass", "failure": "fail", None: "running"}.get(conclusion, str(conclusion))


def _cache(section: dict) -> Path:
    return log_path(section).with_suffix(".ci.json")


def _cached(path: Path) -> Dict[str, str]:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def rows(section: dict, github: str, gh: Gh) -> List[Row]:
    """The latest logged result of each sha and check beside CI's; a pass or fail CI gave is kept in a file beside
    the log, so a sha costs one read."""
    path = log_path(section)
    try:
        entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError):
        return []
    jobs = section.get("ci_jobs", {})
    cache = _cached(_cache(section))
    latest = {(e["sha"], e["check"]): e for e in entries}
    found, fresh = [], {}
    for (sha, check), e in latest.items():
        key = f"{sha}|{jobs.get(check, '')}"
        ci = "no job" if check not in jobs else cache.get(key) or ci_result(gh, github, sha, jobs[check])
        if ci in ("pass", "fail") and key not in cache:
            fresh[key] = ci
        found.append(Row(sha, check, e["local"], ci))
    if fresh:
        _cache(section).write_text(json.dumps({**cache, **fresh}), encoding="utf-8")
    return found


def tally(found: List[Row]) -> Tuple[int, int, int]:
    """(compared pairs, locally missed failures, false alarms) of the rows that hold a local and a CI pass or fail."""
    pairs = [(r.local, r.ci) for r in found if r.ci in ("pass", "fail") and r.local in ("pass", "fail")]
    return (len(pairs), sum(1 for p in pairs if p == ("pass", "fail")), sum(1 for p in pairs if p == ("fail", "pass")))


def evidence(section: dict, github: str, gh: Gh) -> Evidence:
    """What the log says about blocking: the diff-coverage rows' tally, and whether a CI read failed."""
    found = [r for r in rows(section, github, gh) if r.check == COMPARED]
    pairs, _, alarms = tally(found)
    return Evidence(pairs, alarms, any(r.ci == "unread" for r in found))


def describe_rows(found: List[Row]) -> List[str]:
    """The local result beside CI's for each logged sha, then what the pairs say."""
    if not found:
        return ["no local parity result logged yet"]
    out = [f"{r.sha[:10]} {r.check}: local {r.local}, CI {r.ci}" for r in found]
    compared, missed, alarm = tally(found)
    out.append(f"{compared} compared: {compared - missed - alarm} agree, {missed} missed locally (local pass, CI fail), "
               f"{alarm} false alarms (local fail, CI pass)")
    return out
