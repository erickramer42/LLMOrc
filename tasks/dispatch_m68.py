"""`dispatch m68`: M-68's result read from the job records, GitHub's commit lists and the hand-step log, with no model."""

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from tasks import dispatch_hc, dispatch_preread, dispatch_state, pr_ready_merge
from tasks.dispatch_config import Config, DispatchError
from tasks.dispatch_hub import HubError

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE = 20
WINDOW_DAYS = 14
SHIP_PERCENT = 70
SLACK_S = 60
SINCE = "cc5d704"
LOG_ENV = "LLMORCH_M68_LOG"
REACHED = ("merge-ready", "armed", "merged")
OPEN = ("running", "draft", "ready", "held", "batched")
KINDS = ("fix", "resume", "drop", "answer", "slug re-tag", "push", "recheck")
NAMES = (("slug re-tag", r"\bslug|re ?tag|\btag"), ("fix", r"\bfix"), ("resume", r"\bresum"), ("drop", r"\bdrop"),
         ("answer", r"\banswer"), ("recheck", r"\brecheck"), ("push", r"\bpush"), ("arm", r"\barm"))
Say = Callable[[str], None]


@dataclass
class Step:
    item: str
    kind: str
    sources: List[str] = field(default_factory=list)
    why: str = ""

    def text(self) -> str:
        return f"{self.kind} ({'+'.join(self.sources)}{': ' + self.why if self.why else ''})"


class Sample(NamedTuple):
    items: List[str]
    target: int
    closes: datetime


class Entries(NamedTuple):
    steps: List[Step]
    unreadable: int
    found: bool
    arms: Tuple[Step, ...] = ()


def when(text) -> Optional[datetime]:
    try:
        got = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return got if got.tzinfo else got.astimezone()


def cutoff(since: str, root: Path = REPO_ROOT, run: Callable = subprocess.run) -> datetime:
    """The time a commit of this repository was made, or the ISO time given."""
    got = None
    if re.fullmatch(r"[0-9a-f]{7,40}", since):
        out = run(["git", "-C", str(root), "show", "-s", "--format=%cI", since], capture_output=True, text=True,
                  encoding="utf-8", check=False)
        got = when((out.stdout or "").strip()) if out.returncode == 0 else None
    got = got or when(since)
    if got is None:
        raise DispatchError(f"--since takes a commit of this repository or an ISO time, not {since!r}")
    return got


def groups_of(records: List[dict]) -> Dict[str, List[dict]]:
    found: Dict[str, List[dict]] = {}
    for rec in records:
        found.setdefault(rec["item"], []).append(rec)
    for rounds in found.values():
        rounds.sort(key=lambda r: r["round"])
    return found


def began(rounds: List[dict]) -> datetime:
    times = [t for t in (when(r.get("started")) for r in rounds) if t]
    return min(times) if times else datetime.max.replace(tzinfo=timezone.utc)


def pick(groups: Dict[str, List[dict]], since: datetime, now: datetime) -> Sample:
    """The first SAMPLE items started at or after the cutoff, or all started within WINDOW_DAYS when fewer start."""
    after = sorted((began(rs), item) for item, rs in groups.items() if began(rs) >= since and began(rs) <= now)
    closes = since + timedelta(days=WINDOW_DAYS)
    chosen = after[:SAMPLE] if len(after) >= SAMPLE else [x for x in after if x[0] <= closes]
    target = SAMPLE if len(after) >= SAMPLE or now < closes else len(chosen)
    return Sample([item for _, item in chosen], target, closes)


def state_of(rec: dict, alive: Callable[[int], bool]) -> str:
    """The latest round's state; a running record whose runner is gone reads as lost, with nothing written."""
    if rec["state"] == "running" and rec.get("runner_pid") and not dispatch_state.runner_alive(rec, alive):
        return "lost"
    return rec["state"]


def record_steps(item: str, rounds: List[dict]) -> List[Step]:
    """The hand steps the records show; a `retry` of fresh or resume, a continued round, a resumed round of a lost job and a
    round on a lean no one answered are the dispatcher's, any other `reuse` a person's, as is a fix round a person's
    `dispatch fix` started; a round on a pre-read's or the ready check's note (started_by pre-read or ready-check) is the
    dispatcher's."""
    out = []
    for rec in rounds:
        if (rec["kind"] == "fix" and "owner_note" in rec and not rec.get("resumes")
                and rec.get("started_by") not in (dispatch_preread.BY, pr_ready_merge.BY)):
            out.append(Step(item, "fix", ["records"], f"round {rec['round']}, {'extra round' if rec.get('extra_round') else 'a round on a note'}"))
        elif rec["kind"] == "fix" and rec.get("fix_asked"):
            out.append(Step(item, "fix", ["records"], f"round {rec['round']}, started by a person's dispatch fix"))
        if rec.get("retry") == "reuse" and not rec.get("continued") and not rec.get("by_lean") and not rec.get("resumes"):
            out.append(Step(item, "answer" if rec.get("answer") else "resume", ["records"], f"round {rec['round']}"))
        if rec.get("taken"):
            out.append(Step(item, "fix", ["records"], f"round {rec['round']}, its pull request taken by a person's dispatch fix"))
        if rec.get("rechecked"):
            out.append(Step(item, "recheck", ["records"], f"round {rec['round']}, a person's dispatch recheck"))
        if rec["state"] == "dropped":
            out.append(Step(item, "drop", ["records"], str(rec.get("dropped_why") or "")))
        if str(rec.get("note") or "").startswith("moved:"):
            out.append(Step(item, "push", ["records"], f"round {rec['round']}, {rec['note']}"))
        elif rec.get("adopted"):
            out.append(Step(item, "push", ["records"], f"round {rec['round']}, adopted {', '.join(s[:7] for s in rec['adopted'])}"))
    return out


def retag_steps(groups: Dict[str, List[dict]]) -> Dict[str, List[Step]]:
    """An item whose line text a first item already ran under another id: the slug was changed."""
    first: Dict[str, str] = {}
    out: Dict[str, List[Step]] = {}
    for item in sorted(groups, key=lambda i: began(groups[i])):
        text = groups[item][0].get("hash")
        if text in first and first[text] != item:
            out[item] = [Step(item, "slug re-tag", ["records"], f"same text as {first[text]}")]
        first.setdefault(text, item)
    return out


OWN_SHAS = ("head", "merged_main", "rescued", "wip", "replayed_from")


def on_pr(groups: Dict[str, List[dict]], item: str, number: int) -> List[dict]:
    """The item's rounds and, of every other item with a round on the same pull request (a batch sibling), its rounds on
    that pull request or on none yet; a sibling's round under another pull request is left out."""
    return groups[item] + [r for other, rs in groups.items() if other != item and any(x.get("pr") == number for x in rs)
                           for r in rs if r.get("pr") in (number, None)]


def push_steps(item: str, rounds: List[dict], commits: List[Tuple[str, str]], now: datetime) -> List[Step]:
    """Runs of pull request commits that are not job-pushed: not a sha a round records as the dispatcher's (a head, a merge
    of main, a rescue, a wip save, the job's own head before a replay), and made outside every round's start to end.
    `rounds` holds the item's rounds and its batch siblings' rounds on the pull request or on none (`on_pr`); a commit no record names stays a person's push."""
    slack = timedelta(seconds=SLACK_S)
    heads = {r.get(k) for r in rounds for k in OWN_SHAS} - {None} - {sha for r in rounds for sha in r.get("adopted") or []}
    spans = [(t - slack, (when(r.get("ended")) or now) + slack) for r in rounds if (t := when(r.get("started")))]
    runs: List[List[str]] = []
    current: List[str] = []
    for sha, date in commits:
        made = when(date)
        if made is not None and sha not in heads and not any(a <= made <= b for a, b in spans):
            current.append(sha)
        elif current:
            runs.append(current)
            current = []
    runs.extend([current] if current else [])
    return [Step(item, "push", ["github"], f"{len(run)} commit{'s' if len(run) > 1 else ''} no job pushed, from {run[0][:7]}")
            for run in runs]


def canon(kind) -> str:
    text = re.sub(r"[^a-z]+", " ", str(kind).lower()).strip()
    for name, pattern in NAMES:
        if re.search(pattern, text):
            return name
    return text or "unknown"


def read_log(path: Path, records: List[dict], since: Optional[datetime] = None) -> Entries:
    """The hand-step log's lines as steps; a missing file is `found` false, a line that is not an object with a kind is counted, with `since`, a line stamped before it or with no readable stamp is left out."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return Entries([], 0, False)
    steps, arms, bad = [], [], 0
    for line in filter(str.strip, lines):
        try:
            entry = json.loads(line)
        except ValueError:
            entry = None
        if not isinstance(entry, dict) or not entry.get("kind"):
            bad += 1
            continue
        made = when(entry["utc"]) if entry.get("utc") else None
        if since is not None and (made is None or made < since):
            continue
        rec = dispatch_state.for_pr(records, entry["pr"]) if isinstance(entry.get("pr"), int) else None
        item = str(entry.get("item") or (rec["item"] if rec else ""))
        said = ": ".join(str(entry[k]) for k in ("by", "why") if entry.get(k))
        step = Step(item, canon(entry["kind"]), ["log"], said)
        (arms if step.kind == "arm" else steps).append(step)
    return Entries(steps, bad, True, tuple(arms))


def add(steps: List[Step], new: Step) -> None:
    """A step another source already found joins it; otherwise it is a step of its own."""
    for old in steps:
        if old.item == new.item and old.kind == new.kind and new.sources[0] not in old.sources:
            old.sources.extend(new.sources)
            old.why = "; ".join(w for w in (old.why, new.why) if w)
            return
    steps.append(new)


def need(target: int) -> int:
    return -(-target * SHIP_PERCENT // 100)


def verdict(unattended: int, still: int, target: int) -> str:
    """met at the ship line, missed when no outcome of the open and unstarted items could reach it, else undecided."""
    if unattended >= need(target):
        return "met"
    return "missed" if unattended + still < need(target) else "undecided"


def tally(counts: Dict[str, int]) -> str:
    return ", ".join(f"{k} {v}" for k, v in counts.items() if v) or "none"


class Row(NamedTuple):
    item: str
    pr: Optional[int]
    state: str
    steps: List[Step]
    recovered: bool

    @property
    def unattended(self) -> bool:
        return self.state in REACHED and not self.steps

    def line(self) -> str:
        said = "; ".join(s.text() for s in self.steps)
        if self.unattended:
            tail = "unattended"
        elif self.state in REACHED:
            tail = f"with a person: {said}"
        else:
            tail = ("open" if self.state in OPEN else "not merge-ready") + (f": {said}" if said else "")
        return f"{self.item} {'#' + str(self.pr) if self.pr else '-'} {self.state} {tail}"


def gather(groups: Dict[str, List[dict]], sample: Sample, hub, entries: Entries,
           now: datetime) -> Tuple[Dict[str, List[Step]], List[str]]:
    """Each sampled item's hand steps from the records, GitHub and the log, one step once however many sources saw it."""
    retag = retag_steps(groups)
    steps: Dict[str, List[Step]] = {}
    notes: List[str] = []
    for item in sample.items:
        rounds = groups[item]
        steps[item] = []
        for step in [*record_steps(item, rounds), *retag.get(item, [])]:
            add(steps[item], step)
        number = next((r["pr"] for r in reversed(rounds) if r.get("pr")), None)
        if number and hub is not None:
            try:
                commits = hub.commits(number)
            except HubError as exc:
                notes.append(f"github unread for {item} #{number}, its pushes unchecked: {exc}")
                continue
            for step in push_steps(item, on_pr(groups, item, number), commits, now):
                add(steps[item], step)
    for step in entries.steps:
        if step.item in steps:
            add(steps[step.item], step)
    return steps, notes


def rows_of(groups: Dict[str, List[dict]], sample: Sample, steps: Dict[str, List[Step]],
            alive: Callable[[int], bool]) -> List[Row]:
    rows = []
    for item in sample.items:
        last = groups[item][-1]
        rows.append(Row(item, next((r["pr"] for r in reversed(groups[item]) if r.get("pr")), None), state_of(last, alive),
                        steps[item], any(r.get("fault") for r in groups[item])))
    return rows


def total_lines(rows: List[Row], sample: Sample) -> List[str]:
    done = sum(1 for r in rows if r.unattended)
    still = sum(1 for r in rows if r.state in OPEN) + sample.target - len(rows)
    percent = round(100 * done / sample.target) if sample.target else 0
    states = {k: sum(1 for r in rows if r.state == k) for k in dispatch_state.STATES}
    kinds: Dict[str, int] = {}
    for row in rows:
        for step in row.steps:
            kinds[step.kind] = kinds.get(step.kind, 0) + 1
    ordered = {k: kinds.get(k, 0) for k in (*KINDS, *sorted(set(kinds) - set(KINDS)))}
    other = {k: states[k] for k in ("failed", "stopped", "question", "unfinished", "dropped", "closed", "done")}
    from_source = {s: sum(1 for r in rows for st in r.steps if s in st.sources) for s in ("records", "github", "log")}
    return [
        f"unattended {done} of {sample.target} ({percent}%), ship line {SHIP_PERCENT}% ({need(sample.target)} of {sample.target}): "
        f"{verdict(done, still, sample.target)}" + (f"; {sample.target - len(rows)} not started yet" if sample.target > len(rows) else ""),
        f"interventions {sum(kinds.values())} over {sum(1 for r in rows if r.steps)} items: {tally(ordered)}",
        f"found by: {tally(from_source)}",
        f"blocked {states['blocked']}, lost {states['lost']}, unverified {states['unverified']}; other not merge-ready: {tally(other)}; "
        f"open {sum(states[k] for k in OPEN)}",
        f"recovered by the dispatcher (a fault, then merge-ready, no person): {sum(1 for r in rows if r.unattended and r.recovered)}",
    ]


def arm_line(groups: Dict[str, List[dict]], sample: Sample, entries: Entries) -> str:
    """Arms by a person on a sampled item: reported, never counted as an intervention (M-68 names only fix, resume, drop, re-tag and push)."""
    found = [f"{i} (records: armed by the owner)" for i in sample.items if any(r.get("owner_armed") for r in groups[i])]
    found += [f"{s.item} (log{': ' + s.why if s.why else ''})" for s in entries.arms if s.item in sample.items]
    return f"arms, not counted under M-68: {len(found)}" + (": " + "; ".join(found) if found else "")


def hand_line(groups: Dict[str, List[dict]], sample: Sample) -> str:
    """Fix rounds a posted hand check started on a sampled item: reported, never counted, since no person ran a command."""
    found = [f"{i} round {r['round']}" for i in sample.items for r in groups[i] if r.get("started_by") == dispatch_hc.STARTED_BY]
    return f"fix rounds a posted hand check started, not counted under M-68: {len(found)}" + (": " + "; ".join(found) if found else "")


def log_lines(path: str, entries: Entries, steps: Dict[str, List[Step]]) -> List[str]:
    if not path:
        return [f"no hand-step log given (--log or {LOG_ENV}): steps come from the records and GitHub only"]
    if not entries.found:
        return [f"hand-step log {path} is missing: steps come from the records and GitHub only"]
    outside = [s for s in entries.steps if s.item not in steps]
    out = [f"hand-step log {path}: {len(entries.steps) + len(entries.arms)} lines, {len(entries.steps) - len(outside)} step lines on sampled items, "
           f"{len(outside)} outside the sample, {entries.unreadable} unreadable"]
    out.extend(f"log, outside the sample: {s.item or 'no item'} {s.kind}" + (f" ({s.why})" if s.why else "") for s in outside)
    return out


def report(cfg: Config, say: Say, since: str = SINCE, log: Optional[str] = None, hub=None, now: Optional[datetime] = None,
           alive: Callable[[int], bool] = dispatch_state.alive_pid, run: Callable = subprocess.run, root: Path = REPO_ROOT) -> None:
    """M-68's per-item and total lines for the project's dispatch records, writing nothing."""
    now = now or datetime.now().astimezone()
    log = log or os.environ.get(LOG_ENV) or ""
    start = cutoff(since, root, run)
    records = dispatch_state.read_all(cfg.state_dir)
    groups = groups_of([r for r in records if r["state"] != "stale" and not r.get("report")])
    sample = pick(groups, start, now)
    entries = read_log(Path(log), records) if log else Entries([], 0, False)
    steps, notes = gather(groups, sample, hub, entries, now)
    rows = rows_of(groups, sample, steps, alive)
    say(f"M-68 on {cfg.project}: read {len(records)} records from {dispatch_state.jobs_dir(cfg.state_dir)}; jobs started since {since} "
        f"({start.isoformat(timespec='minutes')}), {len(rows)} sampled, window closes {sample.closes.date().isoformat()}")
    if not records:
        say("no job records there: run from the checkout whose records folder holds them (a worktree without projects.json reads its own empty one)")
    for row in rows:
        say(row.line())
    for line in [*total_lines(rows, sample), arm_line(groups, sample, entries), hand_line(groups, sample), *log_lines(log, entries, steps),
                 *notes]:
        say(line)
