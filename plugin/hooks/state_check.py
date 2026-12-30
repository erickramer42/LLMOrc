"""Keeps the coordination state folder small: an allowlist of names, no logs, no big files, boards replaced and never appended."""

import os
import sys
from pathlib import Path
from typing import List

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin.hooks import common, prompt_alert  # noqa: E402
from tasks.projects import CoordinationRule, ProjectError  # noqa: E402


def where(rule: CoordinationRule) -> str:
    return (f"allowed in {rule.state_dir.name}/: {', '.join(rule.allowed)}; a task goes in the message to its "
            "lane, and raw output and logs go outside this folder")


def line_count(path: Path) -> int:
    return path.read_text(encoding="utf-8", errors="replace").count("\n")


def longest_line(path: Path) -> int:
    return max((len(x) for x in path.read_text(encoding="utf-8", errors="replace").splitlines()), default=0)


def sweep_lines(ns, rule: CoordinationRule) -> List[str]:
    """The notes sweep's lines, its moves made, for the coordinator's session only (role_env equals role_value, else the
    project's main checkout); nothing for any other session, a project with no notes file and a sweep that cannot run."""
    if not prompt_alert.is_coordinator(rule, os.environ, os.getcwd()):
        return []
    try:
        from agent_tools import notes_sweep
        found = notes_sweep.for_project(ns.project, common.projects_file(ns), apply=True)
    except Exception as exc:  # trap: a session start must never fail on the sweep
        return [f"notes sweep: not run: {exc}"]
    return found.lines if found else []


def problems(root: Path, rule: CoordinationRule) -> List[str]:
    out = []
    for p in sorted(root.rglob("*")):
        parts = p.relative_to(root).parts
        rel = "/".join(parts)
        if ".git" in parts:
            continue
        if p.is_dir():
            if not rule.holds(parts):
                out.append(f"{rel}/: not allowed here. {where(rule)}")
            continue
        bad = None
        if rel.endswith(".log"):
            bad = "a log"
        elif not rule.allows(rel):
            bad = "not an allowed name"
        elif p.stat().st_size > rule.byte_cap(rel):
            bad = f"over {rule.byte_cap(rel)} bytes"
        elif rule.line_cap(rel) is not None and line_count(p) > rule.line_cap(rel):
            bad = f"over {rule.line_cap(rel)} lines (replace, never append)"
        elif rule.char_cap(rel) is not None and (long := longest_line(p)) > rule.char_cap(rel):
            bad = f"has a line of {long} characters, over {rule.char_cap(rel)}"
        if bad:
            out.append(f"{rel}: {bad}. {where(rule)}")
    return out


def hook_hit(root: Path, data: dict) -> bool:
    path = common.text(common.tool_input(data).get("file_path"))
    if not path:
        return False
    try:
        Path(os.path.normcase(os.path.realpath(path))).relative_to(os.path.normcase(os.path.realpath(root)))
    except ValueError:
        return False
    return True


def main(argv=None) -> int:
    ns = common.parse(argv, ["--hook", "--session"])
    quiet = ns.hook or ns.session
    data = common.stdin_json() if ns.hook else {}
    try:
        rule = common.load(ns)
    except ProjectError as exc:
        print(f"state_check: {exc}", file=sys.stdout if ns.session else sys.stderr)
        return 0 if ns.session else 2
    root = rule.state_dir
    if not root.is_dir():
        if quiet:
            return 0
        print(f"state_check: {root} does not exist: create it or fix coordination.state_dir", file=sys.stderr)
        return 2
    if ns.hook and not hook_hit(root, data):
        return 0
    swept = sweep_lines(ns, rule) if ns.session else []
    found = problems(root, rule)
    if swept:
        print("notes sweep:\n- " + "\n- ".join(swept))
    if not found:
        return 0
    msg = f"{root} is over its allowlist:\n- " + "\n- ".join(found)
    if ns.session:
        print(msg)
        return 0
    print(msg, file=sys.stderr)
    return 2 if ns.hook else 1


if __name__ == "__main__":
    sys.exit(main())
