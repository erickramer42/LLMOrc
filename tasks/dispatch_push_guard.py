"""A job's hooks folder: a pre-push guard that refuses any pushed ref but the job's own branch, then the repository's own hooks."""

import shlex
import stat
import subprocess
from pathlib import Path
from typing import Callable, Dict

GIT_TIMEOUT_S = 20
MARKER = ": dispatch push guard"
FOLDER = "push-guard"
HOOK_NAMES = ("applypatch-msg", "pre-applypatch", "post-applypatch", "pre-commit", "pre-merge-commit",
              "prepare-commit-msg", "commit-msg", "post-commit", "pre-rebase", "post-checkout", "post-merge",
              "pre-push", "pre-auto-gc", "post-rewrite", "reference-transaction", "post-index-change")


class GuardError(RuntimeError):
    """The repository's own hooks folder cannot be read, so the guard could not run them; the message names the fix."""


def own_hooks(repo: Path, run: Callable = subprocess.run) -> Path:
    """The repository's own hooks folder, absolute, as git resolves it before the job's environment points it elsewhere."""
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


def guard_text(branch: str, hooks: Path) -> str:
    """The pre-push guard: any pushed ref but refs/heads/<branch>, or a deletion, refuses the whole push; an empty branch
    refuses every push. The refs pass on unchanged to the repository's own pre-push hook."""
    return "\n".join([
        "#!/bin/sh", MARKER,
        f"BRANCH={shlex.quote(branch)}",
        f"OWN={shlex.quote((hooks / 'pre-push').as_posix())}",
        "IN=$(cat)",
        'BAD=$(printf "%s\\n" "$IN" | while read -r lref lsha rref rsha; do',
        '    [ -n "$lref$rref" ] || continue',
        '    case "$lsha" in *[!0]*) del=0 ;; *) del=1 ;; esac',
        '    if [ -z "$BRANCH" ] || [ "$rref" != "refs/heads/$BRANCH" ] || [ "$del" = 1 ]; then printf " %s" "$rref"; fi',
        "done)",
        'if [ -n "$BAD" ]; then',
        '    if [ -z "$BRANCH" ]; then echo "dispatch push guard: this job pushes nothing; refused:$BAD" >&2',
        '    else echo "dispatch push guard: a job pushes only refs/heads/$BRANCH, never the trunk, a tag, another '
        'branch or a deletion; refused:$BAD; push with git push -u origin HEAD:refs/heads/$BRANCH" >&2; fi',
        "    exit 1",
        "fi",
        '[ -x "$OWN" ] || exit 0',
        'if [ -n "$IN" ]; then printf "%s\\n" "$IN"; fi | "$OWN" "$@"',
        ""])


def forward_text(name: str, hooks: Path) -> str:
    """A hook that runs the repository's own hook of that name with its arguments and input, when there is one."""
    return "\n".join(["#!/bin/sh", MARKER, f"OWN={shlex.quote((hooks / name).as_posix())}", '[ -x "$OWN" ] || exit 0',
                      'exec "$OWN" "$@"', ""])


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def write(folder: Path, branch: str, hooks: Path) -> Path:
    """The guard folder written fresh: the pre-push guard, and a forward for each other hook the repository has now."""
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.iterdir():
        if old.is_file():
            old.unlink()
    _write(folder / "pre-push", guard_text(branch, hooks))
    for name in HOOK_NAMES:
        if name != "pre-push" and (hooks / name).is_file():
            _write(folder / name, forward_text(name, hooks))
    return folder


def env(base: Dict[str, str], folder: Path) -> Dict[str, str]:
    """The variables that set core.hooksPath to the guard folder for every git the job starts, after any entries the
    environment already holds; it outranks the repository's own config."""
    try:
        count = int(base.get("GIT_CONFIG_COUNT", "0") or "0")
    except ValueError:
        count = 0
    count = max(count, 0)
    return {"GIT_CONFIG_COUNT": str(count + 1), f"GIT_CONFIG_KEY_{count}": "core.hooksPath",
            f"GIT_CONFIG_VALUE_{count}": folder.as_posix()}
