"""`dispatch nightly`: each job a person touched in the last day with its cause from the job record, sent to report_to, with no model."""

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from agent_tools import capacity, check_candidates, notes_sweep
from tasks import dispatch_hold, dispatch_m68, dispatch_state, replace_retry
from tasks.dispatch_config import Config
from tasks.dispatch_hub import HubError
from tasks.dispatch_step import Step

HOURS = 24
SHORT = 160
STALE_SHOWN = 25
SENT_FILE = "nightly-stale-sent.json"
SETTLED = ("merged", "closed", "dropped")
Say = Callable[[str], None]
Notify = Callable[[str, str], str]


def sweep_notes(project: str, stamp: datetime, say: Say) -> None:
    """The nightly's last step: the project's finished notes lines archived (agent_tools notes-sweep --apply), each line said; a
    project with no coordination block says nothing and a failure is one line."""
    try:
        found = notes_sweep.for_project(project, apply=True, now=stamp)
    except Exception as exc:  # trap: the sweep must never stop the nightly report
        say(f"notes sweep: not run: {exc}")
        return
    for line in found.lines if found else []:
        say(f"notes sweep: {line}")


def after_report(cfg: Config, stamp: datetime, say: Say, notify: Optional[Notify]) -> None:
    """After the report: the notes sweep, then the weekly check candidates (check_candidates.weekly, off by default)."""
    sweep_notes(cfg.project, stamp, say)
    check_candidates.weekly(cfg, notify, stamp, say)


def touched(rec: dict, since: datetime) -> bool:
    return any((got := dispatch_m68.when(rec.get(k))) is not None and got >= since for k in ("started", "ended"))


def cause(rec: dict) -> str:
    """Why the job's latest round ended where it did, from its record: state, stop reason, fault, then the first of why, note and question."""
    said = [rec["state"]]
    if rec.get("stop"):
        said.append(f"stop {rec['stop']}")
    if rec.get("fault"):
        said.append(f"fault {rec['fault']}")
    for key, label in (("stopped_why", "why"), ("dropped_why", "why"), ("note", "note"), ("question", "asked")):
        if rec.get(key):
            said.append(f"{label} {' '.join(str(rec[key]).split())[:SHORT]}")
            break
    return ", ".join(said)


def line(item: str, rounds: List[dict], steps: List[Step]) -> str:
    number = next((r["pr"] for r in reversed(rounds) if r.get("pr")), None)
    return f"{item} {'#' + str(number) if number else '-'} {'; '.join(s.text() for s in steps)} | cause: {cause(rounds[-1])}"


def recent_commits(hub, number: int, since: datetime) -> List[Tuple[str, str]]:
    return [(sha, date) for sha, date in hub.commits(number) if (made := dispatch_m68.when(date)) is not None and made >= since]


def lines_of(cfg: Config, since: datetime, now: datetime, hub=None, log: str = "") -> Tuple[List[str], List[str]]:
    """The job lines and the notes: a job is listed when a hand step in the window is found for it; the record steps come from its rounds that started or ended in the window."""
    records = [r for r in dispatch_state.read_all(cfg.state_dir) if r["state"] != "stale" and not r.get("report")]
    groups = dispatch_m68.groups_of(records)
    retag = dispatch_m68.retag_steps(groups)
    entries = dispatch_m68.read_log(Path(log), records, since) if log else dispatch_m68.Entries([], 0, False)
    out, notes = [], []
    for item in sorted(groups, key=lambda i: dispatch_m68.began(groups[i])):
        rounds = groups[item]
        recent = [r for r in rounds if touched(r, since)]
        steps: List[Step] = []
        for step in [*dispatch_m68.record_steps(item, recent), *(retag.get(item, []) if touched(rounds[0], since) else [])]:
            dispatch_m68.add(steps, step)
        number = next((r["pr"] for r in reversed(rounds) if r.get("pr")), None)
        if number and hub is not None and (recent or rounds[-1]["state"] not in SETTLED):
            try:
                found = dispatch_m68.push_steps(item, dispatch_m68.on_pr(groups, item, number), recent_commits(hub, number, since), now)
            except HubError as exc:
                notes.append(f"github unread for {item} #{number}, its pushes unchecked: {exc}")
                found = []
            for step in found:
                dispatch_m68.add(steps, step)
        for step in entries.steps:
            if step.item == item:
                dispatch_m68.add(steps, step)
        if steps:
            out.append(line(item, rounds, steps))
    out.extend(f"{s.item or 'no item'} {s.kind} (log{': ' + s.why if s.why else ''}) | cause: no job record in the window"
               for s in entries.steps if s.item not in groups)
    return out, notes


def sent_path(cfg: Config) -> Path:
    return cfg.state_dir / SENT_FILE


def sent_before(cfg: Config) -> List[str]:
    """The stale lines an earlier nightly sent; none when the file is absent or unreadable (the lines are then sent again)."""
    try:
        got = json.loads(sent_path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [s for s in got if isinstance(s, str)] if isinstance(got, list) else []


def remember(cfg: Config, found: List[str]) -> None:
    """The lines found now kept as sent; a line no longer found drops out, so one that turns stale again is sent again."""
    path = sent_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(sorted(set(found)), indent=1), encoding="utf-8")
    replace_retry.replace(tmp, path)


def report(cfg: Config, say: Say, notify: Optional[Notify] = None, hours: int = HOURS, hub=None, log: Optional[str] = None,
           now: Optional[datetime] = None, day: Optional[capacity.Day] = None, stale: Optional[List[str]] = None) -> None:
    """The jobs a person touched in the last `hours` and each hold the project has on, said and, with a notifier, sent to report_to; writes no record.
    With `day`, one line after the head gives the window's idle build-slot minutes and CI wait minutes. With `stale` (the lines of
    `roadmap stale`), a count line and the lines end the report: finished work still open on the roadmap or the board."""
    now = now or datetime.now().astimezone()
    found, scanned = list(stale or []), stale is not None
    if notify is not None and scanned:
        before = set(sent_before(cfg))
        stale = [s for s in found if s not in before]
    jobs, notes = lines_of(cfg, now - timedelta(hours=hours), now, hub, log or os.environ.get(dispatch_m68.LOG_ENV) or "")
    head = f"dispatch nightly {cfg.project}, {now.date().isoformat()}, last {hours} h: "
    numbers = [capacity.day_line(cfg.project, day)] if day is not None else []
    if denied := dispatch_state.denial_line([r for r in dispatch_state.read_all(cfg.state_dir) if not r.get("report")]):
        numbers.append(denied)
    left = [f"roadmap stale: {len(stale)} line(s) a merge left behind", *stale[:STALE_SHOWN],
            *([f"and {len(stale) - STALE_SHOWN} more: agent_tools roadmap stale --project {cfg.project}"] if len(stale) > STALE_SHOWN else [])] if stale else []
    text = "\n".join([head + (f"{len(jobs)} jobs a person touched" if jobs else "no job a person touched"), *numbers, *dispatch_hold.lines(cfg), *jobs, *notes, *left])
    for row in text.splitlines():
        say(row)
    if notify is not None:
        got = notify(f"nightly-{cfg.project}-{now.date().isoformat()}", text)
        if got.startswith("notify:"):
            say(got)
        elif scanned:
            remember(cfg, found)
