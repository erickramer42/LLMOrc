"""A project's `dispatch` block in projects.json, checked."""

import json
import os
import re
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import NamedTuple, Optional, Tuple

from tasks import dispatch_iso, dispatch_paths, dispatch_quiet, dispatch_rerun, profile_pin
from tasks.board import records_dir
from tasks.projects import Project, ProjectError, load_project, projects_path

SIZES = ("S", "S-M", "M", "M-L", "L")
CORE_TOOLS = ("Read", "Edit", "Write", "Glob", "Grep", "Bash")
HELPER_TOOLS = ("TaskStop", "ToolSearch")
RERUN_NOTE = ("the push hook runs the failed tests CI named again with {command} and refuses the push while one still fails; "
              "a red job of another OS than this machine's is skipped with a line, so fix that one from its log")


class DispatchError(ValueError):
    """The dispatch block is missing or cannot be used; the message names the fix."""


class NoDispatch(DispatchError):
    """The project has no dispatch block, so it has no dispatcher."""


class Prepare(NamedTuple):
    command: Tuple[str, ...]
    skip_if: Tuple[str, ...] = ()
    timeout_min: int = 90
    watch: Tuple[str, ...] = ()
    canary_retry_min: int = 30


class Docs(NamedTuple):
    only: Tuple[str, ...]
    lint: Tuple[str, ...] = ()
    timeout_min: int = 5


class SafetyRead(NamedTuple):
    """dispatch.safety_read: the delta cold read of a safety pull request at each push (tasks/dispatch_safety_read.py)."""
    on: bool = False
    model: str = "opus"
    max_cost_usd: float = 5.0
    timeout_min: int = 30


class Fresh(NamedTuple):
    """dispatch.fresh_context: a job past `turns` assistant turns or `context_tokens` of context hands over to a fresh round
    (tasks/dispatch_pause.py), at most `max` times per item; 0 turns or tokens is that trigger off."""
    turns: int = 0
    context_tokens: int = 0
    max: int = 3


class Pool(NamedTuple):
    size: int
    build_dirs: Tuple[str, ...]
    key_files: Tuple[str, ...] = ()
    key_command: Tuple[str, ...] = ()


class PreRead(NamedTuple):
    """The dispatch block's pre_read: a read of each job pull request by `model` while its CI runs (dispatch_preread)."""
    on: bool = True
    model: str = "fable"
    max_cost_usd: float = 2.0
    timeout_min: int = 15


class HandRead(NamedTuple):
    """The dispatch block's hand_read: a headless read beside the coordinator's hand check, sealed until the coordinator's
    findings are recorded (tasks/dispatch_hand_read.py, M-86). The stop numbers are the entry's: 20 pull requests, 21 days,
    60 USD in all. `after_sample` (off by default) reads each non-safety draft once the stop has closed the sample, one
    read per head, marked outside the sample, under `max_cost_usd` and `weekly_cap_usd` in the last 7 days."""
    on: bool = False
    model: str = "opus"
    effort: str = "high"
    max_cost_usd: float = 4.0
    total_cap_usd: float = 60.0
    max_pulls: int = 20
    days: int = 21
    timeout_min: int = 20
    after_sample: bool = False
    weekly_cap_usd: float = 20.0


class Saver(NamedTuple):
    """dispatch.saver (absent: the saver is never on by itself and steps nothing down; ADR-0212): `weekly_share` turns the
    saver on by itself while the weekly usage window is at or over it (0: never by itself); `model` and `effort`, while it is on,
    replace the model and effort of a non-safety job pull request's pre-read and of its fix rounds ("": that one stays)."""
    weekly_share: float = 0.0
    model: str = ""
    effort: str = ""


class Pace(NamedTuple):
    """dispatch.pace (absent: the pace line shows while a current reading is kept and no step runs; tasks/dispatch_pace.py): `on` runs the steps against the
    plan line, `points` the plan's (time, share) points, straight between them (an even week when none falls in the window);
    `metering_until` and `metering_factor` a metering change inside the window: until that time each action counts `factor`
    against the windows; `target_usd` the project's weekly spend target that `dispatch pace` sets its spend against."""
    on: bool = False
    points: Tuple[Tuple[datetime, float], ...] = ()
    metering_until: Optional[datetime] = None
    metering_factor: float = 1.0
    target_usd: float = 0.0


APPROVED_READERS = ("opus",)


class HeadlessCheck(NamedTuple):
    """dispatch.headless_check (absent: off; M-89, ADR-0210): a clean read of `model` at a non-safety job pull request's
    head counts as its hand check, so the project's default arm hold (`dispatch.arm` hold) lifts for it. Of the first `first`
    pull requests it passes, one in `one_in` (by a hash of the pull request number) also waits for a person's hand check.
    Only `opus` is approved: M-89 scored it over the lines and `fable` under the all-defects line."""
    model: str
    one_in: int = 5
    first: int = 20


class LightStart(NamedTuple):
    """dispatch.light_start (absent: off; ADR-0216): one in `one_in` new jobs, by a hash of the item, starts without what the
    client's settings can take out of the first turn and no job uses (tasks/dispatch_light.py); the arm is in the job record."""
    one_in: int = 1


class MultiRead(NamedTuple):
    """dispatch.multi_read (absent: off; ADR-0219): one in `one_in` new jobs, by a hash of the item, has the one-call search and
    read command named in its brief and a hint after four single search or read turns in a row (tasks/dispatch_multi_read.py);
    the arm is in the job record."""
    one_in: int = 1


class JobLookup(NamedTuple):
    """dispatch.job_lookup (absent: off; ADR-0220): one in `one_in` new jobs, by a hash of the item, has the files and symbols
    its item names looked up at its base commit and listed in its brief (tasks/dispatch_job_lookup.py); the arm is in the job record."""
    one_in: int = 1


class FoldAreas(NamedTuple):
    """dispatch.fold_areas: batches of different areas close as one pull request, at most `parts` batches and `files`
    changed files, each ready to close within `window_min` minutes of the first (ADR-0189)."""
    parts: int = 3
    files: int = 20
    window_min: int = 60


class Config(NamedTuple):
    project: str
    repo: Path
    github: str
    state_dir: Path
    worktree_root: Path
    client: str = ""
    max_jobs: int = 2
    lane_name: str = "dispatch"
    trunk: str = "main"
    min_free_gb: float = 0.0
    allowed_tools: Tuple[str, ...] = ()
    budgets: Tuple[Tuple[str, float], ...] = ()
    prices: Tuple[Tuple[str, Tuple[Tuple[str, float], ...]], ...] = ()
    fix_rounds: int = 2
    resume_max: int = 2
    round_cap: int = 3
    branch_keep_days: int = 7
    max_open: int = 4
    batch_max: int = 1
    batch_age_h: int = 4
    per_area: int = 1
    area_limits: Tuple[Tuple[str, int], ...] = ()
    fold_parts: int = 3
    fold_files: int = 20
    fold_areas: Optional[FoldAreas] = None
    deny_file: Optional[Path] = None
    report_to: Optional[str] = None
    role_env: Optional[str] = None
    safety_globs: Tuple[str, ...] = ()
    safety_label: Optional[str] = None
    report_lines: int = 6
    coordinated: bool = False
    settings_flag: str = ""
    mcp_flag: Optional[str] = None
    projects_file: Path = Path("projects.json")
    arm: str = "auto"
    merge_method: str = "merge"
    owner: Optional[str] = None
    cold_wait_min: int = 120
    lean_after_min: Optional[int] = None
    state_env: Tuple[Tuple[str, str], ...] = ()
    wait_gpu: bool = False
    quiet_hours: Tuple[dispatch_quiet.Window, ...] = ()
    task_note: Optional[Tuple[str, datetime]] = None
    pause_fill: bool = False
    prepare: Optional[Prepare] = None
    done_when: bool = False
    max_size: Optional[str] = None
    fix_models: Tuple[str, ...] = ()
    fix_step_from: int = 2
    rerun: Tuple[str, ...] = ()
    rerun_cwd: str = ""
    docs: Optional[Docs] = None
    area_trees: bool = False
    warm_pool: Optional[Pool] = None
    run_in: Optional[dispatch_iso.RunIn] = None
    checked_writes: dispatch_paths.Policy = dispatch_paths.Policy()
    safety_read: Optional[SafetyRead] = None
    state_table: str = ""
    state_table_body: bool = False
    pre_read: Optional[PreRead] = None
    web_guard: bool = False
    fix_stale: bool = False
    red_past_cap: bool = False
    one_list: bool = False
    light_start: Optional[LightStart] = None
    multi_read: Optional[MultiRead] = None
    job_lookup: Optional[JobLookup] = None
    end_at_push: bool = False
    premise_check: bool = False
    cost_pause: bool = False
    fresh_context: Optional[Fresh] = None
    tools: Tuple[str, ...] = ()
    usage_hold: float = 0.90
    usage_holds: Tuple[Tuple[str, float], ...] = ()
    hand_read: Optional[HandRead] = None
    headless_check: Optional[HeadlessCheck] = None
    release: str = ""
    saver: Optional[Saver] = None
    pace: Pace = Pace()

    def budget(self, key: str) -> Optional[float]:
        return dict(self.budgets).get(key)

    def usage_share(self, kind: str) -> float:
        """The share of a usage window kind (as the client adapter names it) at or over which no new job starts: its own
        entry in `usage_holds`, else `usage_hold`; 0 is that window's hold off."""
        return dict(self.usage_holds).get(kind, self.usage_hold)

    def job_tools(self) -> Tuple[str, ...]:
        """The built-in tools a job loads (ADR-0198): `tools` when set, else CORE_TOOLS and each tool `allowed_tools`
        names (the permissions still refuse what it does not allow), with the helpers TaskStop and ToolSearch, which need
        no permission, after either."""
        named = tuple(_tool_name(t) for t in self.allowed_tools if not t.startswith("mcp__"))
        return tuple(dict.fromkeys((*(self.tools or (*CORE_TOOLS, *named)), *HELPER_TOOLS)))

    def areas(self) -> dict:
        """The jobs one area may hold at once: `{"default": n, "<area>": m, ...}`, as the queue plan takes it."""
        return {"default": self.per_area, **dict(self.area_limits)}

    def rerun_lead(self) -> list:
        """The fix brief's line that names the push gate (tasks/dispatch_rerun.py), when the project has a rerun command."""
        where = f" (from {self.rerun_cwd}/)" if self.rerun_cwd else ""
        return [RERUN_NOTE.format(command=" ".join(self.rerun) + where)] if self.rerun else []

    def stepped(self, model: str) -> str:
        """The model one step up `fix_models` from this one, an entry being a lower-case part of its name; the model itself
        when it is the last entry or none."""
        name = (model or "").lower()
        return next((self.fix_models[i + 1] for i, step in enumerate(self.fix_models[:-1]) if step in name), model)


def _client(entry: dict, name: str) -> str:
    value = entry.get("client")
    if not isinstance(value, str) or not value.strip() or re.search(r"\s", value):
        raise DispatchError(f"project {name!r}: dispatch.client takes the headless client's executable name or path")
    return value


def _flag(entry: dict, key: str, name: str, needed: bool = True) -> str:
    value = entry.get(key, "")
    if not isinstance(value, str) or (needed and not value.strip()) or re.search(r"\s", value) or (value and not value.startswith("-")):
        raise DispatchError(f"project {name!r}: dispatch.{key} takes the client's command-line flag, such as --name")
    return value


def _fold_areas(value: object, name: str) -> Optional[FoldAreas]:
    """dispatch.fold_areas: None when the key is absent (off), else the caps of an object whose keys are parts, files and
    window_min, each a whole number of 1 or more and each optional."""
    if value is None:
        return None
    defaults = FoldAreas()._asdict()
    if not isinstance(value, dict) or set(value) - set(defaults) \
            or any(isinstance(v, bool) or not isinstance(v, int) or v < 1 for v in value.values()):
        raise DispatchError(f"project {name!r}: dispatch.fold_areas takes an object with optional parts, files and window_min, each a "
                            f"whole number, 1 or more (defaults {defaults['parts']}, {defaults['files']} and {defaults['window_min']})")
    return FoldAreas(**{**defaults, **value})


def _count(entry: dict, key: str, default: int, name: str) -> int:
    value = entry.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise DispatchError(f"project {name!r}: dispatch.{key} takes a whole number, 1 or more (default {default})")
    return value


def _per_area(entry: dict, name: str) -> Tuple[int, Tuple[Tuple[str, int], ...]]:
    """`per_area` as a whole number, or an object `{"default": n, "<area>": m}` giving some areas their own number."""
    value = entry.get("per_area", 1)
    if not isinstance(value, dict):
        return _count(entry, "per_area", 1, name), ()
    area = re.compile(r"[a-z0-9][a-z0-9_-]*")
    for key, number in value.items():
        if not area.fullmatch(key) or isinstance(number, bool) or not isinstance(number, int) or number < 1:
            raise DispatchError(f"project {name!r}: dispatch.per_area takes a whole number, 1 or more (default 1), or an object "
                                f"{{\"default\": n, \"<area>\": n}} of such numbers, not {key!r}: {number!r}")
    return value.get("default", 1), tuple(sorted((k, v) for k, v in value.items() if k != "default"))


def _word(entry: dict, key: str, default: str, name: str, pattern: str = r"[a-z][a-z0-9-]*") -> str:
    value = entry.get(key, default)
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise DispatchError(f"project {name!r}: dispatch.{key} takes one word of lower-case letters, digits and "
                            f"hyphens, not {value!r}")
    return value


def _budgets(value, name: str) -> Tuple[Tuple[str, float], ...]:
    keys = ("max_tokens", "max_wall_min", "max_cost_usd", "stall_min", "max_tool_min", "max_tool_wait_min")
    if value is None:
        return ()
    if (not isinstance(value, dict) or set(value) - set(keys)
            or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 for v in value.values())):
        raise DispatchError(f"project {name!r}: dispatch.budgets takes numbers above 0 for {', '.join(keys)}")
    return tuple(sorted((k, float(v)) for k, v in value.items()))


def _prices(value, name: str) -> Tuple[Tuple[str, Tuple[Tuple[str, float], ...]], ...]:
    kinds = ("input", "output", "cache_read", "cache_creation")
    if value is None:
        return ()
    if (not isinstance(value, dict) or not all(isinstance(t, dict) and t and not set(t) - set(kinds) and all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 for v in t.values())
            for t in value.values())):
        raise DispatchError(f"project {name!r}: dispatch.prices maps a model class to its USD per million "
                            f"tokens for {', '.join(kinds)}")
    return tuple((k.lower(), tuple(sorted((a, float(b)) for a, b in t.items()))) for k, t in value.items())


def _tools(value, name: str) -> Tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(t, str) and t.strip() for t in value):
        raise DispatchError(f"project {name!r}: dispatch.allowed_tools takes a list of tool patterns")
    return tuple(value)


def _tool_name(pattern: str) -> str:
    """The tool a permission pattern names: Bash for `Bash(git:*)`."""
    return pattern.split("(", 1)[0].strip()


def _job_tools(value, allowed: Tuple[str, ...], name: str) -> Tuple[str, ...]:
    """dispatch.tools: the built-in tool names a job loads, each tool `allowed_tools` names among them."""
    if value is None:
        return ()
    if not isinstance(value, list) or not value or not all(isinstance(t, str) and re.fullmatch(r"[A-Za-z]\w*", t) for t in value):
        raise DispatchError(f"project {name!r}: dispatch.tools takes a list of built-in tool names, such as Bash and Read")
    missing = [t for t in dict.fromkeys(_tool_name(a) for a in allowed if not a.startswith("mcp__")) if t not in value]
    if missing:
        raise DispatchError(f"project {name!r}: dispatch.tools leaves out {', '.join(missing)}, which allowed_tools names: "
                            "add it to tools or drop it from allowed_tools")
    return tuple(dict.fromkeys(value))


def _path(entry: dict, key: str, base: Path, name: str, default: Optional[Path] = None) -> Path:
    value = entry.get(key)
    if value is None and default is not None:
        return default
    if not isinstance(value, str) or not value.strip():
        raise DispatchError(f"project {name!r}: dispatch.{key} takes a path, relative to the projects file or absolute")
    return (base / Path(value).expanduser()).resolve()


def _free(entry: dict, name: str) -> float:
    value = entry.get("min_free_gb", 0)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise DispatchError(f"project {name!r}: dispatch.min_free_gb takes a number, 0 or more")
    return float(value)


def _gpu(entry: dict, name: str) -> bool:
    value = entry.get("wait_gpu", False)
    if not isinstance(value, bool):
        raise DispatchError(f"project {name!r}: dispatch.wait_gpu takes true (a start waits while an Ollama model is loaded) or false (the default)")
    return value


def _quiet(value, name: str) -> Tuple[dispatch_quiet.Window, ...]:
    if value is None:
        return ()
    fix = (f"project {name!r}: dispatch.quiet_hours takes a list of local windows written \"HH:MM-HH:MM\" on a 24-hour clock, "
           "such as [\"23:00-04:00\"] (an end before the start crosses midnight; the two times differ)")
    if not isinstance(value, list):
        raise DispatchError(fix)
    out = []
    for item in value:
        window = dispatch_quiet.parse_one(item)
        if window is None:
            raise DispatchError(f"{fix}; {item!r} is not one")
        out.append(window)
    return tuple(out)


def _pause(entry: dict, name: str) -> bool:
    value = entry.get("pause_fill", False)
    if not isinstance(value, bool):
        raise DispatchError(f"project {name!r}: dispatch.pause_fill takes true (the webhook, a job's exit and the scheduled task start no fill; "
                            "a hand `dispatch fill` still does) or false (the default)")
    return value


def _share(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1


def _usage_fix(name: str) -> str:
    return (f"project {name!r}: dispatch.usage_hold takes a share of the client's usage window from 0 to 1 (default 0.9) for every "
            "window, or an object with a share for each window kind the client reports and `default` for the rest "
            '(`{"seven_day": 0.97, "default": 0.9}`): over it fill starts no new job until the window resets, except an item '
            "tagged urgent; 0 turns that window's hold off")


def _usage(entry: dict, name: str) -> float:
    """The share every usage window without one of its own holds at: dispatch.usage_hold as a number, or its `default`."""
    value = entry.get("usage_hold", 0.90)
    if isinstance(value, dict):
        _usage_windows(entry, name)
        value = value.get("default", 0.90)
    if not _share(value):
        raise DispatchError(_usage_fix(name))
    return float(value)


def _usage_windows(entry: dict, name: str) -> Tuple[Tuple[str, float], ...]:
    """The shares of the window kinds dispatch.usage_hold names in an object (every key but `default`); none for a number."""
    value = entry.get("usage_hold", 0.90)
    if not isinstance(value, dict):
        return ()
    bad = [k for k, v in value.items() if not isinstance(k, str) or not k or not _share(v)]
    if bad:
        raise DispatchError(f"{_usage_fix(name)}; {', '.join(repr(k) for k in bad)}: each takes a share from 0 to 1 "
                            "(a window kind as the client reports it, or default)")
    return tuple((k, float(v)) for k, v in sorted(value.items()) if k != "default")


def _red_past_cap(entry: dict, name: str) -> bool:
    value = entry.get("red_past_cap", False)
    if not isinstance(value, bool):
        raise DispatchError(f"project {name!r}: dispatch.red_past_cap takes true (a non-safety draft past the round cap that is red on CI alone "
                            "gets one more round, its brief naming the failing jobs and log lines; a second red tells the coordinator) "
                            "or false (the default)")
    return value


def _one_list(entry: dict, name: str) -> bool:
    value = entry.get("one_list", False)
    if not isinstance(value, bool):
        raise DispatchError(f"project {name!r}: dispatch.one_list takes true (one list of every read's findings per head, a fix round "
                            "started from it once every read due at the head has ended; red CI and a conflict carry it) or false "
                            "(the default)")
    return value


def _light_start(value, name: str) -> Optional[LightStart]:
    """The light_start key; None when it is absent or null."""
    if value is None:
        return None
    one_in = value.get("one_in", 1) if isinstance(value, dict) else None
    if (not isinstance(value, dict) or set(value) - set(LightStart._fields) or not isinstance(one_in, int) or isinstance(one_in, bool)
            or one_in < 1):
        raise DispatchError(f"project {name!r}: dispatch.light_start takes {{\"one_in\": <whole number over 0, default 1>}} (one in "
                            "that many new jobs, by a hash of the item, starts light, the arm in the job record) or null (the default: "
                            "off)")
    return LightStart(one_in)


def _multi_read(value, name: str) -> Optional[MultiRead]:
    """The multi_read key; None when it is absent or null."""
    if value is None:
        return None
    one_in = value.get("one_in", 1) if isinstance(value, dict) else None
    if (not isinstance(value, dict) or set(value) - set(MultiRead._fields) or not isinstance(one_in, int) or isinstance(one_in, bool)
            or one_in < 1):
        raise DispatchError(f"project {name!r}: dispatch.multi_read takes {{\"one_in\": <whole number over 0, default 1>}} (one in "
                            "that many new jobs, by a hash of the item, gets the one-call search and read command in its brief and "
                            "the hint, the arm in the job record) or null (the default: off)")
    return MultiRead(one_in)


def _job_lookup(value, name: str) -> Optional[JobLookup]:
    """The job_lookup key; None when it is absent or null."""
    if value is None:
        return None
    one_in = value.get("one_in", 1) if isinstance(value, dict) else None
    if (not isinstance(value, dict) or set(value) - set(JobLookup._fields) or not isinstance(one_in, int) or isinstance(one_in, bool)
            or one_in < 1):
        raise DispatchError(f"project {name!r}: dispatch.job_lookup takes {{\"one_in\": <whole number over 0, default 1>}} (one in "
                            "that many new jobs, by a hash of the item, gets the files and symbols its item names looked up in its "
                            "brief, the arm in the job record) or null (the default: off)")
    return JobLookup(one_in)


def _end_at_push(entry: dict, name: str) -> bool:
    value = entry.get("end_at_push", False)
    if not isinstance(value, bool):
        raise DispatchError(f"project {name!r}: dispatch.end_at_push takes true (a job ends its turn at its push and never "
                            "waits on CI; the webhook or the scheduled pass settles its head, and red starts a fix round) or "
                            "false (the default: the job waits on CI with ci-wait --block)")
    return value


def _premise(entry: dict, name: str) -> bool:
    value = entry.get("premise_check", False)
    if not isinstance(value, bool):
        raise DispatchError(f"project {name!r}: dispatch.premise_check takes true (before its first round a queued item is checked against "
                            "the trunk, its blockers and the open pull requests' files, and held with the reason in `plan` and `status` "
                            "on a hit or on a check that could not be read) or false (the default, also when the key is absent)")
    return value


def _cost_pause(entry: dict, name: str) -> bool:
    value = entry.get("cost_pause", False)
    if not isinstance(value, bool):
        raise DispatchError(f"project {name!r}: dispatch.cost_pause takes true (a job at 80 percent of max_cost_usd by the estimated spend is "
                            "told once to commit, push, open its draft pull request when none is open and end on a `RESUME:` line) or false "
                            "(the default, also when the key is absent)")
    return value


def _fresh(value: object, name: str) -> Optional[Fresh]:
    """dispatch.fresh_context: absent is off; else `turns` and/or `context_tokens` (whole numbers above 0) and `max` (a whole
    number above 0, default 3), at least one of the first two."""
    if value is None:
        return None
    whole = (lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0)
    if (not isinstance(value, dict) or set(value) - set(Fresh._fields) or not ({"turns", "context_tokens"} & set(value))
            or any(not whole(v) for v in value.values())):
        raise DispatchError(f"project {name!r}: dispatch.fresh_context takes \"turns\" (a job past that many assistant turns) and/or "
                            "\"context_tokens\" (past that context size), whole numbers above 0, and optionally \"max\" (a whole number "
                            "above 0, default 3: the fresh rounds one item gets); such a job commits, pushes, says what is done and left "
                            "and goes on in a fresh round that is no fix round. Absent, the key is off")
    return Fresh(value.get("turns", 0), value.get("context_tokens", 0), value.get("max", 3))


def _stale(entry: dict, name: str) -> bool:
    value = entry.get("fix_stale", False)
    if not isinstance(value, bool):
        raise DispatchError(f"project {name!r}: dispatch.fix_stale takes true (pr-watch starts one fix round for a non-safety pull request "
                            "that waited an hour on its author or a hold with no job, lane or running check, and tells the coordinator "
                            "the rest) or false (the default)")
    return value


def _areas(entry: dict, name: str) -> bool:
    value = entry.get("area_trees", False)
    if not isinstance(value, bool):
        raise DispatchError(f"project {name!r}: dispatch.area_trees takes true (a task job of an area starts in the area's kept "
                            "worktree, its build files kept) or false (the default: a fresh worktree per job)")
    return value


def _web(entry: dict, name: str) -> bool:
    value = entry.get("web_guard", False)
    if not isinstance(value, bool):
        raise DispatchError(f"project {name!r}: dispatch.web_guard takes true (once a job's session used WebSearch or WebFetch, "
                            "no shell command sends data out, and its pull request's hand-check packet and pre-read say it "
                            "used the web, with flags from the diff; ADR-0196) or false (the default)")
    return value


def _rel(value) -> bool:
    return isinstance(value, str) and bool(value.strip()) and not Path(value).anchor and ".." not in Path(value).parts


def _pool(value, name: str) -> Optional[Pool]:
    problem = (f"project {name!r}: dispatch.warm_pool takes {{\"size\": <whole number, 1 or more>, \"build_dirs\": [<build folders in the "
               "worktree>], \"key_files\": [<files whose contents key a build folder>] (optional), \"key_command\": [<program>, "
               "<argument>...] (optional: its output joins the key, {main} names the main checkout)}")
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {"size", "build_dirs", "key_files", "key_command"}:
        raise DispatchError(problem)
    size, dirs, files, command = value.get("size"), value.get("build_dirs"), value.get("key_files", []), value.get("key_command", [])
    if isinstance(size, bool) or not isinstance(size, int) or size < 1:
        raise DispatchError(problem)
    if not (isinstance(dirs, list) and dirs and all(_rel(d) for d in dirs) and isinstance(files, list) and all(_rel(f) for f in files)):
        raise DispatchError(problem)
    if not (isinstance(command, list) and all(isinstance(w, str) and w for w in command)):
        raise DispatchError(problem)
    return Pool(size, tuple(dirs), tuple(files), tuple(command))


def _system_program(program: str, system: Optional[Path] = None) -> Optional[Path]:
    """The file in Windows' System32 folder that a bare program name starts, which the OS finds ahead of PATH; None for a name with a
    folder in it, off Windows (when `system` is not given) or when System32 holds no such file."""
    if re.search(r"[\\/:]", program):
        return None
    if system is None:
        if os.name != "nt":
            return None
        system = Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32"
    for file in ((program,) if "." in program else (program + ".exe", program + ".com")):
        if (system / file).is_file():
            return system / file
    return None


def _prepare(value, name: str) -> Optional[Prepare]:
    problem = (f"project {name!r}: dispatch.prepare takes {{\"command\": [<program>, <argument>...] (the placeholders {{tree}} and {{main}} "
               "name the job's worktree and the main checkout), \"skip_if\": [<paths in the worktree>] (optional: any that exists means "
               "the build tree is there and is reused), \"timeout_min\": <whole minutes> (optional, default 90), \"watch\": [<paths at the trunk>] "
               "(optional: files or folders whose change runs the prepare canary again), \"canary_retry_min\": <whole minutes, at least 5> "
               "(optional, default 30: a failed canary runs again that long after it ended)}")
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {"command", "skip_if", "timeout_min", "watch", "canary_retry_min"}:
        raise DispatchError(problem)
    command, skip, minutes, watch = value.get("command"), value.get("skip_if", []), value.get("timeout_min", 90), value.get("watch", [])
    if not (isinstance(command, list) and command and all(isinstance(w, str) and w for w in command)):
        raise DispatchError(problem)
    shadow = _system_program(command[0])
    if shadow:
        raise DispatchError(f"project {name!r}: dispatch.prepare command starts with the bare name {command[0]!r}, which Windows resolves to "
                            f"{shadow} before it looks on PATH (bash.exe there is WSL, not Git Bash): give the program's full path")
    if not all(isinstance(paths, list) and all(isinstance(w, str) and w.strip() and not Path(w).anchor and ".." not in Path(w).parts
                                                for w in paths) for paths in (skip, watch)):
        raise DispatchError(problem)
    retry = value.get("canary_retry_min", 30)
    if any(isinstance(m, bool) or not isinstance(m, int) or m < low for m, low in ((minutes, 1), (retry, 5))):
        raise DispatchError(problem)
    return Prepare(tuple(command), tuple(skip), minutes, tuple(watch), retry)


def _docs(value, name: str) -> Optional[Docs]:
    problem = (f"project {name!r}: dispatch.docs takes {{\"only\": [<program>, <argument>...] (the project's docs-only rule, run in the job's "
               "worktree with {base} and {head} filled; it prints a line docs_only=true when the diff is docs alone), \"lint\": "
               "[<program>, <argument>...] (optional: the docs lint the job's brief names), \"timeout_min\": <whole minutes> (optional, default 5)}")
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {"only", "lint", "timeout_min"}:
        raise DispatchError(problem)
    only, lint, minutes = value.get("only"), value.get("lint", []), value.get("timeout_min", 5)
    words = (lambda v: isinstance(v, list) and all(isinstance(w, str) and w for w in v))
    if not (words(only) and only and words(lint)) or isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 1:
        raise DispatchError(problem)
    return Docs(tuple(only), tuple(lint), minutes)


def _note(value, name: str) -> Optional[Tuple[str, datetime]]:
    problem = (f"project {name!r}: dispatch.task_note takes {{\"text\": <a line for each job's brief>, "
               "\"until\": <an ISO date and time, local when it has no offset>}}")
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"text", "until"} or not isinstance(value["text"], str) or not value["text"].strip():
        raise DispatchError(problem)
    try:
        until = datetime.fromisoformat(str(value["until"]))
    except ValueError:
        raise DispatchError(problem) from None
    return value["text"].strip(), until if until.tzinfo else until.astimezone()


def _models(value, name: str) -> Tuple[str, ...]:
    """The fix_models list: each fix round after a pull request's first runs on the model one step up from the round before."""
    if value is None:
        return ()
    if (not isinstance(value, list) or len(value) < 2 or len(set(value)) != len(value)
            or not all(isinstance(m, str) and re.fullmatch(r"[a-z][a-z0-9.-]*", m) for m in value)):
        raise DispatchError(f"project {name!r}: dispatch.fix_models takes a list of two or more model names, weakest first, such as "
                            "[\"sonnet\", \"opus\"]: a fix round after the first runs on the one after its job's")
    return tuple(value)


def _pre_read(value, name: str) -> Optional[PreRead]:
    problem = (f"project {name!r}: dispatch.pre_read takes {{\"on\": true or false, \"model\": <the client's model name, default "
               "fable>, \"max_cost_usd\": <a number over 0 a read may spend, default 2>, \"timeout_min\": <whole minutes, default 15>}}")
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - set(PreRead._fields):
        raise DispatchError(problem)
    got = PreRead(**value)
    cost, minutes = got.max_cost_usd, got.timeout_min
    if (not isinstance(got.on, bool) or not isinstance(got.model, str) or not re.fullmatch(r"[a-z][a-z0-9.-]*", got.model)
            or isinstance(cost, bool) or not isinstance(cost, (int, float)) or cost <= 0
            or isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 1):
        raise DispatchError(problem)
    return got._replace(max_cost_usd=float(cost))


def _saver(value, name: str) -> Optional[Saver]:
    """The saver block, checked; None when it is absent."""
    if value is None:
        return None
    problem = (f"project {name!r}: dispatch.saver takes {{\"weekly_share\": <0 to 1: the weekly usage window's share that turns the "
               "saver on by itself, default 0 (never)>, \"model\": <the client's model name that replaces a non-safety pre-read's "
               "and fix round's while it is on>, \"effort\": <the effort that replaces a fix round's and a pre-read's while it is on>}")
    if not isinstance(value, dict) or set(value) - set(Saver._fields):
        raise DispatchError(problem)
    got = Saver(**value)
    word = (lambda v: isinstance(v, str) and (v == "" or re.fullmatch(r"[a-z][a-z0-9.-]*", v)))
    if not _share(got.weekly_share) or not word(got.model) or not word(got.effort):
        raise DispatchError(problem)
    return got._replace(weekly_share=float(got.weekly_share))


def _when(value: object) -> Optional[datetime]:
    try:
        at = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return at if at.tzinfo else at.astimezone()


def _pace(value, name: str) -> Pace:
    """The pace block, checked; the default (off, an even line, no metering change, no target) when it is absent."""
    if value is None:
        return Pace()
    problem = (f"project {name!r}: dispatch.pace takes {{\"on\": true or false (default false), \"points\": [[<ISO time, local "
               "when it has no offset>, <share 0 to 1>], ...], \"metering\": {\"until\": <ISO time>, \"factor\": <over 0 to 1: what "
               "each action counts until then>}, \"target_usd\": <the weekly spend target, 0 or more>}")
    if not isinstance(value, dict) or set(value) - {"on", "points", "metering", "target_usd"}:
        raise DispatchError(problem)
    points, meter, target = value.get("points") or [], value.get("metering"), value.get("target_usd", 0)
    if (not isinstance(value.get("on", False), bool) or not isinstance(points, list)
            or not all(isinstance(p, list) and len(p) == 2 and _when(p[0]) and _share(p[1]) for p in points)
            or isinstance(target, bool) or not isinstance(target, (int, float)) or target < 0):
        raise DispatchError(problem)
    until, factor = None, 1.0
    if meter is not None:
        if not isinstance(meter, dict) or set(meter) != {"until", "factor"} or not _when(meter["until"]) \
                or isinstance(meter["factor"], bool) or not isinstance(meter["factor"], (int, float)) or not 0 < meter["factor"] <= 1:
            raise DispatchError(problem)
        until, factor = _when(meter["until"]), float(meter["factor"])
    return Pace(value.get("on", False), tuple(sorted((_when(t), float(s)) for t, s in points)), until, factor, float(target))


def _hand_read(value, name: str) -> Optional[HandRead]:
    """The hand_read block, checked; None when it is absent (no read, and the commands refuse)."""
    problem = (f"project {name!r}: dispatch.hand_read takes {{\"on\": true or false (default false), \"model\": <the client's model "
               "name, default opus>, \"effort\": <default high>, \"max_cost_usd\": <a number over 0 one read may spend, default 4>, "
               "\"total_cap_usd\": <a number over 0 all reads may spend, default 60>, \"max_pulls\": <whole number over 0, default 20>, "
               "\"days\": <whole number over 0, default 21>, \"timeout_min\": <whole minutes, default 20>, \"after_sample\": <true or "
               "false (default false): read each non-safety draft past the sample, outside it>, \"weekly_cap_usd\": <a number "
               "over 0 the reads past the sample may spend in 7 days, default 20>}")
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - set(HandRead._fields):
        raise DispatchError(problem)
    got = HandRead(**value)
    number = (lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0)
    whole = (lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0)
    word = (lambda v: isinstance(v, str) and re.fullmatch(r"[a-z][a-z0-9.-]*", v))
    if (not isinstance(got.on, bool) or not word(got.model) or not word(got.effort) or not number(got.max_cost_usd)
            or not number(got.total_cap_usd) or not whole(got.max_pulls) or not whole(got.days) or not whole(got.timeout_min)
            or not isinstance(got.after_sample, bool) or not number(got.weekly_cap_usd)):
        raise DispatchError(problem)
    if got.weekly_cap_usd < got.max_cost_usd:
        raise DispatchError(f"project {name!r}: dispatch.hand_read.weekly_cap_usd ({got.weekly_cap_usd}) is under max_cost_usd "
                            f"({got.max_cost_usd}): no read past the sample could ever start")
    return got._replace(max_cost_usd=float(got.max_cost_usd), total_cap_usd=float(got.total_cap_usd),
                        weekly_cap_usd=float(got.weekly_cap_usd))


def _headless_check(value, hand: Optional[HandRead], arm: str, name: str) -> Optional[HeadlessCheck]:
    """The headless_check key, checked against the hand_read block that makes its reads and the arm hold it lifts; None when
    it is absent."""
    problem = (f"project {name!r}: dispatch.headless_check takes {{\"model\": <{', '.join(APPROVED_READERS)}>, \"one_in\": <whole "
               "number over 0, default 5>, \"first\": <whole number over 0, default 20>}: M-89 approved only the models named")
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - set(HeadlessCheck._fields) or "model" not in value:
        raise DispatchError(problem)
    got = HeadlessCheck(**value)
    whole = (lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0)
    if got.model not in APPROVED_READERS or not whole(got.one_in) or not whole(got.first):
        raise DispatchError(problem)
    if hand is None or hand.model != got.model:
        raise DispatchError(f"project {name!r}: dispatch.headless_check names {got.model!r}, and the reads are made by "
                            f"dispatch.hand_read's model ({hand.model if hand else 'no hand_read block'})")
    if arm != "hold":
        raise DispatchError(f"project {name!r}: dispatch.headless_check lifts the arm hold, and dispatch.arm is {arm}, so it has no "
                            "hand check to take over")
    return got


def _rerun(value, name: str) -> Tuple[Tuple[str, ...], str]:
    """(command, cwd) of the rerun gate: a fix round's push gate runs the command with the failed tests CI named appended,
    each as one argument, from the folder cwd names under the worktree's root (the root itself when empty). The value is
    the command as a list of words, or `{"command": [...], "cwd": "<folder>"}`."""
    if value is None:
        return (), ""
    command, cwd = (value.get("command"), value.get("cwd", "")) if isinstance(value, dict) else (value, "")
    parts = PurePosixPath(cwd).parts if isinstance(cwd, str) else ()
    if (isinstance(value, dict) and set(value) - {"command", "cwd"}) or not isinstance(cwd, str) \
            or cwd.startswith(("/", "\\")) or ":" in cwd or ".." in parts or "\\" in cwd \
            or not isinstance(command, list) or not command or not all(isinstance(x, str) and x.strip() for x in command):
        raise DispatchError(f"project {name!r}: dispatch.rerun takes a command as a list of words, such as "
                            "[\"python\", \"-m\", \"unittest\"], or {\"command\": [...], \"cwd\": \"tests\"} with cwd a folder "
                            "under the worktree's root: a fix round's push hook runs it on the failed tests CI named")
    return tuple(command), cwd.strip("/")


def _state_table(value, name: str) -> Tuple[str, bool]:
    """Where a safety task writes its state table (ADR-0187): (the folder in the repository, False) for `{"dir": "<folder>"}`,
    ("", True) for `{"in": "body"}`, the pull request body file; ("", False), no step and no gate, when unset."""
    if value is None:
        return "", False
    if value == {"in": "body"}:
        return "", True
    folder = value.get("dir") if isinstance(value, dict) else None
    parts = PurePosixPath(folder).parts if isinstance(folder, str) else ()
    if not isinstance(value, dict) or set(value) != {"dir"} or not isinstance(folder, str) or not folder.strip("/") \
            or folder.startswith(("/", "\\")) or ":" in folder or ".." in parts or "\\" in folder or " " in folder:
        raise DispatchError(f"project {name!r}: dispatch.state_table takes {{\"in\": \"body\"}}, the table in the pull "
                            "request body, or {\"dir\": \"<folder in the repository>\"}, such as {\"dir\": "
                            "\"docs/state-tables\"}: a safety task writes its state table there before it codes")
    return folder.strip("/"), False


RELEASE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _release(value, name: str) -> str:
    """dispatch.release: the project's current release, whose jobs (a roadmap item tagged `release:<name>`) take the
    machine's next free build slot and test place first; empty when unset."""
    if value is None:
        return ""
    if not isinstance(value, str) or not RELEASE_NAME.fullmatch(value):
        raise DispatchError(f"project {name!r}: dispatch.release takes the current release's name, letters, digits, dots, "
                            f"hyphens and underscores, such as \"1.4\": a job of a roadmap item tagged release:<name> takes "
                            f"the next free build slot and test place first")
    return value


def _admission(value, name: str) -> Tuple[bool, Optional[str]]:
    """(done_when, max_size) of the admission block: what a queued line must carry before a job starts on it."""
    if value is None:
        return False, None
    if (not isinstance(value, dict) or set(value) - {"done_when", "max_size"} or not isinstance(value.get("done_when", False), bool)
            or value.get("max_size", SIZES[0]) not in SIZES):
        raise DispatchError(f"project {name!r}: dispatch.admission takes \"done_when\": true (a queued line says 'Done when: <text>') "
                            f"and \"max_size\": one of {', '.join(SIZES)} (the tag's size= is at most this)")
    return value.get("done_when", False), value.get("max_size")


CHECKED_WRITES = ("refuse_paths", "held_paths", "max_files", "max_lines", "max_blob_kb", "binary_allow", "secrets_allow", "workflows_allow")


def _checked_writes(value, name: str) -> dispatch_paths.Policy:
    """The checked_writes block (ADR-0225), checked; the defaults when it is absent. The checks run on every job under run_in, so
    the block only sets what they allow and add."""
    problem = (f"project {name!r}: dispatch.checked_writes takes {', '.join(CHECKED_WRITES)}: refuse_paths, held_paths, binary_allow and "
               "workflows_allow are lists of strings (path globs, and for workflows_allow roadmap item ids), max_files, max_lines "
               "and max_blob_kb whole numbers above 0, and secrets_allow a list of {\"path\": <glob>, \"shape\": <token shape>}")
    if value is None:
        return dispatch_paths.Policy()
    if not isinstance(value, dict) or set(value) - set(CHECKED_WRITES):
        raise DispatchError(problem)
    out = {}
    for key in ("refuse_paths", "held_paths", "binary_allow", "workflows_allow"):
        items = value.get(key, [])
        if not isinstance(items, list) or not all(isinstance(i, str) and i.strip() and not i.startswith("/") for i in items):
            raise DispatchError(problem)
        out[key] = tuple(items)
    for key, default in (("max_files", 300), ("max_lines", 20000), ("max_blob_kb", 1024)):
        number = value.get(key, default)
        if isinstance(number, bool) or not isinstance(number, int) or number < 1:
            raise DispatchError(problem)
        out[key] = number
    allow = value.get("secrets_allow", [])
    if not isinstance(allow, list) or not all(isinstance(a, dict) and set(a) == {"path", "shape"} and all(isinstance(v, str) and v.strip() for v in a.values())
                                              for a in allow):
        raise DispatchError(problem)
    out["secrets_allow"] = tuple((a["path"], a["shape"]) for a in allow)
    return dispatch_paths.Policy(**out)


def _safety_read(value, name: str) -> Optional[SafetyRead]:
    """The safety_read block, checked; None when it is absent."""
    if value is None:
        return None
    number = (lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0)
    if (not isinstance(value, dict) or set(value) - set(SafetyRead._fields) or not isinstance(value.get("on", False), bool)
            or not re.fullmatch(r"[\w.\[\]-]+", str(value.get("model", "opus"))) or not number(value.get("max_cost_usd", 5.0))
            or not (isinstance(value.get("timeout_min", 30), int) and number(value.get("timeout_min", 30)))):
        raise DispatchError(f"project {name!r}: dispatch.safety_read takes \"on\": true or false, \"model\": the client's model "
                            "name, \"max_cost_usd\": a number above 0 and \"timeout_min\": a whole number above 0")
    return SafetyRead(value.get("on", False), str(value.get("model", "opus")), float(value.get("max_cost_usd", 5.0)),
                      value.get("timeout_min", 30))


def parse(entry: dict, proj: Project, base: Path, records: Path, projects_file: Optional[Path] = None) -> Config:
    keys = ("client", "settings_flag", "mcp_flag", "max_jobs", "state_dir", "worktree_root", "lane_name", "trunk", "min_free_gb", "allowed_tools",
            "budgets", "prices", "fix_rounds", "round_cap", "branch_keep_days", "resume_max", "max_open", "batch_max", "batch_age_h", "per_area", "fold_parts", "fold_files", "fold_areas", "deny_file", "report_to", "arm", "merge_method", "cold_wait_min", "lean_after_min", "wait_gpu", "quiet_hours", "task_note",
            "pause_fill", "prepare", "admission", "fix_models", "fix_step_from", "rerun", "docs", "area_trees", "warm_pool", "run_in", "checked_writes", "safety_read", "state_table",
            "pre_read", "web_guard", "tools", "usage_hold", "hand_read", "headless_check", "fix_stale", "red_past_cap", "one_list", "light_start", "multi_read", "job_lookup", "end_at_push", "premise_check", "cost_pause",
            "fresh_context", "release", "saver", "pace")
    name = proj.name
    if not isinstance(entry, dict) or set(entry) - set(keys) or not {"worktree_root", "client", "settings_flag"} <= set(entry):
        raise DispatchError(f"project {name!r}: dispatch takes client, settings_flag, worktree_root and optional {', '.join(k for k in keys if k not in ('worktree_root', 'client', 'settings_flag'))}")
    if not proj.github:
        raise DispatchError(f"project {name!r}: dispatch needs the project's github repository")
    coord = proj.coordination
    deny = entry.get("deny_file")
    report = entry.get("report_to")
    if report is not None and (not isinstance(report, str) or not report.strip()):
        raise DispatchError(f"project {name!r}: dispatch.report_to takes the coordinator's name")
    arm = entry.get("arm", "auto")
    if arm not in ("auto", "hold"):
        raise DispatchError(f"project {name!r}: dispatch.arm takes auto (arm a clear job pull request) or hold "
                            "(leave it unarmed and tell report_to to check it)")
    method = entry.get("merge_method", "merge")
    if method not in ("merge", "squash", "rebase"):
        raise DispatchError(f"project {name!r}: dispatch.merge_method takes merge, squash or rebase, whichever the repository allows")
    done_when, max_size = _admission(entry.get("admission"), name)
    try:
        run_in = dispatch_iso.parse(entry.get("run_in"))
    except ValueError as exc:
        raise DispatchError(f"project {name!r}: {exc}") from None
    per_area, area_limits = _per_area(entry, name)
    rerun, rerun_cwd = _rerun(entry.get("rerun"), name)
    unrunnable = dispatch_rerun.clone_problem(rerun) if run_in and rerun else ""
    if unrunnable:
        raise DispatchError(f"project {name!r}: dispatch.rerun runs in the job's Linux clone under run_in, which cannot run its "
                            f"command: {unrunnable}. Only a leading `python` is read as `python3`; write the command for a "
                            "POSIX shell (a bare program name or a path in the clone)")
    state_table, state_table_body = _state_table(entry.get("state_table"), name)
    hand_read = _hand_read(entry.get("hand_read"), name)
    return Config(
        run_in=run_in, checked_writes=_checked_writes(entry.get("checked_writes"), name), safety_read=_safety_read(entry.get("safety_read"), name), pre_read=_pre_read(entry.get("pre_read"), name),
        hand_read=hand_read, headless_check=_headless_check(entry.get("headless_check"), hand_read, arm, name),
        release=_release(entry.get("release"), name), saver=_saver(entry.get("saver"), name), pace=_pace(entry.get("pace"), name),
        state_table=state_table, state_table_body=state_table_body, web_guard=_web(entry, name), usage_hold=_usage(entry, name),
        usage_holds=_usage_windows(entry, name),
        done_when=done_when, max_size=max_size, fix_models=_models(entry.get("fix_models"), name),
        fix_step_from=_count(entry, "fix_step_from", 2, name), rerun=rerun, rerun_cwd=rerun_cwd, docs=_docs(entry.get("docs"), name),
        project=name, arm=arm, merge_method=method, owner=proj.owner, cold_wait_min=_count(entry, "cold_wait_min", 120, name),
        lean_after_min=_count(entry, "lean_after_min", 1, name) if "lean_after_min" in entry else None, repo=proj.root, github=proj.github, client=_client(entry, name),
        settings_flag=_flag(entry, "settings_flag", name),
        mcp_flag=_flag(entry, "mcp_flag", name, False) or None, coordinated=coord is not None,
        projects_file=projects_file or base / "projects.json",
        state_dir=_path(entry, "state_dir", base, name, records / "dispatch" / name),
        worktree_root=_path(entry, "worktree_root", base, name),
        max_jobs=_count(entry, "max_jobs", 2, name), lane_name=_word(entry, "lane_name", "dispatch", name),
        trunk=_word(entry, "trunk", "main", name, r"[\w./-]+"), min_free_gb=_free(entry, name), wait_gpu=_gpu(entry, name), quiet_hours=_quiet(entry.get("quiet_hours"), name), task_note=_note(entry.get("task_note"), name),
        pause_fill=_pause(entry, name), fix_stale=_stale(entry, name), red_past_cap=_red_past_cap(entry, name), one_list=_one_list(entry, name), light_start=_light_start(entry.get("light_start"), name), multi_read=_multi_read(entry.get("multi_read"), name), job_lookup=_job_lookup(entry.get("job_lookup"), name), end_at_push=_end_at_push(entry, name), premise_check=_premise(entry, name), cost_pause=_cost_pause(entry, name), fresh_context=_fresh(entry.get("fresh_context"), name), area_trees=_areas(entry, name), warm_pool=_pool(entry.get("warm_pool"), name), prepare=_prepare(entry.get("prepare"), name),
        allowed_tools=_tools(entry.get("allowed_tools"), name),
        tools=_job_tools(entry.get("tools"), _tools(entry.get("allowed_tools"), name), name), budgets=_budgets(entry.get("budgets"), name), prices=_prices(entry.get("prices"), name),
        fix_rounds=_count(entry, "fix_rounds", 2, name), round_cap=_count(entry, "round_cap", 3, name), branch_keep_days=_count(entry, "branch_keep_days", 7, name), resume_max=_count(entry, "resume_max", 2, name), max_open=_count(entry, "max_open", 4, name), batch_max=_count(entry, "batch_max", 1, name), batch_age_h=_count(entry, "batch_age_h", 4, name), per_area=per_area, area_limits=area_limits,
        fold_parts=_count(entry, "fold_parts", coord.fold_parts if coord else 3, name), fold_files=_count(entry, "fold_files", 20, name),
        fold_areas=_fold_areas(entry.get("fold_areas"), name),
        deny_file=_path(entry, "deny_file", base, name) if deny else None,
        report_to=report or (coord.coordinator if coord else None),
        role_env=coord.role_env if coord else None,
        state_env=((name.upper().replace("-", "_") + "_STATE_DIR", str(coord.state_dir)),) if coord else (),
        safety_globs=coord.safety_globs if coord else (), safety_label=coord.safety_label if coord else None,
        report_lines=coord.report_lines if coord else 6)


class Machine(NamedTuple):
    """The projects file's machine block: the memory one dispatch job or lane holds, and the memory kept free (None: each
    project's dispatch.min_free_gb)."""
    job_gb: float = 1.0
    floor_gb: Optional[float] = None


def parse_machine(value) -> Machine:
    """The projects file's machine block, checked; the defaults when it has none."""
    if value is None:
        return Machine()
    problem = ('machine takes {"job_gb": <GB one dispatch job or lane holds, above 0, default 1>, '
               '"floor_gb": <GB kept free, 0 or more, default each project dispatch.min_free_gb>}')
    number = (lambda v: isinstance(v, (int, float)) and not isinstance(v, bool))
    if not isinstance(value, dict) or set(value) - {"job_gb", "floor_gb"}:
        raise DispatchError(problem)
    job, floor = value.get("job_gb", 1.0), value.get("floor_gb")
    if not number(job) or job <= 0 or (floor is not None and (not number(floor) or floor < 0)):
        raise DispatchError(problem)
    return Machine(float(job), None if floor is None else float(floor))


def live_prepare(cfg: Config) -> Optional[Prepare]:
    """The dispatch.prepare block of the live projects file, read from the file itself and not from a runtime snapshot's copy."""
    try:
        entry = json.loads(Path(cfg.projects_file).read_text(encoding="utf-8"))["projects"][cfg.project]["dispatch"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise DispatchError(f"project {cfg.project!r}: the live projects file cannot be read: {exc}") from None
    return _prepare(entry.get("prepare"), cfg.project)


def load(name: str, path: Optional[Path] = None) -> Config:
    path = Path(path or projects_path())
    try:
        proj = load_project(name, path)
        entry = json.loads(profile_pin.read_path(path).read_text(encoding="utf-8"))["projects"][name].get("dispatch")
    except (ProjectError, OSError, ValueError, KeyError) as exc:
        raise DispatchError(str(exc)) from None
    if entry is None:
        raise NoDispatch(f"project {name!r} has no dispatch block: add one with worktree_root to its projects.json "
                            "entry to turn the dispatcher on")
    return parse(entry, proj, path.parent, records_dir(), path.resolve())


def runs_in(name: str, path: Optional[Path] = None) -> bool:
    """Whether the project's dispatch block sets run_in (ADR-0184), read from the projects file with no other check of the
    block; a project or block that is not there says no, as the dispatcher then starts no job. A file that cannot be read or
    parsed, or whose top level, "projects" or project entry is no object, is a DispatchError naming why, never no: the caller
    would run the merged tree on the host on that answer."""
    where = Path(path or projects_path())
    try:
        data = json.loads(profile_pin.read_path(where).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DispatchError(f"the projects file {where} cannot be read, so whether project {name!r} runs its jobs under run_in is "
                            f"not known: {' '.join(str(exc).split())[:200]}") from None
    projects = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(projects, dict):
        raise DispatchError(f"the projects file {where} cannot be read, so whether project {name!r} runs its jobs under run_in is "
                            f"not known: it is not a JSON object with a \"projects\" object")
    project = projects.get(name)
    if project is None:
        return False
    if not isinstance(project, dict):
        raise DispatchError(f"the projects file {where} cannot be read, so whether project {name!r} runs its jobs under run_in is "
                            f"not known: the entry of {name!r} is not an object")
    entry = project.get("dispatch")
    return isinstance(entry, dict) and entry.get("run_in") is not None
