"""The must-fix review items open at a pull request's head, which hold pr-watch's APPROVE there, and the concerns it lists instead (ADR-0175); GitHub, records, git."""

from pathlib import Path
from typing import Iterable, List, NamedTuple, Optional, Sequence, Tuple

from agent_tools import review
from tasks import dispatch_config, dispatch_state, post_text, pr_hand_check, pr_head_checks, pr_review, pr_rules
from tasks.board import Board, TaskError, _now
from tasks.pr_body import APPROVE, COMMENT, MENTION, REQUEST_CHANGES
from tasks.pr_github import GitHub, NotGreen
from tasks.projects import Project

CLAIM_CHARS = 160
SHOWN = 10
UNREAD = (TaskError, review.ReviewError, dispatch_config.DispatchError, OSError, ValueError, KeyError, TypeError)
CONCERN = "concern"
HELD = ("Not an approval: these must-fix review items are open at this head, and each must be fixed, refuted, "
        "decided or cleared before this head is approved:")
LISTED = "Concerns open at this head (they do not hold this approval):"
UNREAD_LEAD = "Not an approval: the review items open at this head could not be read ({why}), so none is approved."
REOPENED = ("The approval of this head is withdrawn: these must-fix review items opened after it, and each must be "
            "fixed, refuted, decided or cleared before this head is approved:")
CLOSED = "The review items that held this head are closed, so the approval of this head from the same read stands."
DISMISSAL = "Withdrawn: {n} review items opened at {head} after this approval; review {id} names them."


class Item(NamedTuple):
    kind: str
    where: str
    text: str

    def line(self) -> str:
        return f"{self.kind} {self.where}: {' '.join(self.text.split())[:CLAIM_CHARS]}"


def threads(gh: GitHub, number: int) -> List[Item]:
    """Each review thread on the pull request that is not resolved; reviews pr-watch posts carry no thread."""
    return [Item("thread", f"{t['path']}:{t['line']}" if t.get("line") else (t["path"] or "the pull request"),
                 f"a review thread {t['author'] or 'someone'} opened is not resolved")
            for t in gh.review_threads(number) if not t["resolved"]]


def held(board: Board, proj: Project, number: int, head: str, pending: Optional[dict] = None) -> List[Item]:
    """Each item of a posted review that holds at the head, or is stale there (agent_tools review), with pending, the
    record of a review about to post at the head, read last in place of the head's own, and each blocker the head's hand
    check left open."""
    root = board.dir.parent
    out = []
    if pending is not None or review.posted(proj.github, number, root / "pr_reviews"):
        rep = review.report(proj.github, number, "open", review.repo_at(proj, head), root=root, pending=pending)
        out = [Item(i.severity, f"{i.file}:{i.line or i.cited or '?'}", i.claim)
               for i in rep.items if i.state in review.UNSETTLED]
    blockers = pr_hand_check.open_blockers(board, proj.github, number, head)
    return out + [Item("blocker", "hand check", line.partition(" ")[2])
                  for line in pr_hand_check.blocker_lines(blockers, CLAIM_CHARS)]


def pending(record: dict, standing: List[dict], rows: dict, gone: Iterable[Tuple[dict, str]]) -> dict:
    """The record a review about to post at the record's head leaves, as agent_tools review reads it: what stands on it,
    its follow-ups, its hand checks and the items it refutes, under the current review rules."""
    return {**record, "standing": standing, "earlier": list(record.get("earlier") or []) + [r for r in [
                record.get("review")] if r],
            "review": {"posted_utc": "", "review_rules": pr_rules.REVIEW_RULES, "hand_checks": rows.get("hand") or [],
                       "followups": [{"file": f.get("file"), "quote": f.get("quote")}
                                     for f in rows.get("followups") or []],
                       "refuted": [{"item": {"file": item["file"], "quote": item["quote"]}} for item, _ in gone
                                   if item.get("file") and item.get("quote")]}}


def running(board: Board, proj: Project, number: int) -> List[Item]:
    """A dispatcher job of the pull request still running: it may push again, so its head is not the last one."""
    try:
        cfg = dispatch_config.load(proj.name, Path(board.projects_file) if board.projects_file else None)
    except dispatch_config.NoDispatch:
        return []
    return [Item("job", r["item"], f"dispatcher round {r['round']} ({r['kind']}) is still running on this pull request")
            for r in dispatch_state.read_all(cfg.state_dir) if r.get("pr") == number and dispatch_state.live(r)]


def read(board: Board, proj: Project, gh: GitHub, number: int, head: str, about: Optional[dict] = None) -> List[Item]:
    """Every review item open at the head, concerns included, blockers first, with about the record of a review about to
    post there (pending); a TaskError naming the source when one could not be read, so a read that failed never reads
    as none open."""
    try:
        found = held(board, proj, number, head, about) + threads(gh, number) + running(board, proj, number)
    except UNREAD as exc:
        raise TaskError(f"{type(exc).__name__}: {exc}") from None
    return sorted(found, key=lambda i: (i.kind != "blocker", i.kind == "job"))


def open_items(board: Board, proj: Project, gh: GitHub, number: int, head: str, about: Optional[dict] = None
               ) -> List[Item]:
    """The must-fix items open at the head, which hold an approval: a concern holds none (ADR-0175); a TaskError when
    an item could not be read."""
    return [i for i in read(board, proj, gh, number, head, about) if i.kind != CONCERN]


def refusal(board: Board, proj: Project, gh: GitHub, number: int, head: str) -> str:
    """Why no APPROVE posts at the head for its open items (open_items), or "" when none is open."""
    try:
        items = open_items(board, proj, gh, number, head)
    except TaskError as exc:
        return f"the review items open at this head could not be read: {exc}"
    if not items:
        return ""
    more = f"; {len(items) - 3} more" if len(items) > 3 else ""
    return f"{len(items)} must-fix review items are open at this head: " + "; ".join(i.line() for i in items[:3]) + more


def items_lines(items: Sequence[Item]) -> List[str]:
    lines = [MENTION.sub("&#64;", f"- `{i.where}` ({i.kind}): {' '.join(i.text.split())[:CLAIM_CHARS]}")
             for i in items[:SHOWN]]
    return lines + ([f"- and {len(items) - SHOWN} more"] if len(items) > SHOWN else [])


def gate(board: Board, proj: Project, gh: GitHub, number: int, head: str, event: str, body: str,
         about: dict) -> Tuple[str, str, Optional[dict]]:
    """The event and body to post at the head, and the hold to keep on the review: an APPROVE with a must-fix item open
    at the head once the review posts (about, its pending record), or whose open items could not be read, becomes a
    COMMENT that names them, its approval body kept for when they close; an APPROVE with only concerns open posts, its
    body naming those the review does not carry; any other event passes as it is."""
    if event != APPROVE:
        return event, body, None
    try:
        found = read(board, proj, gh, number, head, about)
    except TaskError as exc:
        return COMMENT, UNREAD_LEAD.format(why=exc) + "\n\n" + body, {"items": [], "unread": str(exc), "approve_body": body}
    items = [i for i in found if i.kind != CONCERN]
    if not items:
        return event, body + listed(found, body), None
    lead = "\n".join([HELD, "", *items_lines(items)])
    return COMMENT, lead + "\n\n" + body, {"items": [i.line() for i in items], "approve_body": body}


def listed(found: Sequence[Item], body: str) -> str:
    """The lines naming the concerns open at the head that the review's body does not already carry, so an approval
    leaves none unseen; "" when it carries them all."""
    seen = " ".join(body.split())
    concerns = [i for i in found if i.kind == CONCERN and " ".join(i.text.split()) not in seen]
    return "\n\n" + "\n".join([LISTED, "", *items_lines(concerns)]) if concerns else ""


def keep(review_row: dict, hold: Optional[dict]) -> None:
    review_row.update(pr_rules.GATED)
    if hold:
        review_row["items_hold"] = hold


def reapprove(board: Board, proj: Project, gh: GitHub, number: int, head: str, path: Path, record: dict) -> str:
    """pr-watch's step for a head whose COMMENT an open item made of an APPROVE: once no item is open and every check
    passed, posts the APPROVE from the same read. "" while an item is open or cannot be read, and for any other review,
    so the reply re-read still runs; NotGreen while a check has not passed."""
    old = record["review"]
    hold = old.get("items_hold")
    if not hold or old["event"] == APPROVE:
        return ""
    try:
        if record.get("attribution_hold") or open_items(board, proj, gh, number, head):
            return ""
        pull = gh.pull(number)
        if pull["draft"]:
            return ""
    except TaskError:
        return ""
    pr_review.check_attribution(gh, proj, number)
    got = pr_head_checks.read(gh, proj, head, pull.get("base_ref"))
    if not got.green:
        raise NotGreen(head, got)
    posted = pr_review._post(gh, proj, number, head, APPROVE, CLOSED + "\n\n" + hold["approve_body"],
                             rules=str(old.get("review_rules") or ""))
    record.setdefault("earlier", []).append(old)
    record["review"] = {**posted, "followups": old.get("followups") or [], **pr_rules.rules_of(old), **pr_rules.GATED}
    pr_review._save(path, record)
    return f"reapproved: {head[:12]} again, the review items that held it are closed"


def withdraw(board: Board, proj: Project, gh: GitHub, number: int, head: str, path: Path, record: dict) -> str:
    """pr-watch's step for a head with an APPROVE: an item open at the head since dismisses that APPROVE and posts a
    COMMENT naming the items, or a REQUEST_CHANGES naming them when the dismissal fails, so no approval stands while an
    item is open. "" while none is open or the items cannot be read, and for an APPROVE no gate passed (posted
    before the gate), which leaves the approval as it is: the pull request's next head is gated."""
    old = record["review"]
    if old["event"] != APPROVE or not old.get("items_gate"):
        return ""
    try:
        items = open_items(board, proj, gh, number, head)
    except TaskError:
        return ""
    if not items:
        return ""
    body = "\n".join([REOPENED, "", *items_lines(items)]) + "\n\n" + old["body"]
    hold = {"items": [i.line() for i in items], "approve_body": old["body"]}
    rules = str(old.get("review_rules") or "")
    posted = pr_review._post(gh, proj, number, head, COMMENT, body, rules=rules)
    message = DISMISSAL.format(n=len(items), head=head[:12], id=posted["id"])
    try:
        post_text.check(f"the dismissal message at {head[:12]}", message)
        gh.dismiss_review(number, old["id"], message)
        post_text.sent(message)
        kept, what = [{**old, "dismissed_utc": _now()}], f"posted: COMMENT at {head[:12]}, dismissing APPROVE {old['id']}"
    except TaskError as exc:
        kept, what = [old, posted], f"posted: REQUEST_CHANGES at {head[:12]} over APPROVE {old['id']} (dismissal failed: {exc})"
        posted = pr_review._post(gh, proj, number, head, REQUEST_CHANGES, body, rules=rules)
    record.setdefault("earlier", []).extend(kept)
    record["review"] = {**posted, "items_hold": hold, "followups": old.get("followups") or [], **pr_rules.rules_of(old),
                        **pr_rules.GATED}
    pr_review._save(path, record)
    return f"{what}: {len(items)} review items opened after it"
