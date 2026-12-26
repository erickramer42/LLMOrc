"""A pull request waiting on its author with no lane or running dispatch job on it is told once per wait to the owner and to the project's session (ADR-0106); reads the action list, the coordination file and the dispatcher's records, sends only through pr_notify."""

from datetime import datetime, timedelta
from typing import Dict, List, Optional

from agent_tools import lane_config
from tasks import dispatch_event, dispatch_orphan, dispatch_state, pr_actions, pr_notify, pr_review
from tasks.board import Board, TaskError
from tasks.dispatch_config import DispatchError
from tasks.projects import ProjectError

AFTER_MINUTES = 120
UNREAD = (*dispatch_orphan.LANES_UNREAD, DispatchError, KeyError)


def _must_fix(state: str) -> bool:
    """Whether the step is a must-fix item holding the pull request: changes requested, a blocker hold, red checks or
    refused text. A COMMENT (a draft's own reason) or a skipped draft, which waits on merge order or its author by
    design, is not."""
    state = pr_actions.WITHDREW.sub("", state)
    event = pr_actions.EVENT.match(state)
    return bool(event and event[1] == pr_review.REQUEST_CHANGES
                or state.startswith(("held:", "checks failed", "blocked: refused text")))


def due(actions: Optional[dict], now: datetime, minutes: float = AFTER_MINUTES) -> List[dict]:
    """The pull requests at the author's move for minutes or more, longest wait first. A draft is counted only when a
    must-fix item holds it (changes requested, a blocker hold, red checks, refused text); one whose only reason is the
    draft's COMMENT or a wait on merge order is left out: it waits on its author or the earlier pull request by design."""
    waited = [i for i in (actions or {}).get("items", [])
              if i["what"] == "pull" and i["move"] == pr_actions.AUTHOR
              and not (i.get("draft") and not _must_fix(i["state"]))
              and pr_actions.waited(i, now) >= timedelta(minutes=minutes)]
    return sorted(waited, key=lambda i: i["since"])


def key(item: dict, to: str) -> str:
    """One wait is one head at one move since one time, so a push, which starts a new wait, is told again."""
    return f"#{item['pr']} {item['head']} stale {item['since']} {to}"


def _job(board: Board, project: str, number: int, branch: str) -> bool:
    """Whether a dispatch job with a live runner holds the pull request or its branch; False for a project with no
    dispatcher."""
    cfg = dispatch_event.load(board, project)
    return cfg is not None and any(
        dispatch_state.live(r) for r in dispatch_state.read_all(cfg.state_dir)
        if r.get("pr") == number or (branch and r.get("branch") == branch))


def _text(project: str, item: dict, now: datetime) -> str:
    return (f"pr-watch {project}: #{item['pr']} {item['head'][:8]} has waited on its author {pr_actions.age(item, now)} "
            f"with no lane and no running job on it: {item['need']}; {item['state']}")


def step(board: Board, project: str, actions: Optional[dict], now: datetime,
         branches: Optional[Dict[int, str]] = None) -> List[str]:
    """The pass's lines for the pull requests due that no live lane (a busy lane on the branch or naming the number, as
    `agent_tools lanes` counts it; a closed or cleared row is not live) and no running job holds: one note to notify.owner_inbox, whose session pushes it to the owner, and one to
    notify.inbox_file, the project's session, each once per wait and kept apart so a send that failed is tried again alone
    next pass. A pull request whose lanes or jobs cannot be read is left alone with a line saying so."""
    sends = (("owner", pr_notify.owner_inbox, "push the owner: "), ("session", pr_notify.inbox_file, ""))
    try:
        if pr_notify.inbox_file(board, project) is None:
            return []
    except ProjectError as exc:
        return [f"stale: no pull request told: {exc}"]
    waiting = [i for i in due(actions, now) if not all(pr_notify.told(board, project, key(i, to)) for to, _, _ in sends)]
    if not waiting:
        return []
    try:
        proj = pr_review.github_project(board, project)
        lane_config.load(proj)
    except (TaskError, ProjectError, lane_config.LaneConfigError) as exc:
        return [f"stale: no pull request told, lanes not read: {exc}"]
    out = []
    for item in waiting:
        number, branch = item["pr"], (branches or {}).get(item["pr"]) or ""
        try:
            if dispatch_orphan.holding(proj, number, branch) or _job(board, project, number, branch):
                continue
        except UNREAD as exc:
            out.append(f"stale: #{number} not told, lanes or jobs not read: {exc}")
            continue
        text = _text(project, item, now)
        out += [line for to, where, lead in sends
                if (line := pr_notify.note(board, project, key(item, to), lead + text, to=where))]
    return out
