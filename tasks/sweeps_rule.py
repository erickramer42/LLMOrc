"""A project's sweeps entry: the scheduled headless cleanup runs, the rules that skip one, and how a sweep branch's pull request opens."""

import re
from dataclasses import dataclass
from typing import Optional, Tuple

TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
ROOT_KEYS = {"client", "entries", "skip_if", "land", "branch_pattern", "base", "open_prs_at"}
ENTRY_KEYS = {"name", "skill", "prompt", "time", "budget_usd", "model", "effort"}
SKIP_KEYS = {"lock", "on_battery", "wait_minutes"}
WAIT_MINUTES = 90


@dataclass(frozen=True)
class Sweep:
    name: str
    prompt: str
    time: str
    budget_usd: float
    model: Optional[str] = None
    effort: Optional[str] = None


@dataclass(frozen=True)
class SkipRule:
    lock: Optional[str] = None
    on_battery: bool = False
    wait_minutes: int = WAIT_MINUTES


@dataclass(frozen=True)
class Sweeps:
    client: str
    entries: Tuple[Sweep, ...]
    skip: SkipRule = SkipRule()
    land: Tuple[str, ...] = ()
    branch_pattern: Optional[str] = None
    base: str = "origin/main"
    open_prs_at: Optional[str] = None


def _text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _entry(item, name: str) -> Sweep:
    why = (f"project {name!r}: each sweeps entry takes name, time (HH:MM), budget_usd (a positive number), exactly one of "
           "skill or prompt, and optional model and effort")
    if not isinstance(item, dict) or set(item) - ENTRY_KEYS:
        raise ValueError(why)
    if not _text(item.get("name")) or not isinstance(item.get("time"), str) or not TIME.fullmatch(item["time"]):
        raise ValueError(why)
    budget = item.get("budget_usd")
    if isinstance(budget, bool) or not isinstance(budget, (int, float)) or budget <= 0:
        raise ValueError(why)
    if ("skill" in item) == ("prompt" in item) or not _text(item.get("skill", item.get("prompt"))):
        raise ValueError(why)
    for key in ("model", "effort"):
        if key in item and not _text(item[key]):
            raise ValueError(why)
    prompt = item["prompt"] if "prompt" in item else "/" + item["skill"].strip().lstrip("/")
    return Sweep(item["name"].strip(), prompt, item["time"], float(budget), item.get("model"), item.get("effort"))


def _skip(value, name: str) -> SkipRule:
    why = (f"project {name!r}: sweeps.skip_if takes lock (a path), on_battery (true or false) and "
           "wait_minutes (a whole number of minutes, 0 or more)")
    if value is None:
        return SkipRule()
    if not isinstance(value, dict) or set(value) - SKIP_KEYS:
        raise ValueError(why)
    lock, battery, wait = value.get("lock"), value.get("on_battery", False), value.get("wait_minutes", WAIT_MINUTES)
    if lock is not None and not _text(lock):
        raise ValueError(why)
    if not isinstance(battery, bool) or isinstance(wait, bool) or not isinstance(wait, int) or wait < 0:
        raise ValueError(why)
    return SkipRule(lock, battery, wait)


def _land(value, name: str) -> Tuple[str, ...]:
    ok = isinstance(value, list) and all(_text(v) for v in value) and any("{branch}" in v for v in value)
    if not ok:
        raise ValueError(f"project {name!r}: sweeps.land takes a command as a list of strings naming "
                         "{branch}; {title} and {body_file} are also filled")
    return tuple(value)


def _pattern(value, name: str) -> str:
    try:
        if not _text(value):
            raise re.error("empty")
        re.compile(value)
    except re.error:
        raise ValueError(f"project {name!r}: sweeps.branch_pattern takes a regular expression matched against "
                         "a branch name without its remote") from None
    return value


def parse(entry, name: str) -> Optional[Sweeps]:
    """The project's sweeps block; ValueError names the fix."""
    if entry is None:
        return None
    if not isinstance(entry, dict) or set(entry) - ROOT_KEYS:
        raise ValueError(f"project {name!r}: sweeps takes {', '.join(sorted(ROOT_KEYS))}")
    client = entry.get("client")
    if not _text(client):
        raise ValueError(f"project {name!r}: sweeps.client takes the headless client's executable name or path")
    items = entry.get("entries")
    if not isinstance(items, list) or not items:
        raise ValueError(f"project {name!r}: sweeps.entries takes a non-empty list of sweeps")
    found = tuple(_entry(item, name) for item in items)
    if len({s.name for s in found}) != len(found):
        raise ValueError(f"project {name!r}: sweeps.entries names must differ")
    at = entry.get("open_prs_at")
    if at is not None and (not isinstance(at, str) or not TIME.fullmatch(at)):
        raise ValueError(f"project {name!r}: sweeps.open_prs_at takes HH:MM")
    base = entry.get("base", "origin/main")
    if not _text(base):
        raise ValueError(f"project {name!r}: sweeps.base takes a ref such as origin/main")
    land = _land(entry["land"], name) if "land" in entry else ()
    pattern = _pattern(entry["branch_pattern"], name) if "branch_pattern" in entry else None
    if bool(land) != bool(pattern):
        raise ValueError(f"project {name!r}: sweeps.land and sweeps.branch_pattern go together")
    if at and not land:
        raise ValueError(f"project {name!r}: sweeps.open_prs_at needs sweeps.land and sweeps.branch_pattern")
    return Sweeps(client.strip(), found, _skip(entry.get("skip_if"), name), land, pattern, base.strip(), at)
