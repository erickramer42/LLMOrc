"""A dispatcher push: its tries and limit by caller (push_from), its process tree ended at the limit (ADR-0143)."""

import contextlib
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional, Tuple

from agent_tools import precheck_hook, proc_tree
from tasks import dispatch_readback

PUSH_S = 120.0
HOOK_S = 3600.0
HOOK_PUSH_S = PUSH_S + HOOK_S
TRIES = 3
BLOCK = "push"
NOT_DONE = "git push did not finish"
LEFT = "not tried while the start lock is held: precheck holds no passed record of this head and would run its checks"
GIT_S = 30.0
RUNNER, HAND, LOCKED = "runner", "hand", "locked"


def limit(hooks: Optional[Path]) -> float:
    """PUSH_S, or HOOK_PUSH_S when the hooks folder holds a pre-push hook, or cannot be read (None). HOOK_S is a chosen
    bound, not one derived from the hook: precheck ends each command it runs at precheck.TIMEOUT but has no deadline on
    its whole run, so a hook slower than HOOK_S is ended with the push, which then fails as one that did not finish."""
    return HOOK_PUSH_S if hooks is None or (hooks / "pre-push").is_file() else PUSH_S


def limit_in(tree: Path, run: Callable = subprocess.run) -> float:
    """The push limit of a push from the tree with the hooks git runs there (a job's push guard, which chains the
    repository's own pre-push hook)."""
    try:
        out = run(["git", "-C", str(tree), "rev-parse", "--path-format=absolute", "--git-path", "hooks"], capture_output=True,
                  text=True, encoding="utf-8", check=False, timeout=GIT_S)
    except (OSError, subprocess.TimeoutExpired):
        return limit(None)
    text = (out.stdout or "").strip()
    return limit(Path(text) if out.returncode == 0 and text else None)


def tree_run(argv: list, timeout: float, start: Callable = proc_tree.start, **_given) -> subprocess.CompletedProcess:
    """subprocess.run's captured text result with no stdin; on a timeout the command's whole tree, its pre-push hook and
    the precheck under it, is ended before TimeoutExpired is raised, so no orphan pushes later or holds a build or test line."""
    tree = start(argv, None, None, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                 encoding="utf-8", errors="replace")
    try:
        out, err = tree.child.communicate(timeout=timeout)
    except BaseException:
        tree.stop()
        with contextlib.suppress(subprocess.TimeoutExpired):
            tree.child.communicate(timeout=proc_tree.DRAIN_S)
        raise
    finally:
        tree.close()
    return subprocess.CompletedProcess(argv, tree.child.returncode, out, err)


def runner(run: Callable) -> Callable:
    """The push's runner: tree_run in place of subprocess.run; a caller's own runner (a test's) as given."""
    return tree_run if run is subprocess.run else run


def push(tree: Path, argv: list, branch: str, head: str, limit_s: float, run: Callable = subprocess.run,
         tries: int = TRIES) -> Tuple[Optional[subprocess.CompletedProcess], str]:
    """(git's answer, the failure; empty once origin's branch holds the head). A push that timed out or could not start is
    read back (dispatch_readback) and, while origin lacks the head, tried again alone, `tries` times in all, with no model
    and no new round; one that git answered is not tried again. A second try at the same head is quick when the first one's
    precheck passed: the hook reuses that pass (precheck_pass.reuse)."""
    why, count = "", max(1, tries)
    for _ in range(count):
        try:
            out = runner(run)(argv, capture_output=True, text=True, encoding="utf-8", check=False, timeout=limit_s)
        except (OSError, subprocess.TimeoutExpired) as exc:
            if dispatch_readback.holds(tree, branch, head, run):
                return None, ""
            why = f"{NOT_DONE} ({type(exc).__name__}; {count} {'try' if count == 1 else 'tries'} of {limit_s:g} s)"
            continue
        if out.returncode == 0 or dispatch_readback.holds(tree, branch, head, run):
            return out, ""
        return out, " ".join((out.stderr or "git push failed").split())
    return None, why


def quick(tree: Path, hooks: Optional[Path], source: str, head: str, branch: str, run: Callable = subprocess.run) -> bool:
    """Whether pushing `source` (at `head`) to origin's `branch` from the tree makes precheck run no long check: the hooks
    hold no pre-push hook; or they hold precheck's own (precheck_hook.installed) and the tree has another commit checked
    out, since precheck checks only the checked-out head (precheck_hook.pushed_ranges); or precheck already holds a passed
    record of this head, as the hook's own `--reuse-only` step reads it (a pass of the ref at this HEAD in the last 15
    minutes, a sha the project records as passed, or one origin already holds). A hooks folder that cannot be read, a
    pre-push hook that is not precheck's, or a read that fails is not quick."""
    if hooks is None:
        return False
    hook = hooks / "pre-push"
    if not hook.is_file():
        return True
    try:
        found = precheck_hook.installed(hook.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return False
    if found is None:
        return False
    now = dispatch_readback.head_of(tree, run)
    if now and now != head:
        return True
    root, project = os.environ.get("LLMORC_DIR") or found[0], found[1]
    argv = [sys.executable, "-m", "agent_tools", "precheck", "--pre-push", "--reuse-only", "--remote", "origin",
            "--project", project, "--repo", str(tree)]
    try:
        out = run(argv, input=f"{source} {head} refs/heads/{branch} {precheck_hook.ZERO}\n", capture_output=True, text=True,
                  encoding="utf-8", check=False, timeout=GIT_S, cwd=str(tree), env={**os.environ, "PYTHONPATH": root})
    except (OSError, subprocess.TimeoutExpired):
        return False
    return out.returncode == 0


def short_push(tree: Path, argv: list, branch: str, head: str, hooks: Optional[Path], run: Callable = subprocess.run,
               source: str = "") -> Tuple[Optional[subprocess.CompletedProcess], str]:
    """push's answer for a push while the start lock is held (a fill, an event pass): one try under PUSH_S, and only when it
    makes precheck run no long check (`quick`); else no push, and while origin lacks the head the failure is NOT_DONE with
    LEFT, so the member stays blocked on its push. No push here waits on a precheck run."""
    if not quick(tree, hooks, source or head, head, branch, run):
        return None, "" if dispatch_readback.holds(tree, branch, head, run) else f"{NOT_DONE}: {LEFT}"
    return push(tree, argv, branch, head, PUSH_S, run, tries=1)


def push_from(where: str, tree: Path, argv: list, branch: str, head: str, hooks: Optional[Path],
              run: Callable = subprocess.run) -> Tuple[Optional[subprocess.CompletedProcess], str]:
    """push's answer for a push made from `where`. Each caller, its tries and its limit
    (test_each_caller_pushes_with_its_own_tries_and_limit pins it):
    - RUNNER, the member's own runner (`dispatch job`, no start lock): the batch push at its end (dispatch_batch_run.finish)
      and the leave rebase before the client starts (dispatch_leave.rebase, through push and limit_in): TRIES tries under
      the hook limit.
    - HAND, a person's `dispatch recheck`, its push made with the start lock released (dispatch_batch_run.by_hand): one try
      under the hook limit.
    - LOCKED, under the start lock (a fill, an event pass): the automatic retry of a push-only block
      (dispatch_batch_run.repush), the push of a retry round of one (dispatch_retry._push_retries), and the batch rebuild
      and the fold push (dispatch_batch_rebuild._push, through short_push): short_push, one try under PUSH_S only when
      precheck runs no long check (`quick`), else none.
    - The job branch's wall push in the client watch loop (dispatch_job.push_branch, through push): one try under PUSH_S."""
    if where == LOCKED:
        return short_push(tree, argv, branch, head, hooks, run)
    return push(tree, argv, branch, head, limit(hooks), run, tries=TRIES if where == RUNNER else 1)
