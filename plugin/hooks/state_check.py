"""Keeps the coordination state folder small: an allowlist of names, no logs, no big files, boards replaced and never appended."""

import os
import sys
from pathlib import Path
from typing import List

_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parents[1]))

from plugin.hooks import common  # noqa: E402
from tasks.projects import CoordinationRule, ProjectError  # noqa: E402


def where(rule: CoordinationRule) -> str:
    return (f"allowed in {rule.state_dir.name}/: {', '.join(rule.allowed)}; a task goes in the message to its "
            "lane, and raw output and logs go outside this folder")


def problems(root: Path, rule: CoordinationRule) -> List[str]:
    out = []
    folders = {n.rstrip("/") for n in rule.allowed if n.endswith("/")}
    limits = dict(rule.max_lines)
    for p in sorted(root.rglob("*")):
        parts = p.relative_to(root).parts
        rel = "/".join(parts)
        if ".git" in parts:
            continue
        if p.is_dir():
            if len(parts) == 1 and parts[0] not in folders:
                out.append(f"{rel}/: not allowed here. {where(rule)}")
            elif len(parts) > 1:
                out.append(f"{rel}/: {parts[0]}/ is flat. {where(rule)}")
            continue
        bad = None
        if rel.endswith(".log"):
            bad = "a log"
        elif p.stat().st_size > rule.max_bytes:
            bad = f"over {rule.max_bytes} bytes"
        elif len(parts) == 1 and parts[0] not in rule.allowed:
            bad = "not an allowed name"
        elif len(parts) > 1 and (len(parts) != 2 or parts[0] not in folders):
            bad = "not in an allowed folder"
        elif p.suffix == ".md" and len(parts) > 1:
            bad = "an .md outside the allowed top files"
        elif rel in limits and p.read_text(encoding="utf-8", errors="replace").count("\n") > limits[rel]:
            bad = f"over {limits[rel]} lines (replace, never append)"
        if bad:
            out.append(f"{rel}: {bad}. {where(rule)}")
    return out


def hook_hit(root: Path, data: dict) -> bool:
    path = common.text(common.tool_input(data).get("file_path"))
    if not path:
        return False
    try:
        Path(os.path.normcase(os.path.abspath(path))).relative_to(os.path.normcase(os.path.abspath(root)))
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
    found = problems(root, rule)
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
