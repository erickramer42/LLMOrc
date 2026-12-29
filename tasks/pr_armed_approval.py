"""Owner-armed approval (ADR-0108): auto-merge armed by the project's owner at a head the read left a COMMENT approves that head, once no blocker stands, every check passed and the head is unchanged; reads and posts through pr_github's client."""

import json
from typing import Optional

from tasks import (
    dispatch_acts,
    pr_hosted,
    pr_open_items,
    pr_owner_approval,
    pr_pair,
    pr_review,
    pr_rules,
    text_stand_in,
)
from tasks.board import DONE, Board, TaskError
from tasks.dispatch_config import DispatchError
from tasks.pr_github import GitHub
from tasks.projects import Project

BODY = ("Approved at {head}: {owner}, the project's owner, armed auto-merge at this head, "
        "which approves it (ADR-0108). No blocker stands at it and {passed}.")


def _armer(pull: dict, owner: str) -> str:
    armed = pull.get("armed_by")
    if not armed:
        return "GitHub names no one who armed auto-merge"
    if armed.lower() != owner.lower():
        return f"auto-merge was armed by {armed}, not the owner {owner}"
    return ""


def _dispatchers(board: Board, proj: Project, gh: GitHub, number: int) -> str:
    """Why the arming is the dispatcher's own under the owner's login, or may be, or ""; the dispatcher's action record and
    GitHub's arm time decide (dispatch_acts). With a dispatch block, a missing record or an unreadable line that may be
    this pull request's refuses."""
    try:
        where = dispatch_acts.state_dir(proj.name, board.projects_file)
        if where is None:
            return ""
        own = dispatch_acts.read(where)
    except FileNotFoundError:
        return "the dispatcher's action record is missing, so its arm cannot be told from a person's"
    except (DispatchError, OSError) as exc:
        return f"the dispatcher's action record cannot be read, so its arm cannot be told from a person's: {exc}"
    enabled = gh.armed_at(number)
    who = dispatch_acts.who_armed(own, number, enabled)
    if who == dispatch_acts.UNKNOWN:
        return f"the dispatcher's action record cannot say who armed it ({dispatch_acts.why_unknown(own, number, enabled)})"
    if who == dispatch_acts.OURS:
        return "the dispatcher armed auto-merge under the owner's login, which is not a person's arm"
    return ""


def _blocked(board: Board, proj: Project, record: dict) -> str:
    """Why a blocker may stand at the record's head, or "" when none does."""
    review = record["review"]
    if review["event"] == pr_review.REQUEST_CHANGES:
        return "a REQUEST_CHANGES stands at this head"
    if review.get("escalated"):
        return "the review is an escalation whose blockers may stand"
    if record.get("attribution_hold"):
        return "refused text holds the approval of this head"
    if "standing" not in record:
        return "the record lists no standing items"
    if pr_hosted.needs_review(record):
        return "the review stands on a hosted answer that demoted a blocker, so the head is reviewed again"
    if pr_rules.stale_rules(record):
        return f"the review predates review rules r{pr_rules.SETTLED_RULES}, so a read under them comes first"
    if any(item.get("severity") != "concern" for item in pr_hosted.restored(record)["standing"]):
        return "a blocker stands at this head"
    if pr_pair.view(board, proj, record)["state"] != DONE:
        return "the read at this head is not done"
    return ""


def _refusal(board: Board, proj: Project, gh: GitHub, pull: dict, record: dict) -> str:
    """Why the arming does not approve this head, or "" when it does; the head is
    read again last, so a push after the checks is caught."""
    why = (text_stand_in.refusal_or_hold(board.dir.parent, proj.name, pull["number"], record) or _armer(pull, proj.owner) or _dispatchers(board, proj, gh, pull["number"])
           or _blocked(board, proj, record))
    if why:
        return why
    got = gh.checks(pull["head"], proj.unrun_cancels)
    if not got.green:
        return got.why(pull["head"])
    now = gh.pull(pull["number"])
    if now["head"] != pull["head"]:
        return f"the head moved to {now['head'][:12]}"
    return (_armer(now, proj.owner) or _dispatchers(board, proj, gh, pull["number"])
            or pr_open_items.refusal(board, proj, gh, pull["number"], pull["head"]))


def _earlier(gh: GitHub, number: int, head: str, review: dict) -> Optional[dict]:
    """The APPROVE the account that posted the head's review already has at
    the head on GitHub (a post whose record was not saved), or None."""
    listed = gh.reviews(number)
    me = next(((r.get("user") or {}).get("login") for r in listed if r.get("id") == review["id"]),
              None)
    if not me:
        raise TaskError(f"review {review['id']} is not listed on #{number}")
    found = [r for r in listed if (r.get("user") or {}).get("login") == me
             and r.get("commit_id") == head and r.get("state") == "APPROVED"]
    if not found:
        return None
    last = max(found, key=lambda r: r["id"])
    return {"event": pr_review.APPROVE, "id": last["id"], "posted_utc": last.get("submitted_at"),
            "body": last.get("body") or ""}


def step(board: Board, proj: Project, gh: GitHub, pull: dict) -> str:
    """The pass's suffix for a head whose review is not an approval while the
    owner has armed auto-merge: posts the APPROVE when the arming stands for this
    head, and otherwise posts nothing and names the condition that failed. Says
    nothing with no owner, no arming or no review at the head yet."""
    number, head = pull["number"], pull["head"]
    if not proj.owner or not pull.get("auto_merge"):
        return ""
    path = pr_review.record_path(board, proj.github, number, head)
    record = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    review = record.get("review")
    if not review or review["event"] == pr_review.APPROVE:
        return ""
    try:
        why = _refusal(board, proj, gh, pull, record)
    except TaskError as exc:
        why = f"GitHub could not be read: {exc}"
    if why:
        return f"; owner-armed approval refused: {why}"
    posted = _earlier(gh, number, head, review)
    if posted is None:
        passed = gh.checks(head, proj.unrun_cancels).passed_text()
        body = BODY.format(head=head[:12], owner=proj.owner, passed=passed)
        posted = pr_review._post(gh, proj, number, head, pr_review.APPROVE, body,
                                 rules=str(review.get("review_rules") or ""))
    record.setdefault("earlier", []).append(review)
    record.pop("over_cap", None)
    record["review"] = {**posted, "armed_by": pull["armed_by"], **pr_rules.rules_of(review), **pr_rules.GATED}
    pr_review._save(path, record)
    pr_owner_approval.record(board, proj.github, number, head,
                             {"via": "auto-merge", "armed_by": pull["armed_by"],
                              "review": posted["id"]})
    return f"; owner-armed approval posted at {head[:12]}, armed by {pull['armed_by']}"
