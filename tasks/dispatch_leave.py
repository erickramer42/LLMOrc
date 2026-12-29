"""A member that left a batch, once the batch has merged: its branch rebased off the earlier members' commits (ADR-0169)."""

import subprocess
from pathlib import Path
from typing import Callable, List

from tasks import dispatch_job, dispatch_push, dispatch_readback, stop_writes
from tasks.dispatch_config import Config
from tasks.dispatch_job import JobError


def due(rec: dict, records: List[dict]) -> bool:
    """Whether the record left a batch after members that pushed to the batch branch, and the batch has merged."""
    left = rec.get("left_batch")
    return bool(left and rec.get("left_from")) and any(left in (r.get("batch"), (r.get("fold") or {}).get("from")) and r["state"] == "merged" for r in records)


def _git(tree: Path, *args: str, run: Callable) -> subprocess.CompletedProcess:
    try:
        return run(["git", "-C", str(tree), *args], capture_output=True, text=True, encoding="utf-8", check=False,
                   timeout=dispatch_job.PUSH_S)
    except subprocess.TimeoutExpired:
        raise dispatch_job.Transient(f"git {args[0]} did not finish") from None


def _failed(out: subprocess.CompletedProcess) -> str:
    return " ".join(((out.stderr or "") + (out.stdout or "")).split())[:300]


def _remote_head(tree: Path, branch: str, run: Callable) -> List[str]:
    """The remote branch's head, empty when it was never pushed; JobError, nothing rebased, when it cannot be read or holds
    a commit the local branch does not, since the forced push would erase it."""
    remote = _git(tree, "ls-remote", "origin", f"refs/heads/{branch}", run=run)
    if remote.returncode != 0:
        raise JobError(f"{branch} was not rebased: the remote could not be read: {_failed(remote)}")
    held = remote.stdout.split()[:1]
    if held and _git(tree, "merge-base", "--is-ancestor", held[0], "HEAD", run=run).returncode != 0:
        raise JobError(f"{branch} was not rebased: the remote branch has commits the job did not push; "
                       f"fetch them into {tree}, rebase by hand and resume")
    return held


def rebase(cfg: Config, rec: dict, tree: Path, records: List[dict], run: Callable = subprocess.run) -> str:
    """When the batch this record left has merged, its branch moved onto the trunk without the batch's commits and the remote
    branch replaced under a lease on the head it had (a branch that already contains the trunk is left as it is, and one
    whose range holds merge commits merges the trunk and pushes plainly); returns a line saying so, or an empty string when none is due or the
    tree holds uncommitted work (the round goes on, the rebase waits for a clean one). JobError ends the job blocked, a
    conflict after `git rebase --abort`, so the tree is as it was. The job's own runner calls it (dispatch_run.run_job)
    before its client starts, with no start lock held, so its push gets the runner's tries under the hook limit."""
    if not due(rec, records) or dispatch_job.dirty(tree, run):
        return ""
    branch, target = rec["branch"], f"origin/{cfg.trunk}"
    why = stop_writes.reason(project=cfg.project, repo=cfg.github)
    if why:
        raise JobError(f"{branch} was not rebased onto {target}: {why}")
    dispatch_job.fetch(cfg, run=run)
    held = _remote_head(tree, branch, run)
    if _git(tree, "merge-base", "--is-ancestor", target, "HEAD", run=run).returncode == 0:
        rec.update(left_from=None, base=None)
        return f"{branch} already contains {target}: no rebase needed"
    merges = _git(tree, "rev-list", "--merges", f"{rec['left_from']}..HEAD", run=run).stdout.split()
    if merges:
        out = _git(tree, "merge", "--no-edit", target, run=run)
        if out.returncode != 0:
            _git(tree, "merge", "--abort", run=run)
            raise JobError(f"{branch} does not merge {target} now that batch {rec['left_batch']} merged "
                           f"({_failed(out) or 'git merge failed'}): merge it by hand and resume")
        push = ("push", "origin", f"HEAD:refs/heads/{branch}")
        verb = "merged with"
    else:
        out = _git(tree, "rebase", "--onto", target, rec["left_from"], run=run)
        if out.returncode != 0:
            _git(tree, "rebase", "--abort", run=run)
            raise JobError(f"{branch} does not rebase onto {target} now that batch {rec['left_batch']} merged "
                           f"({_failed(out) or 'git rebase failed'}): rebase it by hand and resume")
        push = ("push", f"--force-with-lease=refs/heads/{branch}:{held[0] if held else ''}", "origin", f"HEAD:refs/heads/{branch}")
        verb = "rebased onto"
    if held:
        out, failed = dispatch_push.push(tree, ["git", "-C", str(tree), *push], branch, dispatch_readback.head_of(tree, run),
                                         dispatch_push.limit_in(tree, run), run)
        if failed.startswith(dispatch_push.NOT_DONE):
            raise dispatch_job.Transient(f"{branch} was updated in {tree} but {failed}")
        if failed:
            raise JobError(f"{branch} was updated in {tree} but the push to replace it failed: {_failed(out)}")
    rec.update(left_from=None, base=None)
    return f"{branch} {verb} {target}: batch {rec['left_batch']} merged"
