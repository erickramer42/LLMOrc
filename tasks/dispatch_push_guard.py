"""A job's hooks folder: a pre-push guard that refuses any pushed ref but the job's own branch, then the repository's own hooks."""

import os
import shlex
import stat
import subprocess
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from tasks import hook_env

GIT_TIMEOUT_S = 20
MARKER = ": dispatch push guard"
FOLDER = "push-guard"
GATE = "rerun-gate.sh"
TABLE_GATE = "state-table-gate.sh"
PRE_READ_GATE = "pre-read-gate.sh"
BASE = "trunk-base"
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
HOOK_NAMES = ("applypatch-msg", "pre-applypatch", "post-applypatch", "pre-commit", "pre-merge-commit",
              "prepare-commit-msg", "commit-msg", "post-commit", "pre-rebase", "post-checkout", "post-merge",
              "pre-push", "pre-auto-gc", "post-rewrite", "reference-transaction", "post-index-change")


class GuardError(RuntimeError):
    """The guard cannot be set up (the repository's hooks folder unread, or the worktree not reading the guard back); the
    message names the fix."""


def own_hooks(repo: Path, run: Callable = subprocess.run) -> Path:
    """The repository's own hooks folder, absolute, as the main worktree resolves it."""
    try:
        out = run(["git", "-C", str(repo), "rev-parse", "--path-format=absolute", "--git-path", "hooks"],
                  capture_output=True, text=True, encoding="utf-8", timeout=GIT_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        raise GuardError(f"cannot read the hooks folder of {repo}: {exc}; check that git runs there") from None
    text = (out.stdout or "").strip()
    if out.returncode != 0 or not text:
        raise GuardError(f"cannot read the hooks folder of {repo}: {(out.stderr or '').strip()[:200]}; check that "
                         "dispatch.repo is the project's checkout")
    return Path(text)


def switch_lines(records: Path, project: str) -> List[str]:
    """The guard's read of the stop-writes switch (tasks/stop_writes.py): `STOP_WRITES` or `STOP_WRITES.<project>` in the
    records folder refuses the push; a records folder that exists but cannot be listed or entered counts as on."""
    names = " ".join(shlex.quote(n) for n in ("STOP_WRITES", f"STOP_WRITES.{project}"))
    return [
        f"SWITCH={shlex.quote(records.as_posix())}",
        'if [ -e "$SWITCH" ]; then',
        '    if [ -d "$SWITCH" ] && { [ ! -r "$SWITCH" ] || [ ! -x "$SWITCH" ]; }; then',
        '        echo "dispatch push guard: the records folder $SWITCH cannot be read, so the stop-writes switch counts as '
        'on; refused" >&2; exit 1',
        "    fi",
        f"    for f in {names}; do",
        '        if [ -d "$SWITCH" ] && { [ -e "$SWITCH/$f" ] || [ -L "$SWITCH/$f" ]; }; then',
        '            echo "dispatch push guard: $f is set, writes are stopped (stop-writes); refused: nothing is pushed '
        'while the switch is on" >&2; exit 1',
        "        fi",
        "    done",
        "fi"]


def base_lines(base: Path) -> List[str]:
    """The guard's read of the `base` file (keep_base): a pushed commit that does not contain the trunk commit the file
    names, the one the branch was cut from, refuses the push, since the job amended or dropped a trunk commit; a rebase
    or merge of a newer trunk still holds it and passes. No file, or an empty one, checks nothing."""
    return [
        f"BASEFILE={shlex.quote(base.as_posix())}",
        'BASE=$(cat "$BASEFILE" 2>/dev/null)',
        'if [ -n "$BASE" ]; then',
        '    LOST=$(printf "%s\\n" "$IN" | while read -r lref lsha rref rsha; do',
        '        [ -n "$lref$rref" ] || continue',
        '        git merge-base --is-ancestor "$BASE" "$lsha" 2>/dev/null || printf " %s" "$lsha"',
        "    done)",
        '    if [ -n "$LOST" ]; then',
        '        echo "dispatch push guard: the pushed commit does not contain $BASE, the trunk commit this branch was cut '
        'from, so a trunk commit was amended or dropped; refused:$LOST; put the job\'s changes in a new commit on top of '
        'it (after an amend: git reset --soft $BASE, then git commit) and push again" >&2',
        "        exit 1",
        "    fi",
        "fi"]


def guard_text(branch: str, hooks: Optional[Path], gate: Optional[Path] = None, table: Optional[Path] = None,
               switch: Optional[Tuple[Path, str]] = None, base: Optional[Path] = None,
               pre_read: Optional[Path] = None) -> str:
    """The pre-push guard: the stop-writes switch, when `switch` names its records folder and project, refuses every push
    while it is on; any pushed ref but refs/heads/<branch>, or a deletion, refuses the whole push; an empty branch
    refuses every push; a pushed commit without the trunk commit the `base` file names refuses it (base_lines); the `gate` script, when it is there at push time (a fix round's rerun of the tests CI failed),
    refuses it when it fails; so does the `table` script (a safety task's state-table check), run with the pushed and
    the remote sha, and the `pre_read` script (dispatch_push_read, only when given: the first push's read, which refuses
    it once when it gave blockers). The refs pass on unchanged to the repository's own pre-push hook, when `hooks` names
    its folder."""
    clean = hook_env.NAME
    own = [f"OWN={shlex.quote((hooks / 'pre-push').as_posix())}"] if hooks else []
    chain = ['[ -x "$OWN" ] || exit 0',
             f'if [ -n "$IN" ]; then printf "%s\\n" "$IN"; fi | {clean} "$OWN" "$@"'] if hooks else ["exit 0"]
    return "\n".join([
        "#!/bin/sh", MARKER,
        *hook_env.lines(),
        *(switch_lines(*switch) if switch else []),
        f"BRANCH={shlex.quote(branch)}",
        *own,
        "IN=$(cat)",
        'BAD=$(printf "%s\\n" "$IN" | while read -r lref lsha rref rsha; do',
        '    [ -n "$lref$rref" ] || continue',
        '    case "$lsha" in (*[!0]*) del=0 ;; (*) del=1 ;; esac',
        '    if [ -z "$BRANCH" ] || [ "$rref" != "refs/heads/$BRANCH" ] || [ "$del" = 1 ]; then printf " %s" "$rref"; fi',
        "done)",
        'if [ -n "$BAD" ]; then',
        '    if [ -z "$BRANCH" ]; then echo "dispatch push guard: this job pushes nothing; refused:$BAD" >&2',
        '    else echo "dispatch push guard: a job pushes only refs/heads/$BRANCH, never the trunk, a tag, another '
        'branch or a deletion; refused:$BAD; push with git push -u origin HEAD:refs/heads/$BRANCH" >&2; fi',
        "    exit 1",
        "fi",
        *(base_lines(base) if base else []),
        *([f"GATE={shlex.quote(gate.as_posix())}", f'if [ -f "$GATE" ]; then {clean} sh "$GATE" || exit 1; fi'] if gate else []),
        *([f"TABLE={shlex.quote(table.as_posix())}",
           'if [ -f "$TABLE" ]; then',
           '    PUSHED=$(printf "%s\\n" "$IN" | while read -r lref lsha rref rsha; do',
           '        if [ -n "$lref$rref" ]; then printf "%s %s" "$lsha" "$rsha"; break; fi',
           "    done)",
           f'    {clean} sh "$TABLE" $PUSHED || exit 1',
           "fi"] if table else []),
        *([f"PREREAD={shlex.quote(pre_read.as_posix())}",
           'if [ -f "$PREREAD" ]; then',
           '    PUSHED=$(printf "%s\\n" "$IN" | while read -r lref lsha rref rsha; do',
           '        if [ -n "$lref$rref" ]; then printf "%s %s" "$lsha" "$rsha"; break; fi',
           "    done)",
           f'    {clean} sh "$PREREAD" $PUSHED || exit 1',
           "fi"] if pre_read else []),
        *chain,
        ""])


def forward_text(name: str, hooks: Path) -> str:
    """A hook that runs the repository's own hook of that name with its arguments and input, when there is one."""
    return "\n".join(["#!/bin/sh", MARKER, f"OWN={shlex.quote((hooks / name).as_posix())}", '[ -x "$OWN" ] || exit 0',
                      'exec "$OWN" "$@"', ""])


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def write(folder: Path, branch: str, hooks: Path, switch: Optional[Tuple[Path, str]] = None, sandboxed: bool = False,
          pre_read: bool = False) -> Path:
    """The guard folder written fresh: the pre-push guard, and a forward for each other hook the repository has now. For a
    job under dispatch.run_in (`sandboxed`) the guard chains none of the repository's hooks and runs no rerun gate, since
    each would run the job's committed code on the host as the owner; the relay runs the gate in the job's clone (ADR-0184).
    With `pre_read` (dispatch_push_read.due) the guard runs the first push's pre-read gate; without it the guard's text is
    as before."""
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.iterdir():
        if old.is_file():
            old.unlink()
    _write(folder / "pre-push", guard_text(branch, None if sandboxed else hooks, None if sandboxed else folder / GATE,
                                           folder / TABLE_GATE, switch, folder / BASE,
                                           folder / PRE_READ_GATE if pre_read and not sandboxed else None))
    for name in () if sandboxed else HOOK_NAMES:
        if name != "pre-push" and (hooks / name).is_file():
            _write(folder / name, forward_text(name, hooks))
    return folder


def _git(run: Callable, cwd: Path, *args: str) -> Tuple[int, str]:
    try:
        out = run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8", timeout=GIT_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return out.returncode, (out.stdout or "").strip() or (out.stderr or "").strip()


def _sha(code: int, said: str) -> str:
    return said if code == 0 and len(said) in (40, 64) and all(c in "0123456789abcdef" for c in said) else ""


def keep_base(tree: Path, folder: Path, trunk: str, run: Callable = subprocess.run, known: str = "", branch: str = "") -> str:
    """The trunk commit the worktree's branch was cut from written to the guard folder's `base` file, which the pre-push
    guard reads (base_lines): `known`, the one an earlier round of the job kept, when the tree has that commit, since a
    later round's tree may hold the amended trunk commit an earlier push was refused for; else the merge base of
    origin/<branch>, which only a guarded push moved, when `branch` is on the remote, or of HEAD, with origin/<trunk>.
    The commit, or an empty string, with no file written, when git finds none."""
    found = _sha(*_git(run, tree, "rev-parse", "--verify", "-q", f"{known}^{{commit}}")) if _sha(0, known) else ""
    if not found:
        tip = f"origin/{branch}" if branch and _sha(*_git(run, tree, "rev-parse", "--verify", "-q",
                                                             f"refs/remotes/origin/{branch}")) else "HEAD"
        found = _sha(*_git(run, tree, "merge-base", tip, f"origin/{trunk}"))
    (folder / BASE).unlink(missing_ok=True)
    if found:
        (folder / BASE).write_text(found + "\n", encoding="utf-8", newline="\n")
    return found


def _same(a: str, b: Path) -> bool:
    return bool(a) and os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(str(b)))


def install(repo: Path, tree: Path, folder: Path, run: Callable = subprocess.run, sandboxed: bool = False) -> None:
    """The job's worktree pointed at the guard folder by its own config.worktree (extensions.worktreeConfig set in the
    repository), so its git alone runs the guard, whatever environment starts it, and every other repository and
    worktree keeps its own hooks; GuardError when git does not read the folder back as the tree's hooks folder. For a job
    under dispatch.run_in (`sandboxed`) the worktree also reads its attributes from the empty tree (attr.tree), so no
    filter or diff driver the job's .gitattributes names runs when the host's git checks its commits out; else that
    setting is cleared, for a pool slot that served such a job."""
    code, said = _git(run, repo, "config", "--get", "core.worktree")
    if code == 0 and said:
        raise GuardError(f"{repo} sets core.worktree in its shared config, which a per-worktree config would hand every "
                         "worktree: move it into the main worktree's config.worktree")
    code, said = _git(run, repo, "config", "--bool", "--get", "extensions.worktreeConfig")
    if said != "true":
        code, said = _git(run, repo, "config", "extensions.worktreeConfig", "true")
        if code != 0:
            raise GuardError(f"cannot set extensions.worktreeConfig in {repo}: {said[:200]}")
    code, said = _git(run, tree, "config", "--worktree", "core.hooksPath", folder.as_posix())
    if code != 0:
        raise GuardError(f"cannot set core.hooksPath in the worktree config of {tree}: {said[:200]}")
    if sandboxed:
        code, said = _git(run, tree, "config", "--worktree", "attr.tree", EMPTY_TREE)
        if code != 0:
            raise GuardError(f"cannot set attr.tree in the worktree config of {tree}: {said[:200]}")
    else:
        _git(run, tree, "config", "--worktree", "--unset-all", "attr.tree")
    code, said = _git(run, tree, "rev-parse", "--path-format=absolute", "--git-path", "hooks")
    if code != 0 or not _same(said, folder):
        raise GuardError(f"git in {tree} reads its hooks from {said[:200]!r}, not the push guard {folder}: the job "
                         "would push unguarded, so it does not start")
