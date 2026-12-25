"""Deterministic checks for rules a project's agent docs only state in prose, run against a checkout; no model."""

import importlib.util
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from agent_tools import VERSION
from tasks import profile_pin
from tasks.projects import ProjectError, projects_path


class RuleChecksError(Exception):
    """The project or its check module cannot be used; the message names the fix."""


SKIP_DIRS = {".git", "node_modules", "third_party", "__pycache__"}


@dataclass(frozen=True)
class Check:
    name: str
    rule: str
    run: object


@dataclass(frozen=True)
class Context:
    root: Path
    commits: str = ""

    def files(self, *suffixes: str, under: str = "") -> list[str]:
        """Tracked files with a suffix (a git checkout) or else every file not in a build, vendor or git folder."""
        if (self.root / ".git").exists():
            done = subprocess.run(["git", "ls-files", "-z"], cwd=self.root, capture_output=True, check=False)
            if done.returncode:
                raise ValueError(f"cannot list the files of {self.root}: {done.stderr.decode('utf-8', 'replace').strip()}")
            names = [n for n in done.stdout.decode("utf-8", "replace").split("\0") if n]
        else:
            names = [p.relative_to(self.root).as_posix() for p in sorted(self.root.rglob("*"))
                     if p.is_file() and not SKIP_DIRS & set(p.relative_to(self.root).parts)]
        return [n for n in names if n.endswith(suffixes) and n.startswith(under) and (self.root / n).is_file()]

    def text(self, rel: str) -> str:
        return (self.root / rel).read_text(encoding="utf-8", errors="replace")

    def subjects(self) -> list[str]:
        spec = self.commits or "origin/main..HEAD"
        done = subprocess.run(["git", "log", "--no-merges", "--format=%s%x00", spec], cwd=self.root,
                              capture_output=True, check=False)
        if done.returncode:
            raise ValueError(f"cannot read commits {spec}: {done.stderr.decode('utf-8', 'replace').strip()}")
        return [s.strip() for s in done.stdout.decode("utf-8", "replace").split("\0") if s.strip()]


def entries() -> dict:
    path = projects_path()
    try:
        return json.loads(profile_pin.read_path(path).read_text(encoding="utf-8")).get("projects", {})
    except (OSError, ValueError):
        raise RuleChecksError(f"cannot read {path}: copy examples/projects.example.json and name your projects") from None


def pick_project(args, root: Path) -> tuple[str, dict]:
    """The named project's entry, else the one whose root is the checkout being read."""
    found = entries()
    if args.project:
        if not isinstance(found.get(args.project), dict):
            raise RuleChecksError(f"no project {args.project!r} in projects.json")
        return args.project, found[args.project]
    base = projects_path().parent
    same = [n for n, e in found.items() if isinstance(e, dict) and isinstance(e.get("root"), str)
            and (base / e["root"]).resolve() == root]
    if len(same) != 1:
        raise RuleChecksError(f"{len(same)} projects in projects.json have the root {root}: pass --project")
    return same[0], found[same[0]]


def checks_of(path: Path) -> dict:
    """The CHECKS tuple of (name, rule, function) a project's check file defines, by name."""
    try:
        spec = importlib.util.spec_from_file_location(f"rule_checks_{path.stem}_{abs(hash(str(path)))}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return {name: Check(name, rule, fn) for name, rule, fn in module.CHECKS}
    except (OSError, ImportError, AttributeError, TypeError, ValueError, SyntaxError) as exc:
        raise RuleChecksError(f"{path} has no usable CHECKS tuple of (name, rule, function): fix it ({exc})") \
            from None


def project_checks(args, root: Path) -> dict:
    name, entry = pick_project(args, root)
    rel = entry.get("rule_checks")
    if not isinstance(rel, str) or not rel.strip():
        raise RuleChecksError(f'{name} has no rule_checks file: add "rule_checks": "<path>.py" to its entry in '
                              f"projects.json, a Python file that defines CHECKS")
    return checks_of(profile_pin.read_path((projects_path().parent / rel.strip()).resolve()))


def load_root(project: str) -> Path:
    base = projects_path().parent
    entry = entries().get(project)
    if not isinstance(entry, dict) or not isinstance(entry.get("root"), str):
        raise RuleChecksError(f"no project {project!r} with a root in projects.json")
    return (base / entry["root"]).resolve()


def main(args) -> int:
    try:
        explicit = Path(args.root).resolve() if args.root else None
        if explicit is None and args.project:
            explicit = Path(load_root(args.project))
        root = explicit or Path.cwd().resolve()
        checks = project_checks(args, root)
        if args.name == "list":
            for check in checks.values():
                print(f"{check.name}  {check.rule}")
            return 0
        names = [n for n in checks if n != "commit-subject" or (root / ".git").exists()] if args.name == "all" \
            else [args.name]
        if args.name != "all" and args.name not in checks:
            raise RuleChecksError(f"unknown check {args.name!r}: run rule-check list")
        if not root.is_dir():
            raise RuleChecksError(f"{root} is not a folder")
        ctx = Context(root, args.commits or "")
        results = {name: checks[name].run(ctx) for name in names}
    except (RuleChecksError, ProjectError, ValueError) as exc:
        print(f"cannot check: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({"version": VERSION, "root": str(root), "checks": results}, indent=1))
    else:
        for name, found in results.items():
            print("\n".join(found) if found else f"ok {name}")
    return 1 if any(results.values()) else 0
