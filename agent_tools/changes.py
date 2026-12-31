"""Round, pr-actions and dispatch status read together, only the rows that differ from the caller's last call printed (ADR-0081)."""

import json
import os
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from agent_tools import review, round_digest, usage_log
from agent_tools.logtext import shorten
from tasks import dispatch, dispatch_config, pr_actions, pr_service
from tasks.board import STAMP, Board, records_dir

FAILS = round_digest.FAILS + (dispatch_config.DispatchError, subprocess.SubprocessError)
ROUND_SKIPS = ("queue",)
ACTIONS = "pr-actions"
DISPATCH = "dispatch"
NO_FILE = "no action list yet: no pr-watch-service pass has written one"
AGE_WORDS = (re.compile(r" \(since [^)]*\)"), re.compile(r" for \d+(?: h \d+)? min\b"), re.compile(r"\bwaits \d+m\b"),
             re.compile(r"\basked \d+(?: h \d+)? min ago"), re.compile(r"\bidle \d+ h\b"))
JOB_AGE = re.compile(r"^(\S+ \S+ \S+ \S+) \d+m\b")
UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
STATE_FOLDER = "changes"
VERSION = 1


@dataclass
class Source:
    """One source's rows as (stable key, line to print) and why it was not read, if it was not."""
    name: str
    rows: list[tuple[str, str]] = field(default_factory=list)
    error: str = ""


def why(exc: Exception) -> str:
    return shorten(" ".join(str(exc).split()) or type(exc).__name__, round_digest.ERROR_CHARS)


def stable(name: str, line: str) -> str:
    """The row without the parts that change every minute (a wait's length, a job's age), so a row differs only when it did."""
    if name == DISPATCH:
        line = JOB_AGE.sub(r"\1", line)
    for pattern in AGE_WORDS:
        line = pattern.sub("", line)
    return " ".join(line.split())


def _rows(name: str, lines: list[str]) -> list[tuple[str, str]]:
    """A line indented under another (a red check's first error) belongs to the row above it."""
    joined: list[str] = []
    for line in lines:
        if line.startswith("  ") and joined:
            joined[-1] += " | " + line.strip()
        else:
            joined.append(line)
    return [(stable(name, x), x) for x in joined]


def round_sources(proj, records: Path, run, now: datetime) -> list[Source]:
    """The round digest's sections but the action queue, each as its own source; a section that failed carries its reason."""
    digest = round_digest.build(proj, records, run, now)
    return [Source(s.name, [] if s.error else _rows(s.name, s.full), s.error) for s in digest.sections if s.name not in ROUND_SKIPS]


def actions_source(proj, records: Path, now: datetime) -> tuple[Source, str]:
    """(the pr-actions rows, how old the file is); the age is "" when there is no file."""
    actions = pr_actions.read(pr_actions.path(Board(records / "tasks"), proj.name))
    if not actions:
        return Source(ACTIONS, error=NO_FILE), ""
    try:
        written = datetime.strptime(actions["written_utc"], STAMP).replace(tzinfo=timezone.utc)
        items = [pr_actions.describe(i, now) for i in actions["items"]]
    except FAILS as exc:
        return Source(ACTIONS, error=why(exc)), ""
    minutes = max(0, int((now - written).total_seconds() // 60))
    age = f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"
    stale = f", over {pr_service.STALE_MINUTES} min: the service may be stopped" if minutes > pr_service.STALE_MINUTES else ""
    return Source(ACTIONS, _rows(ACTIONS, items)), f"{age} old{stale}"


def dispatch_source(proj) -> Source | None:
    """`dispatch status`'s lines, read from the job records now and with no GitHub sweep (a running job whose runner is gone is
    still recorded as lost, as `dispatch status` does); None only when the project has no dispatch block, any other config
    failure is a source that was not read."""
    try:
        cfg = dispatch_config.load(proj.name)
    except dispatch_config.NoDispatch:
        return None
    except dispatch_config.DispatchError as exc:
        return Source(DISPATCH, error=why(exc))
    lines: list[str] = []
    try:
        dispatch.status(cfg, lines.append)
    except FAILS as exc:
        return Source(DISPATCH, error=why(exc))
    return Source(DISPATCH, _rows(DISPATCH, lines))


def state_path(records: Path, project: str, caller: str) -> Path:
    return Path(records) / STATE_FOLDER / f"{UNSAFE.sub('_', project)}__{UNSAFE.sub('_', caller)}.json"


def load(where: Path) -> dict | None:
    try:
        data = json.loads(where.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("sources"), dict) else None


def save(where: Path, at: datetime, sources: list[Source], prior: dict | None) -> None:
    """Each read source's rows become the baseline; a source that failed keeps its last good rows."""
    kept = dict((prior or {}).get("sources") or {})
    for s in sources:
        if not s.error:
            kept[s.name] = [list(r) for r in s.rows]
    where.parent.mkdir(parents=True, exist_ok=True)
    part = where.with_name(where.name + ".part")
    part.write_text(json.dumps({"at": at.isoformat(), "sources": kept}, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(part, where)


def diff(sources: list[Source], prior: dict | None) -> tuple[list[str], list[str]]:
    """(rows new or changed, rows gone) over the sources that were read, as 'source: line'; with no prior call every row is new."""
    seen = (prior or {}).get("sources") or {}
    added, gone = [], []
    for s in sources:
        if s.error:
            continue
        before = Counter(k for k, _ in seen.get(s.name, []))
        now = Counter(k for k, _ in s.rows)
        added += [f"{s.name}: {line}" for k, line in _surplus(s.rows, before)]
        gone += [f"{s.name}: {line}" for k, line in _surplus([tuple(r) for r in seen.get(s.name, [])], now)]
    return added, gone


def _surplus(rows: list, other: Counter) -> list:
    """The rows past the count their key has in the other list, so two rows with one key are two rows, not one."""
    spare, out = Counter(other), []
    for key, line in rows:
        if spare[key] > 0:
            spare[key] -= 1
        else:
            out.append((key, line))
    return out


def report(project: str, at: datetime, sources: list[Source], ages: str, prior: dict | None, full: bool) -> list[str]:
    since = datetime.fromisoformat(prior["at"]) if prior and prior.get("at") else None
    mode = "full" if full else f"since {since:%H:%M}" if since else "first call, full"
    head = f"changes {project} {at:%m-%d %H:%M} ({mode}); round and dispatch read now" + (f"; pr-actions file {ages}" if ages else "")
    out = [head] + [f"{s.name}: not read ({s.error})" for s in sources if s.error]
    if full or prior is None:
        out += [f"{s.name}: {line}" for s in sources if not s.error for _, line in s.rows]
        return out
    added, gone = diff(sources, prior)
    out += [f"+ {x}" for x in added] + [f"- {x}" for x in gone]
    if not added and not gone:
        out.append("no row changed in the sources that were read")
    return out


def main(args) -> int:
    try:
        proj = review.project(args.project)
    except (review.ReviewError, OSError) as exc:
        print(f"cannot start: {exc}", file=sys.stderr)
        return 2
    records = records_dir()
    now = datetime.now(timezone.utc).astimezone()
    sources = round_sources(proj, records, None, now)
    action, ages = actions_source(proj, records, now)
    sources.append(action)
    dispatched = dispatch_source(proj)
    if dispatched is not None:
        sources.append(dispatched)
    where = state_path(records, proj.name, usage_log.caller(getattr(args, "caller", None)))
    prior = load(where)
    lines = report(proj.name, now, sources, ages, prior, args.full)
    try:
        save(where, now, sources, prior)
    except OSError as exc:
        lines.append(f"baseline not saved ({why(exc)}): the next call prints these rows again")
    if args.json:
        print(json.dumps({"version": VERSION, "lines": lines, "pr_actions_age": ages,
                          "errors": {s.name: s.error for s in sources if s.error}}, indent=1))
    else:
        print("\n".join(lines))
    return 0
