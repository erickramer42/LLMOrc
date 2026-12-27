#!/usr/bin/env python3
"""The pre-commit stop-writes gate: runs the guard-coverage scan when a staged Python file can hold an outward write."""
import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FOLDERS = ("tasks/", "agent_tools/", "scripts/", "mcp_server/")
SELF = "tests/test_stop_writes.py"
FIX = "fix: call stop_writes.check(site, project) before the write, in the function that makes it; there is no exemption"


def relevant(out):
    return [p for p in out.splitlines()
            if p.endswith(".py") and (p.startswith(FOLDERS) or "/" not in p or p == SELF)]


def check(files, scan):
    if not files:
        return 0, ""
    hits = scan()
    if not hits:
        return 0, ""
    return 1, "unguarded outward writes:\n" + "\n".join(f"  {h}" for h in hits) + "\n" + FIX


def scan_tree():
    sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
    spec = importlib.util.spec_from_file_location("test_stop_writes", ROOT / SELF)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.unguarded()


def main():
    out = subprocess.run(["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout
    rc, msg = check(relevant(out), scan_tree)
    if msg:
        print(msg, file=sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main())
