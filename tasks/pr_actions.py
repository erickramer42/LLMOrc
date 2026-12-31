"""Whose move each open pull request and read waits on, and how long (ADR-0013); reads the board and pr-watch's records, no network."""

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from tasks import pr_escalate, pr_pair, pr_review
from tasks.board import FAILED, STAMP, Board, TaskError

AUTHOR, WORKER, REVIEWER, OWNER, CHECKS = "author", "worker", "reviewer", "owner", "checks"
MOVES = (AUTHOR, WORKER, REVIEWER, OWNER, CHECKS)
AUTHOR_MINUTES = 60
REVIEWER_MINUTES = 60
UNCLAIMED_MINUTES = 10
EVENT = re.compile(r"^(?:reviewed|posted): (APPROVE|COMMENT|REQUEST_CHANGES) at ")
WITHDREW = re.compile(r" \(withdrew [^)]*\)$")
MERGE_IT = "merge it"
READY = "ready: manual merge (auto-merge not set)"
AUTO_MERGE = "wait for its checks or for GitHub's auto-merge"
DRAFT_IDLE = "skipped: a draft"
MERGE_WAIT = "wait for #"
ORDER = re.compile(r"; not ready: waits for #(\d+), open before it and changing ([^;]+)")
STEPS = (
    ("held: " + pr_escalate.HOLD, OWNER,
     "decide what its reason names, then release the hold (pr-hold --release)"),
    ("held:", REVIEWER, "release the hold or act on its reason"),
    (DRAFT_IDLE, AUTHOR, "mark it ready for review"),
    ("skipped: no pool read: held", REVIEWER, "release the hold, or record the sweep's hand check (pr-hand-check)"),
    ("skipped: no pool read: checks failed", AUTHOR, "fix the failed checks and push"),
    ("skipped: no pool read: checks running", CHECKS, "wait for its checks"),
    ("skipped: no pool read", AUTHOR, "wait for the fix round's push (or the job's), or settle the confirmed blocker"),
    ("fetch:", REVIEWER, "fetch its head into the clone"),
    ("blocked: refused text", AUTHOR, "remove the refused text the review names"),
    ("checks failed", AUTHOR, "fix the failed checks and push"),
    ("waiting on checks", CHECKS, "wait for its checks"),
    ("settling:", CHECKS, "wait for its checks or its quiet minutes (ADR-0024)"),
    ("submitted: read", WORKER, "claim and answer the read"),
    ("waiting: read", WORKER, "claim and answer the read"),
    ("submitted: re-read", WORKER, "claim and answer the re-read of the author's reply"),
    ("waiting: re-read", WORKER, "claim and answer the re-read of the author's reply"),
    ("submitted: full read", WORKER, "claim and answer the full read of the files read in part"),
    ("waiting: full read", WORKER, "claim and answer the full read of the files read in part"),
    ("replied:", REVIEWER, "check the author's reply by hand (pr-review --refuted)"),
    ("stopped:", REVIEWER, "decide what follows the withdrawn read"),
    ("waiting: hand check", REVIEWER,
     "confirm or refute each blocker by hand (pr-hand-check-waiting, pr-hand-check-blocker)"),
)


def path(board: Board, project: str) -> Path:
    return board.dir.parent / "pr_watch" / f"{project}.actions.json"


def read(where: Path) -> Optional[dict]:
    try:
        return json.loads(where.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def classify(step: str, failed_read: bool = False, in_part: bool = False,
             for_owner: bool = False) -> Tuple[str, str]:
    """(whose move, what it needs) for a pr-watch step; failed_read when the
    review at the head is the COMMENT for a read that failed, in_part when it
    is the COMMENT for a safety or abi read that read files in part, for_owner
    when it is the COMMENT giving a safety or abi pull request's concerns to
    the owner (ADR-0035)."""
    step = WITHDREW.sub("", step)
    event = EVENT.match(step)
    if (event and event[1] == pr_review.APPROVE) or step.startswith("reapproved:"):
        return (OWNER, MERGE_IT) if READY in step else (CHECKS, AUTO_MERGE)
    if event and failed_read:
        return REVIEWER, "the read failed: post a fresh read or review it by hand"
    if event and in_part:
        return REVIEWER, ("the read was in part: read the files it names in full, then "
                          "pr-review --read-in-full")
    if event and event[1] == pr_review.COMMENT and for_owner:
        return OWNER, "decide the concerns its review lists; no blocker stands"
    order = ORDER.search(step) if event and event[1] == pr_review.COMMENT else None
    if order:
        return AUTHOR, f"{MERGE_WAIT}{order[1]} to merge first (it changes {order[2].strip()}): merge order, nothing to fix on this one"
    if event:
        return AUTHOR, f"answer the {event[1]}: fix what it names and push"
    for prefix, move, need in STEPS:
        if step.startswith(prefix):
            return move, need
    return REVIEWER, "look at pr-watch's line"


def must_fix(state: str) -> bool:
    """Whether the step is a must-fix item holding the pull request: changes requested, a blocker hold, red checks or
    refused text. A COMMENT (a draft's own reason) or a skipped draft, which waits on merge order or its author by
    design, is not."""
    state = WITHDREW.sub("", state)
    event = EVENT.match(state)
    return bool(event and event[1] == pr_review.REQUEST_CHANGES
                or state.startswith(("held:", "checks failed", "blocked: refused text")))


def _utc(stamp: str) -> datetime:
    return datetime.strptime(stamp, STAMP).replace(tzinfo=timezone.utc)


def _record(board: Board, repo: str, number: int, head: str) -> Optional[dict]:
    try:
        return json.loads(pr_review.record_path(board, repo, number, head)
                          .read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _failed_read(board: Board, record: Optional[dict]) -> bool:
    if not record or not record.get("task_id"):
        return False
    try:
        return pr_pair.state(board, record) == FAILED
    except TaskError:
        return False


def _posted(record: Optional[dict], step: str) -> Optional[str]:
    """When the review the step names was posted, if the record holds it."""
    event = EVENT.match(step)
    review = (record or {}).get("review") or {}
    return review.get("posted_utc") if event and review.get("event") == event[1] else None


def _unclaimed(board: Board, row: dict) -> Tuple[str, Optional[int]]:
    """(since when the read waits, the minutes it may wait before it is red
    or None for the default); a split part waits from its read's last
    activity for the lease that moves it to the pool (board_split.idle)."""
    try:
        lapsed = board.peek(row["task_id"]).get("expired_claims") or []
        idle = board.part_activity(row["task_id"])
    except TaskError:
        lapsed, idle = [], None
    since = max([row["created_utc"]] + [c["expired_utc"] for c in lapsed]
                + ([idle[0]] if idle else []))
    return since, idle[1] if idle else None


def _clean(review: dict) -> bool:
    """Whether the review at the head is the COMMENT with no findings a draft's would-be approval became
    (pr_review.draft_clean), which the low notify level does not send (ADR-0191)."""
    return review.get("event") == pr_review.COMMENT and pr_review.DRAFT_REASON in str(review.get("body") or "")


def _pull_items(board: Board, repo: str, steps: Dict[int, dict], before: Dict[str, dict],
                stamp: str) -> List[dict]:
    items = []
    for number, step in sorted(steps.items()):
        key = f"#{number}"
        if step["step"].startswith("error:") and key in before:
            items.append(before[key])
            continue
        record = _record(board, repo, number, step["head"])
        review = (record or {}).get("review") or {}
        move, need = classify(step["step"], _failed_read(board, record),
                              bool(review.get("read_in_part")), bool(review.get("for_owner")))
        old = before.get(key)
        since = (old["since"] if old and (old["head"], old["move"]) == (step["head"], move)
                 else _posted(record, step["step"]) or stamp)
        items.append({"key": key, "what": "pull", "pr": number, "head": step["head"],
                      "draft": step["draft"], "move": move, "need": need,
                      "state": step["step"], "since": since, **({"clean": True} if _clean(review) else {})})
    return items


def build(board: Board, project: str, steps: Optional[Dict[int, dict]], reads: List[dict],
          prior: Optional[dict], now: datetime) -> dict:
    """The action list: one item per open pull request, from the pass's steps
    (the prior list's when steps is None, as when the pass reached no pull
    request), then one per open read. An item's since is when its head and
    move were first seen together, or when the review it answers was posted;
    a read's is when it was posted or its last claim lapsed. A pull request's
    open_read says whether one of its reads is open."""
    stamp = now.astimezone(timezone.utc).strftime(STAMP)
    before = {i["key"]: i for i in (prior or {}).get("items", [])}
    if steps is None:
        pulls = [i for i in before.values() if i["what"] == "pull"]
    else:
        pulls = _pull_items(board, pr_review.github_project(board, project).github, steps,
                            before, stamp)
    reads = [r for r in reads if r["pr"] is not None]
    pulls = [{**i, "open_read": any(r["pr"] == i["pr"] for r in reads)} for i in pulls]
    reads_out = []
    for r in reads:
        since, red_after = _unclaimed(board, r)
        reads_out.append({"key": r["task_id"], "what": "read", "pr": r["pr"], "head": r["head"],
                          "move": WORKER, "need": "claim and answer the read",
                          "state": f"open, posted by {r['poster']}"
                          + (f", side {r['side']}" if r.get("side") else ""),
                          "since": since, **({"red_after": red_after} if red_after else {})})
    return {"project": project, "written_utc": stamp, "items": pulls + reads_out}


def is_red(item: dict, now: datetime, author_minutes: float = AUTHOR_MINUTES,
           unclaimed_minutes: float = UNCLAIMED_MINUTES,
           reviewer_minutes: float = REVIEWER_MINUTES) -> bool:
    """An author's move waiting author_minutes or more, a reviewer's move
    reviewer_minutes or more with no read of the pull request open, or a
    read unclaimed unclaimed_minutes or more (a split part's, its red_after
    minutes with no activity on its read); now is timezone-aware."""
    if item["what"] == "read":
        limit = item.get("red_after", unclaimed_minutes)
    elif item["move"] == AUTHOR:
        limit = author_minutes
    elif item["move"] == REVIEWER and not item.get("open_read"):
        limit = reviewer_minutes
    else:
        return False
    return now - _utc(item["since"]) >= timedelta(minutes=limit)


def waited(item: dict, now: datetime) -> timedelta:
    return now - _utc(item["since"])


def age(item: dict, now: datetime) -> str:
    minutes = max(0, int(waited(item, now).total_seconds() // 60))
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"


def mains_red(item: dict, main: Optional[dict]) -> str:
    """The label for a pull request whose failed checks include a job red on
    main's latest decided commit (main_ci.red_on_main), else ""."""
    if not main or item["what"] != "pull" or not item["state"].startswith("checks failed"):
        return ""
    failed = ", " + WITHDREW.sub("", item["state"]).partition(": ")[2]
    shared = [job for job in main["jobs"] if f", {job}=" in failed]
    if not shared:
        return ""
    return (f"; main's red, not the author's: {', '.join(shared)} also red on main at "
            f"{main['sha'][:12]}")


def describe(item: dict, now: datetime, main: Optional[dict] = None) -> str:
    name = (f"read {item['key']}" + (f" (#{item['pr']})" if item["pr"] is not None else "")
            if item["what"] == "read" else item["key"])
    since = _utc(item["since"]).astimezone().strftime("%Y-%m-%d %H:%M")
    red = "red: " if is_red(item, now) else ""
    return (f"{red}{name} waits on the {item['move']} for {age(item, now)} (since {since}): "
            f"{item['need']}; {item['state']}{mains_red(item, main)}")


def red_lines(actions: Optional[dict], now: datetime) -> List[str]:
    return [describe(i, now) for i in (actions or {}).get("items", []) if is_red(i, now)]


def update(board: Board, project: str, steps: Optional[Dict[int, dict]], reads: List[dict],
           now: datetime) -> List[str]:
    """Rewrites the project's action list; returns one line per item that
    turned red since the last list was written."""
    where = path(board, project)
    prior = read(where)
    actions = build(board, project, steps, reads, prior, now)
    red = [f"{i['key']} {i['since']}" for i in actions["items"] if is_red(i, now)]
    actions["red"] = red
    where.parent.mkdir(parents=True, exist_ok=True)
    part = where.with_name(where.name + ".part")
    part.write_text(json.dumps(actions, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(part, where)
    was = set((prior or {}).get("red") or [])
    return [describe(i, now) for i in actions["items"]
            if is_red(i, now) and f"{i['key']} {i['since']}" not in was]


def show(actions: Optional[dict], now: datetime, moves: Optional[List[str]] = None,
         red_only: bool = False, stale_minutes: float = 20,
         main: Optional[dict] = None) -> List[str]:
    """The lines pr-actions prints: when the list was written, then each item
    with one of the moves (every move when None), red ones only with red_only;
    main labels failed checks main shares (mains_red)."""
    if not actions:
        return ["no action list yet: no pr-watch-service pass has written one"]
    written = _utc(actions["written_utc"])
    head = f"{actions['project']} actions as of {written.astimezone():%Y-%m-%d %H:%M}"
    if now - written > timedelta(minutes=stale_minutes):
        head += f", over {int(stale_minutes)} minutes old: pr-watch-service may be stopped"
    items = [i for i in actions["items"] if (moves is None or i["move"] in moves)
             and (not red_only or is_red(i, now))]
    if not items:
        return [head, f"nothing waits on {' or '.join(moves or MOVES)}"
                + (" past its limit" if red_only else "")]
    return [head] + [describe(i, now, main) for i in items]
