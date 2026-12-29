"""The outcome report's wait split by cause, no model: pr-watch's log (and its rotated files), the job records' round spans and the pull request's GitHub timeline give each minute of a merged pull request's wait outside the job rounds one cause, the first in ORDER that holds at that minute; the rounds' time less model, build, queue and the CI wait is `inside a round`; what none holds is `unexplained`, kept apart."""

import bisect
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from agent_tools.outcome_read import Unread, stamp

NOT_OPENED, LANE, MERGE_ORDER, HAND_CHECK, OWNER, RED, CONFLICT, READ, CHECKS, PERSON, ROUND = (
    "batch or pull request not opened", "held for a lane", "merge order", "hand check", "owner's merge", "red CI", "conflict",
    "review read", "checks running", "waiting on a person", "inside a round")
UNEXPLAINED = "unexplained"
ORDER = (NOT_OPENED, LANE, MERGE_ORDER, HAND_CHECK, OWNER, RED, CONFLICT, READ, CHECKS, PERSON, ROUND)
NAMES = ORDER + (UNEXPLAINED,)
SLUGS = {NOT_OPENED: "not_opened", LANE: "lane", MERGE_ORDER: "merge_order", HAND_CHECK: "hand_check", OWNER: "owner_merge",
         RED: "red_ci", CONFLICT: "conflict", READ: "review_read", CHECKS: "checks_running", PERSON: "person",
         ROUND: "inside_round", UNEXPLAINED: "unexplained"}
GAP_S = 1800.0
LAST_PASS_S = 300.0

LINE = re.compile(r"^(\d{4}-\d\d-\d\dT\S+) (.*)$")
PASS = re.compile(r"^pass \w+$")
PR_LINE = re.compile(r"^#(\d+) (.*)$")
OPEN_READ = re.compile(r"^waiting: task_\S+ #(\d+) at ")
TAGS = (
    (LANE, re.compile(r"\bheld: waits on one lane\b")),
    (MERGE_ORDER, re.compile(r"not ready: waits for #\d+, open before it|\bheld: merge order\b|\bheld \(overlap:")),
    (HAND_CHECK, re.compile(r"^waiting: hand check\b|arm held: check it")),
    (OWNER, re.compile(r"safety pull request|held \(safety:|merge-ready \(arm it\)")),
    (RED, re.compile(r"checks failed, (?:the approval|a re-approval) is not posted|held \(red\b|blocked: red after|draft \(red")),
    (CONFLICT, re.compile(r"(?:started|blocked): conflict\b")),
    (READ, re.compile(r"^waiting: (?:full |re-)?read task_\S+ is (?:open|claimed)|^submitted: (?:full |re-|resolution )?read task_")),
    (CHECKS, re.compile(r"^waiting on checks for (?:the approval|a re-approval)|^settling: \S+ waits for its checks")),
    (PERSON, re.compile(r"\bready: manual merge \(auto-merge not set\)|: a person (?:or the retry )?decides, no fix job"
                        r"|\bheld: text check: .* held for a person\b|\bheld: for the owner:|\bonly the owner can arm it\b")),
)

Span = Tuple[float, float]


@dataclass
class Watch:
    """What the pr-watch log says of each pull request: per number, (seen at, held until, causes) for each line of a pass that
    names one; `first` is the time of the log's first pass."""
    seen: Dict[int, List[Tuple[float, float, Tuple[str, ...]]]]
    first: Optional[float]


def observed(text: str) -> Optional[Tuple[int, Tuple[str, ...]]]:
    """The pull request a log line (the text after its time) is about and the causes it states, or None for a line about
    no pull request (a shadow copy's task is not the pull request's own read)."""
    found = OPEN_READ.match(text)
    if found:
        return int(found.group(1)), (READ,)
    found = PR_LINE.match(text)
    if not found:
        return None
    return int(found.group(1)), tuple(cause for cause, rx in TAGS if rx.search(found.group(2)))


def parse_watch(lines: Iterable[str]) -> Watch:
    """The log's lines, oldest first (the rotated files before the live one), as a Watch. A line stands from its time to the
    start of the next pass, but at most GAP_S, so a stretch the log does not cover is left to `unexplained`."""
    groups: List[List[Tuple[float, str]]] = []
    current: List[Tuple[float, str]] = []
    for line in lines:
        found = LINE.match(line)
        when = stamp(found.group(1)) if found else None
        if when is None:
            continue
        current.append((when.timestamp(), found.group(2)))
        if PASS.match(found.group(2)):
            groups.append(current)
            current = []
    if current:
        groups.append(current)
    starts = [group[0][0] for group in groups]
    seen: Dict[int, List[Tuple[float, float, Tuple[str, ...]]]] = defaultdict(list)
    for k, group in enumerate(groups):
        for when, text in group:
            found = observed(text)
            if found and found[1]:
                until = starts[k + 1] if k + 1 < len(groups) else when + LAST_PASS_S
                seen[found[0]].append((when, min(max(until, when), when + GAP_S), found[1]))
    return Watch(dict(seen), starts[0] if starts else None)


def merge(spans: Iterable[Span]) -> List[Span]:
    out: List[Span] = []
    for lo, hi in sorted(s for s in spans if s[1] > s[0]):
        if out and lo <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], hi))
        else:
            out.append((lo, hi))
    return out


def minus(spans: List[Span], cut: List[Span]) -> List[Span]:
    """The merged `spans` less the merged `cut`."""
    out = []
    for lo, hi in spans:
        for c_lo, c_hi in cut:
            if c_hi <= lo or c_lo >= hi:
                continue
            if c_lo > lo:
                out.append((lo, c_lo))
            lo = max(lo, c_hi)
            if lo >= hi:
                break
        if lo < hi:
            out.append((lo, hi))
    return out


def inside(spans: List[Span], room: List[Span]) -> List[Span]:
    """The merged `spans` within the merged `room`."""
    return minus(spans, minus([(min(s[0] for s in spans + room), max(s[1] for s in spans + room))], room)) if spans and room else []


def seconds(spans: List[Span]) -> float:
    return sum(hi - lo for lo, hi in spans)


def round_spans(row: dict) -> List[Span]:
    """When the row's job rounds ran: start to end, else start plus the recorded wall minutes."""
    out = []
    for recs in row["items"].values():
        for rec in recs:
            began = stamp(rec.get("started"))
            if not began:
                continue
            ended = stamp(rec.get("ended"))
            last = ended.timestamp() if ended else began.timestamp() + 60.0 * (rec.get("wall_min") or 0)
            out.append((began.timestamp(), last))
    return merge(out)


def cause_spans(watch: Watch, number: int, pushes: Optional[List[float]]) -> Dict[str, List[Span]]:
    """Each cause's spans for a pull request from the log; a red check stands until the next push when the timeline gave
    the pushes, since a rerun or a quiet pass does not make the head green."""
    spans: Dict[str, List[Span]] = {cause: [] for cause in ORDER}
    reds = []
    for when, until, tags in watch.seen.get(number, []):
        for tag in tags:
            spans[tag].append((when, until))
        if RED in tags:
            reds.append(when)
    if pushes:
        held = float("-inf")
        for when in sorted(reds):
            nxt = bisect.bisect_right(pushes, when)
            if when >= held and nxt < len(pushes):
                spans[RED].append((when, pushes[nxt]))
                held = pushes[nxt]
    return {cause: merge(found) for cause, found in spans.items()}


def split_wait(row: dict, start: float, wait_h: float, ci_h: float, watch: object,
               pushes_of: Callable[[int], List[float]]) -> Tuple[Dict[str, float], List[str]]:
    """One merged pull request's wait in hours by cause, adding up to `wait_h`, and the notes on what was not read. The
    minutes outside the job rounds go to the first cause in ORDER that holds at them, those before the pull request was
    opened (a batch's finished member waiting for its siblings, a branch waiting for its pull request) to NOT_OPENED; the
    CI wait inside rounds (`ci_h`, from the stream logs) is checks running; the rounds' span less model, build and queue
    (the start to merge less `wait_h`) and less `ci_h`, not below zero, is ROUND; the rest, and any minute the cap of
    `wait_h` cuts off, is unexplained. A log that cannot be read leaves every minute unexplained and no cause a figure."""
    if isinstance(watch, Unread) or watch is None:
        return {UNEXPLAINED: wait_h}, [f"no cause split: {watch if watch is not None else 'the pr-watch log was not read'}"]
    notes = []
    number, merged = row["number"], row["pr"]["merged"].timestamp()
    if watch.first is not None and watch.first > start:
        notes.append("the pr-watch log starts after the pull request's start")
    pushes = None
    if any(RED in tags for _, _, tags in watch.seen.get(number, [])):
        try:
            pushes = sorted(pushes_of(number))
        except Unread as exc:
            notes.append(f"red CI ends at the last red line, not the next push: {exc}")
    spans = cause_spans(watch, number, pushes)
    opened = row["pr"].get("created")
    spans[NOT_OPENED] = [(start, opened.timestamp())] if opened is not None and opened.timestamp() > start else []
    rounds = inside(round_spans(row), [(start, merged)])
    free = minus([(start, merged)], rounds)
    busy = merged - start - wait_h * 3600.0
    more = {CHECKS: ci_h * 3600.0, ROUND: max(seconds(rounds) - busy - ci_h * 3600.0, 0.0)}
    out: Dict[str, float] = {}
    left, taken = wait_h * 3600.0, []
    for cause in ORDER:
        mine = minus(inside(spans[cause], free), taken)
        taken = merge(taken + mine)
        found = seconds(mine) + more.get(cause, 0.0)
        out[cause] = min(found, left) / 3600.0
        left -= min(found, left)
    out[UNEXPLAINED] = left / 3600.0
    return out, notes
