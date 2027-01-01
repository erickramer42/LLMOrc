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
CHECK_S = HOOK_S
CHECKS_LATE = ("its pre-push checks ran past their own {limit:g} s limit (a wait for a build slot counts), so nothing was "
               "pushed and it is not tried again")
SAID_CHARS = 300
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


def tree_run(argv: list, timeout: float, start: Callable = proc_tree.start, input: Optional[str] = None,
             cwd: Optional[str] = None, env: Optional[dict] = None, **_given) -> subprocess.CompletedProcess:
    """subprocess.run's captured text result, with `input` as its stdin (else none); on a timeout the command's whole tree,
    its pre-push hook and the precheck under it, is ended before TimeoutExpired is raised, so no orphan pushes later or
    holds a build or test line."""
    tree = start(argv, cwd, env, stdin=subprocess.DEVNULL if input is None else subprocess.PIPE, stdout=subprocess.PIPE,
                 stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    try:
        out, err = tree.child.communicate(input=input, timeout=timeout)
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
    record of this head, as the hook's own `--reuse-only` step reads it (a pass of this HEAD and base in the last 15
    minutes, a sha the project records as passed, or one origin already holds). A hooks folder that cannot be read, a
    pre-push hook that is not precheck's, or a read that fails is not quick."""
    if hooks is None:
        return False
    if not (hooks / "pre-push").is_file():
        return True
    found = own_precheck(hooks)
    if found is None:
        return False
    now = dispatch_readback.head_of(tree, run)
    if now and now != head:
        return True
    try:
        out = run(_precheck_argv(found, tree, "--reuse-only", "--remote", "origin"), **_precheck_kw(found, tree, source, head, branch),
                  timeout=GIT_S)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return out.returncode == 0


def own_precheck(hooks: Optional[Path]) -> Optional[Tuple[str, str]]:
    """(root, project) of the hooks folder's pre-push hook when it is precheck's own (precheck_hook.installed), the root
    LLMORC_DIR names first, as the hook reads it; None for no folder or hook, another hook or one that cannot be read."""
    if hooks is None:
        return None
    try:
        found = precheck_hook.installed((hooks / "pre-push").read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    return None if found is None else (os.environ.get(precheck_hook.ROOT_ENV) or found[0], found[1])


def _precheck_argv(found: Tuple[str, str], tree: Path, *flags: str) -> list:
    return [sys.executable, "-m", "agent_tools", "precheck", "--pre-push", *flags, "--project", found[1], "--repo", str(tree)]


def _precheck_kw(found: Tuple[str, str], tree: Path, source: str, head: str, branch: str) -> dict:
    """The keywords of a precheck run as the hook runs it: the pre-push line on stdin, from the tree, the hook's root on
    PYTHONPATH, so its pass is the one the push's hook reuses."""
    return dict(input=f"{source} {head} refs/heads/{branch} {precheck_hook.ZERO}\n", capture_output=True, text=True,
                encoding="utf-8", check=False, cwd=str(tree), env={**os.environ, "PYTHONPATH": found[0]})


def checks_then_push(tree: Path, argv: list, branch: str, head: str, hooks: Optional[Path], run: Callable = subprocess.run,
                     source: str = "") -> Tuple[Optional[subprocess.CompletedProcess], str]:
    """push's answer for a push made with the hook limit (RUNNER, HAND): the checks first under their own limit, then the
    push under its own. When the hooks are precheck's and it has a long check to make (not `quick`), its pre-push checks run
    on their own under CHECK_S, as the hook runs them (a wait for a build slot inside them included), and the push's PUSH_S
    starts once they end, its hook reusing their pass; checks that refuse the head end it with their lines, and no push is
    made. A push that makes no long check is one try under PUSH_S; one whose hook is not precheck's or cannot be read is
    one try under the whole HOOK_PUSH_S. One timeout, of the checks or of the push, ends it with no retry, the failure
    NOT_DONE naming what ran out and its limit."""
    found = own_precheck(hooks)
    if found is None:
        return push(tree, argv, branch, head, limit(hooks), run, tries=1)
    if quick(tree, hooks, source or head, head, branch, run):
        return push(tree, argv, branch, head, PUSH_S, run, tries=1)
    if dispatch_readback.holds(tree, branch, head, run):
        return None, ""
    try:
        out = runner(run)(_precheck_argv(found, tree), **_precheck_kw(found, tree, source or head, head, branch), timeout=CHECK_S)
    except subprocess.TimeoutExpired:
        return None, f"{NOT_DONE}: {CHECKS_LATE.format(limit=CHECK_S)}"
    except OSError as exc:
        return None, f"{NOT_DONE}: its pre-push checks could not start ({exc})"
    if out.returncode != 0:
        said = " ".join(((out.stdout or "") + " " + (out.stderr or "")).split())
        return out, f"the pre-push checks refused {head[:7]}, so nothing was pushed: {said[-SAID_CHARS:] or f'exit {out.returncode}'}"
    return push(tree, argv, branch, head, PUSH_S, run, tries=1)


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
    - RUNNER, the member's own runner (`dispatch job`, no start lock): the batch push at its end (dispatch_batch_run.finish),
      through checks_then_push: the checks under CHECK_S, then one try under PUSH_S, and no retry after a timeout. The
      leave rebase before the client starts (dispatch_leave.rebase, through push and limit_in): TRIES tries under the hook
      limit.
    - HAND, a person's `dispatch recheck`, its push made with the start lock released (dispatch_batch_run.by_hand): as
      RUNNER's batch push, through checks_then_push.
    - LOCKED, under the start lock (a fill, an event pass): the automatic retry of a push-only block
      (dispatch_batch_run.repush), the push of a retry round of one (dispatch_retry._push_retries), and the batch rebuild
      and the fold push (dispatch_batch_rebuild._push, through short_push): short_push, one try under PUSH_S only when
      precheck runs no long check (`quick`), else none.
    - The job branch's wall push in the client watch loop (dispatch_job.push_branch, through push): one try under PUSH_S."""
    if where == LOCKED:
        return short_push(tree, argv, branch, head, hooks, run)
    return checks_then_push(tree, argv, branch, head, hooks, run)
