"""`dispatch fix <pr>` on an open pull request no job record holds and no ended job's branch matches: once a review item holds at its head, a record adopts it and the fix round starts from there (ADR-0143)."""

import re
import time
from typing import List, Optional, Union

from agent_tools import lane_config, lane_open, lane_status, lanes, owner
from tasks import dispatch_end, dispatch_state
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub, HubError
from tasks.projects import ProjectError, load_project

MODEL, EFFORT = "sonnet", "high"
STALE_BY = "stale-fix"


def item_id(number: int) -> str:
    return f"pr-{number}"


LANES_UNREAD = (lane_config.LaneConfigError, lane_status.LaneStatusError, owner.OwnerError, OSError, ValueError)
ENDED = re.compile(r"\b(closed|cleared)\b", re.I)


def ended(proj, row: lanes.Row) -> bool:
    """The row's Status cell reads closed or cleared and nothing running: the session is gone, so a worktree left
    behind (its commit minutes old) is not a live lane. A worktree no row names has no such cell, and a project with no
    board configured has none to read: both answer False, so lanes.busy judges the row as before. A configured board
    that cannot be read raises."""
    status = row.status
    if status.lane == lanes.NO_ROW:
        return False
    try:
        cell = lane_open.status_text(proj, status.lane, status.task)
    except lane_config.NoBoard:
        return False
    return bool(ENDED.search(cell)) and not lane_open.BUSY.search(cell)


def holding(proj, number: int, branch: str) -> Optional[str]:
    """Which lane is live on this pull request's branch now: a lane or worktree row on the branch (matched only when the
    branch is known) or whose task names the pull request, by `#N` in its text whatever branch its worktree is on, that
    is busy, as `agent_tools lanes` counts it, as a line; None when none is. Raises LANES_UNREAD when the
    lanes cannot be read. A closed or cleared row, or a quiet worktree, is not live."""
    now = time.time()
    answer = lanes.read(proj, pulls=lambda: [{"number": number, "headRefName": branch}], now=now)
    hours = float(lane_config.status(proj).get("quiet_hours", lanes.QUIET_HOURS))
    top = lane_status.trunk_name(proj.root)
    for row in answer.rows:
        on = (bool(branch and row.status.tree and row.status.tree.branch == branch)
              or bool(row.pr and row.pr["number"] == number)
              or any(int(n) == number for n in lane_status.PR_REF.findall(row.status.task)))
        if on and not ended(proj, row) and lanes.busy(row, now, hours, top):
            who = "an unnamed worktree" if row.status.lane == lanes.NO_ROW else f"lane {row.status.lane}"
            return f"{who} holds {branch or f'#{number}'}"
    return None


def lane_holding(cfg: Config, number: int, branch: str) -> Optional[str]:
    """`holding` for the dispatcher's project. A project whose lanes cannot be read answers with the failure, so the pull
    request is not adopted: a fix job's push under a live lane is worse than a refused adoption."""
    try:
        return holding(load_project(cfg.project, cfg.projects_file), number, branch)
    except (ProjectError, *LANES_UNREAD) as exc:
        return f"the lanes could not be read ({exc}) and no lane is ruled out"


def adopt(cfg: Config, hub: Hub, records: List[dict], number: int, write: bool = True,
          cause: Optional[str] = None) -> Union[dict, str, None]:
    """The record that takes this open pull request, written unless `write` is false; a line saying why it is not taken
    when GitHub cannot be read, a job or a live lane holds its branch (or the lanes cannot be read), a review item cannot be read; None when no review item
    holds at its head and no `cause` is given, so the command has nothing to adopt it for. A cause (pr-watch's stale fix: a
    hold whose reason names work, a failed check) stands in for the review item. The record is `held`, never running: the fix
    round that follows is the job, on the pull request's own branch, and its retries and rounds count under the item
    `pr-<number>`."""
    try:
        pull = hub.view(number)
    except HubError as exc:
        return f"#{number}: not adopted, the pull request could not be read: {exc}"
    if pull["state"] != "OPEN" or not pull["branch"] or pull["branch"] == cfg.trunk:
        return None
    if any(r["branch"] == pull["branch"] and dispatch_state.live(r) for r in records):
        return f"#{number}: a job is running on {pull['branch']}, so it is not adopted"
    held = lane_holding(cfg, number, pull["branch"])
    if held:
        return f"#{number}: {held}, so it is not adopted"
    try:
        problem: Optional[str] = dispatch_end.held_problem(cfg, pull)
    except dispatch_end.ReviewUnread as exc:
        return f"#{number}: not adopted, the review items could not be read: {exc}"
    problem = problem or (f"held: {cause}" if cause else None)
    if not problem:
        return None
    rec = dispatch_state.new_record(item_id(number), "task", f"adopted #{number} on {pull['branch']}", MODEL, EFFORT,
                                    cfg.safety_label in (pull["labels"] or ()), None)
    now = dispatch_state.stamp()
    rec.update(branch=pull["branch"], pr=number, head=pull["head"], state="held", note=problem, ended=now, adopted_pr=True)
    if write:
        dispatch_state.write(cfg.state_dir, rec)
    return rec
