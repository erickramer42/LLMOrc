"""A round's own commit that origin's branch lacks, pushed with its pre-push hook on before the round's end is read (ADR-0143)."""

import subprocess
from pathlib import Path
from typing import Callable

from tasks import dispatch_push, dispatch_state, dispatch_strand, dispatch_unpushed, stop_writes
from tasks.dispatch_config import Config

SHOWN = 300


def push(cfg: Config, rec: dict, tree: Path, run: Callable = subprocess.run) -> dict:
    """The record's change for a round whose worktree's HEAD is a commit the round made (dispatch_strand.made: off its
    recorded `start_head`) and origin's branch lacks (dispatch_strand.ahead), in whatever state the round ended: HEAD pushed
    to origin's branch from the worktree with no --no-verify, as the job's own `git push` goes, so the job's push guard and
    the repository's pre-push hook run, under the hook limit with the runner's tries (dispatch_push.push);
    `round_pushed` (the sha) and `round_pushed_at` once origin holds it. A push git refuses (the hook, a head that is no
    fast-forward of origin's branch) or that does not finish is blocked with git's reason and `round_push_failed` (the
    sha), never a draft. Nothing for a report job or a batch member, whose ends keep their own push rules; a tree with
    changed paths or a WIP stop commit at HEAD, whose WIP save and rescue push keep that end; a HEAD the round did not
    move, or origin holds, or git cannot read; and while the stop-writes switch is on, whose stop keeps its end."""
    if rec.get("report") or rec.get("batch") or not tree.is_dir() or dispatch_unpushed.dirty(tree, run):
        return {}
    head = dispatch_strand.tree_head(tree, run)
    if not head or not dispatch_strand.made(rec, head) or not dispatch_strand.ahead(cfg, tree, rec["branch"], run):
        return {}
    if stop_writes.reason(project=cfg.project, repo=cfg.github):
        return {}
    argv = ["git", "-C", str(tree), "push", "origin", f"HEAD:refs/heads/{rec['branch']}"]
    _, failed = dispatch_push.push(tree, argv, rec["branch"], head, dispatch_push.limit_in(tree, run), run)
    if failed:
        return {"state": "blocked", "round_push_failed": head,
                "note": f"unpushed: the round's commit {head[:7]} did not reach origin/{rec['branch']}: {failed[:SHOWN]}"}
    return {"round_pushed": head, "round_pushed_at": dispatch_state.stamp()}
