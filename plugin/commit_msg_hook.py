"""The commit-msg hook that refuses attribution trailers, and its merge with a hook the repository already has."""

import json
import os
import stat
import subprocess
from pathlib import Path
from typing import NamedTuple

MARKER = ": llmorch commit-msg hook"
LOCAL = "commit-msg.local"
TIMEOUT_S = 60
HEAD = f"""#!/bin/sh
{MARKER}
MSG="$1"
HERE=$(dirname "$0")
if [ -e "$HERE/{LOCAL}" ]; then
    if [ -x "$HERE/{LOCAL}" ]; then
        "$HERE/{LOCAL}" "$@" || exit $?
    else
        sh "$HERE/{LOCAL}" "$@" || exit $?
    fi
fi
BODY=$(grep -v '^#' "$MSG")
"""
RULE = """if printf '%s\\n' "$BODY" | grep -iEq '{pattern}'; then
    echo "commit-msg: {message}" >&2
    exit 1
fi
"""


def text() -> str:
    """The hook's script, its refusal rules read from the manifest's commit_msg.refuse."""
    rules = json.loads((Path(__file__).resolve().parent / "plugin.json").read_text(encoding="utf-8"))["commit_msg"]["refuse"]
    for rule in rules:
        if any(c in rule["pattern"] + rule["message"] for c in "'\"$`"):
            raise HookError(f"commit_msg rule {rule['pattern']!r} holds a quote, a dollar sign or a backtick")
    return HEAD + "".join(RULE.format(**rule) for rule in rules) + "exit 0\n"


class HookError(ValueError):
    """A hook the install cannot place; the message says why."""


class Plan(NamedTuple):
    path: Path
    state: str
    chain: bool


def hook_path(root: Path) -> Path:
    out = subprocess.run(["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-path", "hooks/commit-msg"],
                         capture_output=True, text=True, encoding="utf-8", timeout=TIMEOUT_S)
    if out.returncode != 0 or not out.stdout.strip():
        raise HookError(f"cannot find the hooks folder of {root}: {out.stderr.strip()}")
    return Path(out.stdout.strip())


def state(root: Path) -> str:
    """installed (ours, current), outdated (ours, differs) or missing (none, or one that is not ours)."""
    path = hook_path(root)
    held = path.read_bytes().decode("utf-8", "replace").replace("\r\n", "\n") if path.is_file() else ""
    if MARKER not in held:
        return "missing"
    return "installed" if held == text() else "outdated"


def plan(root: Path) -> Plan:
    """What an install would do: unchanged, create, update, or merge (move a hook that is not ours to commit-msg.local); refuses when that file exists."""
    path = hook_path(root)
    held = path.read_bytes().decode("utf-8", "replace").replace("\r\n", "\n") if path.is_file() else ""
    local = path.with_name(LOCAL)
    chain = bool(held) and MARKER not in held
    if chain and local.exists():
        raise HookError(f"{path} is a commit-msg hook this install did not write and {local} already exists: "
                        "fold them into one hook that refuses attribution trailers, then install again")
    if held == text():
        return Plan(path, "unchanged", False)
    return Plan(path, "merge" if chain else "update" if held else "create", chain)


def apply(found: Plan) -> None:
    found.path.parent.mkdir(parents=True, exist_ok=True)
    if found.chain:
        os.replace(found.path, found.path.with_name(LOCAL))
    found.path.write_text(text(), encoding="utf-8", newline="\n")
    found.path.chmod(found.path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
