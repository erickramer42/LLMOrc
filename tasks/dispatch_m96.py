"""M-96's arm comparison: each sampled item's arm from its lineage's `plan_check`, every measure per arm (in all, size M and safety apart), the plan reads' spend against the cap and the ship rule's verdict; read only, no model."""

import argparse
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Dict, List, Optional

from tasks import dispatch_hand_read, dispatch_state
from tasks.dispatch_plan_check import BLOCKERS, CLEAN, FIELD, NO_CHECK, RESULT, SIZE, eligible

NOTE_CAUSES = ("note", "pre-read", "read list", "held", "person")
MERGED, CLOSED = "merged", "closed"
CLOSED_STATES = ("closed", "dropped")
SAMPLE = 80
DAYS = 21
CAP_USD = 60.0
STOP_USD = 59.0
FEWER_ROUNDS = 0.10
MORE_COST = 0.10
EPS = 1e-9
PLAN, CONTROL = "plan", "control"
Say = Callable[[str], None]


@dataclass
class Item:
    item: str
    arm: str
    size: Optional[str]
    safety: bool
    start: datetime
    outcome: str
    rounds: List[dict] = field(default_factory=list)
    hand: List[int] = field(default_factory=lambda: [0, 0])


def _when(text: Optional[str]) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(text))
    except ValueError:
        return None


def _cost(part: object) -> float:
    return float(part.get("cost") or 0.0) if isinstance(part, dict) else 0.0


def outcome(rounds: List[dict]) -> str:
    """merged when any round of the lineage merged, closed when its last round is closed or dropped, else open."""
    if any(r.get("state") == MERGED for r in rounds):
        return MERGED
    return CLOSED if rounds[-1].get("state") in CLOSED_STATES else "open"


def items(records: List[dict], since: datetime, until: datetime) -> List[Item]:
    """The sample: each item whose round 0 is eligible, drew an arm (`plan_check` true or false) and started in [since, until),
    its rounds in round order; the arm is the lineage's draw, as dispatch_state.carry copies it to every later round."""
    lineages: Dict[str, List[dict]] = {}
    for r in records:
        if r.get("state") != "unreadable":
            lineages.setdefault(r["item"], []).append(r)
    out = []
    for name, rounds in lineages.items():
        rounds.sort(key=lambda r: r["round"])
        first, start = rounds[0], _when(rounds[0].get("started"))
        if first["round"] != 0 or not eligible(first) or not isinstance(first.get(FIELD), bool) or start is None:
            continue
        if not since <= start < until:
            continue
        out.append(Item(name, PLAN if first[FIELD] else CONTROL, first.get("size"), bool(first.get("safety")), start,
                        outcome(rounds), rounds))
    return sorted(out, key=lambda i: i.start)


def hand_findings(state_dir: Path, sample: List[Item]) -> None:
    """Each item's hand-check findings over its pull requests' heads: the headless read's and the coordinator's, apart."""
    by_pr: Dict[int, List[int]] = {}
    for read_, coord in dispatch_hand_read.records(SimpleNamespace(state_dir=state_dir)):
        pr = (read_ or coord)["pr"]
        got = by_pr.setdefault(pr, [0, 0])
        got[0] += len(read_.get("findings") or []) if read_ else 0
        got[1] += len(coord.get("findings") or []) if coord else 0
    for it in sample:
        prs = {r["pr"] for r in it.rounds if isinstance(r.get("pr"), int)}
        it.hand = [sum(by_pr.get(p, [0, 0])[k] for p in prs) for k in (0, 1)]


@dataclass
class Row:
    merged: int
    closed: int
    cost: float
    rounds: float
    pre: float
    headless: float
    coordinator: float
    minutes: float
    plan_min: float

    @property
    def findings(self) -> float:
        return self.pre + self.headless + self.coordinator


def row(group: List[Item]) -> Row:
    """The measures over a group's merged and closed items, each divided by its merged items (0 with none merged)."""
    done = [i for i in group if i.outcome in (MERGED, CLOSED)]
    merged = sum(1 for i in done if i.outcome == MERGED)
    rounds = [r for i in done for r in i.rounds]
    per = (lambda x: x / merged) if merged else (lambda x: 0.0)
    return Row(merged=merged, closed=len(done) - merged,
               cost=per(sum(float(r.get("cost") or 0.0) + _cost(r.get("pre_read")) + _cost(r.get(RESULT)) for r in rounds)),
               rounds=per(sum(1 for r in rounds if r.get("kind") == "fix" and r.get("start_cause") in NOTE_CAUSES)),
               pre=per(sum(len((r.get("pre_read") or {}).get("findings") or []) for r in rounds)),
               headless=per(sum(i.hand[0] for i in done)), coordinator=per(sum(i.hand[1] for i in done)),
               minutes=per(sum(float(r.get("wall_min") or 0.0) for r in rounds)),
               plan_min=per(sum(float((r.get(RESULT) or {}).get("min") or 0.0) for r in rounds)))


def row_line(arm: str, part: str, x: Row) -> str:
    return (f"{arm} {part}: {x.merged} merged, {x.closed} closed; per merged item: cost ${x.cost:.2f}, note-driven fix rounds "
            f"{x.rounds:.2f}, findings {x.findings:.2f} (pre-read {x.pre:.2f}, headless {x.headless:.2f}, coordinator "
            f"{x.coordinator:.2f}), minutes {x.minutes:.1f} (plan read {x.plan_min:.1f} beside, not added)")


def plan_line(group: List[Item]) -> str:
    """The plan arm's verdicts, blockers and armed rounds that ran no check, over its sampled items' round 0."""
    reads = [i.rounds[0].get(RESULT) or {} for i in group]
    count = {v: sum(1 for r in reads if r.get("verdict") == v) for v in (CLEAN, BLOCKERS, NO_CHECK)}
    none = sum(1 for r in reads if r.get("verdict") not in (CLEAN, BLOCKERS))
    blockers = sum(len(r.get("blockers") or []) for r in reads)
    return (f"plan arm verdicts: {count[CLEAN]} clean, {count[BLOCKERS]} blockers, {count[NO_CHECK]} no check; "
            f"{blockers} blocker(s); {none} of {len(reads)} armed round(s) ran no check")


def spend(records: List[dict]) -> float:
    """What the plan reads cost so far, summed from every record's `plan_read` cost."""
    return sum(_cost(r.get(RESULT)) for r in records)


def verdict(plan: Row, control: Row, stopped: bool) -> str:
    """The ship rule: met or missed on at least SAMPLE merged items in each arm, undecided before."""
    if min(plan.merged, control.merged) < SAMPLE:
        tail = ("the run stopped first: set the key to null, the run is not extended" if stopped else
                "the counts are not met yet")
        return f"ship rule: undecided (plan {plan.merged}, control {control.merged} of {SAMPLE} merged each); {tail}"
    fewer = plan.rounds <= control.rounds - FEWER_ROUNDS + EPS
    cheap = plan.cost <= control.cost * (1 + MORE_COST) + EPS
    said = (f"note-driven rounds {plan.rounds:.2f} against {control.rounds:.2f} "
            f"({'at least' if fewer else 'less than'} {FEWER_ROUNDS:.2f} lower), cost ${plan.cost:.2f} against "
            f"${control.cost:.2f} ({'at most' if cheap else 'over'} {MORE_COST:.0%} higher)")
    if fewer and cheap:
        return f"ship rule: met, {said}: the key goes to {{\"one_in\": 1}}; the owner decides"
    return f"ship rule: missed, {said}: the key goes to null and the plan check is dropped; the owner decides"


def report(state_dir: Path, say: Say, since: Optional[datetime] = None, now: Optional[datetime] = None) -> int:
    """M-96's lines for the state folder's records, writing nothing; `since` is when the key went on (by default the first
    drawn round 0's start)."""
    now = now or datetime.now().astimezone()
    records = dispatch_state.read_all(state_dir)
    drawn = [_when(r.get("started")) for r in records if r.get("round") == 0 and isinstance(r.get(FIELD), bool)]
    drawn = [d for d in drawn if d is not None]
    if since is None and not drawn:
        say(f"M-96: no drawn item in {dispatch_state.jobs_dir(state_dir)}: the key has not been on")
        return 0
    since = since or min(drawn)
    until = since + timedelta(days=DAYS)
    sample = items(records, since, until)
    hand_findings(state_dir, sample)
    say(f"M-96: {len(records)} records, key on since {since.isoformat(timespec='minutes')}, {len(sample)} items drawn")
    rows = {}
    for arm in (PLAN, CONTROL):
        group = [i for i in sample if i.arm == arm]
        rows[arm] = row(group)
        for part, sub in (("all", group), (f"size {SIZE}", [i for i in group if i.size == SIZE]),
                          ("safety", [i for i in group if i.safety])):
            say(row_line(arm, part, rows[arm] if part == "all" else row(sub)))
    say(plan_line([i for i in sample if i.arm == PLAN]))
    spent = spend(records)
    say(f"plan reads: ${spent:.2f} of the ${CAP_USD:.0f} cap")
    stops = []
    if spent >= STOP_USD - EPS:
        stops.append(f"stop: the plan reads reached ${STOP_USD:.0f}: set dispatch.plan_check to null at once")
    if now >= until:
        stops.append(f"stop: {DAYS} days since the key went on")
    if min(rows[PLAN].merged, rows[CONTROL].merged) >= SAMPLE:
        stops.append(f"stop: {SAMPLE} merged items in each arm")
    for line in stops:
        say(line)
    say(verdict(rows[PLAN], rows[CONTROL], bool(stops)))
    return 0


def main(argv: Optional[List[str]] = None, say: Say = print) -> int:
    from tasks import dispatch_config
    p = argparse.ArgumentParser(prog="python -m tasks.dispatch_m96", description=__doc__.splitlines()[0])
    p.add_argument("--project", default="llmorch")
    p.add_argument("--since", help="the ISO time the key went on (default: the first drawn round 0's start)")
    p.add_argument("--state-dir", help="read this dispatch state folder instead of the project's")
    a = p.parse_args(argv)
    try:
        since = datetime.fromisoformat(a.since).astimezone() if a.since else None
        state = Path(a.state_dir) if a.state_dir else dispatch_config.load(a.project).state_dir
    except (ValueError, dispatch_config.DispatchError) as exc:
        say(f"error: {exc}")
        return 1
    return report(state, say, since)


if __name__ == "__main__":
    sys.exit(main())
