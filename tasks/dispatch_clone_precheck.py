"""The precheck in a run_in job's clone (ADR-0184): the reduced projects file the runner writes there, and the brief's line on it."""

import json
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

from tasks import dispatch_iso
from tasks.projects import ProjectError, load_project

FILE = ".git/llmorc/projects.json"
ROOT_FROM_FILE = "../.."
END = "LLMORC_PROJECTS"
WRITE_S = 60


def held(tree: Path) -> bool:
    """Whether the clone of this tree holds the precheck itself."""
    return (tree / "agent_tools" / "precheck.py").is_file()


def _profile(cfg, tree: Path) -> str:
    """The project's profile folder as a path in the repository, when the tree holds its lanes.json, else empty."""
    try:
        live = load_project(cfg.project, cfg.projects_file).live_profile
        rel = live.relative_to(Path(cfg.repo).resolve()).as_posix() if live else ""
    except (ProjectError, OSError, ValueError):
        return ""
    return rel if rel and (tree / rel / "lanes.json").is_file() else ""


def reduced(cfg, tree: Path) -> dict:
    """The projects file for the clone: only what the precheck reads, each path relative to the file, nothing of the host's."""
    entry = {"root": ROOT_FROM_FILE, "clone_trunk": cfg.trunk}
    profile = _profile(cfg, tree)
    if profile:
        entry["profile"] = f"{ROOT_FROM_FILE}/{profile}"
    return {"projects": {cfg.project: entry}}


def command(cfg) -> str:
    return f"LLMORCH_PROJECTS_FILE={FILE} python3 -m agent_tools precheck origin/{cfg.trunk}..HEAD --project {cfg.project}"


def note(cfg, tree: Path) -> str:
    """The brief's line for a sandboxed job: the precheck command that works in its clone, or that none does."""
    if not held(tree):
        return ("The precheck does not run in this clone (it holds no agent_tools): none of its checks has run until CI. "
                "Skip the precheck named above.")
    said = "" if _profile(cfg, tree) else " The project profile's precheck settings are not in the clone, so those checks do not run."
    return (f"In this clone the precheck is `{command(cfg)}`, run from the clone's top; it replaces the precheck named above. "
            f"It compiles the changed Python, runs the changed test files and names what needs the host.{said}")


def write(cfg, tree: Path, job, run: Callable = subprocess.run) -> Optional[str]:
    """The reduced file written into the started job's clone, outside its tracked tree; why it could not be, else None."""
    if not held(tree):
        return None
    script = f"set -eu\nmkdir -p .git/llmorc\ncat > {FILE} <<'{END}'\n{json.dumps(reduced(cfg, tree))}\n{END}\n"
    argv = dispatch_iso.entry(cfg.run_in, job.clone, f"{job.name}-precheck", "inside", str(WRITE_S), interactive=True)
    try:
        out = dispatch_iso._call(argv, job.step_env(), run, WRITE_S, script.encode("utf-8"))
    except (OSError, subprocess.TimeoutExpired) as exc:
        why = str(exc)
    else:
        why = "" if out.returncode == 0 else f"exit {out.returncode}: {dispatch_iso.said(out, 200)}"
    if not why:
        return None
    print(f"dispatch: the precheck's projects file was not written into {job.clone}: {why}", file=sys.stderr)
    return why
