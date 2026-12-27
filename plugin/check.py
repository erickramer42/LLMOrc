"""Checks an install through its installed entry points: each skill's shell commands and the MCP entry, no model."""

import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path, PurePosixPath
from typing import Callable, Dict, List, Optional, Tuple

from agent_tools import precheck
from llmorch import profiles
from plugin import clients, commit_msg_hook, install, settings_hooks
from tasks.projects import ProjectError, load_project

FIXTURE = install.PLUGIN_DIR / "check_fixture.json"
SHELL_COMMAND = re.compile(r'^\s*("[^"\n]+"|\S+) (\S+/agent_tools) ([a-z][a-z-]*)', re.MULTILINE)
STEP_TIMEOUT_S = 120
LIST_LIMIT = 30


class CheckFailed(RuntimeError):
    """A step of the check failed; the message names the step."""


def resolve(command: str, what: str, which: Callable[[str], Optional[str]] = shutil.which) -> str:
    """The command as written (a shell word, quotes stripped), found on PATH as a client would run it; fails naming the
    missing interpreter."""
    word = command[1:-1] if len(command) >= 2 and command[0] == command[-1] == '"' else command
    found = which(word)
    if not found:
        raise CheckFailed(f"{what} names {word}, which is not on PATH, so it cannot start: install Python 3 or put it "
                          "on PATH, or rerun the install so it names the interpreter found here")
    return found


def installed_skills(root: Path, spec: dict, names: Optional[List[str]] = None) -> List[Path]:
    """Each skill's file in the folders of the clients (named, else every client's); a missing one fails the check."""
    paths = [root / folder / s["name"] / "SKILL.md" for folder in install.skills_dirs(spec, names) for s in spec["skills"]]
    missing = [p.relative_to(root).as_posix() for p in paths if not p.is_file()]
    if missing:
        raise CheckFailed(f"skills not installed: {', '.join(missing)}; run the install")
    return paths


def shell_commands(texts: List[str], which: Callable[[str], Optional[str]] = shutil.which) -> List[List[str]]:
    """Each distinct agent_tools command the skills name, as the argv of its --help behind the interpreter they name."""
    seen = sorted({m.groups() for t in texts for m in SHELL_COMMAND.finditer(t)})
    if not seen:
        raise CheckFailed("the installed skills name no agent_tools command")
    return [[resolve(python, "the installed skills' command", which), tool, cmd, "--help"] for python, tool, cmd in seen]


def run_shell(root: Path, argv: List[str]) -> str:
    try:
        out = subprocess.run(argv, cwd=root, capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=STEP_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        raise CheckFailed(f"{shlex.join(argv[1:])}: {exc}") from None
    if out.returncode != 0:
        raise CheckFailed(f"{shlex.join(argv[1:])} exited {out.returncode}: {out.stderr.strip()[-400:]}")
    return argv[2]


def client_entries(root: Path, spec: dict) -> Dict[str, dict]:
    """The llmorch entry of each client whose config file holds one, as the install wrote it."""
    found = {}
    for name, client in spec["clients"].items():
        try:
            entry = clients.read_entry(client, root / client["file"])
        except clients.ConfigError as exc:
            raise CheckFailed(str(exc)) from None
        if entry is None:
            continue
        if entry.get("type", "stdio") != "stdio" or not entry.get("command"):
            raise CheckFailed(f"the llmorch entry in {client['file']} is not a stdio command")
        found[name] = entry
    if not found:
        files = ", ".join(c["file"] for c in spec["clients"].values())
        raise CheckFailed(f"no llmorch entry in any of {files}; run the install")
    return found


def expect(fixture: dict, answer: dict) -> List[str]:
    """Each finding whose outcome differs from the fixture's, as a line; empty when all match."""
    got = [r["outcome"] for r in answer.get("results", [])]
    want = [f["expect"] for f in fixture["findings"]]
    if len(got) != len(want):
        return [f"{len(got)} outcomes for {len(want)} findings"]
    return [f"finding {i}: {g}, expected {w}" for i, (g, w) in enumerate(zip(got, want)) if g != w]


async def _session(entry: dict, root: Path, project: str, fixture: dict) -> dict:
    import anyio
    from mcp import Client, StdioServerParameters

    params = StdioServerParameters(command=entry["command"], args=list(entry.get("args", [])),
                                   cwd=str(root), env={**os.environ, **entry.get("env", {})})
    findings = [{k: f[k] for k in ("claim", "file", "quote")} for f in fixture["findings"]]
    with anyio.fail_after(STEP_TIMEOUT_S):
        async with Client(params) as client:
            tools = {t.name for t in (await client.list_tools()).tools}
            verified = await client.call_tool("verify_findings", {"diff": fixture["diff"], "findings": findings})
            rules = await client.call_tool("rules_for_paths", {"project": project, "paths": fixture["paths"]})
    for name, res in (("verify_findings", verified), ("rules_for_paths", rules)):
        if res.is_error:
            raise CheckFailed(f"{name}: {res.content[0].text if res.content else 'error'}")
    return {"tools": len(tools), "verify": verified.structured_content, "rules": rules.structured_content}


def check(repo: str, project: Optional[str] = None, fixture_path: Path = FIXTURE) -> dict:
    """Runs each skill's agent_tools command's --help and, through the installed MCP entry,
    verify_findings on the fixture and rules_for_paths for the project; raises CheckFailed."""
    import anyio

    root = install.git_root(repo)
    spec = install.manifest()
    entries = client_entries(root, spec)
    texts = [p.read_text(encoding="utf-8") for p in installed_skills(root, spec, list(entries))]
    projects_file = Path(next(iter(entries.values())).get("env", {}).get("LLMORCH_PROJECTS_FILE") or install.projects_path())
    project = project or _project(root, projects_file)
    shell = [run_shell(root, argv) for argv in shell_commands(texts)]
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    sessions = {}
    for name, entry in entries.items():
        entry = {**entry, "command": resolve(entry["command"], f"the {name} MCP entry")}
        try:
            sessions[name] = anyio.run(_session, entry, root, project, fixture)
        except CheckFailed:
            raise
        except Exception as exc:
            raise CheckFailed(f"the {name} MCP entry: {type(exc).__name__}: {exc}") from None
        wrong = expect(fixture, sessions[name]["verify"])
        if wrong:
            raise CheckFailed(f"verify_findings on the fixture through the {name} entry: " + "; ".join(wrong))
    got = next(iter(sessions.values()))
    return {"repo": root.as_posix(), "project": project, "shell": shell,
            "mcp_tools": {n: s["tools"] for n, s in sessions.items()},
            "verify": got["verify"]["counts"], "unmatched": got["rules"].get("unmatched", []),
            "unlayered": unlayered(root, project, projects_file), "commit_msg_hook": _hook(root),
            "attribution": attribution(root, install.manifest()),
            "hooks": stale_hooks(root, project, projects_file),
            "skills": skills(root, install.manifest(), project, list(entries), projects_file)}


def stale_hooks(root: Path, project: str, projects_file: Path) -> Dict[str, object]:
    """The coordination hooks the project's settings lack or hold outdated; a report with the fix when any, empty when the project has no coordination block."""
    try:
        found = install.hooks(str(root), project, projects_file)
    except (install.InstallError, install.UsageError):
        return {}
    missing = [h["hook"] for h in found["hooks"] if h["state"] != "unchanged" and h.get("file") == "settings.json"]
    return {"missing": missing, **({"note": "the settings lack current coordination hooks: run python plugin hooks --apply, then restart the session"} if missing else {})}


def attribution(root: Path, spec: dict, user: Optional[Path] = None) -> Dict[str, object]:
    """Whether the project's or the user's settings set `attribution`; a report with the fix when neither does."""
    where = [root / spec["clients"]["mcp-json"]["settings"], user or install.user_settings_path()]
    try:
        found = {name: "attribution" in settings_hooks.read(path)
                 for name, path in zip(("project", "user"), where)}
    except settings_hooks.SettingsError as exc:
        raise CheckFailed(str(exc)) from None
    return {**found, **({} if any(found.values()) else {
        "note": "neither the project's settings nor yours set attribution: run install, or install --user-attribution-off"})}


def skills(root: Path, spec: dict, project: str, names: List[str], projects_file: Optional[Path] = None) -> Dict[str, object]:
    """The skill files at the plugin's paths that differ from its copy, marked (stale) and unmarked; a report with the fix when any does."""
    stale, unmarked = install.stale_skills(root, spec, project, names, projects_file)
    return {"stale": stale, "unmarked": unmarked,
            **({"note": "an installed skill differs from the plugin's copy: rerun plugin install"} if stale else {}),
            **({"unmarked_note": "an unmarked skill file differs from the plugin's copy: rerun plugin install --adopt"} if unmarked else {})}


def _hook(root: Path) -> Dict[str, str]:
    """Whether the commit-msg hook that refuses attribution trailers is in place; a report, not a failure."""
    try:
        found = commit_msg_hook.state(root)
    except commit_msg_hook.HookError as exc:
        raise CheckFailed(str(exc)) from None
    note = {"installed": "", "outdated": "the hook differs from the plugin's: run install --apply",
            "missing": "no commit-msg hook that refuses attribution trailers: run install --apply"}[found]
    return {"state": found, **({"note": note} if note else {})}


def unlayered(root: Path, project: str, projects_file: Path) -> Dict[str, object]:
    """The tracked source files no layer pattern of the project's profile matches, which get the fallback layer's note."""
    try:
        folder = load_project(project, projects_file).profile
        profile = profiles.load(folder, drafts=True) if folder else None
    except (ProjectError, profiles.ProfileError, OSError, ValueError) as exc:
        raise CheckFailed(f"the profile of {project}: {exc}") from None
    if profile is None:
        return {"profile": None}
    code, out = precheck.run_process(["git", "-C", str(root), "ls-files", "-z"], str(root), None)
    if code != 0:
        raise CheckFailed(f"git ls-files failed in {root}: {out.strip()[:200]}")
    exts = _extensions(profile.index)
    real = [p for p in out.split("\0") if p and PurePosixPath(p).suffix in exts]
    loose = [p for p in real if profile.layer_of(p) is profile.fallback]
    return {"profile": profile.name, "source_files": len(real), "files": loose[:LIST_LIMIT],
            "more": max(0, len(loose) - LIST_LIMIT)}


def _extensions(language: Optional[str]) -> Tuple[str, ...]:
    from llmorch.indexer import LANGUAGES
    chosen = [LANGUAGES[language]] if language else list(LANGUAGES.values())
    return tuple(e for spec in chosen for e in spec.extensions)


def _project(root: Path, projects_file: Path) -> str:
    name = install.existing_entry(install.read_projects(projects_file), root, projects_file)
    if not name:
        raise CheckFailed(f"no project in {projects_file.name} has its root at {root.as_posix()}; "
                          "run the install or pass --project")
    return name
