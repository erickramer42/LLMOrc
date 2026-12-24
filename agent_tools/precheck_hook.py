"""The git pre-push hook that runs precheck on the pushed range, and its install."""

import os
import re
import shlex
import stat
import sys
from pathlib import Path
from typing import Callable, List, NamedTuple, Optional, Tuple

from . import precheck

MARKER = ": agent_tools precheck pre-push hook"
LOCAL = "pre-push.local"
ZERO = "0" * 40
NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
DEFAULT_BASE = "origin/main"
KEEPALIVE_OPTIONS = "-o ServerAliveInterval=15 -o ServerAliveCountMax=8"
KEEPALIVE = f"ssh {KEEPALIVE_OPTIONS}"


class Install(NamedTuple):
    path: Path
    text: str
    written: bool
    note: str


def hook_text(project: str, root: str) -> str:
    if not NAME.match(project):
        raise precheck.PrecheckError(f"project name {project!r} cannot go in a hook: use letters, digits, _ . -")
    return "\n".join([
        "#!/bin/sh", MARKER,
        'IN=$(mktemp) || exit 1',
        'trap \'rm -f "$IN"\' EXIT',
        'cat > "$IN"',
        'GC=$(git rev-parse --git-common-dir 2>/dev/null)',
        "KEY=$(sed 's/ [^ ]*$//' \"$IN\" | git hash-object --stdin 2>/dev/null)",
        "VDIR=",
        'if [ -n "$GC" ] && [ -n "$KEY" ]; then VDIR="$GC/precheck-verdicts"; fi',
        'if [ -n "$VDIR" ] && [ -f "$VDIR/$KEY" ] && [ -n "$(find "$VDIR/$KEY" -mmin -15 2>/dev/null)" ]; then',
        '    VERDICT=$(cat "$VDIR/$KEY" 2>/dev/null)',
        '    if [ "$VERDICT" = pass ]; then',
        "        exit 0",
        "    fi",
        '    if [ "$VERDICT" = fail ]; then',
        '        echo "precheck: these refs failed the checks a moment ago on another push URL; push refused (git push --no-verify skips this hook)" >&2',
        "        exit 1",
        "    fi",
        "fi",
        "status=0",
        f"LLMORC_DIR=${{LLMORC_DIR:-{shlex.quote(root)}}}",
        'HERE=$(dirname "$0")',
        f'if [ -e "$HERE/{LOCAL}" ]; then',
        f'    "$HERE/{LOCAL}" "$@" < "$IN" || status=$?',
        "fi",
        'PY=$(command -v python3 || command -v python)',
        'if [ ! -d "$LLMORC_DIR" ]; then',
        '    echo "precheck: no llmOrchestrator checkout at $LLMORC_DIR (set LLMORC_DIR); this push was not prechecked" >&2',
        'elif [ ! -f "$LLMORC_DIR/agent_tools/precheck.py" ]; then',
        '    echo "llmOrchestrator checkout broken: $LLMORC_DIR has no agent_tools/precheck.py (set LLMORC_DIR); push refused" >&2',
        "    status=1",
        'elif ! WHY=$(PYTHONPATH="$LLMORC_DIR" "$PY" -c "import agent_tools.precheck_hook" 2>&1); then',
        '    echo "llmOrchestrator checkout broken: cannot import precheck from $LLMORC_DIR: $(printf %s "$WHY" | tail -n 1); push refused" >&2',
        "    status=1",
        "else",
        f'    PYTHONPATH="$LLMORC_DIR" "$PY" -m agent_tools precheck --pre-push --project {project} < "$IN" || status=$?',
        "fi",
        'if [ -n "$VDIR" ] && mkdir -p "$VDIR" 2>/dev/null; then',
        '    if [ "$status" = 0 ]; then VERDICT=pass; else VERDICT=fail; fi',
        '    TMP=$(mktemp "$VDIR/.tmp.XXXXXX" 2>/dev/null) && printf "%s\\n" "$VERDICT" > "$TMP" && mv -f "$TMP" "$VDIR/$KEY"',
        '    find "$VDIR" -type f -mmin +1440 -exec rm -f {} + 2>/dev/null',
        "fi",
        'exit "$status"',
        ""])


def own_root() -> str:
    return Path(__file__).resolve().parent.parent.as_posix()


def hook_path(run: precheck.Runner, repo: str) -> Path:
    code, out = run(["git", "--no-optional-locks", "-C", repo, "rev-parse", "--git-path", "hooks/pre-push"], repo, None)
    if code != 0:
        raise precheck.PrecheckError(f"{repo} is not a git repository: pass the project's checkout with --repo")
    path = Path(out.strip())
    return path if path.is_absolute() else Path(repo) / path


def keepalive(repo: str, apply: bool, run: precheck.Runner) -> str:
    code, out = run(["git", "--no-optional-locks", "-C", repo, "config", "--get", "core.sshCommand"], repo, None)
    if code == 0 and out.strip():
        return f"core.sshCommand is set ({out.strip()}) and left alone: add {KEEPALIVE_OPTIONS} to it so GitHub does not drop the connection during a long precheck"
    if not apply:
        return f"it would set core.sshCommand to {KEEPALIVE}"
    code, out = run(["git", "-C", repo, "config", "core.sshCommand", KEEPALIVE], repo, None)
    if code != 0:
        raise precheck.PrecheckError(f"cannot set core.sshCommand in {repo}: {out.strip()[:120]}")
    return f"set core.sshCommand to {KEEPALIVE}"


def install(repo: str, project: str, apply: bool, run: precheck.Runner = precheck.run_process,
            root: str = "") -> Install:
    done = install_hook(repo, project, apply, run, root)
    return done._replace(note=f"{done.note}; {keepalive(repo, apply, run)}")


def install_hook(repo: str, project: str, apply: bool, run: precheck.Runner = precheck.run_process,
                 root: str = "") -> Install:
    text = hook_text(project, root or own_root())
    path = hook_path(run, repo)
    local = path.with_name(LOCAL)
    held = path.read_bytes().decode("utf-8", "replace") if path.is_file() else ""
    chain = bool(held) and MARKER not in held
    if chain and local.exists():
        raise precheck.PrecheckError(f"{path} is a pre-push hook this tool did not write and {local} already "
                                     "exists: fold them into one hook that calls precheck, then install again")
    if held == text:
        return Install(path, text, False, f"already installed at {path}")
    move = f"; it moves the existing hook to {local.name} unchanged and runs it first" if chain else ""
    if not apply:
        return Install(path, text, False, f"dry run: nothing written; pass --apply to write {path}{move}")
    path.parent.mkdir(parents=True, exist_ok=True)
    if chain:
        os.replace(path, local)
    path.write_text(text, encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return Install(path, text, True, f"wrote {path}" + (f"; moved the existing hook to {local.name}" if chain else ""))


def pushed_ranges(lines: List[str], head: str) -> Tuple[List[str], List[str]]:
    """(ranges to check, notes) from pre-push's stdin: only the checked-out head can be read, each from origin/main as CI does."""
    ranges: List[str] = []
    notes: List[str] = []
    for line in lines:
        parts = line.split()
        if len(parts) != 4:
            continue
        ref, local = parts[0], parts[1]
        if local == ZERO:
            continue
        if local != head:
            notes.append(f"{ref} is not the checkout's HEAD: its range was not checked")
            continue
        ranges.append(f"{DEFAULT_BASE}..{local}")
    return ranges, notes


def pre_push(repo: str, lines: List[str], compile_db: str = "", run: precheck.Runner = precheck.run_process,
             env: Optional[dict] = None, check: Callable = precheck.check,
             test_paths: Tuple[str, ...] = (), generated: Optional[dict] = None,
             checks: Optional[List[dict]] = None, extra: Optional[Callable] = None,
             ui_sources: Optional[List[dict]] = None,
             ui_flows: Optional[List[dict]] = None, screens: Optional[List[dict]] = None) -> Tuple[int, List[str]]:
    """(exit status, output): the cheap checks block, clang-tidy that cannot run is skipped; `extra(repo, spec,
    results)` adds a project's own results to each range's."""
    code, out = run(["git", "--no-optional-locks", "-C", repo, "rev-parse", "--verify", "HEAD^{commit}"], repo, None)
    if code != 0:
        raise precheck.PrecheckError(f"cannot read HEAD in {repo}: {out.strip()[:120]}")
    ranges, notes = pushed_ranges(lines, out.strip())
    output, status = list(notes), 0
    for spec in ranges:
        results = check(repo, spec, run, env, compile_db=compile_db, soft=True, test_paths=test_paths,
                        generated=generated, checks=checks, ui_sources=ui_sources, ui_flows=ui_flows,
                        screens=screens)
        results += extra(repo, spec, results) if extra else []
        output += precheck.describe(results)
        status = 1 if precheck.failed(results) else status
    if status:
        output.append("push refused: fix the failed checks above (git push --no-verify skips this hook)")
    return status, output


def main_stdin() -> List[str]:
    return sys.stdin.read().splitlines()
