"""A project's lanes.json: the start-footer template and the coordination table's place and limits."""

import json
import os
import re

from agent_tools import false_docs, generated_files, parity_config, precheck_caps, precheck_checks, ui_copy, ui_screens
from agent_tools import ui_flows as flow_copy

PLACEHOLDER = re.compile(r"\{(\w+)\}")
KNOWN = ("lane", "task", "tools_dir")
BOARD_KEYS = ("file", "section", "max_lines", "max_line_chars")


class LaneConfigError(Exception):
    """The config is missing or cannot be used; the message names the fix."""


class NoBoard(LaneConfigError):
    """The config configures no board at all (as against a board that is malformed or cannot be read)."""


def load(proj) -> dict:
    """The project's lanes.json, checked: a template with {lane} and {task}, and a board."""
    if proj.profile is None:
        raise LaneConfigError(f"project {proj.name!r} names no profile: add a \"profile\" folder to its "
                              f"projects.json entry and create lanes.json in it")
    path = proj.profile / "lanes.json"
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        raise LaneConfigError(f"no lanes.json in {proj.profile.name}: create it with a template "
                              f"and a board") from None
    except json.JSONDecodeError as exc:
        raise LaneConfigError(f"{path.name} is not JSON: {exc}") from None
    if not isinstance(config, dict):
        raise LaneConfigError(f"{path.name} is an object with a template and a board")
    _check_template(config.get("template"), path.name)
    return config


def _check_template(template, name: str) -> None:
    if (not isinstance(template, list) or not template
            or not all(isinstance(line, str) and line.strip() for line in template)):
        raise LaneConfigError(f"{name}: template is a list of non-empty lines")
    used = {m for line in template for m in PLACEHOLDER.findall(line)}
    unknown = sorted(used - set(KNOWN))
    if unknown:
        raise LaneConfigError(f"{name}: template names {{{unknown[0]}}}; its placeholders are "
                              f"{', '.join('{' + k + '}' for k in KNOWN)}: fix the template")
    for needed in ("lane", "task"):
        if needed not in used:
            raise LaneConfigError(f"{name}: template lacks {{{needed}}}: add it to the template")


def board(config: dict, name: str = "lanes.json") -> dict:
    """The config's board section, checked."""
    section = config.get("board")
    if not isinstance(section, dict):
        raise NoBoard(f"{name} has no board: add one with {', '.join(BOARD_KEYS)}")
    missing = [k for k in BOARD_KEYS if k not in section]
    if missing:
        raise LaneConfigError(f"{name}: board lacks {', '.join(missing)}")
    for key in ("file", "section"):
        if not isinstance(section[key], str) or not section[key].strip():
            raise LaneConfigError(f"{name}: board.{key} is a non-empty string")
    for key in ("max_lines", "max_line_chars"):
        value = section[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise LaneConfigError(f"{name}: board.{key} is a whole number, 1 or more")
    return section


def precheck(proj) -> dict:
    """The project's optional precheck section: compile_db, a path to the WSL build's compile_commands.json, and
    test_paths, the git globs that name its test files, and generated, the files a generator writes with the command
    that checks each one (generated_files.py), parity, the CI-first checks and their mode (parity_config.py), and
    caps, fail (the default) or warn for the size-caps result, with caps_files, the project's file-length script (its LIMIT, exempt and BASELINE), and caps_functions, its function baseline, and checks, the {name, argv} commands that stand in for a repository's missing CI workflow, and passed_records, path
    templates with {sha} (under the main checkout, the git common directory's parent) whose file marks a commit another tool
    already verified, so a push of it skips the pre-push checks, and fix_rounds and first_pushes, each full (the default)
    or quick, with fix_round_suites, fix_round_ci, fix_round_ci_local and fix_round_log, a dispatcher job's quick push (precheck_quick.py),
    and checks_off, the fix-cause checks the project turns off by name (precheck_checks.OFF), and false_docs, the
    {commits, hits, false_hits} replay numbers that let the false-docs check refuse (false_docs.refuses)."""
    # trap: precheck imports this module and precheck_quick imports precheck, so a top-level import is a cycle
    from agent_tools import precheck_quick
    section = _paths(proj, "precheck", "compile_db", *precheck_caps.KEYS, *precheck_quick.KEYS,
                     lists=("test_paths", "passed_records", "checks_off", *precheck_quick.LISTS),
                     raw=("generated", "parity", "checks", "screens", "false_docs", *precheck_quick.RAW))
    bad = precheck_quick.problem(section)
    bad = bad or (generated_files.problem(section["generated"]) if "generated" in section else "")
    bad = bad or (parity_config.problem(section["parity"]) if "parity" in section else "")
    if not bad and "checks" in section and precheck_checks.problem(section["checks"]):
        bad = f"checks: {precheck_checks.problem(section['checks'])}"
    bad = bad or precheck_caps.problem(section) or precheck_checks.off_problem(section) or false_docs.problem(section)
    if not bad and "screens" in section:
        bad = f"screens: {ui_screens.problem(section['screens'])}" if ui_screens.problem(section["screens"]) else ""
    for template in section.get("passed_records", []):
        found = _record_problem(template)
        bad = bad or (f"passed_records {template!r} {found}" if found else "")
    if bad:
        raise LaneConfigError(f"lanes.json: precheck.{bad}")
    return section


def _record_problem(template: str) -> str:
    if "{sha}" not in template:
        return "needs {sha}, the pushed commit"
    if template.startswith(("/", "\\")) or ":" in template or ".." in template.replace("\\", "/").split("/"):
        return "must be a path inside the checkout, with no .. and no drive"
    return ""


def ui_sources(proj) -> list:
    """The project's prose.ui_sources, the {glob, kind} files whose user-facing strings the prose rules read (ui_copy.py); empty when absent."""
    section = _paths(proj, "prose", raw=("ui_sources", "ui_flows"))
    bad = ui_copy.problem(section["ui_sources"]) if "ui_sources" in section else ""
    if bad:
        raise LaneConfigError(f"lanes.json: prose.{bad}")
    return section.get("ui_sources", [])


def ui_flows(proj) -> list:
    """The project's prose.ui_flows, the {name, sources, words} flows whose copy has a word budget (ui_flows.py); empty when absent."""
    section = _paths(proj, "prose", raw=("ui_sources", "ui_flows"))
    bad = flow_copy.problem(section["ui_flows"]) if "ui_flows" in section else ""
    if bad:
        raise LaneConfigError(f"lanes.json: prose.{bad}")
    return section.get("ui_flows", [])


def status(proj) -> dict:
    """The project's optional status section: verify_dir, the verify queue's state folder, log_dir, a worktree's
    log folder, and quiet_hours, how long a commit keeps a worktree in lanes' default view."""
    return _paths(proj, "status", "verify_dir", "log_dir", numbers=("quiet_hours",))


def tidy(proj) -> dict:
    """The project's optional tidy section: out_dirs, the folders whose files expire (log_dir's parent when absent), and
    keep, fnmatch globs of branch and worktree folder names the scheduled pass never removes; days, out_days, the age in days at which clutter, an idle worktree or an out folder file goes; branch_days, the age in days of its tip commit at which the scheduled pass bundles and deletes a local branch that holds work no remote has (7)."""
    return _paths(proj, "tidy", numbers=("days", "out_days", "branch_days"), lists=("out_dirs", "keep"))


def build_home(proj) -> dict:
    """The project's optional build_home section: root, the folder that holds the worktrees' build trees (under trees/) and
    the compiler cache (sccache/), root_env, the name of a variable that holds the root and wins over root when set, trees, the
    folder names in a worktree that become links into it, old_roots, earlier roots whose folders tidy offers for removal,
    old_roots_env, the name of a variable that holds more of them (separated by the platform's path separator; none when it
    is unset), and idle_days, how long such a folder must be unwritten (default 1); empty when absent."""
    section = _paths(proj, "build_home", "root", "root_env", "old_roots_env", numbers=("idle_days",), lists=("trees", "old_roots"))
    if not section:
        return {}
    named = os.environ.get(section.get("root_env", ""), "").strip()
    if named:
        section["root"] = named
    if "root" not in section or "trees" not in section:
        raise LaneConfigError("lanes.json: build_home takes root and trees (root_env, a set variable, stands in for root): add the missing one")
    if "old_roots_env" in section and not re.fullmatch(r"[A-Z][A-Z0-9_]*", section["old_roots_env"]):
        raise LaneConfigError("lanes.json: build_home.old_roots_env is the name of a variable like HAVNE_OLD_BUILD_ROOTS: the folders are never written in the file")
    bad = [t for t in section["trees"] if t in (".", "..") or "/" in t or chr(92) in t]
    if bad:
        raise LaneConfigError(f"lanes.json: build_home.trees names {bad[0]!r}; each is one folder name directly in the worktree")
    return section


UI_RUN_ENV = ("lanes.json: ui_run.env maps a build folder name in the worktree to the command (a list of non-empty "
              "strings, run there) that prints that tree's compiler environment as export lines")


def ui_run_env(proj) -> dict:
    """The project's optional ui_run.env: for each build folder name, the command that prints its compiler environment
    as `export NAME='value'` lines, used by ui-run --build for that tree's configure and build when it is a Ninja tree
    on Windows; empty when absent."""
    env = _paths(proj, "ui_run", raw=("env",)).get("env", {})
    ok = isinstance(env, dict) and all(
        isinstance(k, str) and k.strip() and k not in (".", "..") and "/" not in k and chr(92) not in k
        and isinstance(v, list) and v and all(isinstance(a, str) and a.strip() for a in v) for k, v in env.items())
    if not ok:
        raise LaneConfigError(UI_RUN_ENV)
    return env


def reap(proj) -> dict:
    """The project's optional reap section: keep, more command line patterns of long-lived services that stay; names, the
    process names reap may stop in place of its own list; grace_min, how old a parentless process is before it goes."""
    return _paths(proj, "reap", numbers=("grace_min",), lists=("keep", "names"))


LAUNCH_OS = ("windows", "linux", "macos")
POS = re.compile(r"^-?\d+,-?\d+$")


def launch(proj) -> dict:
    """The project's optional launch section for `lane open`: windows, linux and macos, each the terminal command (a list of
    words; {project}, {lane} and {cwd} are filled, {pos} becomes --pos x,y or nothing, {command} becomes the session's
    command) that opens a tab, client, the session's program and its first words ({lane}, {model} and {effort} filled; the
    defaults are in agent_tools/lane_launch.json), resume, the words that resume a coordinator's old session after a
    failed restart ({session} filled too; default the client's words with --resume {session}, ADR-0206), and pos, a
    window's x,y."""
    section = _paths(proj, "launch", "pos", lists=(*LAUNCH_OS, "client", "resume"))
    if "pos" in section and not POS.match(section["pos"]):
        raise LaneConfigError(f"lanes.json: launch.pos is x,y in whole numbers, not {section['pos']!r}")
    bad = next((k for k in LAUNCH_OS if k in section and section[k].count("{command}") != 1), None)
    if bad:
        raise LaneConfigError(f"lanes.json: launch.{bad} names {{command}} once, the word the session's command takes")
    return section


def copies(proj) -> dict:
    """The project's optional copies section: dir, the folder of the synced build copies on WSL and the Linux host, written $HOME/<folder> (a copy is dir/<worktree folder name>), wsl, the command words that run a script in WSL (absent off Windows: only the host's copies are tidied), and host_env, the name of the variable that holds the host's user@host (never the host itself); empty when absent."""
    section = _paths(proj, "copies", "dir", "host_env", lists=("wsl",))
    if not section:
        return {}
    if "dir" not in section:
        raise LaneConfigError("lanes.json: copies takes dir (and wsl on a machine that builds through WSL): add dir")
    section.setdefault("wsl", [])
    if not re.fullmatch(r"\$HOME(/[A-Za-z0-9._-]+)+", section["dir"]) or ".." in section["dir"].split("/"):
        raise LaneConfigError(f"lanes.json: copies.dir is $HOME/<folder> in plain folder names, not {section['dir']!r}")
    if "host_env" in section and not re.fullmatch(r"[A-Z][A-Z0-9_]*", section["host_env"]):
        raise LaneConfigError("lanes.json: copies.host_env is the name of a variable like HAVNE_LINUX_HOST: the host is never written in the file")
    return section


def prune(proj) -> dict:
    """The project's optional prune section: archive_dir, where prune saves a dirty worktree's changes (a relative folder is read from the profile folder), branch_days, the age in days past which a branch with no pull request is archived and deleted, and active_hours, how long after its newest change a worktree stays (6)."""
    return _paths(proj, "prune", "archive_dir", numbers=("branch_days", "active_hours"))


def _paths(proj, name: str, *keys: str, numbers: tuple = (), lists: tuple = (), raw: tuple = ()) -> dict:
    path = None if proj.profile is None else proj.profile / "lanes.json"
    if path is None or not path.is_file():
        return {}
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise LaneConfigError(f"{path.name} cannot be read: {exc}") from None
    except ValueError as exc:
        raise LaneConfigError(f"{path.name} is not JSON: {exc}") from None
    if not isinstance(config, dict):
        raise LaneConfigError(f"{path.name} is an object with a template and a board")
    section = config.get(name, {})
    if not isinstance(section, dict) or not all(k in raw or _valid(k, v, numbers, lists) for k, v in section.items()):
        raise LaneConfigError(f"{path.name}: {name} is an object of non-empty strings ({', '.join(keys)})"
                              + "".join(f" and a number above 0 ({n})" for n in numbers)
                              + "".join(f" and a list of non-empty strings ({n})" for n in lists))
    unknown = sorted(set(section) - set(keys) - set(numbers) - set(lists) - set(raw))
    if unknown:
        raise LaneConfigError(f"{path.name}: {name} has {unknown[0]}; it takes "
                              f"{', '.join(keys + numbers + lists + raw)}")
    return section


def _valid(key: str, value, numbers: tuple, lists: tuple) -> bool:
    if key in numbers:
        return _number(value)
    if key in lists:
        return isinstance(value, list) and bool(value) and all(isinstance(v, str) and v.strip() for v in value)
    return isinstance(value, str) and bool(value.strip())


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
