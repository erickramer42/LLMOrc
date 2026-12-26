"""`dispatch fix <pr>` on an open pull request no job record holds and no ended job's branch matches: once a review item holds at its head, a record adopts it and the fix round starts from there (ADR-0143)."""

from typing import List, Optional, Union

from tasks import dispatch_end, dispatch_state
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub, HubError

MODEL, EFFORT = "sonnet", "high"


def item_id(number: int) -> str:
    return f"pr-{number}"


def adopt(cfg: Config, hub: Hub, records: List[dict], number: int, write: bool = True) -> Union[dict, str, None]:
    """The record that takes this open pull request, written unless `write` is false; a line saying why it is not taken
    when a job runs on its branch, a review item cannot be read or the pull request is not open; None when no review item
    holds at its head, so the command has nothing to adopt it for. The record is `held`, never running: the fix round that
    follows is the job, on the pull request's own branch, and its retries and rounds count under the item `pr-<number>`."""
    try:
        pull = hub.view(number)
    except HubError:
        return None
    if pull["state"] != "OPEN" or not pull["branch"] or pull["branch"] == cfg.trunk:
        return None
    if any(r["branch"] == pull["branch"] and dispatch_state.live(r) for r in records):
        return f"#{number}: a job is running on {pull['branch']}, so it is not adopted"
    try:
        problem: Optional[str] = dispatch_end.held_problem(cfg, pull)
    except dispatch_end.ReviewUnread as exc:
        return f"#{number}: not adopted, the review items could not be read: {exc}"
    if not problem:
        return None
    rec = dispatch_state.new_record(item_id(number), "task", f"adopted #{number} on {pull['branch']}", MODEL, EFFORT,
                                    cfg.safety_label in (pull["labels"] or ()), None)
    now = dispatch_state.stamp()
    rec.update(branch=pull["branch"], pr=number, head=pull["head"], state="held", note=problem, ended=now, adopted_pr=True)
    if write:
        dispatch_state.write(cfg.state_dir, rec)
    return rec
