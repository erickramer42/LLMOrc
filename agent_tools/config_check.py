"""A projects.json checked against the main checkout's own loader, so an edit that only a change not yet pulled understands is caught before the hooks meet it."""

import json
import subprocess
import sys
from pathlib import Path
from typing import List

from agent_tools import egress_report
from tasks.projects import REPO_ROOT, projects_path

CHILD = Path(__file__).resolve().with_name("config_check_child.py")
TIMEOUT_S = 120


class ConfigCheckError(Exception):
    """The check could not run; the message names the fix."""


def checkout() -> Path:
    """The main checkout of this repository: the checkout whose code the hooks and the dispatcher run."""
    try:
        out = subprocess.run(["git", "-C", str(REPO_ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                             capture_output=True, text=True, timeout=10, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        raise ConfigCheckError(f"cannot find the main checkout from {REPO_ROOT}: run it inside the repository") from None
    root = Path(out).parent if out else None
    if root is None or not (root / "tasks" / "projects.py").is_file():
        raise ConfigCheckError(f"{root} is not a checkout with tasks/projects.py: pass --main")
    return root


def run(where: Path, projects: Path, names: List[str]) -> List[dict]:
    """Each project's result from the main checkout's loader: its error, the keys whose removal alone clears it, and the
    keys no code there reads."""
    if not projects.is_file():
        raise ConfigCheckError(f"no {projects}: pass --projects-file")
    try:
        done = subprocess.run([sys.executable, "-I", str(CHILD), str(where), str(projects), *names],
                              capture_output=True, text=True, timeout=TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ConfigCheckError(f"the main checkout's loader did not run: {exc}") from None
    try:
        found = json.loads(done.stdout)
    except ValueError:
        tail = (done.stderr.strip().splitlines() or ["no output"])[-1]
        raise ConfigCheckError(f"the main checkout's loader gave no result ({tail}): fix {projects.name} so it parses, "
                               "or pull the main checkout") from None
    return found if isinstance(found, list) else []


def lines(found: List[dict], where: Path) -> List[str]:
    out: List[str] = []
    for item in found:
        name = item["project"]
        if item["error"]:
            out.append(f"{name}: does not load with {where}: {item['error']}")
            if item["unknown"]:
                keys = ", ".join(item["unknown"])
                out.append(f"  key the running code does not know: {keys} (loading without it works): pull the main "
                           "checkout, or take the key out until its change is pulled")
            if item["rejected"]:
                out.append(f"  value the loader rejects: {', '.join(item['rejected'])}: fix it as the message says")
            if not item["unknown"] and not item["rejected"]:
                out.append("  no single key clears it: fix the values the message names")
        if item["unread"]:
            out.append(f"{name}: no code in {where} reads: {', '.join(item['unread'])}: the key does nothing until its "
                       "change is pulled, or it is misspelled")
        out.extend(f"{name}: {problem}" for problem in item.get("problems", []))
    return out


def main(args) -> int:
    """Exit 0 when every project loads and every key is read, 1 on a finding, 2 when the check could not run; with --egress,
    the project's egress routes instead (agent_tools/egress_report.py): exit 1 when a project whose local_only is true has one on."""
    if getattr(args, "egress", False):
        if getattr(args, "main", None):
            print("cannot check the config: --egress loads with this checkout's code, so --main DIR would be ignored: "
                  "drop one of them", file=sys.stderr)
            return 2
        return egress_report.main(args)
    try:
        where = Path(args.main).resolve() if args.main else checkout()
        projects = Path(args.projects_file) if args.projects_file else projects_path()
        found = run(where, projects, args.project or [])
    except ConfigCheckError as exc:
        print(f"cannot check the config: {exc}", file=sys.stderr)
        return 2
    findings = [i for i in found if i["error"] or i["unread"] or i.get("problems")]
    if getattr(args, "json", False):
        print(json.dumps({"main": str(where), "projects": found}, indent=1))
    elif findings:
        print("\n".join(lines(found, where)))
    else:
        print(f"{len(found)} project{'s' if len(found) != 1 else ''} in {projects.name} load with {where} and every key is read")
    return 1 if findings else 0
