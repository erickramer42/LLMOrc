"""What a job's client run is given outside its worktree: a settings file with the project's hooks, its MCP config, the merged deny file and the push guard."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Iterable, NamedTuple, Optional

from agent_tools import precheck_hook, schedule_os, test_lock
from plugin import settings_hooks
from tasks import (
    dispatch_client_env,
    dispatch_deny,
    dispatch_fix_arm,
    dispatch_iso,
    dispatch_job_lookup,
    dispatch_light,
    dispatch_multi_read,
    dispatch_plan_check,
    dispatch_push_guard,
    dispatch_push_read,
    dispatch_rerun,
    dispatch_state_table,
    github_host,
    job_guard,
    profile_pin,
)
from tasks.board import records_dir
from tasks.dispatch_config import Config
from tasks.pr_github import JOB_VAR, TOKEN_VAR, USER_DROPS

if os.name == "nt":
    import winreg

GH_TOKEN_VARS = USER_DROPS
REPO_ROOT = Path(__file__).resolve().parent.parent
MACHINE_ENV = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
GIT_TIMEOUT_S = 20
CLIENT_TOOL_CEILING_MIN = 24 * 60
MARKER = profile_pin.MARKER
WINDOWS = os.name == "nt"
WINDOWS_NAMES = ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "CommonProgramFiles", "CommonProgramFiles(x86)",
                 "CommonProgramW6432", "ProgramData", "SystemRoot", "SystemDrive", "windir", "ComSpec", "PSModulePath",
                 "OneDrive", "DriverData")


WEB_MATCHER = "|WebSearch|WebFetch"
RUN_IN_OS = "linux"


class EnvError(RuntimeError):
    """The job's hooks, settings or MCP config cannot be resolved; the message names the fix and nothing was started."""


class Files(NamedTuple):
    settings: Path
    mcp: Optional[Path]
    deny: Path
    hooks: Optional[Path] = None


def wait_dir(deny: Optional[Path]) -> Optional[Path]:
    """The folder a turn the job runs reports its queue waits in (`test_lock.report_wait`), beside the job's deny file;
    None with no deny file."""
    return Path(deny).parent / f"{Path(deny).stem}.waits" if deny else None


def reported(deny: Optional[Path], waiting: Callable[[], Optional[str]]) -> Callable[[], Optional[str]]:
    """The monitor's reader: the wait the state folder shows for the job's worktree, else the one a turn under the job
    reported in its wait folder, so a queue wait the tickets do not name for the tree still counts toward no budget."""
    def kind() -> Optional[str]:
        return waiting() or test_lock.reported_wait(wait_dir(deny), time.time())
    return kind


def main_root(path: Path, run: Callable = subprocess.run) -> Path:
    """The repository's main checkout, which a worktree shares a git common directory with."""
    try:
        out = run(["git", "-C", str(path), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                  capture_output=True, text=True, encoding="utf-8", timeout=GIT_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return path
    return Path(out.stdout.strip()).parent.resolve() if out.returncode == 0 and out.stdout.strip() else path


def windows_names(env: dict) -> dict:
    """The environment with each variable Windows names in mixed case under that name again: a copy of os.environ holds every
    name in upper case, and a case-sensitive child such as Git Bash then finds no `ProgramFiles(x86)`."""
    out = dict(env)
    for name in WINDOWS_NAMES:
        for key in [k for k in out if k.upper() == name.upper() and k != name]:
            out.setdefault(name, out[key])
            del out[key]
    return out


def stored_review_token() -> str:
    """The review account's token in the stored user or machine environment, where setx puts it, or off Windows in the
    env file a job register stores (schedule_os.ENV_FILE); "" when none is stored."""
    if os.name != "nt":
        return schedule_os.stored_token(TOKEN_VAR)
    for hive, key in ((winreg.HKEY_CURRENT_USER, "Environment"), (winreg.HKEY_LOCAL_MACHINE, MACHINE_ENV)):
        try:
            with winreg.OpenKey(hive, key) as opened:
                value = str(winreg.QueryValueEx(opened, TOKEN_VAR)[0]).strip()
        except OSError:
            continue
        if value:
            return value
    return ""


def host_token(cfg: Config) -> str:
    """The review account's token for the project's github_host, "" when its variable holds none."""
    return github_host.token(cfg.github_host)


def process_env(cfg: Config, base: Optional[dict] = None, stored: Callable[[], str] = stored_review_token) -> dict:
    """The environment of a runner, its prepare command and its client: the process's own without the review account's
    token, under its own name or as GH_TOKEN or GITHUB_TOKEN holding the value of the variable or of the stored one, with
    Windows' mixed-case names restored on Windows and the project's state variable set when it is unset or empty."""
    src = os.environ if base is None else base
    review = {v for v in (*(val.strip() for k, val in src.items() if github_host.is_review_token(k)), stored().strip()) if v}
    out = {k: v for k, v in src.items()
           if not github_host.is_review_token(k) and not (k in GH_TOKEN_VARS and v.strip() in review)}
    if WINDOWS:
        out = windows_names(out)
    for key, value in cfg.state_env:
        if not out.get(key):
            out[key] = value
    return out


def client_vars(cfg: Config, adapter_env: Iterable[str] = ()) -> dict:
    """The variables of the project's dispatch.client_env file, read now; empty when it names none, EnvError when the file
    cannot be read or sets a name the dispatcher sets for the job itself (KEEP_ENV, the review token, the job-guard, deny-file and
    wait variables, the hook's LLMORC_DIR, the state and role variables, and the adapter's own `adapter_env`). The values go to the client's environment
    alone (tasks/dispatch_client_env.py)."""
    if not cfg.client_env:
        return {}
    reserved = (*dispatch_iso.KEEP_ENV, *GH_TOKEN_VARS, JOB_VAR, test_lock.WAIT_DIR, test_lock.RELEASE_ENV, test_lock.FIX_ENV, job_guard.BASES_ENV,
                precheck_hook.ROOT_ENV,
                job_guard.SCRATCH_ENV, *(k for k, _ in cfg.state_env), *filter(None, [cfg.role_env]), *adapter_env)
    try:
        return dispatch_client_env.read(cfg.client_env, reserved)
    except ValueError as exc:
        raise EnvError(str(exc)) from None


def apply(cfg: Config) -> None:
    """Makes this process's own environment process_env's: an update alone would keep the review account's token for the
    prepare and docs commands it runs."""
    want = process_env(cfg)
    names = {k.upper() for k in want} if WINDOWS else set(want)
    for key in list(os.environ):
        if (key.upper() if WINDOWS else key) not in names:
            del os.environ[key]
    os.environ.update(want)


def paths(cfg: Config, rec: dict) -> Files:
    """Where a job's files are written; nothing is read or written."""
    folder = cfg.state_dir / "job-files" / f"{rec['item']}-{rec['round']}"
    mcp = main_root(cfg.repo) / ".mcp.json" if cfg.mcp_flag else None
    return Files(folder / "settings.json", mcp, folder / "deny.json", folder / dispatch_push_guard.FOLDER)


def resolve(cfg: Config, run: Callable = subprocess.run) -> Path:
    """The orchestrator checkout holding the hook scripts, or EnvError naming what is missing: the pinned snapshot this runner
    runs from (tasks/dispatch_runtime.py), else the main checkout."""
    if not cfg.coordinated:
        raise EnvError(f"project {cfg.project!r} has no coordination block: a job runs under its hooks, so add the block "
                       "(lane_prefix, coordinator, state_dir) to projects.json")
    root = REPO_ROOT if (REPO_ROOT / MARKER).is_file() else main_root(REPO_ROOT, run)
    if not (root / "plugin" / "hooks" / "deny_commands.py").is_file():
        raise EnvError(f"the hook scripts are not under {root}: run the dispatcher from the orchestrator's checkout")
    return root


def check(cfg: Config, rec: dict, run: Callable = subprocess.run) -> Files:
    """Everything a job needs resolves: hooks, settings flag, MCP config and deny rules; EnvError names the first that does not."""
    resolve(cfg, run)
    files = paths(cfg, rec)
    if not cfg.settings_flag:
        raise EnvError("dispatch.settings_flag is not set: name the flag that gives the client a settings file")
    if cfg.mcp_flag and not (files.mcp and files.mcp.is_file()):
        raise EnvError(f"dispatch.mcp_flag is set but {files.mcp} does not exist: put the project's MCP config in its "
                       "main checkout or remove mcp_flag")
    try:
        dispatch_deny.merged(cfg)
    except ValueError as exc:
        raise EnvError(str(exc)) from None
    return files


def bases_value(cfg: Config, rec: dict) -> str:
    """The job's BASES_ENV value: the branches its pull request may target, the right one first (job_guard.job_bases)."""
    # trap: dispatch_batch reaches this module through dispatch_done, so a top-level import is a cycle
    from tasks import dispatch_batch

    batch = dispatch_batch.branch(rec["batch"]) if rec.get("batch") else None
    return " ".join(job_guard.job_bases(cfg.trunk, rec.get("base"), batch))


def release_of(cfg: Config, rec: dict) -> str:
    """The current release a job works for: dispatch.release when the job's roadmap item carries its tag
    `release:<name>`, else empty (no release named, another release's item, or an untagged one)."""
    return cfg.release if cfg.release and rec.get("release") == cfg.release else ""


def line_env(cfg: Config, rec: dict) -> dict:
    """The variables that place a job's build and test tickets in line (agent_tools/test_lock.py `in_line`):
    AGENT_TOOLS_TURN_RELEASE for a job of the current release (`release_of`), and AGENT_TOOLS_TURN_FIX, the round's
    number, for a fix round of a project with dispatch.fix_first on; empty for new work."""
    out = {test_lock.RELEASE_ENV: release} if (release := release_of(cfg, rec)) else {}
    if cfg.fix_first and rec.get("kind") == "fix":
        out[test_lock.FIX_ENV] = str(rec.get("round", 1))
    return out


def with_line(environ: dict, cfg: Config, rec: dict) -> dict:
    """`environ` with the job's own line variables (`line_env`) in place of any it inherited."""
    out = {k: v for k, v in environ.items() if k not in (test_lock.RELEASE_ENV, test_lock.FIX_ENV)}
    return {**out, **line_env(cfg, rec)}


def build(cfg: Config, rec: dict, run: Callable = subprocess.run) -> Files:
    """The job's settings file (the coordination hooks from the runner's snapshot), merged deny file and push guard folder
    (a report job's pushes nothing; every job's refuses a push while the project's stop-writes switch is on), written; the
    files to pass; under dispatch.run_in the guard chains none of the repository's hooks and runs no rerun gate, and the
    gate file the relay runs in the clone is written for the clone's OS, Linux (RUN_IN_OS), not the host's, with a leading
    `python` of the rerun command as the clone's `python3` (dispatch_rerun.for_clone, ADR-0184).
    Every job's shell timeout is the client ceiling, the one
    its brief names, so a long call is not moved to the background (ADR-0191). Under dispatch.web_guard the deny hook runs
    on WebSearch and WebFetch too, to write the job's web-use mark (ADR-0196). Under dispatch.light_start the job's arm is
    drawn into `rec` and a light job's settings file gains dispatch_light.SETTINGS beside the same hooks (ADR-0216). Under dispatch.multi_read the job's arm is drawn into `rec` too, and an armed job's env gains
    dispatch_multi_read.ENV, the switch of the single-reads hint (ADR-0219). Under dispatch.job_lookup the job's arm is drawn
    into `rec` as well; it changes nothing here, only the brief (ADR-0220), and so does dispatch.plan_check's for an item of
    size M or tagged safety (ADR-0241). Under dispatch.fix_model_arm a non-safety item's
    arm is drawn into `rec` too, under run_in as well; it changes only its fix rounds' model."""
    files = check(cfg, rec, run)
    root = resolve(cfg, run)
    args = f'--project {cfg.project} --projects-file "{cfg.projects_file.as_posix()}"'
    matcher = settings_hooks.EDITS + (WEB_MATCHER if getattr(cfg, "web_guard", False) else "")
    data, _ = settings_hooks.merge({}, settings_hooks.job_wanted(root.as_posix(), args, matcher=matcher))
    ms = str(CLIENT_TOOL_CEILING_MIN * 60_000)
    data["env"] = {job_guard.ENV: str(files.deny), job_guard.BASES_ENV: bases_value(cfg, rec),
                   "BASH_MAX_TIMEOUT_MS": ms, "BASH_DEFAULT_TIMEOUT_MS": ms,
                   **dispatch_multi_read.env(dispatch_multi_read.arm(cfg, rec))}
    data.update(dispatch_light.settings(dispatch_light.arm(cfg, rec)))
    dispatch_job_lookup.arm(cfg, rec)
    dispatch_plan_check.arm(cfg, rec)
    dispatch_fix_arm.arm(cfg, rec)
    files.settings.parent.mkdir(parents=True, exist_ok=True)
    files.settings.write_text(json.dumps(data, indent=2), encoding="utf-8")
    dispatch_deny.write(cfg, files.deny, rec["safety"], bool(rec.get("report")), bool(rec.get("batch")), rec.get("branch") or "")
    try:
        hooks = dispatch_push_guard.own_hooks(cfg.repo, run)
    except dispatch_push_guard.GuardError as exc:
        raise EnvError(str(exc)) from None
    dispatch_push_guard.write(files.hooks, "" if rec.get("report") else rec.get("branch") or "", hooks,
                              (records_dir().resolve(), cfg.project), sandboxed=bool(cfg.run_in),
                              pre_read=dispatch_push_read.due(cfg, rec))
    gate = dispatch_rerun.write(cfg, rec, files.hooks, local=RUN_IN_OS if cfg.run_in else None, clone=bool(cfg.run_in))
    if gate:
        print(f"dispatch: {gate}", file=sys.stderr)
    for said in (dispatch_state_table.write(cfg, rec, files.hooks), dispatch_push_read.write(cfg, rec, files.hooks)):
        if said:
            print(f"dispatch: {said}", file=sys.stderr)
    return files


READ_TOOLS_MATCHER = "Read|Glob|Grep"


def read_settings(cfg: Config, folder: Path, run: Callable = subprocess.run) -> Path:
    """A read-only reader's settings file, written into its run folder: a PreToolUse hook runs deny_commands on Read, Glob
    and Grep with one rule that refuses a path outside the working folder (a missing path is the folder itself)."""
    root = resolve(cfg, run)
    args = f'--project {cfg.project} --projects-file "{cfg.projects_file.as_posix()}"'
    hooks = [h for h in settings_hooks.wanted(root.as_posix(), args, True, False, matcher=READ_TOOLS_MATCHER)
             if h.script == "deny_commands"]
    data, _ = settings_hooks.merge({}, hooks)
    data["env"] = {job_guard.ENV: str(dispatch_deny.write_read_only(folder / "read_deny.json"))}
    path = folder / "read_settings.json"
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


def guard(cfg: Config, tree: Path, files: Files, run: Callable = subprocess.run, rec: Optional[dict] = None) -> None:
    """The job's worktree set to run the push guard build wrote, with the trunk commit its branch was cut from kept for the
    guard (dispatch_push_guard.keep_base): the one the record's `trunk_base` holds, which the job's first round works out
    and dispatch_state.carry hands each later round, so a round on a tree that holds an amended trunk commit is still
    refused; EnvError, which starts no client, when it cannot be."""
    if not isinstance(files.hooks, Path):
        raise EnvError("the push guard: the job has no guard folder, so it does not start")
    try:
        dispatch_push_guard.install(cfg.repo, tree, files.hooks, run, sandboxed=bool(cfg.run_in))
    except dispatch_push_guard.GuardError as exc:
        raise EnvError(f"the push guard: {exc}") from None
    kept = rec or {}
    base = dispatch_push_guard.keep_base(tree, files.hooks, cfg.trunk, run, kept.get("trunk_base") or "", kept.get("branch") or "")
    if rec is not None and base:
        rec["trunk_base"] = base
