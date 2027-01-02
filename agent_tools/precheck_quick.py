"""A dispatcher job's quick push, fix round or first push (ADR-0192): the runner's mode read, its suites run, it logged."""

import json
import re
import statistics
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from agent_tools import affected, precheck, precheck_once
from agent_tools.parity_config import STEPS
from agent_tools.precheck import Result
from tasks.projects import _glob

FILE = "precheck-mode.json"
GUARD_MARK = ": dispatch push guard"
MODES = ("full", "quick")
KEYS = ("fix_rounds", "first_pushes", "default_pushes", "fix_round_log")
TO_CI = "fix_round_ci_local"
LISTS = ("fix_round_suites", TO_CI)
RAW = ("fix_round_ci",)
SHA = re.compile(r"[0-9a-f]{40}")
NAME = "fix-round"
SUITES = "round-suites"
STEPS_ONCE = "parity-steps"
RAN = ("affected-suites", "diff-coverage", "mutate")
FIX, FIRST, DEFAULT = "fix", "first", "default"
SETTING = {FIX: "fix_rounds", FIRST: "first_pushes"}
SETTINGS = {**SETTING, DEFAULT: "default_pushes"}
LOCAL = ("mutate",)
TRIAL_JUDGED = 10
ByStep = Callable[[str, str, List[Result], List[str]], List[Result]]
Gh = Callable[[List[str]], Tuple[int, str]]


class Quick(NamedTuple):
    pr: Optional[int]
    since: str
    branch: str
    safety: Tuple[str, ...] = ()
    push: str = FIX


def quick_for(section: dict, push: str) -> bool:
    """Whether the setting for this kind of push (fix for a fix round, first for a job's first push, default for any other
    push outside a dispatcher job) is quick; an absent key is full."""
    return section.get(SETTINGS.get(push, ""), "full") == "quick"


def on(section: dict) -> bool:
    return any(quick_for(section, push) for push in SETTINGS)


def problem(section: dict) -> str:
    """Why the section's quick-push keys are malformed, empty when they are not."""
    for key in SETTINGS.values():
        if section.get(key, "full") not in MODES:
            return f"{key} is full (the default) or quick"
    for key in SETTINGS.values():
        if section.get(key) == "quick" and not section.get("fix_round_suites"):
            return (f"{key} quick needs fix_round_suites, the argv that builds and runs the push's suites "
                    "({ctest}, {pytest}, {since}, {head})")
    ci = section.get("fix_round_ci", {})
    if not isinstance(ci, dict) or not all(k in STEPS and isinstance(v, str) and v.strip() for k, v in ci.items()):
        return f"fix_round_ci maps a parity step ({', '.join(STEPS)}) to the name of the CI job that runs it"
    to_ci = section.get(TO_CI, [])
    odd = [s for s in to_ci if s not in LOCAL]
    if odd:
        return f"{TO_CI} names {odd[0]}; it names a step that stays local by default ({', '.join(LOCAL)})"
    kept = [s for s in LOCAL if s in ci and s not in to_ci]
    if kept:
        return (f"fix_round_ci cannot map {kept[0]} unless {TO_CI} names it: by default CI's mutation gate runs only on "
                "a safety label, which a quick push never carries, so the step stays local")
    unmapped = [s for s in to_ci if s not in ci]
    if unmapped:
        return f"{TO_CI} names {unmapped[0]}, which fix_round_ci maps to no CI job"
    return ""


def _git(run: precheck.Runner, repo: str, *args: str) -> Optional[str]:
    code, out = run(["git", "--no-optional-locks", "-C", repo, *args], repo, None)
    return out.strip() if code == 0 else None


def read(repo: str, run: precheck.Runner = precheck.run_process) -> Tuple[Optional[Quick], str]:
    """(the round, "") when the runner's mode file in the checkout's hooks folder holds for this checkout; (None, why)
    otherwise. The folder is the one git reads hooks from, and it must be a job's push guard; no environment counts."""
    hooks = _git(run, repo, "rev-parse", "--path-format=absolute", "--git-path", "hooks")
    if not hooks:
        return None, "the hooks folder cannot be read"
    folder = Path(hooks)
    if not (folder / FILE).is_file():
        return None, "no runner's mode file (a push the runner kept full, or no dispatcher job)"
    try:
        guarded = GUARD_MARK in (folder / "pre-push").read_text(encoding="utf-8").splitlines()
        data = json.loads((folder / FILE).read_text(encoding="utf-8"))
        pr, since, branch, mode = data["pr"], data["since"], data["branch"], data["mode"]
        safety, push = data["safety_globs"], data.get("push", FIX)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None, "the mode file or the push guard cannot be read"
    if not guarded:
        return None, "the hooks folder is not a dispatcher job's push guard"
    numbered = isinstance(pr, int) and not isinstance(pr, bool)
    if (mode != "quick" or push not in SETTING or (pr is not None if push == FIRST else not numbered)
            or not isinstance(since, str) or not SHA.fullmatch(since) or not isinstance(branch, str) or not branch
            or not isinstance(safety, list) or not all(isinstance(g, str) and g for g in safety)):
        return None, "the mode file is malformed"
    here = _git(run, repo, "symbolic-ref", "--quiet", "--short", "HEAD")
    if here != branch:
        return None, f"the checkout is on {here or 'no branch'}, not the job's {branch}"
    if push == FIRST and _git(run, repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}") is not None:
        return None, f"origin already holds {branch}, so this is not the job's first push"
    if _git(run, repo, "merge-base", "--is-ancestor", since, "HEAD") is None:
        start = f"#{pr}'s head" if push == FIX else "the job's start"
        return None, f"HEAD does not hold {start} {since[:12]}, so the push's own diff cannot be read"
    return Quick(pr, since, branch, tuple(safety), push), ""


Labels = Callable[[str], Optional[List[str]]]


def pr_labels(gh: Gh, github: str, branch: str) -> Optional[List[str]]:
    """The label names of the branch's open pull requests (none when it has none); None when gh cannot be asked or its
    answer does not read, which the offline pre-push hook's gh never can."""
    if not github:
        return None
    code, out = gh(["gh", "pr", "list", "--repo", github, "--head", branch, "--state", "open", "--json", "labels"])
    try:
        pulls = json.loads(out) if code == 0 else None
        return [lab["name"] for p in pulls for lab in p["labels"]] if isinstance(pulls, list) else None
    except (ValueError, KeyError, TypeError):
        return None


def default(repo: str, trunk: str, safety: Tuple[str, ...], run: precheck.Runner = precheck.run_process,
            label: str = "", labels: Optional[Labels] = None) -> Tuple[Optional[Quick], str]:
    """(the push, "") for a push outside a dispatcher job, whose own diff is the branch's from its merge base with
    origin/<trunk>; (None, why) when it stays full: no trunk or no safety path to read the safety rule by, no branch, no
    merge base, or, when the project names a safety `label`, a branch origin already holds (so it may have a pull request)
    whose pull request `labels` does not read as free of it, which the offline hook never can; a branch origin does not
    hold has no pull request and no label; (None, "") in a dispatcher job's push guard, where the runner decides and a
    missing mode file is its full."""
    hooks = _git(run, repo, "rev-parse", "--path-format=absolute", "--git-path", "hooks")
    if not hooks:
        return None, "the hooks folder cannot be read"
    try:
        guarded = GUARD_MARK in (Path(hooks) / "pre-push").read_text(encoding="utf-8").splitlines()
    except OSError:
        guarded = False
    if guarded:
        return None, ""
    if not trunk or not safety:
        return None, "the project names no trunk or safety paths, so the safety rule cannot be read"
    branch = _git(run, repo, "symbolic-ref", "--quiet", "--short", "HEAD")
    if not branch:
        return None, "the checkout is on no branch"
    base = _git(run, repo, "merge-base", "HEAD", f"refs/remotes/origin/{trunk}")
    if not base or not SHA.fullmatch(base):
        return None, f"origin/{trunk} has no merge base with HEAD"
    if label and _git(run, repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}") is not None:
        held = labels(branch) if labels else None
        if held is None:
            return None, (f"{branch} is on origin and its pull request's labels cannot be read, "
                          f"so the {label} label is not ruled out")
        if label in held:
            return None, f"{branch}'s pull request carries the {label} label"
    return Quick(None, base, branch, tuple(safety), DEFAULT), ""


def decide(section: dict, repo: str, run: precheck.Runner = precheck.run_process, trunk: str = "",
           safety: Tuple[str, ...] = (), label: str = "", labels: Optional[Labels] = None) -> Tuple[Optional[Quick], str]:
    """The push's quick mode and, when there is none, why: the runner's mode file for the kind its setting makes quick,
    else the project's default push (`default_pushes` quick) outside a dispatcher job."""
    quick, why = read(repo, run)
    if quick is not None and not quick_for(section, quick.push):
        quick, why = None, f"{SETTING[quick.push]} is full, so the runner's quick mode does not count"
    if quick is None and quick_for(section, DEFAULT):
        quick, said = default(repo, trunk, safety, run, label, labels)
        why = said or why
    return quick, why


def on_safety_path(run: precheck.Runner, repo: str, quick: Quick, head: str) -> str:
    """Why the push's own diff (since..head, renames as a delete and an add) makes the push full: a changed file on one
    of the runner's safety globs, or a diff that cannot be read; empty when neither holds."""
    out = _git(run, repo, "-c", "core.quotePath=false", "diff", "--name-only", "--no-renames", f"{quick.since}..{head}")
    if out is None:
        return "the push's changed files cannot be read"
    patterns = [_glob(g) for g in quick.safety]
    hit = next((f for f in out.splitlines() if any(p.fullmatch(f) for p in patterns)), "")
    return f"the push changes {hit}, on a safety path" if hit else ""


def skipped_steps(section: dict) -> Dict[str, str]:
    """Each parity step the project runs that a named CI job repeats, with that job; a step with no job stays local, and
    so does a LOCAL one (mutate) unless fix_round_ci_local names it, for a project whose CI runs it on a non-safety pull
    request. A push with a safety path in its own diff is full and runs every step, these included."""
    parity = section.get("parity")
    steps = parity.get("steps", list(STEPS)) if parity else []
    ci = section.get("fix_round_ci", {})
    to_ci = section.get(TO_CI, [])
    return {s: ci[s] for s in steps if s in ci and (s not in LOCAL or s in to_ci)}


class Unrunnable(Exception):
    """The push's own diff names a suite the project's fix_round_suites command cannot be given."""


def _unrunnable(words: List[str], regex: str, pytest: List[str]) -> str:
    """Why the command cannot run the named suites: a kind named with no placeholder for it, or a {ctest} placeholder
    with no ctest regex to fill it (an empty -R runs every case or none); empty when it can."""
    takes_ctest = any("{ctest}" in w for w in words)
    if pytest and "{pytest}" not in words:
        return f"the push names pytest files ({', '.join(pytest[:3])}) and fix_round_suites takes no {{pytest}}"
    if regex and not takes_ctest:
        return "the push names ctest suites and fix_round_suites takes no {ctest}"
    if takes_ctest and not regex:
        return "the push names no ctest suite to fill fix_round_suites' {ctest}"
    return ""


def suites(repo: str, quick: Quick, head: str, section: dict, run: precheck.Runner) -> Result:
    """The project's fix_round_suites command on the suites the push's own diff (since to HEAD) names; AffectedError when
    that diff cannot be read, Unrunnable when the command cannot be given a suite the diff names."""
    found = affected.find(repo, f"{quick.since}..{head}")
    regex = affected.ctest_regex(found.ctest)
    if not regex and not found.pytest:
        return Result(SUITES, "skipped", ["no suite named by the push's changed files"])
    why = _unrunnable(list(section["fix_round_suites"]), regex, list(found.pytest))
    if why:
        raise Unrunnable(why)
    argv: List[str] = []
    for word in section["fix_round_suites"]:
        if word == "{pytest}":
            argv += found.pytest
        else:
            word = sys.executable if word == "python3" else word
            argv.append(word.replace("{ctest}", regex).replace("{since}", quick.since).replace("{head}", head))
    code, out = run(argv, repo, None)
    shown = " ".join(argv)[:precheck.LINE_CHARS]
    if code == 0:
        return Result(SUITES, "pass", [shown])
    return Result(SUITES, "fail", [f"{shown}: exit {code}"] + precheck._first_lines(out))


def extra(section: dict, repo: str, by_steps: Optional[ByStep], run: precheck.Runner = precheck.run_process,
          clock: Callable[[], float] = time.monotonic, push: bool = False, trunk: str = "",
          safety: Tuple[str, ...] = (), label: str = "", labels: Optional[Labels] = None, mode: str = "",
          now: Callable[[], float] = time.time) -> Callable[[str, str, List[Result]], List[Result]]:
    """The extra step of a project with fix_rounds, first_pushes or default_pushes quick: a quick push of that kind runs
    the suites of its own diff and the parity steps no CI job repeats, each once per head (precheck_once: a verdict at
    this head and base is reused, one at an earlier head after commits that change no code (parity.mutate_reuse) too,
    and after commits that change only tests the suites they name and the steps over those commits alone run; `mode` is
    the parity mode the steps ran under, `now` the clock their verdicts are kept by), and says what it skipped and which
    job covers it;
    a push whose own diff touches a safety path (`safety`, the project's globs, for a default push), and any other
    push, runs every parity step as before. Only a pre-push run (`push`) whose results all passed is logged, with its
    kind (first, fix or default), so the report counts only pushes that went, counts the kinds apart and can tell the
    minutes a quick push saved."""
    quick, why = decide(section, repo, run, trunk, safety, label, labels)
    steps = list((section.get("parity") or {}).get("steps", list(STEPS))) if section.get("parity") else []

    def checked(r: str, spec: str, prior: List[Result]) -> List[Result]:
        start = clock()
        head = _git(run, r, "rev-parse", "HEAD") or ""
        full = why if quick is None else on_safety_path(run, r, quick, head)
        if full:
            return _full(section, r, spec, prior, by_steps, steps, head, full, start, clock, push)
        reuse = (section.get("parity") or {}).get("mutate_reuse")
        try:
            found = precheck_once.once(
                r, SUITES, quick.since, head, section["fix_round_suites"], lambda: [suites(r, quick, head, section, run)],
                run, now, reuse, lambda old: [suites(r, quick._replace(since=old), head, section, run)])
        except affected.AffectedError as exc:
            return _full(section, r, spec, prior, by_steps, steps, head, f"the push's suites cannot be read ({exc})",
                         start, clock, push)
        except Unrunnable as exc:
            return _full(section, r, spec, prior, by_steps, steps, head, str(exc), start, clock, push)
        skipped = skipped_steps(section)
        kept = [s for s in steps if s not in skipped]
        if by_steps and kept:
            try:
                base = precheck.resolve_range(run, r, spec)[0]
            except precheck.PrecheckError as exc:
                return _full(section, r, spec, prior, by_steps, steps, head, str(exc), start, clock, push)
            config = {"parity": section.get("parity"), "steps": kept, "mode": mode}
            found += precheck_once.once(r, STEPS_ONCE, base, head, config, lambda: by_steps(r, spec, prior, kept), run, now,
                                        reuse, lambda old: by_steps(r, f"{old}..{head}", prior, kept))
        elif by_steps:
            found += by_steps(r, spec, prior, kept)
        said = ", ".join(f"{s} (CI job {j})" for s, j in skipped.items()) or "no step"
        if push and not precheck.failed(prior + found):
            _log(section, {"sha": head, "kind": "quick", "push": quick.push, "pr": quick.pr, "branch": quick.branch,
                           "since": quick.since, "skipped": skipped, "s": round(clock() - start, 1)})
        what = {FIX: f"#{quick.pr}'s fix round", FIRST: f"{quick.branch}'s first push"}.get(
            quick.push, f"{quick.branch}'s push")
        by = "the project's default" if quick.push == DEFAULT else "the runner's mode"
        return [Result(NAME, "note", [f"quick push of {what}, {by}: skipped {said}; "
                                      "not checked here, CI is the gate"])] + found
    return checked


def _full(section: dict, r: str, spec: str, prior: List[Result], by_steps: Optional[ByStep], steps: List[str],
          head: str, why: str, start: float, clock: Callable[[], float], push: bool) -> List[Result]:
    found = by_steps(r, spec, prior, steps) if by_steps else []
    if (push and not precheck.failed(prior + found)
            and any(x.name in RAN and x.status in ("pass", "fail") for x in found)):
        _log(section, {"sha": head, "kind": "full", "why": why, "s": round(clock() - start, 1)})
    return [Result(NAME, "note", [f"full precheck: {why}"])] + found


def log_path(section: dict) -> Path:
    return Path(section.get("fix_round_log", "{tmp}/fix-round-log.jsonl").replace("{tmp}", tempfile.gettempdir()))


def _log(section: dict, entry: dict) -> None:
    path = log_path(section)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps({"ts": datetime.now().astimezone().isoformat(timespec="seconds"), **entry}) + "\n")
    except OSError:
        pass


def _entries(path: Path) -> List[dict]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    found = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("sha"), str) and entry.get("kind") in MODES:
            found.append(entry)
    return found


def report(section: dict, github: str, gh: Gh, ci_result: Callable[[Gh, str, str, str], str]) -> List[str]:
    """A line per quick push with each skipped step's CI result, then the count of quick pushes and of the reds a skipped
    step would have caught (its CI job failed at that sha), each split into first pushes, fix rounds and default pushes,
    and the minutes saved against the median full push. The trial line counts only first pushes and fix rounds, the
    pushes that gate default_pushes, and drops its "can be set" once default_pushes is quick."""
    latest = {(e["sha"], e["kind"]): e for e in _entries(log_path(section))}
    quick = [e for (_, kind), e in latest.items() if kind == "quick"]
    full = [e["s"] for (_, kind), e in latest.items() if kind == "full" and isinstance(e.get("s"), (int, float))]
    cache_path = log_path(section).with_suffix(".ci.json")
    try:
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
        cache = cache if isinstance(cache, dict) else {}
    except (OSError, ValueError):
        cache = {}
    out, fresh = [], {}
    pushes, reds = {FIRST: 0, FIX: 0, DEFAULT: 0}, {FIRST: 0, FIX: 0, DEFAULT: 0}
    judged = 0
    for e in quick:
        said, red, results = [], False, []
        for step, job in sorted((e.get("skipped") or {}).items()):
            key = f"{e['sha']}|{job}"
            ci = cache.get(key) or ci_result(gh, github, e["sha"], job)
            if ci in ("pass", "fail") and key not in cache:
                fresh[key] = ci
            red = red or ci == "fail"
            results.append(ci)
            said.append(f"{step} (CI {job}: {ci})")
        kind = _push(e)
        judged += kind != DEFAULT and bool(results) and (red or all(r == "pass" for r in results))
        pushes[kind] += 1
        reds[kind] += red
        what = {FIX: f"#{e.get('pr')}", FIRST: f"{e.get('branch') or 'a branch'} first push"}.get(
            kind, f"{e.get('branch') or 'a branch'} push")
        out.append(f"{e['sha'][:10]} {what} quick: skipped " + (", ".join(said) or "no step"))
    if fresh:
        try:
            cache_path.write_text(json.dumps({**cache, **fresh}), encoding="utf-8")
        except OSError:
            pass
    missed = reds[FIRST] + reds[FIX]
    met = ("; the bar is met, default_pushes can be set"
           if judged >= TRIAL_JUDGED and not missed and not quick_for(section, DEFAULT) else "")
    return out + [f"{len(quick)} quick pushes ({pushes[FIRST]} first pushes, {pushes[FIX]} fix rounds, "
                  f"{pushes[DEFAULT]} default pushes); {sum(reds.values())} reds a skipped step would have caught "
                  f"({reds[FIRST]} on first pushes, {reds[FIX]} on fix rounds, {reds[DEFAULT]} on default pushes); "
                  f"{_saved(quick, full)}",
                  f"trial: {judged} of {TRIAL_JUDGED} judged pushes, {missed} misses{met}"]


def _push(entry: dict) -> str:
    """The logged push's kind; an entry from before first pushes were logged is a fix round's, the only quick push then."""
    return entry["push"] if entry.get("push") in (FIRST, DEFAULT) else FIX


def _saved(quick: List[dict], full: List[float]) -> str:
    if not quick:
        return "0 minutes saved"
    if not full:
        return "minutes saved unknown: no full push with a parity step logged yet"
    median = statistics.median(full)
    saved = sum(max(0.0, median - float(e.get("s") or 0)) for e in quick) / 60
    return f"{saved:.0f} minutes saved (median full push {median / 60:.1f} min over {len(full)})"
