"""A non-safety pull request that waited an hour on its author or a hold with no live job, lane or running check gets one dispatch fix round on its cause, or its coordinator is told once who acts and the exact command; off unless the project's dispatch block sets fix_stale."""

import hashlib
import re
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional, Tuple

from tasks import (
    dispatch,
    dispatch_end,
    dispatch_event,
    dispatch_hold,
    dispatch_orphan,
    dispatch_own,
    dispatch_state,
    post_text,
    pr_actions,
    pr_escalate,
    pr_notify,
    pr_open_items,
    pr_review,
    stop_writes,
)
from tasks.board import Board, TaskError
from tasks.dispatch_config import Config, DispatchError
from tasks.dispatch_hub import Hub, HubError
from tasks.pr_body import COMMENT
from tasks.pr_github import GitHub
from tasks.projects import ProjectError

MINUTES = 60
BY = dispatch_orphan.STALE_BY
NOTE_LIMIT = 2500
UNREAD = (*dispatch_orphan.LANES_UNREAD, DispatchError, KeyError, HubError)
HOLD, RED, REVIEW = "hold", "red", "review"
OWNER_HOLD, TEXT, REFUSED, ORDER, OTHER = "owner-hold", "text", "refused-text", "merge-order", "other"
CONFLICT, FREE, RELEASE = "conflict", "free-hold", "release"
PERSON, DECIDE = "for-a-person", "for-a-person-to-decide"
FIXABLE = (HOLD, RED, REVIEW, CONFLICT)
FIX = "fix:"
ORDER_REASON = "merge order"
CONFLICT_NOTE = "the branch conflicts with its base and nothing else holds it: merge or rebase it on its base, run the checks and push"
EXTRA = "fix rounds: the extra round is a person's"
LASTING = ("round cap reached", "is not a dispatcher job's pull request", "has had its extra round", EXTRA)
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
    reason opens with `fix:` (what `pr-hold` names), red checks or a review to answer is one a job can fix; a hold for the
    owner, a held text, a hold on merge order (its reason opens with `merge order`), any other hold (its reason is free
    text), refused text, a wait on merge order or a step no job answers is not. A step that is none of these is OTHER:
    step reads the pull request for a conflict. A COMMENT is REVIEW here, but step starts a round on it only when an item
    holds at the head (a COMMENT's concerns hold nothing, ADR-0175)."""
    state = _state(item)
    if state.startswith("held: " + pr_escalate.HOLD):
        return OWNER_HOLD, state
    if state.startswith("held:"):
        reason = state[len("held:"):].strip()
        if post_text.TEXT in reason or not reason:
            return TEXT, state
        if reason.startswith(FIX) and reason[len(FIX):].strip():
            return HOLD, ("the pull request is held and the hold's reason names the work, do it and push (the hold stays for "
                          f"a person to release): {reason[len(FIX):].strip()[:NOTE_LIMIT]}")
        return (ORDER if reason.startswith(ORDER_REASON) else FREE), state
    if state.startswith("checks failed"):
        return RED, f"fix the failed checks and push: {state[:NOTE_LIMIT]}"
    if item["need"].startswith(pr_actions.MERGE_WAIT):
        return ORDER, item["need"]
    if state.startswith("blocked: refused text"):
        return REFUSED, state
    if pr_actions.EVENT.match(state):
        return REVIEW, f"{item['need']}; {state[:NOTE_LIMIT]}"
    return OTHER, state


def key(item: dict, kind: str) -> str:
    """One round or tell per cause and head; a hold stands at every head until a person releases it, so it is one per pull
    request and reason."""
    state = _state(item)
    if state.startswith("held:"):
        return f"#{item['pr']} stale-fix {kind} {hashlib.sha1(state.encode('utf-8')).hexdigest()[:12]}"
    return f"#{item['pr']} {item['head']} stale-fix {kind}"


def _comment(item: dict) -> bool:
    """Whether the step is the COMMENT review at the head, which holds nothing by itself: its concerns hold no approval (ADR-0175)."""
    event = pr_actions.EVENT.match(_state(item))
    return bool(event) and event[1] == COMMENT


def _held(board: Board, cfg: Config, item: dict) -> List[pr_open_items.Item]:
    """The must-fix items open at the item's head (pr_open_items: an item of a posted review that holds or is stale at the
    head, an unresolved thread, an open blocker); a TaskError when they cannot be read."""
    proj = pr_review.github_project(board, cfg.project)
    return [i for i in pr_open_items.open_items(board, proj, GitHub(proj.github, host=proj.github_host), item["pr"], item["head"])
            if i.kind != "job"]


def _who(cfg: Config, item: dict, kind: str) -> str:
    if kind in (OWNER_HOLD, TEXT, FREE, RELEASE, PERSON, DECIDE):
        return cfg.owner or "the owner"
    return "its author"


def _earlier(text: str) -> str:
    """The earlier pull request a wait on merge order names, `#N`, or the words for it when none is named."""
    found = re.search(r"#\d+", text)
    return found[0] if found else "the earlier pull request"


def _act(cfg: Config, item: dict, kind: str) -> str:
    """Who acts and what they do: the command for a step with one, the pr-actions need for refused text (its author removes
    it and pushes: no hold exists to release)."""
    who, number, project = _who(cfg, item, kind), item["pr"], cfg.project
    if kind == REFUSED:
        return f"{who}: {item['need']} and push"
    if kind in (OWNER_HOLD, TEXT, FREE, RELEASE):
        return f"{who}: run `python -m tasks pr-hold --project {project} --pr {number} --release`" + (
            f" (a hold that starts a round opens its reason with `{FIX}`)" if kind == FREE else "")
    if kind == ORDER:
        return f"wait for {_earlier(item['need'] if item['need'].startswith(pr_actions.MERGE_WAIT) else _state(item))} to merge: nothing is to be run on #{number}"
    if kind == DECIDE:
        return f"{who}: decide what its job needs, see `python -m tasks dispatch status --project {project}`"
    return f'{who}: run `python -m tasks dispatch fix {number} --project {project} --note "<what to fix>"`'


def _tell(board: Board, cfg: Config, item: dict, kind: str, now: datetime, why: str, mark: str) -> str:
    text = (f"pr-watch {cfg.project}: #{item['pr']} {item['head'][:8]} has waited {pr_actions.age(item, now)} on "
            f"{'a hold' if _state(item).startswith('held:') else 'its author'} with no job, lane or running check and "
            f"no fix round starts: {why}; {_act(cfg, item, kind)}")
    return pr_notify.note(board, cfg.project, mark, text)


def _refusal(cfg: Config) -> Optional[str]:
    """Why no round starts now: writes stopped or the project's fill hold."""
    return stop_writes.reason(project=cfg.project, repo=cfg.github) or dispatch_hold.fill_paused(cfg)


def _safety(cfg: Config, pull: dict, rec: Optional[dict]) -> bool:
    """A safety pull request: the label or a safety glob over its files (as the dispatcher reads one), or a job record of safety."""
    return dispatch_end.is_safety(cfg, pull) or bool(rec and rec.get("safety"))


def _left(cfg: Config, rec: Optional[dict]) -> Tuple[Optional[str], str]:
    """(why, the kind to tell it as) for a job record that holds the pull request and is a person's to decide (a round
    started on it would take what the record left for them): one a person stopped, one blocked at fix_rounds, or any other
    state dispatch leaves to a person (failed, question, lost, dropped, stale ...) that `dispatch fix` does not take itself;
    (None, "") when a round may start."""
    if not rec:
        return None, ""
    if rec["state"] == "stopped":
        return f"its job {rec['item']} was stopped and stays stopped until a person takes it", PERSON
    if rec["state"] == "blocked" and rec.get("stop") == "fix_rounds":
        return f"its job {rec['item']} is blocked after {cfg.fix_rounds} fix rounds, which a person decides", PERSON
    if rec["state"] in dispatch.PERSONS and rec["state"] not in dispatch_own.ENDED:
        return f"its job {rec['item']} is {rec['state']}, which a person or the retry decides", DECIDE
    return None, ""


def _round(board: Board, cfg: Config, item: dict, kind: str, note: str, pull: dict, now: datetime, hub: Hub) -> List[str]:
    number, mark = item["pr"], key(item, kind)
    why = _refusal(cfg)
    if why:
        line = _tell(board, cfg, item, kind, now, why, mark + " paused")
        return [line] if line else []
    if pull["mergeable"] == "CONFLICTING" and kind != CONFLICT:
        note +="; the branch also conflicts with its base: merge or rebase it"
    try:
        said = dispatch.pre_fix(cfg, number, note, hub, by=BY)
    except DispatchError as exc:
        text = " ".join(str(exc).split())
        if not any(words in text for words in LASTING):
            return [f"stale fix: #{number} no round yet, tried again next pass: {text}"]
        line = _tell(board, cfg, item, PERSON if EXTRA in text else kind, now, text[:400], mark)
        return [f"stale fix: #{number} no round: {exc}"] + ([line] if line else [])
    pr_notify.tell(board, cfg.project, mark)
    return [f"stale fix: #{number} {said}"]


def _release(board: Board, cfg: Config, item: dict, records: List[dict], now: datetime) -> List[str]:
    """After a hold's round has run (a stale-fix round is on record for the pull request, and nothing is live on it), the
    owner is told once to release the hold, which stands at every head until a person does."""
    if not any(r["kind"] == "fix" and r.get("pr") == item["pr"] and r.get("started_by") == BY for r in records):
        return []
    why = "its fix round on the hold's reason has run and the hold stands until a person releases it"
    line = _tell(board, cfg, item, RELEASE, now, why, key(item, HOLD) + " release")
    return [line] if line else []


def step(board: Board, project: str, actions: Optional[dict], now: datetime, branches: Optional[Dict[int, str]],
         busy: Busy, hub: Optional[Hub] = None) -> List[str]:
    """The pass's lines for the pull requests that waited MINUTES with no live job, lane or running check on them (busy says
    whether a lane or job holds one): one fix round on the cause, or one note to the project's session naming who acts and
    the command, each once per cause and head (a hold: once per pull request and reason; after its round has run the owner is
    told once to release it). A safety pull request is left alone, and a hold is never released. A project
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
        done = kind != OTHER and pr_notify.told(board, project, key(item, kind))
        if done and kind != HOLD:
            continue
        try:
            if busy(number, (branches or {}).get(number) or ""):
                continue
            hub = hub or Hub(cfg.github, acts=cfg.state_dir)
            pull = hub.view(number)
            records = dispatch_state.read_all(cfg.state_dir)
            rec = dispatch_state.for_pr(records, number)
            if pull["state"] != "OPEN" or pull["head"] != item["head"] or pull.running or _safety(cfg, pull, rec):
                continue
            if kind == REVIEW and _comment(item):
                try:
                    found = _held(board, cfg, item)
                except TaskError as exc:
                    out.append(f"stale fix: #{number} no round, the review items open at this head could not be read: {exc}")
                    continue
                if found:
                    note += "; open at this head: " + "; ".join(i.line() for i in found[:3]) + (
                        f"; {len(found) - 3} more" if len(found) > 3 else "")
                else:
                    kind, note = OTHER, _state(item)
            if kind == OTHER and pull["mergeable"] == "CONFLICTING":
                kind, note = CONFLICT, CONFLICT_NOTE
                done = pr_notify.told(board, project, key(item, kind))
            if kind == OTHER or done and kind != HOLD:
                continue
            if done:
                out += _release(board, cfg, item, records, now)
                continue
            left, who = _left(cfg, rec) if kind in FIXABLE else (None, "")
            if left:
                if line := _tell(board, cfg, item, who, now, left, key(item, kind)):
                    out.append(line)
            elif kind in FIXABLE:
                out += _round(board, cfg, item, kind, note, pull, now, hub)
            elif line := _tell(board, cfg, item, kind, now, note, key(item, kind)):
                out.append(line)
        except (TaskError, ProjectError, OSError, *UNREAD) as exc:
            out.append(f"stale fix: #{number} not handled, {exc}")
    return out
