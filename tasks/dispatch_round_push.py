"""A round's own commit that origin's branch lacks, pushed with its pre-push hook on before the round's end is read (ADR-0143)."""

import subprocess
from pathlib import Path
from typing import Callable

from tasks import dispatch_push, dispatch_state, dispatch_strand, dispatch_unpushed, stop_writes
from tasks.dispatch_config import Config

SHOWN = 300


def _on_branch(tree: Path, rec: dict, run: Callable) -> bool:
    """Whether the worktree's HEAD is the job's branch checked out (not detached, not another branch) and holds the
    round's `start_head`, so the commit pushed is one the round made on top of where it started."""
    def code(*args: str) -> subprocess.CompletedProcess:
        return run(["git", "-C", str(tree), *args], capture_output=True, text=True, encoding="utf-8", check=False)

    ref = code("symbolic-ref", "--quiet", "--short", "HEAD")
    if ref.returncode != 0 or (ref.stdout or "").strip() != rec["branch"]:
        return False
    return code("merge-base", "--is-ancestor", str(rec["start_head"]), "HEAD").returncode == 0


def push(cfg: Config, rec: dict, tree: Path, run: Callable = subprocess.run) -> dict:
    """The record's change for a round whose worktree's HEAD is a commit the round made (dispatch_strand.made: off its
    recorded `start_head`) and origin's branch lacks (dispatch_strand.ahead), in whatever state the round ended: HEAD pushed
    to origin's branch from the worktree with no --no-verify, as the job's own `git push` goes, so the job's push guard and
    the repository's pre-push hook run, under the hook limit with the runner's tries (dispatch_push.push);
    `round_pushed` (the sha) and `round_pushed_at` once origin holds it. A push git refuses (the hook, a head that is no
    fast-forward of origin's branch) or that does not finish gives `round_push_failed` (the sha) and `round_push_note`
    (git's reason), kept on the record whatever the end, and blocked with that reason as the note, never a draft, which
    dispatch_run._exit takes only for a round that ended by itself: a client stop, its cost cap or its outage keeps its
    own end. Nothing for a report job or a batch member, whose ends keep their own push rules; a tree with
    changed paths or a WIP stop commit at HEAD, whose WIP save and rescue push keep that end; a HEAD the round did not
    move (unless it is the earlier round's refused commit the round took, `kept_push`, tried again with the hook on), or
    origin holds, or git cannot read; a HEAD off the job's branch (_on_branch: a detached or other checkout, whose
    commit the round did not make on its branch); and while the stop-writes switch is on, whose stop keeps its end."""
    if rec.get("report") or rec.get("batch") or not tree.is_dir() or dispatch_unpushed.dirty(tree, run):
        return {}
    head = dispatch_strand.tree_head(tree, run)
    if not head or not (dispatch_strand.made(rec, head) or head == rec.get("kept_push")) or not _on_branch(tree, rec, run):
        return {}
    if not dispatch_strand.ahead(cfg, tree, rec["branch"], run):
        return {}
    if stop_writes.reason(project=cfg.project, repo=cfg.github):
        return {}
    argv = ["git", "-C", str(tree), "push", "origin", f"HEAD:refs/heads/{rec['branch']}"]
    _, failed = dispatch_push.push(tree, argv, rec["branch"], head, dispatch_push.limit_in(tree, run), run)
    if failed:
        why = f"unpushed: the round's commit {head[:7]} did not reach origin/{rec['branch']}: {failed[:SHOWN]}"
        return {"state": "blocked", "round_push_failed": head, "round_push_note": why, "note": why}
    return {"round_pushed": head, "round_pushed_at": dispatch_state.stamp()}
