"""`dispatch drop`: an ended job's record set to the terminal state `dropped`, touching no worktree, branch or worktree lock."""

from typing import Callable, Optional

from tasks import dispatch_batch_rebuild, dispatch_end, dispatch_source, dispatch_state
from tasks.dispatch_config import Config, DispatchError
from tasks.dispatch_hub import Hub, HubError

DROPPABLE = ("blocked", "unfinished", "question", "stopped", "failed", "unverified", "lost", "batched", "waiting")
OPEN_PULL_DROPPABLE = DROPPABLE + ("draft", "ready", "held", "armed", "merge-ready")


def _pull_open(cfg: Config, hub: Optional[Hub], item_id: str, rec: dict, close: bool = False) -> bool:
    """False when GitHub says the pull request is merged or closed; a refusal when it cannot be read or, to close it, the open one is safety."""
    pr = rec["pr"]
    if hub is None:
        raise DispatchError(f"{item_id} has pull request #{pr} and no GitHub access to read it: run drop where gh reaches the repo")
    try:
        pull = hub.view(pr)
    except HubError as exc:
        raise DispatchError(f"{item_id}: pull request #{pr} could not be read, record unchanged: {exc}") from None
    if pull["state"] in ("MERGED", "CLOSED"):
        return False
    if close and (rec.get("safety") or dispatch_end.is_safety(cfg, pull)):
        raise DispatchError(f"{item_id} is a safety job with open pull request #{pr}: the owner closes it, then its record settles")
    return True


def _unmoved(cfg: Config, item_id: str, rec: dict) -> dict:
    """The record as read again under the start lock; a refusal when its round or state changed on disk since the check."""
    fresh = dispatch_state.latest(dispatch_state.read_all(cfg.state_dir), item_id)
    if fresh is None or (fresh["round"], fresh["state"]) != (rec["round"], rec["state"]):
        now = f"round {fresh['round']} {fresh['state']}" if fresh else "no record"
        raise DispatchError(f"{item_id}: drop refused: the job moved to {now} meanwhile, record unchanged")
    return fresh


def drop(cfg: Config, item_id: str, why: str, say: Callable[[str], None], hub: Optional[Hub] = None,
         dry_run: bool = False, close: bool = False) -> None:
    if not why.strip():
        raise DispatchError('drop needs --why "<text>"')
    rec = dispatch_state.latest(dispatch_state.read_all(cfg.state_dir), item_id)
    if rec is None:
        raise DispatchError(f"no job record for {item_id!r}")
    if rec["state"] == "running":
        raise DispatchError(f"{item_id} is running: stop it first (dispatch stop {item_id} --why <text>)")
    pr = rec.get("pr")
    open_pull = bool(pr) and _pull_open(cfg, hub, item_id, rec, close)
    allowed = OPEN_PULL_DROPPABLE if open_pull else DROPPABLE
    if rec["state"] not in allowed:
        raise DispatchError(f"{item_id} is {rec['state']}: only {', '.join(allowed)} can be dropped")
    was = rec["state"]
    leaves = was == "batched" and bool(rec.get("batch")) and (not pr or open_pull)
    if leaves and close:
        raise DispatchError(f"{item_id} is a member of batch {rec['batch']}: --close would close the batch's pull request #{pr}, "
                            "which holds the other members' work; drop it without --close")
    if dry_run:
        extra = ""
        if open_pull:
            extra = f", closing pull request #{pr}" if close else f", leaving pull request #{pr} open"
        if leaves:
            extra += f", leaving batch {rec['batch']} as landed: its branch is rebuilt without the member's commits at the next fill"
        say(f"{item_id} would be dropped (is {was}{extra}): {why.strip()}")
        return
    with dispatch_state.start_lock(cfg.state_dir):
        rec = _unmoved(cfg, item_id, rec)
        if open_pull and not close:
            say(f"pull request #{pr} stays open (drop --close closes it)")
        if open_pull and close and hub:
            try:
                hub.close(pr, why.strip())
            except HubError as exc:
                raise DispatchError(f"{item_id}: pull request #{pr} not closed, record unchanged: {exc}") from None
            say(f"pull request #{pr} closed with the reason as a comment")
        now = dispatch_state.stamp()
        rec.update(state="dropped", dropped_why=why.strip(), dropped=now, ended=rec.get("ended") or now)
        if leaves:
            dispatch_batch_rebuild.mark(rec)
        said = None if was == "batched" else dispatch_source.settle(cfg, rec, "dropped")
        dispatch_state.write(cfg.state_dir, rec)
    say(f"{item_id} dropped (was {was}): {why.strip()}")
    if leaves:
        say(f"{item_id} leaves batch {rec['batch']} as landed: the next fill rebuilds its branch without the member's commits; "
            "its roadmap item is not touched")
    if said:
        say(f"{item_id}: {said}")
    if was in ("unfinished", "question", "waiting") and rec.get("worktree"):
        say(f"the worktree {rec['worktree']} stays locked: git worktree unlock it, then remove it or finish the work")
