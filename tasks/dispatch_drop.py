"""`dispatch drop`: an ended job's record set to the terminal state `dropped`, touching no worktree, branch or lock."""

from typing import Callable, Optional

from tasks import dispatch_state
from tasks.dispatch_config import Config, DispatchError
from tasks.dispatch_hub import Hub, HubError

DROPPABLE = ("blocked", "unfinished", "question", "stopped", "failed", "unverified", "lost")


def _pull_open(hub: Optional[Hub], number: int) -> bool:
    """False only when GitHub says the pull request is merged or closed."""
    try:
        return hub is None or hub.view(number)["state"] not in ("MERGED", "CLOSED")
    except HubError:
        return True


def drop(cfg: Config, item_id: str, why: str, say: Callable[[str], None], hub: Optional[Hub] = None,
         dry_run: bool = False) -> None:
    if not why.strip():
        raise DispatchError('drop needs --why "<text>"')
    rec = dispatch_state.latest(dispatch_state.read_all(cfg.state_dir), item_id)
    if rec is None:
        raise DispatchError(f"no job record for {item_id!r}")
    if rec["state"] == "running":
        raise DispatchError(f"{item_id} is running: stop it first (dispatch stop {item_id} --why <text>)")
    if rec.get("pr") and _pull_open(hub, rec["pr"]):
        raise DispatchError(f"{item_id} has pull request #{rec['pr']}: close or merge it, then its record settles")
    if rec["state"] not in DROPPABLE:
        raise DispatchError(f"{item_id} is {rec['state']}: only {', '.join(DROPPABLE)} can be dropped")
    was = rec["state"]
    if dry_run:
        say(f"{item_id} would be dropped (is {was}): {why.strip()}")
        return
    now = dispatch_state.stamp()
    rec.update(state="dropped", dropped_why=why.strip(), dropped=now, ended=rec.get("ended") or now)
    dispatch_state.write(cfg.state_dir, rec)
    say(f"{item_id} dropped (was {was}): {why.strip()}")
    if was in ("unfinished", "question") and rec.get("worktree"):
        say(f"the worktree {rec['worktree']} stays locked: git worktree unlock it, then remove it or finish the work")
