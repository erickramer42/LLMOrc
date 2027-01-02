"""The git pre-push hook that runs precheck on the pushed range, and its install."""

import os
import re
import shlex
import stat
import sys
from pathlib import Path
from typing import Callable, List, NamedTuple, Optional, Tuple

from tasks import hook_env

from . import precheck

MARKER = ": agent_tools precheck pre-push hook"
LOCAL = "pre-push.local"
ZERO = "0" * 40
ROOT_ENV = "LLMORC_DIR"
NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
DEFAULT_BASE = "origin/main"
SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
KEEPALIVE_OPTIONS = "-o ServerAliveInterval=15 -o ServerAliveCountMax=8"
KEEPALIVE = f"ssh {KEEPALIVE_OPTIONS}"


MIRROR_LINES = (
    'MIRROR=$(git config --get precheck.mirror 2>/dev/null)',
    'if [ "$status" = 0 ] && [ -n "$MIRROR" ] && [ "$MIRROR" != "$1" ]; then',
    '    SPECS=$(while read -r lref lsha rref rsha; do',
    '        case $lsha in (*[!0]*) echo "$lsha:$rref";; (*) echo ":$rref";; esac',
    '    done < "$IN")',
    '    LOG=$(git rev-parse --git-path precheck-mirror.log)',
    '    SOURCE=$1',
    '    DEF=$(git symbolic-ref -q --short "refs/remotes/$1/HEAD" 2>/dev/null); DEF=${DEF#*/}',
    '    (',
    '        i=0',
    '        while :; do',
    '            PUSH=""; WAIT=""',
    '            for spec in $SPECS; do',
    '                sha=${spec%%:*}; ref=${spec#*:}; force=+',
    '                case $ref in refs/tags/*|refs/heads/main|refs/heads/dev) force=;; esac',
    '                if [ -z "$sha" ] || { [ -n "$DEF" ] && [ "$ref" = "refs/heads/$DEF" ]; }; then force=; fi',
    '                case $ref in',
    '                    refs/heads/*)',
    '                        cur=$(git rev-parse -q --verify "refs/remotes/$SOURCE/${ref#refs/heads/}" 2>/dev/null)',
    '                        if [ "$cur" = "$sha" ]; then PUSH="$PUSH $force$spec"; else WAIT="$WAIT $ref"; fi;;',
    '                    *) PUSH="$PUSH $force$spec";;',
    '                esac',
    '            done',
    '            [ -z "$WAIT" ] || [ "$i" -ge "${PRECHECK_MIRROR_WAIT:-300}" ] && break',
    '            i=$((i + 1)); sleep 1',
    '        done',
    '        [ -z "$WAIT" ] || echo "mirror: not sent to $MIRROR, $SOURCE never took:$WAIT"',
    '        [ -z "$PUSH" ] || git push --no-verify -q "$MIRROR" $PUSH',
    '    ) < /dev/null >> "$LOG" 2>&1 &',
    "fi",
)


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
        "status=0",
        f"LLMORC_DIR=${{LLMORC_DIR:-{shlex.quote(root)}}}",
        *hook_env.lines(),
        'HERE=$(cd "$(dirname "$0")" && pwd)',
        f'if [ -e "$HERE/{LOCAL}" ]; then',
        f'    {hook_env.NAME} "$HERE/{LOCAL}" "$@" < "$IN" || status=$?',
        "fi",
        'PY=$(command -v python3 || command -v python)',
        'if [ -s "$IN" ] && ! grep -qvE \'^[^ ]+ 0+ \' "$IN"; then',
        "    :",
        'elif [ ! -d "$LLMORC_DIR" ]; then',
        '    echo "precheck: no llmOrchestrator checkout at $LLMORC_DIR (set LLMORC_DIR); this push was not prechecked" >&2',
        'elif [ ! -f "$LLMORC_DIR/agent_tools/precheck.py" ]; then',
        '    echo "llmOrchestrator checkout broken: $LLMORC_DIR has no agent_tools/precheck.py (set LLMORC_DIR); push refused" >&2',
        "    status=1",
        f'elif ! WHY=$({hook_env.NAME} env PYTHONPATH="$LLMORC_DIR" "$PY" -c "import agent_tools.precheck_hook" 2>&1); then',
        '    echo "llmOrchestrator checkout broken: cannot import precheck from $LLMORC_DIR: $(printf %s "$WHY" | tail -n 1); push refused" >&2',
        "    status=1",
        f'elif {hook_env.NAME} env PYTHONPATH="$LLMORC_DIR" "$PY" -m agent_tools precheck --pre-push --reuse-only --remote "$1" --project {project} < "$IN" 2>/dev/null; then',
        "    :",
        "else",
        f'    {hook_env.NAME} env PYTHONPATH="$LLMORC_DIR" "$PY" -m agent_tools precheck --pre-push --project {project} < "$IN" || status=$?',
        "fi",
        *MIRROR_LINES,
        'exit "$status"',
        ""])


ROOT_LINE = re.compile(r"^LLMORC_DIR=\$\{LLMORC_DIR:-(.+)\}$", re.M)
REUSE_PROJECT = re.compile(r' --reuse-only --remote "\$1" --project ([A-Za-z0-9_.-]+) <')


def installed(text: str) -> Optional[Tuple[str, str]]:
    """(the llmOrchestrator root, the project) of a pre-push hook hook_text wrote with its `--reuse-only` step; None for
    any other hook, an older one with no such step included."""
    root, project = ROOT_LINE.search(text), REUSE_PROJECT.search(text)
    if MARKER not in text or root is None or project is None:
        return None
    try:
        parts = shlex.split(root.group(1))
    except ValueError:
        return None
    return (parts[0], project.group(1)) if len(parts) == 1 else None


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


def parse(line: str) -> Optional[List[str]]:
    """[local ref, local sha, remote ref, remote sha] of one pre-push stdin line, None when it is not one."""
    parts = line.split()
    return parts if len(parts) == 4 and SHA.match(parts[1]) and SHA.match(parts[3]) else None


def unread(lines: List[str]) -> List[str]:
    return [line for line in lines if line.strip() and parse(line) is None]


def pushed_ranges(lines: List[str], head: str) -> Tuple[List[str], List[str]]:
    """(ranges to check, notes) from pre-push's stdin: only the checked-out head can be read, each from origin/main as CI does."""
    ranges: List[str] = []
    notes = [f"cannot read the pushed ref line {line!r}: name the source as a branch or a sha" for line in unread(lines)]
    for line in lines:
        parts = parse(line)
        if parts is None:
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
             ui_flows: Optional[List[dict]] = None, screens: Optional[List[dict]] = None,
             caps: Optional[dict] = None, trunk: str = "", lanes=None, project: str = "") -> Tuple[int, List[str]]:
    """(exit status, output): the cheap checks block, clang-tidy that cannot run warns or is skipped; `extra(repo, spec,
    results)` adds a project's own results to each range's; `trunk` is the project's dispatch trunk branch; `lanes`
    and `project` let clang-tidy go to the hosts.json host lanes.json's hosts.steps.tidy names."""
    code, out = run(["git", "--no-optional-locks", "-C", repo, "rev-parse", "--verify", "HEAD^{commit}"], repo, None)
    if code != 0:
        raise precheck.PrecheckError(f"cannot read HEAD in {repo}: {out.strip()[:120]}")
    ranges, notes = pushed_ranges(lines, out.strip())
    output, status = list(notes), 1 if unread(lines) else 0
    ref = precheck.trunk_ref(run, repo, trunk)
    for spec in ranges:
        results = check(repo, spec, run, env, compile_db=compile_db, soft=True, test_paths=test_paths,
                        generated=generated, checks=checks, ui_sources=ui_sources, ui_flows=ui_flows,
                        screens=screens, caps=caps, **({"trunk": ref} if ref else {}),
                        **({"lanes": lanes, "project": project} if lanes is not None else {}))
        results += extra(repo, spec, results) if extra else []
        output += precheck.describe(results)
        status = 1 if precheck.failed(results) else status
    if status:
        output.append("push refused: fix the failed checks or the unread ref lines above (git push --no-verify skips this hook)")
    return status, output


def main_stdin() -> List[str]:
    return sys.stdin.read().splitlines()
