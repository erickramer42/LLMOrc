"""A project's precheck.parity section: its checks, and the mode that warns for a week then blocks; no I/O."""

import re
from datetime import date, timedelta
from typing import Callable, List, NamedTuple, Optional, Tuple

KEYS = ("mode", "since", "warn_days", "min_pairs", "max_false_alarms", "steps", "paths", "queue", "src_env", "sync", "wsl", "build", "judge", "log",
        "ci_jobs", "jobs", "mutate_paths", "mutate_stop_after", "mutate_reuse")
REUSE_KEYS = ("no_code", "comments", "markers")
REQUIRED = ("mode", "paths", "queue", "src_env", "sync", "wsl", "build", "judge")
MODES = ("warn", "block", "auto")
STEPS = ("coverage", "mutate")
PLACE = re.compile(r"\{(\w+)\}")
BUILD_PLACES = ("ctest", "report", "jobs")
JUDGE_PLACES = ("base", "head", "report")
WARN_DAYS = 7
MIN_PAIRS = 10
MAX_FALSE_ALARMS = 1
COMPARED = "diff-coverage"
LOGGED = ("affected-suites", "diff-coverage", "mutate")


def problem(section) -> str:
    """Why a precheck.parity value cannot be used, or an empty string."""
    if not isinstance(section, dict):
        return "parity is an object"
    unknown = sorted(set(section) - set(KEYS))
    if unknown:
        return f"parity has {unknown[0]}; it takes {', '.join(KEYS)}"
    missing = [k for k in REQUIRED if k not in section]
    if missing:
        return f"parity lacks {', '.join(missing)}"
    if section["mode"] not in MODES:
        return f"parity.mode is one of {', '.join(MODES)}"
    if section["mode"] == "auto" and day(section.get("since")) is None:
        return "parity.mode auto needs parity.since, a date as YYYY-MM-DD"
    days = section.get("warn_days", WARN_DAYS)
    if isinstance(days, bool) or not isinstance(days, int) or days < 0:
        return "parity.warn_days is a whole number of days"
    for key, floor, text in (("min_pairs", 1, "a whole number, 1 or more"), ("max_false_alarms", 0, "a whole number, 0 or more")):
        value = section.get(key, floor)
        if isinstance(value, bool) or not isinstance(value, int) or value < floor:
            return f"parity.{key} is {text}"
    steps = section.get("steps", list(STEPS))
    if not isinstance(steps, list) or not steps or not set(steps) <= set(STEPS):
        return f"parity.steps is a list of {', '.join(STEPS)}"
    for key in ("paths", "sync", "wsl", "judge"):
        if not _strings(section[key]):
            return f"parity.{key} is a non-empty list of non-empty strings"
    for key in ("queue", "src_env", "build"):
        if not isinstance(section[key], str) or not section[key].strip():
            return f"parity.{key} is a non-empty string"
    if "log" in section and not (isinstance(section["log"], str) and section["log"].strip()):
        return "parity.log is a non-empty string"
    jobs = section.get("jobs", 1)
    if isinstance(jobs, bool) or not isinstance(jobs, int) or jobs < 1:
        return "parity.jobs is a whole number of build jobs, 1 or more"
    if "jobs" in section and "{jobs}" not in section["build"]:
        return "parity.jobs is set but parity.build has no {jobs} to take it, e.g. cmake --build build-cov -j {jobs}"
    if "mutate_paths" in section and not _strings(section["mutate_paths"]):
        return "parity.mutate_paths is a non-empty list of non-empty strings: the safety area, as regexes"
    stop = section.get("mutate_stop_after", 1)
    if isinstance(stop, bool) or not isinstance(stop, int) or stop < 1:
        return "parity.mutate_stop_after is a whole number of seconds, 1 or more: the time bound of the mutation run"
    ci = section.get("ci_jobs", {})
    if not isinstance(ci, dict) or not all(k in LOGGED and isinstance(v, str) and v for k, v in ci.items()):
        return f"parity.ci_jobs maps {', '.join(LOGGED)} to a CI job name"
    return (_place_problem(section) or _regex_problem("paths", section["paths"])
            or _regex_problem("mutate_paths", section.get("mutate_paths", [])) or _reuse_problem(section))


def _reuse_problem(section: dict) -> str:
    """mutate_reuse: no_code, the regexes of paths that hold no code; comments, of the C and C++ files whose
    comment-only change is no code; markers, of the lines the project's mutation scripts read."""
    if "mutate_reuse" not in section:
        return ""
    reuse = section["mutate_reuse"]
    if not isinstance(reuse, dict) or "no_code" not in reuse or not set(reuse) <= set(REUSE_KEYS):
        return "parity.mutate_reuse is an object with no_code and optionally comments and markers"
    for key in REUSE_KEYS:
        if key in reuse and not _strings(reuse[key]):
            return f"parity.mutate_reuse.{key} is a non-empty list of non-empty strings, as regexes"
        found = _regex_problem(f"mutate_reuse.{key}", reuse.get(key, []))
        if found:
            return found
    return ""


def _strings(value) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(v, str) and v.strip() for v in value)


def day(value) -> Optional[date]:
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _place_problem(section: dict) -> str:
    for key, known, words in (("build", BUILD_PLACES + ("main", "tree", "tmp"), [section["build"]]),
                              ("judge", JUDGE_PLACES, section["judge"])):
        bad = [p for w in words for p in PLACE.findall(w) if p not in known]
        if bad:
            return f"parity.{key} names {{{bad[0]}}}; its placeholders are {', '.join('{' + k + '}' for k in known)}"
    return ""


def _regex_problem(key: str, patterns: List[str]) -> str:
    for p in patterns:
        try:
            re.compile(p)
        except re.error as exc:
            return f"parity.{key} has a bad regex {p!r}: {exc}"
    return ""


class Evidence(NamedTuple):
    """The logged diff-coverage results read against CI's: compared pairs, local fails CI passed, a CI read that failed."""
    pairs: int
    false_alarms: int
    unread: bool


def decide(section: dict, today: date, evidence: Callable[[], Evidence]) -> Tuple[str, str]:
    """(warn or block, why). An auto mode warns until warn_days from `since`, then blocks only when the log holds
    min_pairs compared pairs with at most max_false_alarms false alarms and CI could be read; `evidence` is read
    only then."""
    if section["mode"] != "auto":
        return section["mode"], ""
    since = day(section["since"])
    assert since is not None
    end = since + timedelta(days=section.get("warn_days", WARN_DAYS))
    if today < end:
        return "warn", f"until {end}"
    found = evidence()
    need, allow = section.get("min_pairs", MIN_PAIRS), section.get("max_false_alarms", MAX_FALSE_ALARMS)
    counts = f"{found.pairs} compared {COMPARED} pairs (need {need}), {found.false_alarms} false alarms (allow {allow})"
    if found.unread:
        return "warn", f"CI could not be read, so the log is not trusted yet: {counts}"
    if found.pairs < need or found.false_alarms > allow:
        return "warn", f"the log does not yet back blocking: {counts}"
    return "block", counts


def generated_for(section: dict, mode: str) -> dict:
    """The generated section, failing when the parity mode blocks."""
    return {**section, "fail": True} if mode == "block" else section
