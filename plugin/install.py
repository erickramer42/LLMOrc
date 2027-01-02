"""Installs the plugin into a target git repository: its projects.json entry, skills and MCP entry (never overwrites), and its coordination hooks and skills on request."""

import json
import os
import re
import shlex
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Tuple

from agent_tools import precheck, trunk
from plugin import clients, commit_msg_hook, coord_text, exclude, permissions, seed, settings_hooks, skill_defaults
from plugin.hooks import deny_rules
from tasks import pr_notify, profile_init
from tasks.board import Board
from tasks.projects import REPO_ROOT, CoordinationRule, ProjectError, load_project, projects_path

PLUGIN_DIR = Path(__file__).resolve().parent
MANIFEST = PLUGIN_DIR / "plugin.json"
GIT_TIMEOUT_S = 60
SKILL_MARKER = "Installed by `python plugin install`; a rerun replaces edits to this file."


class InstallError(ValueError):
    """An install that cannot go ahead; the message says why."""


class UsageError(InstallError):
    """A usage error: no git repository, or a name that is malformed or taken."""


def manifest() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def git_root(repo: str) -> Path:
    try:
        out = subprocess.run(["git", "-C", repo, "rev-parse", "--show-toplevel"], capture_output=True,
                             text=True, encoding="utf-8", timeout=GIT_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        raise UsageError(f"cannot run git on {repo}: {exc}") from None
    if out.returncode != 0 or not out.stdout.strip():
        raise UsageError(f"{repo} is not a git repository: {out.stderr.strip()}")
    return Path(out.stdout.strip()).resolve()


def _same(a: Path, b: Path) -> bool:
    return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))


def read_projects(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InstallError(f"cannot read {path}: {exc}") from None
    projects = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(projects, dict):
        raise InstallError(f"{path} has no projects object")
    return projects


def existing_entry(projects: dict, root: Path, projects_file: Path) -> Optional[str]:
    """The name of the projects.json entry whose root is this repository, or None."""
    for name, entry in projects.items():
        where = entry.get("root") if isinstance(entry, dict) else None
        if isinstance(where, str) and _same(projects_file.parent / where, root):
            return name
    return None


def _stray_root(projects: dict, name: str, projects_file: Path) -> Optional[Path]:
    """Where entry `name` points when that folder does not exist (a copied projects file), else None."""
    entry = projects.get(name)
    where = entry.get("root") if isinstance(entry, dict) else None
    if not isinstance(where, str):
        return None
    target = (projects_file.parent / where).resolve()
    return None if target.is_dir() else target


def default_name(root: Path) -> str:
    name = re.sub(r"[^a-z0-9_-]+", "-", root.name.lower()).strip("-_")[:40]
    if not profile_init.NAME.fullmatch(name):
        raise UsageError(f"cannot derive a project name from {root.name!r}; pass --name")
    return name


def _relative(path: Path, start: Path) -> str:
    try:
        return Path(os.path.relpath(path, start)).as_posix()
    except ValueError:
        return path.as_posix()


class RepoState(NamedTuple):
    """What a skill's text depends on in the target: an origin remote, a CI workflow, the trunk's name, and its files."""
    remote: bool
    workflow: bool
    base: str
    files: List[str]
    notes: List[str]


CONDITION = re.compile(r"^\{\{(if (not )?(\w+)|end)\}\}\s*$")
DEFAULT_STATE = RepoState(True, True, "origin/main", [], [])


def _blocks(text: str, state: RepoState) -> str:
    """The text with each {{if flag}} or {{if not flag}} block (flags: remote, workflow) kept or dropped, no nesting."""
    flags = {"remote": state.remote, "workflow": state.workflow}
    out, keep = [], True
    for line in text.split("\n"):
        found = CONDITION.match(line)
        if found is None:
            if keep:
                out.append(line)
        elif found.group(1) == "end":
            keep = True
        elif found.group(3) not in flags:
            raise InstallError(f"a skill template names the flag {found.group(3)!r}; the flags are {', '.join(flags)}")
        else:
            keep = flags[found.group(3)] != bool(found.group(2))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out))


def render(text: str, llmorch: str, project: str, state: RepoState = DEFAULT_STATE, python: Optional[str] = None) -> str:
    """The template with its flags' blocks resolved and {llmorch}, {project}, {base} and {python} (the interpreter on
    PATH, settings_hooks.interpreter, by default) filled in."""
    word = settings_hooks.shell_word(python or _interpreter())
    return (_blocks(text, state).replace("{llmorch}", llmorch).replace("{project}", project)
            .replace("{base}", state.base).replace("{python}", word))


def _interpreter() -> str:
    try:
        return settings_hooks.interpreter()
    except settings_hooks.SettingsError as exc:
        raise InstallError(str(exc)) from None


def repo_state(root: Path) -> RepoState:
    """The target's origin remote, CI workflow, trunk ref and files (tracked, and untracked but not ignored)."""
    run = precheck.run_process
    remote = trunk.has_remote(run, str(root))
    try:
        base, notes = trunk.base(run, str(root))
    except precheck.PrecheckError:
        base, notes = trunk.NAMES[0], ["no origin remote and no local main or master: the skills name main"]
    code, out = run(["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard"], str(root), None)
    return RepoState(remote, (root / seed.WORKFLOW).is_file(), base, out.splitlines() if code == 0 else [], notes)


def mcp_entry(spec: dict, llmorch: str, project: str, projects_file: Path) -> dict:
    entry = json.loads(render(json.dumps(spec["mcpServers"]["llmorch"]), llmorch, project))
    if spec["mcpServers"]["llmorch"].get("command") == "{python}":
        entry["command"] = _interpreter()
    if not _same(projects_file, projects_path()):
        entry["env"] = {"LLMORCH_PROJECTS_FILE": projects_file.resolve().as_posix()}
    return entry


def skills_dirs(spec: dict, names: Optional[List[str]] = None) -> List[str]:
    """The skill folders of the named clients, each once; every client's when none are named."""
    clients_ = [spec["clients"][n] for n in names] if names else list(spec["clients"].values())
    return list(dict.fromkeys(d for c in clients_ for d in c.get("skills_dirs", [])))


def planned_files(spec: dict, root: Path, llmorch: str, project: str, names: Optional[List[str]] = None,
                  state: RepoState = DEFAULT_STATE, config: Optional[dict] = None,
                  python: Optional[str] = None) -> Dict[Path, str]:
    """Each skill file's target path and rendered text, in the folders of the chosen clients; a skill with a `config` key takes its defaults and the project's block."""
    out = {}
    for skill in spec["skills"]:
        text = render((PLUGIN_DIR / skill["source"]).read_text(encoding="utf-8"), llmorch, project, state,
                      python).rstrip("\n")
        if "config" in skill:
            text = skill_defaults.render(text, skill["config"], state.files, (config or {}).get(skill["config"]))
        for folder in skills_dirs(spec, names):
            out[root / folder / skill["name"] / "SKILL.md"] = f"{text}\n\n{SKILL_MARKER}\n"
    return out


def chosen_clients(spec: dict, names: Optional[List[str]]) -> List[str]:
    """The clients to install into: the named ones in order, else the manifest's defaults."""
    names = list(dict.fromkeys(names or spec["install"]["default_clients"]))
    unknown = [n for n in names if n not in spec["clients"]]
    if unknown:
        raise UsageError(f"unknown client {', '.join(unknown)}; known: {', '.join(sorted(spec['clients']))}")
    return names


def _client_plans(spec: dict, root: Path, names: List[str], entry: dict) -> Dict[str, Tuple[Path, Optional[str], str]]:
    out = {}
    for name in names:
        client = spec["clients"][name]
        path = root / client["file"]
        try:
            text, state = clients.plan(client, path, clients.entry_for(client, entry))
        except clients.ConfigError as exc:
            raise InstallError(str(exc)) from None
        out[name] = (path, text, state)
    return out


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _place(files: Dict[Path, str], root: Path, adopt: bool = False) -> Dict[str, List[str]]:
    """Writes each file that is missing or that the plugin wrote (it holds the marker line) and differs; keeps any
    other, unless adopt rewrites it with the marker (the files are the plugin's own skill paths)."""
    done: Dict[str, List[str]] = {"created": [], "updated": [], "adopted": [], "unchanged": [], "kept": []}
    for path, text in files.items():
        rel = path.relative_to(root).as_posix()
        have = path.read_text(encoding="utf-8", errors="replace") if path.exists() else None
        state = ("created" if have is None else "unchanged" if have == text
                 else "updated" if SKILL_MARKER in have else "adopted" if adopt else "kept")
        if state in ("created", "updated", "adopted"):
            _write(path, text)
        done[state].append(rel)
    return done


def skill_config(project: str, projects_file: Path) -> dict:
    """The project's `skills` blocks as skill name to key-value dict; empty when the project does not load."""
    try:
        return {k: dict(v) for k, v in load_project(project, projects_file).skills}
    except (ProjectError, OSError, ValueError):
        return {}


def stale_skills(root: Path, spec: dict, project: str, names: List[str],
                 projects_file: Optional[Path] = None) -> Tuple[List[str], List[str]]:
    """The skill files at the plugin's paths that differ from its copy now: (marked, unmarked)."""
    root = Path(root).resolve()
    config = skill_config(project, Path(projects_file or projects_path()))
    planned = planned_files(spec, root, _relative(REPO_ROOT, root), project, names, repo_state(root), config)
    marked, unmarked = [], []
    for path, text in planned.items():
        have = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else text
        if have != text:
            (marked if SKILL_MARKER in have else unmarked).append(_rel(root, path))
    return marked, unmarked


def _profile(root: Path, name: Optional[str], projects_file: Path, profiles_dir: Optional[Path],
             local_review: bool = True) -> Tuple[str, dict]:
    """The project's name and what happened to its entry; drafts one when none names this root."""
    projects = read_projects(projects_file)
    found = existing_entry(projects, root, projects_file)
    if found:
        return found, {"entry": "unchanged"}
    name = name or default_name(root)
    stray = _stray_root(projects, name, projects_file)
    if stray is not None:
        raise UsageError(f"{projects_file} names {name!r} with a root that resolves to {stray}, not {root}: "
                         f"use the real projects file (LLMORCH_PROJECTS_FILE) or correct that root")
    try:
        made = profile_init.init(str(root), name, profiles_dir=profiles_dir, projects_file=projects_file,
                                 local_review=local_review)
    except profile_init.NameTaken as exc:
        raise UsageError(str(exc)) from None
    except profile_init.InitError as exc:
        raise InstallError(str(exc)) from None
    return name, {"entry": "created", "profile": made["profile"], "edit": made["edit"]}


def _settings_plans(spec: dict, root: Path, names: List[str], llmorch: str, commit: bool) -> Dict[Path, Tuple[dict, dict, Dict[str, List[str]]]]:
    """Each chosen client's settings file with the base permissions merged in: (before, after, rules added)."""
    out = {}
    for n in names:
        where = spec["clients"][n].get("settings")
        if where and root / where not in out:
            try:
                before = settings_hooks.read(root / where)
                merged, added = permissions.merge(before, llmorch, None if commit else REPO_ROOT.as_posix())
                merged, added["attribution"] = permissions.with_attribution(merged)
                out[root / where] = (before, merged, added)
            except settings_hooks.SettingsError as exc:
                raise InstallError(str(exc)) from None
    return out


def _instruction_files(spec: dict, root: Path, names: List[str]) -> List[Path]:
    """The agent-instructions files to draft: the chosen clients', unless the repository already has one."""
    if any((root / c["instructions"]).exists() for c in spec["clients"].values() if "instructions" in c):
        return []
    return [root / f for f in dict.fromkeys(spec["clients"][n]["instructions"] for n in names if "instructions" in spec["clients"][n])]


def _profile_folder(project: str, projects_file: Path) -> Optional[Path]:
    try:
        return load_project(project, projects_file).profile
    except (ProjectError, OSError, ValueError):
        return None


def _layers(folder: Optional[Path]) -> List[str]:
    try:
        return [str(x["layer"]) for x in json.loads((folder / "profile.json").read_text(encoding="utf-8"))["layers"]]
    except (AttributeError, OSError, ValueError, KeyError, TypeError):
        return []


def _extras(spec: dict, root: Path, names: List[str], llmorch: str, project: str, projects_file: Path,
            state: RepoState, settings: dict) -> Tuple[dict, List[Path]]:
    """Seeds the precheck commands, merges the base permissions and drafts the instructions file; (what happened, paths written or planned)."""
    folder = _profile_folder(project, projects_file)
    found = seed.detect_checks(state.files, root) if not state.workflow else []
    checks = seed.seed_checks(folder, found) if not state.workflow else "skipped: the repository has a CI workflow"
    rules = {_rel(root, p): settings_hooks.apply(p, before, after) for p, (before, after, _) in settings.items()}
    drafted = {}
    for path in _instruction_files(spec, root, names):
        _write(path, seed.instructions(root, project, llmorch, _layers(folder), found, state.remote, state.base,
                                       settings_hooks.shell_word(_interpreter())))
        drafted[_rel(root, path)] = "created"
    return ({"checks": checks, "precheck_checks": found, "permissions": rules, "instructions": drafted or "kept: the repository has one"},
            [*settings, *(root / p for p in drafted)])


def _rel(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def install(repo: str, name: Optional[str] = None, projects_file: Optional[Path] = None,
            profiles_dir: Optional[Path] = None, client_names: Optional[List[str]] = None,
            commit: bool = False, local_review: bool = True, apply: bool = False,
            user_attribution_off: bool = False, user_settings: Optional[Path] = None, adopt: bool = False) -> dict:
    """Names the repository in projects.json (drafting its profile when no entry names it), then
    writes each skill and each client's MCP entry that is missing; refreshes a skill file it wrote (marked) that differs;
    keeps every other file and entry that exists, except that adopt rewrites an unmarked file at a skill path of its own.
    Without commit the written paths go into .git/info/exclude, so nothing shows in git status; with apply a
    commit-msg hook refusing attribution trailers is written, an existing one kept and run first (ADR-0119)."""
    root = git_root(repo)
    projects_file = Path(projects_file or projects_path()).resolve()
    spec = manifest()
    names = chosen_clients(spec, client_names)
    llmorch = _relative(REPO_ROOT, root)
    probe = existing_entry(read_projects(projects_file), root, projects_file) or name or default_name(root)
    _client_plans(spec, root, names, mcp_entry(spec, llmorch, probe, projects_file))
    settings = _settings_plans(spec, root, names, llmorch, commit)
    hook = _hook_plan(root)
    user = _user_plan(user_settings or user_settings_path()) if user_attribution_off else None
    project, entry = _profile(root, name, projects_file, profiles_dir, local_review)
    plans = _client_plans(spec, root, names, mcp_entry(spec, llmorch, project, projects_file))
    state = repo_state(root)
    placed = planned_files(spec, root, llmorch, project, names, state, skill_config(project, projects_file))
    files = _place(placed, root, adopt)
    for path, text, _ in plans.values():
        if text is not None:
            _write(path, text)
    extras, more = _extras(spec, root, names, llmorch, project, projects_file, state, settings)
    mcp = {n: {"file": _rel(root, path), "llmorch": st} for n, (path, _, st) in plans.items()}
    hidden = [] if commit else _exclude(root, [*placed, *(p for p, _, _ in plans.values()), *more])
    if apply and hook.state != "unchanged":
        commit_msg_hook.apply(hook)
    attribution = _user_apply(user) if user else None
    return {"repo": root.as_posix(), "project": project, "projects_file": projects_file.as_posix(),
            **entry, "mode": "commit" if commit else "local", "remote": state.remote, "trunk": state.base,
            "workflow": state.workflow, "skills": files, **_kept_note(files), "mcp": mcp, **extras, "exclude": hidden,
            "commit_msg_hook": _hook_answer(hook, apply),
            **({"user_attribution": attribution} if attribution else {}),
            "next": next_step(project, llmorch, entry.get("edit") or [])}


def _kept_note(files: Dict[str, List[str]]) -> dict:
    return {"skills_note": "kept: a skill file without the marker line is the repository's own; rerun install --adopt to rewrite it with the marker"} if files["kept"] else {}


def user_settings_path() -> Path:
    return Path.home() / CLIENT_DIR / "settings.json"


def _user_plan(path: Path) -> Tuple[Path, dict, dict, str]:
    """The user's settings file with the attribution object merged in: (path, before, after, state); read now so a refusal writes nothing."""
    try:
        before = settings_hooks.read(path)
    except settings_hooks.SettingsError as exc:
        raise InstallError(str(exc)) from None
    after, state = permissions.with_attribution(before)
    return path, before, after, state


def _user_apply(plan: Tuple[Path, dict, dict, str]) -> dict:
    """Writes the user's settings after copying an existing file to settings.json.bak-<local time>; nothing when it needs no change."""
    path, before, after, state = plan
    if after == before:
        return {"file": path.as_posix(), "state": state}
    backup = ""
    if path.exists():
        copy = path.with_name(f"{path.name}.bak-{datetime.now():%Y%m%d-%H%M%S}")
        shutil.copy2(path, copy)
        backup = copy.name
    settings_hooks.apply(path, before, after)
    return {"file": path.as_posix(), "state": state, **({"backup": backup} if backup else {})}


def _hook_plan(root: Path) -> commit_msg_hook.Plan:
    try:
        return commit_msg_hook.plan(root)
    except commit_msg_hook.HookError as exc:
        raise InstallError(str(exc)) from None


def _hook_answer(hook: commit_msg_hook.Plan, apply: bool) -> dict:
    done = {"unchanged": "unchanged", "create": "created", "update": "updated", "merge": "merged"}[hook.state]
    kept = f"; the existing hook is moved to {commit_msg_hook.LOCAL} and runs first" if hook.chain else ""
    return {"file": hook.path.as_posix(), "state": done if apply or hook.state == "unchanged" else "dry run",
            "note": "" if apply or hook.state == "unchanged" else f"pass --apply to {hook.state} it{kept}"}


def _exclude(root: Path, paths: List[Path]) -> List[str]:
    """The exclude lines this install added to the repository's .git/info/exclude."""
    try:
        return exclude.add(exclude.exclude_file(root), exclude.top_levels(root, paths))[0]
    except exclude.ExcludeError as exc:
        raise InstallError(str(exc)) from None


def next_step(project: str, llmorch: str, edit: List[str]) -> str:
    check = f"{settings_hooks.shell_word(_interpreter())} {llmorch}/plugin check . --project {project}"
    if edit:
        return (f"edit the marked lines in {llmorch}/profiles/{project}/ ({', '.join(edit)}), "
                f"then run {check}")
    return f"run {check}, then review a branch with the llmorch-review-pr skill"


CLIENT_DIR = ".claude"
SETTINGS = f"{CLIENT_DIR}/settings.json"
LOCAL_SETTINGS = f"{CLIENT_DIR}/settings.local.json"


def main_root(root: Path) -> Path:
    """The repository's main checkout, which a lane's worktree shares a git common directory with."""
    try:
        out = subprocess.run(["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                             capture_output=True, text=True, encoding="utf-8", timeout=GIT_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return root
    return Path(out.stdout.strip()).parent.resolve() if out.returncode == 0 and out.stdout.strip() else root


def hooks(repo: str, project: Optional[str] = None, projects_file: Optional[Path] = None,
          apply: bool = False, uninstall: bool = False, replace: Optional[List[str]] = None) -> dict:
    """Merges the project's coordination hooks into the repository's client settings, or takes them
    out with uninstall; writes only with apply, and keeps every hook it does not own, except the ones
    replace (and the project's coordination.replaces) match in the settings and the local settings (ADR-0138)."""
    root = git_root(repo)
    projects_file = Path(projects_file or projects_path()).resolve()
    paths = {"settings": root / SETTINGS, "local": root / LOCAL_SETTINGS}
    try:
        if uninstall:
            plans = {"settings": settings_hooks.plan(paths["settings"], None)}
        else:
            wanted, replaces = _wanted(root, project, projects_file, replace or [])
            plans = {"settings": settings_hooks.plan(paths["settings"], wanted, replaces),
                     "local": settings_hooks.plan(paths["local"], [], replaces)}
    except settings_hooks.SettingsError as exc:
        raise InstallError(str(exc)) from None
    if apply and not uninstall:
        unresolved(wanted)
    report = [{**h, "file": paths[k].name} for k, (_, _, rows) in plans.items() for h in rows]
    wrote = {k: settings_hooks.apply(paths[k], before, after) if apply else "dry run"
             for k, (before, after, _) in plans.items()}
    changed = [h for h in report if h["state"] != "unchanged"]
    return {"repo": root.as_posix(), "settings": SETTINGS, "hooks": report, "result": wrote["settings"],
            **({"local_result": wrote["local"]} if "local" in wrote and any(h["file"] == "settings.local.json" for h in report) else {}),
            "next": ("rerun with --apply to write it" if changed and not apply else "nothing to change" if not changed
                     else f"restart the session so the client reads {SETTINGS}")}


def unresolved(found: List[settings_hooks.Hook], which=None) -> None:
    """Raises InstallError naming the interpreter of a hook command that is not on PATH: a client runs a hook whose
    command is not found as a non-blocking error, so the gate would stop gating."""
    which = which or shutil.which
    missing = sorted({w for w in (shlex.split(h.command)[0] for h in found) if not which(w)})
    if missing:
        raise InstallError(f"the hook commands name {', '.join(missing)}, which is not on PATH: install Python 3 or put "
                           "it on PATH, then rerun; nothing was written")


def _coordination(root: Path, project: Optional[str], projects_file: Path) -> Tuple[str, CoordinationRule]:
    name = project or existing_entry(read_projects(projects_file), root, projects_file)
    if not name:
        raise UsageError(f"{root.name} has no entry in {projects_file}: run python plugin install first or pass --project")
    try:
        rule = load_project(name, projects_file).coordination
    except (ProjectError, OSError, ValueError) as exc:
        raise InstallError(str(exc)) from None
    if rule is None:
        raise InstallError(f"project {name!r} has no coordination block: add lane_prefix, coordinator and "
                           f"state_dir under \"coordination\" in {projects_file} (docs/usage.md)")
    return name, rule


def coord(repo: str, project: Optional[str] = None, projects_file: Optional[Path] = None,
          apply: bool = False, uninstall: bool = False, role: Optional[str] = None,
          client_names: Optional[List[str]] = None) -> dict:
    """Writes the coordinator and lane skills and the silent-terminal output style, rendered from the
    project's coordination block; writes only with apply. A file the plugin wrote is refreshed when it
    differs, a file it did not write is kept, and uninstall removes only the files it wrote (ADR-0138). With a
    role, the other role's skill the plugin wrote is removed and one it did not write is kept (ADR-0146). With client names (or the block's `clients`), the skills go only into those clients' skill folders and a marked file in another is removed."""
    root = git_root(repo)
    projects_file = Path(projects_file or projects_path()).resolve()
    name, rule = _coordination(root, project, projects_file)
    config = {skill: dict(values) for skill, values in load_project(name, projects_file).skills}
    board = _relative(rule.state_dir / rule.board_file, root)
    try:
        scratch = coord_text.scratch_folder(rule, root)
    except ValueError as exc:
        raise InstallError(str(exc)) from None
    given = coord_text.values(rule, board, scratch, name)
    chosen = list(client_names or rule.clients)
    folders = skills_dirs(manifest(), chosen_clients(manifest(), chosen)) if chosen else None
    try:
        files = coord_text.planned(manifest(), root, given, config=config, every=True)
        mine = coord_text.planned(manifest(), root, given, role, config, skills_dirs=folders)
    except ValueError as exc:
        raise InstallError(str(exc)) from None
    rows = []
    for path, text in files.items():
        found = coord_text.state(path, text, uninstall or path not in mine)
        if not text and found == "unchanged":
            continue
        rows.append({"file": path.relative_to(root).as_posix(), "state": found})
        if apply and found in ("created", "updated"):
            _write(path, text)
        elif apply and found == "removed":
            path.unlink()
            _prune(path.parent, root)
    changed = [r for r in rows if r["state"] in ("created", "updated", "removed")]
    return {"repo": root.as_posix(), "files": rows, "skipped": coord_text.unconfigured(manifest(), config),
            "result": ("written" if changed else "unchanged") if apply else "dry run",
            "next": ("rerun with --apply to write it" if changed and not apply else "nothing to change" if not changed
                     else "select the style with /output-style, and start lanes from the coordinator skill")}


def _prune(folder: Path, root: Path) -> None:
    while folder != root and folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()
        folder = folder.parent


def _wanted(root: Path, project: Optional[str], projects_file: Path,
            replace: List[str]) -> Tuple[List[settings_hooks.Hook], Tuple[str, ...]]:
    name, rule = _coordination(root, project, projects_file)
    if rule.deny_file is not None:
        try:
            deny_rules.load_rules(rule.deny_file)
        except deny_rules.DenyFileError as exc:
            raise InstallError(str(exc)) from None
    for pattern in replace:
        try:
            re.compile(pattern)
        except re.error as exc:
            raise UsageError(f"--replace {pattern!r} is not a regular expression ({exc}); it matches a hook command to remove") from None
    args = f"--project {name}"
    if not _same(projects_file, projects_path()):
        args += f' --projects-file "{projects_file.as_posix()}"'
    inbox = pr_notify.inbox_file(Board(projects_file=projects_file), name) is not None
    found = settings_hooks.wanted(_relative(REPO_ROOT, main_root(root)), args, rule.deny_file is not None, inbox,
                                  _interpreter(), restart=rule.restart is not None)
    return found, tuple(dict.fromkeys([*rule.replaces, *replace]))
