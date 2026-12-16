"""Installs the plugin into a target git repository: its projects.json entry, skills and MCP entry; never overwrites."""

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from plugin import clients
from tasks import profile_init
from tasks.projects import REPO_ROOT, projects_path

PLUGIN_DIR = Path(__file__).resolve().parent
MANIFEST = PLUGIN_DIR / "plugin.json"
GIT_TIMEOUT_S = 60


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


def render(text: str, llmorch: str, project: str) -> str:
    return text.replace("{llmorch}", llmorch).replace("{project}", project)


def mcp_entry(spec: dict, llmorch: str, project: str, projects_file: Path) -> dict:
    entry = json.loads(render(json.dumps(spec["mcpServers"]["llmorch"]), llmorch, project))
    if not _same(projects_file, projects_path()):
        entry["env"] = {"LLMORCH_PROJECTS_FILE": projects_file.resolve().as_posix()}
    return entry


def planned_files(spec: dict, root: Path, llmorch: str, project: str) -> Dict[Path, str]:
    """Each skill file's target path and rendered text."""
    out = {}
    for skill in spec["skills"]:
        text = render((PLUGIN_DIR / skill["source"]).read_text(encoding="utf-8"), llmorch, project)
        for folder in spec["install"]["skills_dirs"]:
            out[root / folder / skill["name"] / "SKILL.md"] = text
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


def _place(files: Dict[Path, str], root: Path) -> Dict[str, List[str]]:
    done: Dict[str, List[str]] = {"created": [], "unchanged": [], "kept": []}
    for path, text in files.items():
        rel = path.relative_to(root).as_posix()
        if not path.exists():
            _write(path, text)
            done["created"].append(rel)
        else:
            same = path.read_text(encoding="utf-8", errors="replace") == text
            done["unchanged" if same else "kept"].append(rel)
    return done


def _profile(root: Path, name: Optional[str], projects_file: Path,
             profiles_dir: Optional[Path]) -> Tuple[str, dict]:
    """The project's name and what happened to its entry; drafts one when none names this root."""
    projects = read_projects(projects_file)
    found = existing_entry(projects, root, projects_file)
    if found:
        return found, {"entry": "unchanged"}
    name = name or default_name(root)
    try:
        made = profile_init.init(str(root), name, profiles_dir=profiles_dir, projects_file=projects_file)
    except profile_init.NameTaken as exc:
        raise UsageError(str(exc)) from None
    except profile_init.InitError as exc:
        raise InstallError(str(exc)) from None
    return name, {"entry": "created", "profile": made["profile"], "edit": made["edit"]}


def install(repo: str, name: Optional[str] = None, projects_file: Optional[Path] = None,
            profiles_dir: Optional[Path] = None, client_names: Optional[List[str]] = None) -> dict:
    """Names the repository in projects.json (drafting its profile when no entry names it), then
    writes each skill and each client's MCP entry that is missing; keeps every file and entry that exists."""
    root = git_root(repo)
    projects_file = Path(projects_file or projects_path()).resolve()
    spec = manifest()
    names = chosen_clients(spec, client_names)
    llmorch = _relative(REPO_ROOT, root)
    probe = existing_entry(read_projects(projects_file), root, projects_file) or name or default_name(root)
    _client_plans(spec, root, names, mcp_entry(spec, llmorch, probe, projects_file))
    project, entry = _profile(root, name, projects_file, profiles_dir)
    plans = _client_plans(spec, root, names, mcp_entry(spec, llmorch, project, projects_file))
    files = _place(planned_files(spec, root, llmorch, project), root)
    for path, text, _ in plans.values():
        if text is not None:
            _write(path, text)
    mcp = {n: {"file": path.relative_to(root).as_posix(), "llmorch": state} for n, (path, _, state) in plans.items()}
    return {"repo": root.as_posix(), "project": project, "projects_file": projects_file.as_posix(),
            **entry, "skills": files, "mcp": mcp, "next": next_step(project, llmorch, entry.get("edit") or [])}


def next_step(project: str, llmorch: str, edit: List[str]) -> str:
    check = f"python {llmorch}/plugin check . --project {project}"
    if edit:
        return (f"edit the marked lines in {llmorch}/profiles/{project}/ ({', '.join(edit)}), "
                f"then run {check}")
    return f"run {check}, then review a branch with the llmorch-review-pr skill"
