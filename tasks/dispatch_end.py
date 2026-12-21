"""What a job's pull request is after its client exits: the draft check, the safety check, arming and disarming, all read from GitHub."""

import re
from typing import Dict, List, Optional

from agent_tools import review
from tasks import dispatch_state, pr_hand_check
from tasks.board import Board
from tasks.dispatch_config import Config
from tasks.dispatch_hub import Hub, HubError, Pull
from tasks.projects import _glob
from tasks.stop_writes import WritesStopped

DESIGN = re.compile(r"(?m)^\s*(?:\*\*)?Design intent:(?:\*\*)?\s*\S")
COLD = re.compile(r"(?im)^\s*(?:[-*]\s*)?(?:\*\*)?cold[- ]read(?:\*\*)?:\s*\S")
TROUBLE = ("conflict", "red", "held")
FAULTS = ("lost", "failed", "unverified")
ITEMS_QUOTED = 3
CLAIM_CHARS = 90
UNREAD = (review.ReviewError, OSError, ValueError, KeyError, TypeError)
HOLD = "hold"

class ReviewUnread(RuntimeError):
    """The posted review's records or the head could not be read, so nothing may be armed past them."""


class NotUnarmed(RuntimeError):
    """Auto-merge could not be confirmed off, so nothing may push to the branch."""


def is_safety(cfg: Config, pull: Pull) -> bool:
    """Whether a changed file matches a safety glob or the pull request carries the safety label."""
    if cfg.safety_label and cfg.safety_label in pull["labels"]:
        return True
    patterns = [_glob(g) for g in cfg.safety_globs]
    return any(p.fullmatch(f) for f in pull["files"] for p in patterns)


def safety_gap(pull: Pull) -> Optional[str]:
    """What a safety pull request's body lacks, or None."""
    if not DESIGN.search(pull["body"]):
        return "its body has no Design intent: line"
    if not COLD.search(pull["body"]):
        return "its body has no cold-read line naming a reader that did not write the diff"
    return None


def trouble(pull: Pull) -> Optional[str]:
    """conflict, red or held when the pull request needs a fix job; None otherwise."""
    if pull["mergeable"] == "CONFLICTING":
        return "conflict"
    if pull.checks == "red":
        return "red"
    if pull["review"] == "CHANGES_REQUESTED":
        return "held"
    return None


def _hand_blockers(cfg: Config, pull: Pull) -> List[str]:
    try:
        found = pr_hand_check.open_blockers(Board(), cfg.github, pull["number"], pull["head"])
    except UNREAD as exc:
        raise ReviewUnread(str(exc)) from None
    return pr_hand_check.blocker_lines(found, CLAIM_CHARS)


def held_items(cfg: Config, pull: Pull) -> List[str]:
    """The items that hold at the pull request's head, one line each, blockers first: those of the latest posted review at that head and the blockers its hand check left open; ReviewUnread when the records, the project or the head cannot be read."""
    items = [*_review_items(cfg, pull), *_hand_blockers(cfg, pull)]
    return sorted(items, key=lambda line: not line.startswith("blocker"))


def _review_items(cfg: Config, pull: Pull) -> List[str]:
    try:
        if not review.posted(cfg.github, pull["number"]):
            return []
        rep = review.report(cfg.github, pull["number"], "open", review.repo_at(review.project(cfg.project), pull["head"]))
    except UNREAD as exc:
        raise ReviewUnread(str(exc)) from None
    if rep.latest.get("head") != pull["head"]:
        return []
    holding = sorted((i for i in rep.items if i.state == review.HOLDS and i.latest), key=lambda i: i.severity != "blocker")
    return [f"{i.severity} {i.file}:{i.line}: {' '.join(i.claim.split())[:CLAIM_CHARS]}" for i in holding]


def held_problem(cfg: Config, pull: Pull) -> Optional[str]:
    """held, with the first items quoted, when a review item holds at the head; None otherwise."""
    items = held_items(cfg, pull)
    if not items:
        return None
    more = f"; {len(items) - ITEMS_QUOTED} more" if len(items) > ITEMS_QUOTED else ""
    return f"held: {len(items)} review items hold at the head: " + "; ".join(items[:ITEMS_QUOTED]) + more


def overlapping(pull: Pull, others: List[Pull]) -> Optional[int]:
    """The number of another open job pull request that changes one of the same files."""
    mine = set(pull["files"])
    return next((o["number"] for o in others if o["number"] != pull["number"] and mine & set(o["files"])), None)


def disarm_confirmed(hub: Hub, number: int) -> None:
    """Auto-merge off and read back as off; NotUnarmed when it cannot be confirmed."""
    try:
        if hub.view(number)["armed"]:
            hub.disarm(number)
            if hub.view(number)["armed"]:
                raise NotUnarmed(f"#{number} is still armed after gh pr merge --disable-auto")
    except (HubError, WritesStopped) as exc:
        raise NotUnarmed(f"auto-merge on #{number} could not be confirmed off: {exc}") from None


def end_check(hub: Hub, rec: dict) -> dict:
    """The job record after the client's exit: a draft pull request for the branch, else blocked or unverified."""
    try:
        numbers = hub.for_branch(rec["branch"])
        pull = hub.view(numbers[0]) if numbers else None
    except HubError as exc:
        return {"state": "unverified", "note": f"GitHub could not be read: {exc}"}
    if pull is None:
        return {"state": "blocked", "note": "no pull request for the branch"}
    if not pull["draft"]:
        return {"state": "blocked", "note": f"#{pull['number']} is not a draft at exit"}
    return {"state": "draft", "pr": pull["number"], "head": pull["head"], "note": None}


def _moved(hub: Hub, rec: dict, pull: Pull) -> dict:
    note = f"head {pull['head'][:7]} is not the job's last push {str(rec['head'])[:7]}"
    if pull["armed"]:
        try:
            disarm_confirmed(hub, pull["number"])
        except NotUnarmed as exc:
            note += f"; {exc}"
    return {"state": "blocked", "note": f"moved: {note}"}


def _clear(pull: Pull) -> bool:
    return pull.checks == "green" and pull["review"] != "CHANGES_REQUESTED"


def _safety(hub: Hub, rec: dict, pull: Pull, safety: bool) -> dict:
    if pull["armed"]:
        try:
            disarm_confirmed(hub, pull["number"])
        except NotUnarmed as exc:
            return {"state": "blocked", "note": f"safety: {exc}"}
    if safety != rec["safety"]:
        return {"state": "held", "note": f"safety: the tag says {'safety' if rec['safety'] else 'no safety'} and the "
                                         f"changed files and labels say {'safety' if safety else 'none'}; never armed"}
    gap = safety_gap(pull)
    if gap:
        return {"state": "blocked", "note": f"safety pull request: {gap}"}
    if _clear(pull):
        return {"state": "merge-ready", "note": "arm it"}
    return {"state": "ready", "note": "safety: waiting on checks or review"}


def settle(cfg: Config, hub: Hub, rec: dict, pull: Pull, others: List[Pull]) -> dict:
    """The state of a ready or armed job pull request: armed only after the head, safety, overlap and body checks."""
    if pull["head"] != rec["head"]:
        return _moved(hub, rec, pull)
    safety = is_safety(cfg, pull)
    if safety or rec["safety"]:
        return _safety(hub, rec, pull, safety)
    if pull["armed"]:
        out = {"state": "merge-ready" if _clear(pull) else "armed", "note": "auto-merge armed"}
        if cfg.arm == HOLD and rec["state"] == "ready":
            out["hand_armed"] = True
        return out
    other = overlapping(pull, others)
    if other:
        return {"state": "held", "note": f"overlap: shares files with #{other}, held until it merges"}
    if cfg.arm == HOLD:
        return {"state": "ready", "note": "arm held: check it, then arm it"}
    try:
        hub.arm(pull["number"])
        if not hub.view(pull["number"])["armed"]:
            return {"state": "blocked", "note": "no auto-merge: GitHub did not report it armed"}
    except (HubError, WritesStopped) as exc:
        return {"state": "blocked", "note": f"no auto-merge: {exc}"}
    return {"state": "armed", "note": "auto-merge armed"}


def handle(cfg: Config, hub: Hub, rec: dict, others: List[Pull]) -> Dict[str, object]:
    """An event for a job's pull request: what changed in the record, or {} when nothing is due now."""
    try:
        pull = hub.view(rec["pr"])
    except HubError as exc:
        return {"state": "unverified", "note": f"GitHub could not be read: {exc}"}
    if pull["state"] in ("MERGED", "CLOSED"):
        return {"state": pull["state"].lower(), "note": None}
    try:
        problem = trouble(pull) or held_problem(cfg, pull)
    except ReviewUnread as exc:
        return {"state": "held", "note": f"the review records could not be read, never armed: {exc}"}
    if problem:
        return {"state": "held", "note": problem, "trouble": problem}
    if pull["draft"]:
        return {"state": "draft"} if rec["state"] != "draft" else {}
    return settle(cfg, hub, rec, pull, others)


def report(rec: dict, cfg: Config) -> str:
    """The runner's report for a state that goes to the coordinator, at most report_lines lines, built from the record."""
    state = rec["state"]
    if state == "merge-ready":
        said = "merge-ready (arm it)" if rec["safety"] else "merge-ready (auto-merge armed)"
    else:
        said = f"{state}: {rec['note']}"
    nxt = {"merge-ready": "arm it" if rec["safety"] else "merge it", "ready": "wait for its checks"}.get(
        state, "read the job log and decide")
    pr = f"#{rec['pr']}" if rec.get("pr") else "none"
    denied = f", {rec['denials']} denied: {rec.get('first_denial')}" if rec.get("denials") else ""
    lines = [rec["item"], f"{rec['branch']}@{str(rec.get('head') or '-')[:7]}", f"pull request {pr}", said,
             f"{rec['tokens']} tokens, {'~' if rec.get('cost_est') else ''}${rec['cost']:.2f}, {rec['wall_min']:.0f} min{denied}", f"next: {nxt}"]
    return "\n".join(lines[:cfg.report_lines])


def update(state_dir, rec: dict, changes: dict) -> dict:
    rec.update({k: v for k, v in changes.items() if k != "trouble"})
    if rec["state"] in FAULTS:
        rec["fault"] = rec["state"]
    dispatch_state.write(state_dir, rec)
    return rec
