"""A pull request behind its trunk takes the trunk by a plain `git merge` and a push, with no model; a real conflict is left to a fix round (ADR-0143)."""

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable, Optional

from tasks import dispatch_end, dispatch_state, git_seal, stop_writes
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub, HubError


def _git(tree: Path, run: Callable, *args: str):
    return run(["git", "-C", str(tree), *args], capture_output=True, text=True, encoding="utf-8", check=False)


def trunk_only(cfg: Config, tree: Path, before: Optional[str], run: Callable = subprocess.run) -> bool:
    """Whether the commits a round added past `before` are only merges of the trunk: at least one merge, and no commit of its
    own that the trunk lacks."""
    if not before or not tree.is_dir():
        return False
    merges = _git(tree, run, "rev-list", "--count", "--merges", f"{before}..HEAD")
    own = _git(tree, run, "rev-list", "--count", "--no-merges", f"{before}..HEAD", f"^origin/{cfg.trunk}")
    return merges.returncode == 0 and own.returncode == 0 and (merges.stdout or "").strip() not in ("", "0") and (own.stdout or "").strip() == "0"


def behind(cfg: Config, branch: str, run: Callable = subprocess.run) -> bool:
    """Whether origin's copy of the branch lacks the trunk's head, after a fetch of both."""
    _git(cfg.repo, run, "fetch", "--quiet", "origin", cfg.trunk, branch)
    return _git(cfg.repo, run, "merge-base", "--is-ancestor", f"origin/{cfg.trunk}", f"origin/{branch}").returncode == 1


def merge(cfg: Config, hub: Hub, rec: dict, run: Callable = subprocess.run) -> Optional[str]:
    """The trunk merged into the job's pull request branch in a scratch worktree and pushed, no model, and a line saying so;
    None when the branch is not behind, the merge conflicts (a fix round resolves it), the pull request cannot be unarmed, or
    git refuses. The merge is recorded on the record (`merged_main`) and is no fix round. The caller asks `clean` first.
    Under dispatch.run_in the branch holds the job's commits, so the scratch worktree is checked out and every git call in
    it runs sealed (git_seal): --no-verify skips no post-merge, post-commit or reference-transaction hook, and a
    core.hooksPath that names a folder of the tree would run the branch's own (ADR-0184)."""
    branch = rec["branch"]
    if not behind(cfg, branch, run):
        return None
    scratch = Path(tempfile.mkdtemp(prefix="merge-main-", dir=_root(cfg)))
    try:
        git_seal.add_worktree(git_seal.raising(run), cfg.repo, scratch, f"origin/{branch}", "--detach", on=bool(cfg.run_in))
        with git_seal.options(bool(cfg.run_in)) as sealed:
            if _git(scratch, run, *sealed, "merge", "--no-edit", "--no-verify", f"origin/{cfg.trunk}").returncode != 0:
                _git(scratch, run, *sealed, "merge", "--abort")
                return None
            stop_writes.check("dispatch merge main", repo=str(cfg.repo))
            dispatch_end.disarm_confirmed(hub, rec["pr"])
            sent = _git(scratch, run, *sealed, "push", "--no-verify", "--quiet", "origin", f"HEAD:refs/heads/{branch}")
            if sent.returncode != 0:
                return None
            sha = (_git(scratch, run, "rev-parse", "HEAD").stdout or "").strip()
    except (git_seal.GitFailed, stop_writes.WritesStopped, dispatch_end.NotUnarmed):
        return None
    finally:
        _git(cfg.repo, run, "worktree", "remove", "--force", str(scratch))
        shutil.rmtree(scratch, ignore_errors=True)
    rec.update(merged_main=sha, merged_main_at=dispatch_state.stamp(), head=sha)
    if rec["state"] in ("armed", "merge-ready"):
        rec["state"] = "ready"
    dispatch_state.write(cfg.state_dir, rec)
    return f"#{rec['pr']}: origin/{cfg.trunk} merged into {branch} at {sha[:7]} and pushed, no model"


def clean(cfg: Config, hub: Hub, rec: dict) -> Optional[str]:
    """A line, and no trunk merge or fix round, when the pull request is approved, green and mergeable, behind its trunk or not,
    or when that cannot be read, since a trunk merge or a fix pushed to it starts its CI over; None otherwise. It can merge
    now, and waits for arm on approval or a person (a safety or held one, or a project whose arm is on hold, for a person)."""
    try:
        pull = hub.view(rec["pr"])
        if not dispatch_end.clean_approved(cfg, pull):
            return None
    except (HubError, dispatch_end.ReviewUnread) as exc:
        return f"no trunk merge or fix job for #{rec['pr']}: whether it is approved and clean cannot be read: {exc}"
    return (f"#{rec['pr']}: approved, green and mergeable at {str(pull['head'])[:7]}: no trunk merge pushed and no fix job; "
            "it can merge now and waits for arm on approval or a person")


def _root(cfg: Config) -> Path:
    cfg.worktree_root.mkdir(parents=True, exist_ok=True)
    return cfg.worktree_root
