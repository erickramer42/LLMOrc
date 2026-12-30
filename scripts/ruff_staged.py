#!/usr/bin/env python3
"""The pre-commit ruff gate: `ruff check` on the staged Python files with the version CI pins."""
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PIN = re.compile(r'"ruff==([^"\s]+)"')
INSTALL = "pip install .[dev]"
WIP_ENV = "LLMORCH_WIP_COMMIT"


def pinned(text):
    m = PIN.search(text)
    return m.group(1) if m else None


def staged_python(out):
    return [p for p in out.splitlines() if p.endswith(".py")]


def check(files, installed, want, run):
    if installed is None:
        return 1, f"ruff is not installed, so the pre-commit gate cannot run: {INSTALL}"
    if want and installed != want:
        return 1, f"ruff {installed} is installed, CI pins {want}: {INSTALL}"
    if not files:
        return 0, ""
    res = run(files)
    if res.returncode == 0:
        return 0, ""
    return 1, (res.stdout + res.stderr).rstrip() + "\nfix: ruff check --fix " + " ".join(files)


def installed_version():
    exe = shutil.which("ruff")
    if exe is None:
        return None
    out = subprocess.run([exe, "--version"], capture_output=True, text=True).stdout
    m = re.search(r"(\d+\.\d+\.\d+)", out)
    return m.group(1) if m else None


def run_ruff(files):
    return subprocess.run(["ruff", "check", "--force-exclude", *files], cwd=ROOT, capture_output=True, text=True)


def main():
    if os.environ.get(WIP_ENV) == "1":
        print(f"ruff_staged: skipped, the runner's WIP commit ({WIP_ENV}=1)", file=sys.stderr)
        return 0
    out = subprocess.run(["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout
    files = staged_python(out)
    if not files:
        return 0
    want = pinned((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    rc, msg = check(files, installed_version(), want, run_ruff)
    if msg:
        print(msg, file=sys.stderr)
    return rc


if __name__ == "__main__":
    sys.exit(main())
