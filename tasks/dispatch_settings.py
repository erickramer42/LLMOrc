"""`dispatch set`, `settings` and `set-undo`: a project's own coordinator changes the settable keys of its dispatch block (and of its lanes.json) with one command, each change checked by the loader the dispatcher uses before it replaces the file, written atomically under a lock with a dated backup, and logged with who, when, old, new and why."""

import getpass
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, List, NamedTuple, Optional, Tuple

from tasks import dispatch_config, dispatch_state, job_guard, json_edit, pipe_inbox, projects
from tasks.board import records_dir
from tasks.dispatch_config import Config, DispatchError
from tasks.json_edit import DELETE

LOG = "settings.log"
BACKUPS = "settings-backups"
LOCK_WAIT_S = 30.0
ACTIONS = ("set", "settings", "set-undo")
WRITES = ("set", "set-undo")


class SettingsError(DispatchError):
    """A change that is refused; nothing was written."""


class Setting(NamedTuple):
    """One settable key. file is "projects" (projects.json, path in the project's entry) or "lanes" (the profile's lanes.json,
    path from its root). on_off is set for a block key (pre_read, safety_read) whose value is the block's `on`: the `on` a
    block without one has."""
    key: str
    file: str
    path: Tuple[str, ...]
    shape: str
    default: str
    on_off: Optional[bool] = None


def _dispatch(key: str, shape: str, default: str, on_off: Optional[bool] = None) -> Setting:
    return Setting(key, "projects", ("dispatch", key), shape, default, on_off)


WHOLE = "a whole number, 1 or more"
SETTABLE = {s.key: s for s in (
    _dispatch("max_jobs", WHOLE, "2"),
    _dispatch("max_open", WHOLE, "4"),
    _dispatch("per_area", f"{WHOLE}, or an object {{\"default\": n, \"<area>\": n}}", "1"),
    _dispatch("quiet_hours", 'a list of "HH:MM-HH:MM" local windows', "none"),
    _dispatch("batch_max", WHOLE, "1"),
    _dispatch("fix_rounds", WHOLE, "2"),
    Setting("order_bound", "projects", ("order_bound",), "a list of globs whose files merge in order", "none"),
    _dispatch("fix_stale", "true or false", "false"),
    _dispatch("fold_areas", 'an object with optional parts, files and window_min, each a whole number, 1 or more', "off"),
    _dispatch("usage_hold", 'a share from 0 to 1, or {"<window kind>": share, "default": share}', "0.9"),
    _dispatch("min_free_gb", "a number of GB, 0 or more", "0"),
    _dispatch("pre_read", "true or false: the read of each job pull request while its CI runs", "off when the block is absent", True),
    _dispatch("safety_read", "true or false: the delta read of a safety pull request at each push", "off", False),
    _dispatch("headless_check", 'an object {"model": "opus", "one_in": n, "first": n}: that model\'s clean read counts as a non-safety pull request\'s hand check (needs dispatch.arm hold and hand_read); null removes it', "off"),
    _dispatch("saver", 'an object {"weekly_share": 0 to 1, "model": name, "effort": name}: the share of the weekly usage window that turns the token saver on by itself and what a non-safety pre-read and fix round run on while it is on (`dispatch saver on|off` is the switch)', "off"),
    _dispatch("pace", "true or false: the usage pace steps against the plan line of dispatch.pace.points (the line shows either way)", "off", False),
    _dispatch("light_start", 'an object {"one_in": n}: one in n new jobs (by a hash of the item) starts without the client\'s git instructions and status and with the default output style, the arm in the job record; null removes it', "off"),
    _dispatch("multi_read", 'an object {"one_in": n}: one in n new jobs (by a hash of the item) has the one-call `where --grep --read` command named in its brief and a hint after four single search or read turns in a row, the arm in the job record; null removes it', "off"),
    _dispatch("job_lookup", 'an object {"one_in": n}: one in n new jobs (by a hash of the item) has the files and symbols its item names looked up at its base commit with the `where` index and listed in its brief, under a size cap, the arm in the job record; null removes it', "off"),
    _dispatch("plan_check", 'an object {"one_in": n}: one in n new items of size M or tagged safety (by a hash of the item) writes its plan before any code and has one bounded read check it for blockers, the arm, the plan and the blockers in the job record; null removes it', "off"),
    _dispatch("fix_model_arm", 'an object {"model": name, "one_in": n}: one in n new non-safety items (by a hash of the item) takes its fix rounds on that model until a mechanical sign moves it up, the arm and the sign in the job record; null removes it', "off"),
    _dispatch("budgets", "an object of numbers above 0 for max_tokens, max_wall_min, max_cost_usd, stall_min, max_tool_min, max_tool_wait_min", "none"),
)}

LANES = (
    ("slots.<slot>.count", re.compile(r"slots\.([a-z][a-z0-9]*)\.count"), ("turn", "slots", "{}", "count"),
     f"the builds the slot runs at once: {WHOLE}", "1"),
    ("slots.<slot>.idle_count", re.compile(r"slots\.([a-z][a-z0-9]*)\.idle_count"), ("turn", "slots", "{}", "gpu_idle", "count"),
     f"the builds at once while no GPU run is on: {WHOLE}", "the slot's count"),
    ("tests.<queue>.count", re.compile(r"tests\.([\w-]+)\.count"), ("turn", "queues", "{}", "tests", "count"),
     f"the test runs of the queue at once: {WHOLE}", "1"),
    ("tests.<queue>.min_idle_pct", re.compile(r"tests\.([\w-]+)\.min_idle_pct"), ("turn", "queues", "{}", "tests", "min_idle_pct"),
     "the CPU idle share a second test run needs: 0 to 100", "40"),
    ("tests.<queue>.idle_count", re.compile(r"tests\.([\w-]+)\.idle_count"), ("turn", "queues", "{}", "tests", "gpu_idle", "count"),
     f"the test runs at once while no GPU run is on: {WHOLE}", "the queue's count"),
    ("tests.<queue>.idle_min_idle_pct", re.compile(r"tests\.([\w-]+)\.idle_min_idle_pct"),
     ("turn", "queues", "{}", "tests", "gpu_idle", "min_idle_pct"),
     "the CPU idle share a second test run needs while no GPU run is on: 0 to 100", "the queue's min_idle_pct"),
)

WIDENS = "widens or redirects what a job may do"
NEVER = {
    "client": f"it names the program a job runs ({WIDENS})",
    "adapter": f"it names the client adapter a job runs through ({WIDENS})",
    "client_env": f"it names the env file whose variables a job's client runs with ({WIDENS})",
    "tools": f"it names the tools a job loads ({WIDENS})",
    "allowed_tools": f"it names what a job's permissions allow ({WIDENS})",
    "deny_file": f"it holds what a job is denied ({WIDENS})",
    "web_guard": f"it guards a job's use of the web ({WIDENS})",
    "run_in": f"it says where a job's commands run ({WIDENS})",
    "checked_writes": f"it holds what the runner refuses in a job's branch ({WIDENS})",
    "prepare": f"it is a command run on the host before a job ({WIDENS})",
    "prices": "it is what a job's cost is counted with, so what its budgets mean",
    "worktree_root": f"it is where a job's files are ({WIDENS})",
    "report_to": "it is who is told about the project's jobs",
    "arm": "projects.json's arm is the owner's default, and changing it leaves a pull request that is armed already armed; "
           "`dispatch hold-arm on|off` is the project's own switch and disarms those",
}
OTHER = "it is not in the settable table (tasks/dispatch_settings.py); it is a change of projects.json made in the LLMOrc checkout"


class Resolved(NamedTuple):
    setting: Setting
    path: Tuple[str, ...]


def resolve(key: str, project: str) -> Resolved:
    """The setting a key names with its full path in the file, or SettingsError naming the key and why it is not settable."""
    if key in SETTABLE:
        found = SETTABLE[key]
        return Resolved(found, ("projects", project, *found.path))
    for _, pattern, path, shape, default in LANES:
        hit = pattern.fullmatch(key)
        if hit:
            where = tuple(hit.group(1) if p == "{}" else p for p in path)
            return Resolved(Setting(key, "lanes", where, shape, default), where)
    raise SettingsError(f"{key!r} is not settable: {NEVER.get(key, OTHER)}")


def shown(value: Any) -> str:
    return "(unset)" if value is DELETE or value is None else json.dumps(value, ensure_ascii=False)


def _display(setting: Setting, raw: Any) -> Any:
    """What a key reads as: the raw value (None when it is unset), or for a block key whether its `on` is set."""
    if setting.on_off is None:
        return None if raw is DELETE else raw
    if not isinstance(raw, dict):
        return False
    return bool(raw.get("on", setting.on_off))


def target_of(setting: Setting, old: Any, text: str) -> Any:
    """The raw value a `set` of the JSON text makes: the value, DELETE for null, or the block with its `on` set."""
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise SettingsError(f"{setting.key}: {text!r} is not JSON ({exc}); a string needs quotes, such as '\"hold\"'") from None
    if setting.on_off is None:
        return DELETE if value is None else value
    if not isinstance(value, bool):
        raise SettingsError(f"{setting.key} takes true or false")
    if old is DELETE and not value:
        return DELETE
    return {**(old if isinstance(old, dict) else {}), "on": value}


def lock_path() -> Path:
    return records_dir() / "dispatch" / "settings.lock"


def _same(a: Path, b: Optional[Path]) -> bool:
    return b is not None and os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def allowed(cfg: Config, cwd: Path, repo_of: Callable[[Path], Optional[Path]] = projects._main_checkout,
            llmorc: Optional[Path] = None) -> bool:
    """Whether the caller's checkout belongs to the project (the same repository as its root, a worktree of it too) or is
    the LLMOrc main checkout itself."""
    here = Path(os.path.realpath(cwd))
    if _same(cwd, cfg.repo) or _same(repo_of(cwd) or cwd, repo_of(cfg.repo)) or (
            os.path.normcase(os.path.realpath(cfg.repo)) in map(os.path.normcase, map(str, here.parents))):
        return True
    main = llmorc or repo_of(projects.REPO_ROOT)
    git = pipe_inbox.git_dir(cwd)
    return bool(main and git and git.is_dir() and git.name == ".git" and _same(git.parent, main))


def guard(cfg: Config, cwd: Path, **where) -> None:
    """SettingsError when a dispatcher job runs this, or when the caller's checkout is another project's."""
    try:
        job_guard.refuse(f"`dispatch set` of project {cfg.project!r}")
    except job_guard.JobRefused as exc:
        raise SettingsError(str(exc)) from None
    if not allowed(cfg, cwd, **where):
        raise SettingsError(f"{cwd} is not a checkout of project {cfg.project!r}: its settings are changed from its own checkout, "
                            "or from the LLMOrc main checkout")


def _by(cfg: Config) -> str:
    return os.environ.get(cfg.role_env or "") or getpass.getuser()


def _read(file: Path) -> Tuple[str, dict]:
    try:
        text = file.read_bytes().decode("utf-8")
        data = json.loads(text)
    except (OSError, ValueError) as exc:
        raise SettingsError(f"{file} cannot be read as JSON ({exc}), so nothing was changed") from None
    if not isinstance(data, dict):
        raise SettingsError(f"{file} is not a JSON object, so nothing was changed")
    return text, data


def _live_profile(cfg: Config) -> Path:
    try:
        folder = projects.load_project(cfg.project, cfg.projects_file).live_profile
    except (projects.ProjectError, OSError, ValueError) as exc:
        raise SettingsError(str(exc)) from None
    if folder is None:
        raise SettingsError(f"project {cfg.project!r} names no profile folder, so it has no lanes.json to change")
    return folder


def _file_of(cfg: Config, setting: Setting) -> Path:
    return cfg.projects_file if setting.file == "projects" else _live_profile(cfg) / "lanes.json"


def _check_projects(cfg: Config, candidate: Path) -> None:
    try:
        dispatch_config.load(cfg.project, candidate)
    except (DispatchError, projects.ProjectError) as exc:
        raise SettingsError(str(exc)) from None


def _check_lanes(cfg: Config, candidate: Path) -> None:
    from agent_tools import lane_config, turn  # trap: agent_tools imports tasks, so a top-level import is a cycle

    with tempfile.TemporaryDirectory() as folder:
        shutil.copyfile(candidate, Path(folder) / "lanes.json")
        proj = replace(projects.load_project(cfg.project, cfg.projects_file), profile=Path(folder))
        try:
            section = json.loads(candidate.read_text(encoding="utf-8")).get("turn")
            queues = section.get("queues") if isinstance(section, dict) else None
            if not isinstance(queues, dict) or not queues:
                raise SettingsError("lanes.json has no turn.queues, so it has no build slot or test line to change")
            lane_config.load(proj)
            for queue in queues:
                turn.load(proj, queue)
        except (lane_config.LaneConfigError, turn.TurnError, ValueError) as exc:
            raise SettingsError(f"lanes.json would not load: {exc}") from None


def _replace(tmp: Path, target: Path) -> None:
    for attempt in range(dispatch_state.REPLACE_TRIES):
        try:
            os.replace(tmp, target)
            return
        except PermissionError:
            if attempt == dispatch_state.REPLACE_TRIES - 1:
                raise
            time.sleep(dispatch_state.REPLACE_WAIT_S)


def _backup(cfg: Config, file: Path) -> Path:
    folder = cfg.state_dir / BACKUPS
    folder.mkdir(parents=True, exist_ok=True)
    stem, now = file.stem, datetime.now().strftime("%Y%m%d-%H%M%S")
    target = folder / f"{stem}-{now}{file.suffix}"
    for n in range(2, 1000):
        if not target.exists():
            break
        target = folder / f"{stem}-{now}-{n}{file.suffix}"
    shutil.copy2(file, target)
    return target


def left_modified(file: Path) -> Optional[Tuple[Path, str]]:
    """The checkout and the repository path of a file git tracks there and that differs from its commit, None when it is
    untracked, as committed or git cannot say."""
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=file.parent, capture_output=True, text=True, encoding="utf-8", timeout=10,
                              check=True).stdout

    try:
        entry = git("status", "--porcelain", "-z", "--", file.name).split("\0")[0]
        top = git("rev-parse", "--show-toplevel").strip()
    except (OSError, subprocess.SubprocessError):
        return None
    if len(entry) < 4 or entry.startswith(("??", "!!")) or not top:
        return None
    return Path(top), entry[3:]


def _commit_note(file: Path) -> str:
    """What a change that leaves a tracked file modified (a profile's lanes.json in the LLMOrc main checkout) adds to its line."""
    found = left_modified(file)
    if found is None:
        return ""
    top, name = found
    return (f"; {name} is a tracked file of {top} and is left modified there: commit it (a pull request into the trunk), or a "
            "later pull that changes it refuses")


def _enc(raw: Any) -> dict:
    return {"absent": True} if raw is DELETE else {"value": raw}


def _dec(found: Any) -> Any:
    if not isinstance(found, dict) or not ("absent" in found or "value" in found):
        raise SettingsError("the last line of the settings log has no old value to put back")
    return DELETE if found.get("absent") else found["value"]


def log_path(cfg: Config) -> Path:
    return cfg.state_dir / LOG


def rows(cfg: Config) -> List[dict]:
    """The settings log's lines, oldest first, each a dict; a line that does not parse (or a log that cannot be read) is a
    dict with only `unreadable`, the reason."""
    try:
        text = log_path(cfg).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError as exc:
        return [{"unreadable": type(exc).__name__}]
    found = []
    for line in filter(str.strip, text.splitlines()):
        try:
            got = json.loads(line)
        except ValueError:
            got = None
        found.append(got if isinstance(got, dict) else {"unreadable": "not JSON" if got is None else "not an object"})
    return found


def last(cfg: Config) -> Optional[dict]:
    """The settings log's last line, None when there is none."""
    found = rows(cfg)
    return found[-1] if found else None


def to_undo(cfg: Config) -> Optional[dict]:
    """The newest change that no later undo has put back (each undo line cancels the change before it), None for none;
    a line that cannot be read stops the walk and is returned as it is."""
    skip = 0
    for row in reversed(rows(cfg)):
        if "unreadable" in row:
            return row
        if row.get("undo"):
            skip += 1
        elif skip:
            skip -= 1
        else:
            return row
    return None


def lines(cfg: Config) -> List[str]:
    """The line `dispatch status` shows: the last change of the settings, none when there was none."""
    row = last(cfg)
    if row is None:
        return []
    if "unreadable" in row:
        return [f"settings: the last line of {log_path(cfg)} could not be read ({row['unreadable']})"]
    undo = " (an undo)" if row.get("undo") else ""
    return [f"settings: {row.get('key')} {shown(row.get('old'))} -> {shown(row.get('new'))}{undo} by {row.get('by')} at "
            f"{row.get('at')}: {' '.join(str(row.get('why', '')).split())}; `dispatch settings --project {cfg.project}` lists the "
            f"keys, `dispatch set-undo --project {cfg.project}` puts the last change back"]


def _append(cfg: Config, row: dict) -> None:
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    with open(log_path(cfg), "a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def _change(cfg: Config, res: Resolved, make: Callable[[Any], Any], why: str, undo: bool, say: Callable[[str], None]) -> int:
    """One change under the lock: the file read, the target made from its old value, the candidate checked by the loaders,
    the old file kept, the candidate put in its place and the line logged."""
    setting, path, file = res.setting, res.path, _file_of(cfg, res.setting)
    with dispatch_state.os_lock(lock_path(), LOCK_WAIT_S, "another settings change is running; run again in a minute"):
        text, data = _read(file)
        old = json_edit.get(data, path)
        target = make(old)
        if target == old or (target is DELETE and old is DELETE):
            say(f"{setting.key}: already {shown(_display(setting, old))}; nothing written")
            return 0
        at, put = path, target
        if setting.on_off is not None and isinstance(old, dict) and isinstance(target, dict):
            at, put = (*path, "on"), target["on"]
        try:
            new_text = json_edit.edit(text, at, put)
            edited = json.loads(new_text) == json_edit.put(data, at, put)
        except (ValueError, IndexError):
            edited = False
        if not edited:
            raise SettingsError(f"{file} has a layout the in-place edit cannot change exactly, and rewriting the whole file would "
                                "reformat it, so nothing was changed: edit it by hand")
        candidate = file.with_name(f".{file.name}.{os.getpid()}.settings.tmp")
        candidate.write_bytes(new_text.encode("utf-8"))
        try:
            (_check_projects if setting.file == "projects" else _check_lanes)(cfg, candidate)
            kept = _backup(cfg, file)
            _replace(candidate, file)
        finally:
            candidate.unlink(missing_ok=True)
        try:
            _append(cfg, {"at": dispatch_state.stamp(), "by": _by(cfg), "project": cfg.project, "key": setting.key,
                          "old": _display(setting, old), "new": _display(setting, target), "why": why.strip(), "undo": undo,
                          "was": _enc(old), "now": _enc(target)})
        except OSError as exc:
            raise SettingsError(f"{setting.key} was changed and {file.name} is written, but {log_path(cfg)} could not be appended to "
                                f"({type(exc).__name__}), so the change is not logged and `set-undo` cannot put it back; the old "
                                f"file is kept as {kept}") from None
    say(f"{setting.key}: {shown(_display(setting, old))} -> {shown(_display(setting, target))}; {file.name} written, the old one kept as "
        f"{kept}; the next command that reads it (a fill, a status) uses it, no restart{_commit_note(file)}")
    return 0


def set_value(cfg: Config, key: str, value: Optional[str], why: str, say: Callable[[str], None]) -> int:
    """`dispatch set <key> <JSON value> --why TEXT`."""
    if value is None or not why.strip():
        raise SettingsError('dispatch set takes a key, a JSON value and --why "<text>": `dispatch settings` lists the keys')
    res = resolve(key, cfg.project)
    return _change(cfg, res, lambda old: target_of(res.setting, old, value), why, False, say)


def undo(cfg: Config, why: str, say: Callable[[str], None]) -> int:
    """`dispatch set-undo`: the key of the last change not put back yet set back to its old value, refused when it is not what
    that change left; again, the change before it."""
    row = to_undo(cfg)
    if row is None:
        raise SettingsError("no settings change is logged that is not put back already, so there is nothing to put back")
    if "unreadable" in row:
        raise SettingsError(f"a line of {log_path(cfg)} could not be read ({row['unreadable']}); fix or remove it")
    res = resolve(str(row.get("key")), cfg.project)
    was, now = _dec(row.get("was")), _dec(row.get("now"))

    def make(old: Any) -> Any:
        if old != now and not (old is DELETE and now is DELETE):
            raise SettingsError(f"{res.setting.key} is {shown(_display(res.setting, old))} now, not what the last change left "
                                f"({shown(_display(res.setting, now))}): it was changed since; set it by hand")
        return was
    return _change(cfg, res, make, why.strip() or f"undo of the change of {res.setting.key} at {row.get('at')}", True, say)


def listing(cfg: Config, say: Callable[[str], None]) -> int:
    """`dispatch settings`: each settable key with its current value, then what is left out and why."""
    _, data = _read(cfg.projects_file)
    say(f"settable keys of project {cfg.project!r}, set with `dispatch set <key> <JSON value> --project {cfg.project} --why TEXT` "
        "(null removes a key, but pre_read and safety_read take only true or false):")
    for key, setting in SETTABLE.items():
        raw = json_edit.get(data, ("projects", cfg.project, *setting.path))
        now = "(unset)" if raw is DELETE and setting.on_off is None else shown(_display(setting, raw))
        say(f"  {key} = {now}   [{setting.shape}; default {setting.default}]")
    say("keys of the profile's lanes.json:")
    _lane_keys(cfg, say)
    say("not settable: " + "; ".join(f"{k} ({why})" for k, why in NEVER.items()) + "; any other key of projects.json")
    return 0


def _lane_keys(cfg: Config, say: Callable[[str], None]) -> None:
    try:
        _, lanes = _read(_live_profile(cfg) / "lanes.json")
    except SettingsError as exc:
        say(f"  none: {exc}")
        return
    turn = lanes.get("turn") if isinstance(lanes.get("turn"), dict) else {}
    scopes = {"slots": turn.get("slots"), "tests": turn.get("queues")}
    for label, _, path, shape, default in LANES:
        scope = scopes[label.split(".")[0]]
        for name in scope if isinstance(scope, dict) else ():
            raw = json_edit.get(lanes, tuple(name if p == "{}" else p for p in path))
            if raw is DELETE and "idle" in label:
                continue
            say(f"  {label.replace('<slot>', name).replace('<queue>', name)} = {shown(raw)}   [{shape}; default {default}]")


def command(cfg: Config, action: str, key: Optional[str], value: Optional[str], why: str, say: Callable[[str], None],
            cwd: Optional[Path] = None, **where) -> int:
    if action != "set" and (key or value is not None):
        raise SettingsError(f"dispatch {action} takes no key or value ({' '.join(w for w in (key, value) if w)!r}); only `dispatch set` does")
    if action in WRITES:
        guard(cfg, cwd or Path.cwd(), **where)
    if action == "set":
        return set_value(cfg, key or "", value, why, say)
    if action == "set-undo":
        return undo(cfg, why, say)
    return listing(cfg, say)
