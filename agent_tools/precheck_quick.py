"""A dispatcher fix round's quick push (ADR-0192): the runner's mode file read, the round's suites run, the push logged."""

import json
import re
import statistics
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from agent_tools import affected, precheck
from agent_tools.parity_config import STEPS
from agent_tools.precheck import Result
from tasks.projects import _glob

FILE = "precheck-mode.json"
GUARD_MARK = ": dispatch push guard"
MODES = ("full", "quick")
KEYS = ("fix_rounds", "fix_round_log")
LISTS = ("fix_round_suites",)
RAW = ("fix_round_ci",)
SHA = re.compile(r"[0-9a-f]{40}")
NAME = "fix-round"
SUITES = "round-suites"
RAN = ("affected-suites", "diff-coverage", "mutate")
ByStep = Callable[[str, str, List[Result], List[str]], List[Result]]
Gh = Callable[[List[str]], Tuple[int, str]]


class Quick(NamedTuple):
    pr: int
    since: str
    branch: str
    safety: Tuple[str, ...] = ()


def on(section: dict) -> bool:
    return section.get("fix_rounds") == "quick"


def problem(section: dict) -> str:
    """Why the section's fix-round keys are malformed, empty when they are not."""
    if section.get("fix_rounds", "full") not in MODES:
        return "fix_rounds is full (the default) or quick"
    if on(section) and not section.get("fix_round_suites"):
        return ("fix_rounds quick needs fix_round_suites, the argv that builds and runs the round's suites "
                "({ctest}, {pytest}, {since}, {head})")
    ci = section.get("fix_round_ci", {})
    if not isinstance(ci, dict) or not all(k in STEPS and isinstance(v, str) and v.strip() for k, v in ci.items()):
        return f"fix_round_ci maps a parity step ({', '.join(STEPS)}) to the name of the CI job that runs it"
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
        return None, "no runner's mode file (a first push, a safety pull request, or no dispatcher job)"
    try:
        guarded = GUARD_MARK in (folder / "pre-push").read_text(encoding="utf-8").splitlines()
        data = json.loads((folder / FILE).read_text(encoding="utf-8"))
        pr, since, branch, mode = data["pr"], data["since"], data["branch"], data["mode"]
        safety = data["safety_globs"]
    except (OSError, ValueError, KeyError, TypeError):
        return None, "the mode file or the push guard cannot be read"
    if not guarded:
        return None, "the hooks folder is not a dispatcher job's push guard"
    if (mode != "quick" or not isinstance(pr, int) or isinstance(pr, bool) or not isinstance(since, str)
            or not SHA.fullmatch(since) or not isinstance(branch, str) or not branch
            or not isinstance(safety, list) or not all(isinstance(g, str) and g for g in safety)):
        return None, "the mode file is malformed"
    here = _git(run, repo, "symbolic-ref", "--quiet", "--short", "HEAD")
    if here != branch:
        return None, f"the checkout is on {here or 'no branch'}, not the round's {branch}"
    if _git(run, repo, "merge-base", "--is-ancestor", since, "HEAD") is None:
        return None, f"HEAD does not hold #{pr}'s head {since[:12]}, so the round's own diff cannot be read"
    return Quick(pr, since, branch, tuple(safety)), ""


def on_safety_path(run: precheck.Runner, repo: str, quick: Quick, head: str) -> str:
    """Why the round's own diff (since..head, renames as a delete and an add) makes the push full: a changed file on one
    of the runner's safety globs, or a diff that cannot be read; empty when neither holds."""
    out = _git(run, repo, "-c", "core.quotePath=false", "diff", "--name-only", "--no-renames", f"{quick.since}..{head}")
    if out is None:
        return "the round's changed files cannot be read"
    patterns = [_glob(g) for g in quick.safety]
    hit = next((f for f in out.splitlines() if any(p.fullmatch(f) for p in patterns)), "")
    return f"the round changes {hit}, on a safety path" if hit else ""


def skipped_steps(section: dict) -> Dict[str, str]:
    """Each parity step the project runs that a named CI job repeats, with that job; a step with no job stays local."""
    parity = section.get("parity")
    steps = parity.get("steps", list(STEPS)) if parity else []
    ci = section.get("fix_round_ci", {})
    return {s: ci[s] for s in steps if s in ci}


def suites(repo: str, quick: Quick, head: str, section: dict, run: precheck.Runner) -> Result:
    """The project's fix_round_suites command on the suites the round's own diff (its pull request's head before the round
    to HEAD) names; AffectedError when that diff cannot be read."""
    found = affected.find(repo, f"{quick.since}..{head}")
    regex = affected.ctest_regex(found.ctest)
    if not regex and not found.pytest:
        return Result(SUITES, "skipped", ["no suite named by the round's changed files"])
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
          clock: Callable[[], float] = time.monotonic, push: bool = False
          ) -> Callable[[str, str, List[Result]], List[Result]]:
    """The extra step of a project with fix_rounds quick: a quick round runs the round's suites and the parity steps no
    CI job repeats and says what it skipped and which job covers it; a round whose own diff touches a safety path, and
    any other push, runs every parity step as before. Only a pre-push run (`push`) whose results all passed is logged,
    so the report counts only pushes that went and can tell the minutes a quick push saved."""
    quick, why = read(repo, run)
    steps = list((section.get("parity") or {}).get("steps", list(STEPS))) if section.get("parity") else []

    def checked(r: str, spec: str, prior: List[Result]) -> List[Result]:
        start = clock()
        head = _git(run, r, "rev-parse", "HEAD") or ""
        full = why if quick is None else on_safety_path(run, r, quick, head)
        if full:
            return _full(section, r, spec, prior, by_steps, steps, head, full, start, clock, push)
        try:
            found = [suites(r, quick, head, section, run)]
        except affected.AffectedError as exc:
            return _full(section, r, spec, prior, by_steps, steps, head, f"the round's suites cannot be read ({exc})",
                         start, clock, push)
        skipped = skipped_steps(section)
        kept = [s for s in steps if s not in skipped]
        found += by_steps(r, spec, prior, kept) if by_steps else []
        said = ", ".join(f"{s} (CI job {j})" for s, j in skipped.items()) or "no step"
        if push and not precheck.failed(prior + found):
            _log(section, {"sha": head, "kind": "quick", "pr": quick.pr, "since": quick.since, "skipped": skipped,
                           "s": round(clock() - start, 1)})
        return [Result(NAME, "note", [f"quick push of #{quick.pr}'s fix round, the runner's mode: skipped {said}; "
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
    """A line per quick push with each skipped step's CI result, then the count of quick pushes, the reds a skipped step
    would have caught (its CI job failed at that sha) and the minutes saved against the median full push."""
    latest = {(e["sha"], e["kind"]): e for e in _entries(log_path(section))}
    quick = [e for (_, kind), e in latest.items() if kind == "quick"]
    full = [e["s"] for (_, kind), e in latest.items() if kind == "full" and isinstance(e.get("s"), (int, float))]
    cache_path = log_path(section).with_suffix(".ci.json")
    try:
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
        cache = cache if isinstance(cache, dict) else {}
    except (OSError, ValueError):
        cache = {}
    out, reds, fresh = [], 0, {}
    for e in quick:
        said, red = [], False
        for step, job in sorted((e.get("skipped") or {}).items()):
            key = f"{e['sha']}|{job}"
            ci = cache.get(key) or ci_result(gh, github, e["sha"], job)
            if ci in ("pass", "fail") and key not in cache:
                fresh[key] = ci
            red = red or ci == "fail"
            said.append(f"{step} (CI {job}: {ci})")
        reds += red
        out.append(f"{e['sha'][:10]} #{e.get('pr')} quick: skipped " + (", ".join(said) or "no step"))
    if fresh:
        try:
            cache_path.write_text(json.dumps({**cache, **fresh}), encoding="utf-8")
        except OSError:
            pass
    return out + [f"{len(quick)} quick pushes; {reds} reds a skipped step would have caught; {_saved(quick, full)}"]


def _saved(quick: List[dict], full: List[float]) -> str:
    if not quick:
        return "0 minutes saved"
    if not full:
        return "minutes saved unknown: no full push with a parity step logged yet"
    median = statistics.median(full)
    saved = sum(max(0.0, median - float(e.get("s") or 0)) for e in quick) / 60
    return f"{saved:.0f} minutes saved (median full push {median / 60:.1f} min over {len(full)})"
