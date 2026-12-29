"""A non-safety pull request that waited an hour on its author or a hold with no live job, lane or running check gets one dispatch fix round on its cause, or its coordinator is told once who acts and the exact command; off unless the project's dispatch block sets fix_stale."""

from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional, Tuple

from tasks import (
    dispatch,
    dispatch_event,
    dispatch_hold,
    dispatch_late,
    dispatch_orphan,
    dispatch_state,
    post_text,
    pr_actions,
    pr_escalate,
    pr_notify,
    stop_writes,
)
from tasks.board import Board, TaskError
from tasks.dispatch_config import Config, DispatchError
from tasks.dispatch_hub import Hub, HubError
from tasks.projects import ProjectError

MINUTES = 60
BY = dispatch_orphan.STALE_BY
NOTE_LIMIT = 2500
UNREAD = (*dispatch_orphan.LANES_UNREAD, DispatchError, KeyError, HubError)
HOLD, RED, REVIEW = "hold", "red", "review"
OWNER_HOLD, TEXT, ORDER, OTHER = "owner-hold", "text", "merge-order", "other"
FIXABLE = (HOLD, RED, REVIEW)
Busy = Callable[[int, str], bool]


def _state(item: dict) -> str:
    return pr_actions.WITHDREW.sub("", item["state"])


def candidates(actions: Optional[dict], now: datetime, minutes: float = MINUTES) -> List[dict]:
    """The pull requests that waited minutes or more on their author or on a hold (a `held:` step, whoever's move it is),
    longest wait first. A draft is counted only when a must-fix item holds it or it waits on merge order."""
    found = [i for i in (actions or {}).get("items", [])
             if i["what"] == "pull" and (i["move"] == pr_actions.AUTHOR or _state(i).startswith("held:"))
             and (not i.get("draft") or pr_actions.must_fix(i["state"]) or i["need"].startswith(pr_actions.MERGE_WAIT))
             and pr_actions.waited(i, now) >= timedelta(minutes=minutes)]
    return sorted(found, key=lambda i: i["since"])


def cause(item: dict) -> Tuple[str, str]:
    """(kind, the note a fix round takes or the words that say why none starts) for a pull request waiting: a hold whose
    reason names work, red checks or a review to answer is one a job can fix; a hold for the owner, a held text, refused text,
    a wait on merge order or a step no job answers is not."""
    state = _state(item)
    if state.startswith("held: " + pr_escalate.HOLD):
        return OWNER_HOLD, state
    if state.startswith("held:"):
        reason = state[len("held:"):].strip()
        if post_text.TEXT in reason or not reason:
            return TEXT, state
        return HOLD, f"the pull request is held and the hold's reason names the work, do it and push (the hold stays for a person to release): {reason[:NOTE_LIMIT]}"
    if state.startswith("checks failed"):
        return RED, f"fix the failed checks and push: {state[:NOTE_LIMIT]}"
    if item["need"].startswith(pr_actions.MERGE_WAIT):
        return ORDER, item["need"]
    if state.startswith("blocked: refused text"):
        return TEXT, state
    if pr_actions.EVENT.match(state):
        return REVIEW, f"{item['need']}; {state[:NOTE_LIMIT]}"
    return OTHER, state


def key(item: dict, kind: str) -> str:
    """One round or tell per cause and head."""
    return f"#{item['pr']} {item['head']} stale-fix {kind}"


def handled(board: Board, project: str, item: dict) -> bool:
    """Whether a fix round was started for this pull request's cause at its head, or the coordinator told why none was."""
    return pr_notify.told(board, project, key(item, cause(item)[0]))


def _who(cfg: Config, item: dict, kind: str) -> str:
    if kind in (OWNER_HOLD, TEXT):
        return cfg.owner or "the owner"
    if kind == ORDER:
        return "the author of the earlier pull request it waits for"
    return "its author"


def _command(cfg: Config, item: dict, kind: str) -> str:
    number, project = item["pr"], cfg.project
    if kind in (OWNER_HOLD, TEXT):
        return f"python -m tasks pr-hold --project {project} --pr {number} --release"
    if kind == ORDER:
        return f"python -m tasks pr-actions --project {project}"
    return f'python -m tasks dispatch fix {number} --project {project} --note "<what to fix>"'


def _tell(board: Board, cfg: Config, item: dict, kind: str, now: datetime, why: str, mark: str) -> str:
    who, command = _who(cfg, item, kind), _command(cfg, item, kind)
    text = (f"pr-watch {cfg.project}: #{item['pr']} {item['head'][:8]} has waited {pr_actions.age(item, now)} on "
            f"{'a hold' if _state(item).startswith('held:') else 'its author'} with no job, lane or running check and "
            f"no fix round starts: {why}; {who}: run `{command}`")
    return pr_notify.note(board, cfg.project, mark, text)


def _refusal(cfg: Config) -> Optional[str]:
    """Why no round starts now: writes stopped or the project's fill hold."""
    return stop_writes.reason(project=cfg.project, repo=cfg.github) or dispatch_hold.fill_paused(cfg)


def _safety(cfg: Config, pull: dict) -> bool:
    rec = dispatch_state.for_pr(dispatch_state.read_all(cfg.state_dir), pull["number"])
    return cfg.safety_label in (pull["labels"] or ()) or bool(rec and rec.get("safety"))


def _round(board: Board, cfg: Config, item: dict, kind: str, note: str, pull: dict, now: datetime, hub: Hub) -> List[str]:
    number, mark = item["pr"], key(item, kind)
    why = _refusal(cfg)
    if why:
        line = _tell(board, cfg, item, kind, now, why, mark + " paused")
        return [line] if line else []
    if pull["mergeable"] == "CONFLICTING":
        note += "; the branch also conflicts with its base: merge or rebase it"
    try:
        said = dispatch.pre_fix(cfg, number, note, hub, by=BY)
    except DispatchError as exc:
        pr_notify.tell(board, cfg.project, mark)
        line = _tell(board, cfg, item, kind, now, " ".join(str(exc).split())[:400], mark + " refused")
        return [f"stale fix: #{number} no round: {exc}"] + ([line] if line else [])
    pr_notify.tell(board, cfg.project, mark)
    return [f"stale fix: #{number} {said}" + ("" if dispatch_late.taken(said) else " (no round)")]


def step(board: Board, project: str, actions: Optional[dict], now: datetime, branches: Optional[Dict[int, str]],
         busy: Busy, hub: Optional[Hub] = None) -> List[str]:
    """The pass's lines for the pull requests that waited MINUTES with no live job, lane or running check on them (busy says
    whether a lane or job holds one): one fix round on the cause, or one note to the project's session naming who acts and
    the command, each once per cause and head. A safety pull request is left alone, and a hold is never released. A project
    whose dispatch block does not set fix_stale is left alone."""
    try:
        cfg = dispatch_event.load(board, project)
    except DispatchError as exc:
        return [f"stale fix: dispatch config: {exc}"]
    if cfg is None or not cfg.fix_stale:
        return []
    out: List[str] = []
    for item in candidates(actions, now):
        number = item["pr"]
        kind, note = cause(item)
        if kind == OTHER or pr_notify.told(board, project, key(item, kind)):
            continue
        try:
            if busy(number, (branches or {}).get(number) or ""):
                continue
            hub = hub or Hub(cfg.github, acts=cfg.state_dir)
            pull = hub.view(number)
            if pull["state"] != "OPEN" or pull["head"] != item["head"] or pull.running or _safety(cfg, pull):
                continue
            if kind in FIXABLE:
                out += _round(board, cfg, item, kind, note, pull, now, hub)
            elif line := _tell(board, cfg, item, kind, now, note, key(item, kind)):
                out.append(line)
        except (TaskError, ProjectError, OSError, *UNREAD) as exc:
            out.append(f"stale fix: #{number} not handled, {exc}")
    return out
