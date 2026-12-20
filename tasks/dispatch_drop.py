"""`dispatch drop`: an ended job's record set to the terminal state `dropped`, touching no worktree, branch or lock."""

from typing import Callable

from tasks import dispatch_state
from tasks.dispatch_config import Config, DispatchError

DROPPABLE = ("blocked", "unfinished", "stopped", "failed", "unverified", "lost")


def drop(cfg: Config, item_id: str, why: str, say: Callable[[str], None]) -> None:
    if not why.strip():
        raise DispatchError('drop needs --why "<text>"')
    rec = dispatch_state.latest(dispatch_state.read_all(cfg.state_dir), item_id)
    if rec is None:
        raise DispatchError(f"no job record for {item_id!r}")
    if rec["state"] == "running":
        raise DispatchError(f"{item_id} is running: stop its runner first")
    if rec.get("pr"):
        raise DispatchError(f"{item_id} has pull request #{rec['pr']}: close or merge it, then its record settles")
    if rec["state"] not in DROPPABLE:
        raise DispatchError(f"{item_id} is {rec['state']}: only {', '.join(DROPPABLE)} can be dropped")
    was = rec["state"]
    now = dispatch_state.stamp()
    rec.update(state="dropped", dropped_why=why.strip(), dropped=now, ended=rec.get("ended") or now)
    dispatch_state.write(cfg.state_dir, rec)
    say(f"{item_id} dropped (was {was}): {why.strip()}")
    if was == "unfinished" and rec.get("worktree"):
        say(f"the worktree {rec['worktree']} stays locked: git worktree unlock it, then remove it or finish the work")
