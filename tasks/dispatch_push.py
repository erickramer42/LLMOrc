"""A dispatcher push: a longer limit under a pre-push hook, its process tree ended at the limit, a timed-out push tried again alone (ADR-0143)."""

import contextlib
import subprocess
from pathlib import Path
from typing import Callable, Optional, Tuple

from agent_tools import proc_tree
from tasks import dispatch_readback

PUSH_S = 120.0
HOOK_S = 3600.0
HOOK_PUSH_S = PUSH_S + HOOK_S
TRIES = 3
FILL_TRIES = 1
BLOCK = "push"
NOT_DONE = "git push did not finish"
GIT_S = 30.0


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
    why = ""
    for _ in range(max(1, tries)):
        try:
            out = runner(run)(argv, capture_output=True, text=True, encoding="utf-8", check=False, timeout=limit_s)
        except (OSError, subprocess.TimeoutExpired) as exc:
            if dispatch_readback.holds(tree, branch, head, run):
                return None, ""
            why = f"{NOT_DONE} ({type(exc).__name__}; {max(1, tries)} tries of {limit_s:g} s)"
            continue
        if out.returncode == 0 or dispatch_readback.holds(tree, branch, head, run):
            return out, ""
        return out, " ".join((out.stderr or "git push failed").split())
    return None, why
