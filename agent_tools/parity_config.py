"""A project's precheck.parity section: its checks, and the mode that warns for a week then blocks; no I/O."""

import re
from datetime import date, timedelta
from typing import List, Optional

KEYS = ("mode", "since", "warn_days", "steps", "paths", "queue", "src_env", "sync", "wsl", "build", "judge", "log",
        "ci_jobs")
REQUIRED = ("mode", "paths", "queue", "src_env", "sync", "wsl", "build", "judge")
MODES = ("warn", "block", "auto")
STEPS = ("coverage", "mutate")
PLACE = re.compile(r"\{(\w+)\}")
BUILD_PLACES = ("ctest", "report")
JUDGE_PLACES = ("base", "head", "report")
WARN_DAYS = 7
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
    ci = section.get("ci_jobs", {})
    if not isinstance(ci, dict) or not all(k in LOGGED and isinstance(v, str) and v for k, v in ci.items()):
        return f"parity.ci_jobs maps {', '.join(LOGGED)} to a CI job name"
    return _place_problem(section) or _regex_problem(section["paths"])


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


def _regex_problem(patterns: List[str]) -> str:
    for p in patterns:
        try:
            re.compile(p)
        except re.error as exc:
            return f"parity.paths has a bad regex {p!r}: {exc}"
    return ""


def effective_mode(section: dict, today: date) -> str:
    """warn or block: an auto mode warns for warn_days from `since`, then blocks."""
    if section["mode"] != "auto":
        return section["mode"]
    since = day(section["since"])
    assert since is not None
    return "warn" if today < since + timedelta(days=section.get("warn_days", WARN_DAYS)) else "block"


def generated_for(section: dict, parity: Optional[dict], today: date) -> dict:
    """The generated section, failing when the parity mode blocks."""
    if not parity or effective_mode(parity, today) != "block":
        return section
    return {**section, "fail": True}
