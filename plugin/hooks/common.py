"""What the coordination hooks share: their arguments, the project's coordination rule and stdin."""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import List, Optional

from tasks import projects
from tasks.projects import CoordinationRule, ProjectError


def parse(argv: Optional[List[str]], flags: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="An LLM Orchestrator coordination hook; the harness runs it")
    p.add_argument("--project", required=True, help="the project's name in projects.json")
    p.add_argument("--projects-file", type=Path, help="the projects.json to read (default: the checkout's)")
    for flag in flags or []:
        p.add_argument(flag, action="store_true")
    return p.parse_args(argv)


def projects_file(ns: argparse.Namespace) -> Path:
    return Path(ns.projects_file or projects.projects_path())


def load(ns: argparse.Namespace) -> CoordinationRule:
    """The project's coordination rule; raises ProjectError naming the fix."""
    try:
        project = projects.load_project(ns.project, projects_file(ns))
    except (OSError, ValueError) as exc:
        raise ProjectError(f"cannot read {projects_file(ns)}: {exc}") from None
    if project.coordination is None:
        raise ProjectError(f"project {ns.project!r} has no coordination block: add one to "
                           f"{projects_file(ns).name} (lane_prefix, coordinator, state_dir) or uninstall "
                           "the hooks with python plugin hooks <repo> --uninstall --apply")
    return project.coordination


def start_name(message: str, rule: CoordinationRule) -> Optional[str]:
    """The lane a message starts ("You are lane2 ..."), or None for any other message."""
    found = re.match(rf"\s*You are ({re.escape(rule.lane_prefix)}-?\d+)\b", message)
    return found.group(1).replace("-", "") if found else None


def tool_input(data: dict) -> dict:
    """The call's tool_input when it is an object, else an empty one."""
    found = data.get("tool_input")
    return found if isinstance(found, dict) else {}


def text(value) -> str:
    return value if isinstance(value, str) else ""


def stdin_json() -> dict:
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}
