"""One digest of every project's health, sent to one session inbox only when a verdict or problem set changes and holds for two runs (a FAIL at once), with each service's restart path checked (ADR-0155)."""

import csv
import io
import json
import os
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional

from agent_tools import health, health_report, schedule_os
from agent_tools.health import FAIL, OK, WARN, Problem
from plugin.hooks import lane_session
from tasks import context_warn, pipe_inbox, pr_notify, stop_writes
from tasks.projects import ProjectError

STATE_NAME = "health_digest.json"
LOG_NAME = "health_digest.log.jsonl"
HOST = "host"
GLOBAL = (health.KEEPER, health.MCP)
PER_ENTRY = 6
HEX_ID = re.compile(r"(?<![0-9a-z])(?=[0-9a-f]*[0-9])[0-9a-f]{6,}(?![0-9a-z])", re.I)
task_names = health.task_names
FIX = {
    health.WEBHOOK: "python scripts/run_tasks.py gh-webhook-service --project {p} --install --apply",
    health.KEEPER: "python -m tasks services-install --apply",
    health.MCP: "python -m tasks services-install --apply",
}
FIX_DEFAULT = "register the scheduled job for it in docs/usage.md (Scheduled tasks)"


@dataclass
class Entry:
    name: str
    problems: List[Problem]

    @property
    def verdict(self) -> str:
        levels = {p.level for p in self.problems}
        return FAIL if FAIL in levels else WARN if WARN in levels else OK

    @property
    def keys(self) -> List[str]:
        return sorted({fingerprint(p) for p in self.problems})


def fingerprint(problem: Problem) -> str:
    """The problem with its numbers and hex ids blanked, so a growing age or a new task id is not a change."""
    return f"{problem.level} {problem.where} {re.sub(r'[0-9]+', '#', HEX_ID.sub('#', problem.text))}"


def task_states(run: Callable = subprocess.run) -> Optional[Dict[str, bool]]:
    """Each registered scheduled job's lower-cased name with whether it is disabled (Windows tasks, named by schtasks
    and read as disabled from PowerShell's Get-ScheduledTask State, which schtasks' localized status column is not;
    elsewhere systemd user timers, crontab lines and launch agents through schedule_os, which list no disabled
    ones), or None when they cannot be listed here. When PowerShell cannot list the states, none reads disabled."""
    if os.name != "nt":
        try:
            return {name.lower(): False for name in schedule_os.default_scheduler(run=run).tasks()}
        except schedule_os.ScheduleError:
            return None
    try:
        got = run(["schtasks", "/Query", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if got.returncode:
        return None
    off = _disabled_on_windows(run)
    return {row[0].lstrip("\\").lower(): row[0].lstrip("\\").lower() in off
            for row in csv.reader(io.StringIO(got.stdout)) if row}


def _disabled_on_windows(run: Callable) -> set:
    """The full paths of the tasks whose State is Disabled (the enum's own name, the same in every language), with the
    leading backslash stripped and lower-cased as the schtasks names are, so a task in a subfolder matches its own row."""
    script = "Get-ScheduledTask | Where-Object { $_.State -eq 'Disabled' } | ForEach-Object { $_.TaskPath + $_.TaskName }"
    try:
        got = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return set()
    return set() if got.returncode else {line.strip().lstrip("\\").lower() for line in got.stdout.splitlines() if line.strip()}


def registered_tasks(run: Callable = subprocess.run) -> Optional[set]:
    """The lower-cased names of the registered scheduled jobs, or None when they cannot be listed here."""
    states = task_states(run)
    return None if states is None else set(states)


def disabled_tasks(run: Callable = subprocess.run) -> Optional[set]:
    """The lower-cased names of the registered jobs that are disabled, or None when they cannot be listed here."""
    states = task_states(run)
    return None if states is None else {name for name, off in states.items() if off}


def restart_problems(project: str, entry: dict, report: health.Report, registered: Optional[set]) -> List[Problem]:
    """A WARN for each running service that no registered scheduled task starts again; nothing when the tasks cannot be listed."""
    if registered is None:
        return []
    out = []
    for row in report.rows:
        if row.state == health.STATE_OFF or (row.service == health.CI_WATCH and row.state == health.STATE_IDLE):
            continue
        names = task_names(row.service, project, entry)
        if any(n.lower() in registered for n in names):
            continue
        fix = FIX.get(row.service, FIX_DEFAULT).format(p=project)
        out.append(Problem(WARN, row.service, f"no restart path: scheduled task {names[0]!r} is not registered",
                           "Task Scheduler", fix))
    return out


def collect(records: Path, projects_file: Path, now: datetime, probe: Optional[Callable] = None,
            registered: Optional[set] = None, disabled: Optional[set] = None) -> List[Entry]:
    """The host's entry (the keeper and mcp-http, once) then one entry per project with a github repository."""
    projects = json.loads(Path(projects_file).read_text(encoding="utf-8"))["projects"]
    host: Dict[str, Problem] = {}
    out = []
    for name, entry in projects.items():
        if not (isinstance(entry, dict) and entry.get("github")):
            continue
        try:
            report = health_report.analyze(health.build(name, records, projects_file, now, probe, disabled))
        except (ProjectError, OSError, ValueError, KeyError) as exc:
            out.append(Entry(name, [Problem(FAIL, "health", f"health could not be read: {exc}",
                                            f"python -m agent_tools start --health --project {name}", "fix the project's entry or its records")]))
            continue
        found = report.problems + restart_problems(name, entry, report, registered)
        host.update({fingerprint(p): p for p in found if p.where in GLOBAL})
        out.append(Entry(name, [p for p in found if p.where not in GLOBAL]))
    return [Entry(HOST, sorted(host.values(), key=lambda p: (p.level != FAIL, p.where)))] + out


def state_path(records: Path) -> Path:
    return Path(records) / STATE_NAME


def log_path(records: Path) -> Path:
    return Path(records) / LOG_NAME


def snapshot(entry: Entry) -> dict:
    return {"verdict": entry.verdict, "keys": entry.keys}


def read_state(records: Path) -> dict:
    """{"sent": the state of the last send per entry, "seen": each entry's state on the previous run}."""
    try:
        state = json.loads(state_path(records).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"sent": {}, "seen": {}}
    if not isinstance(state, dict):
        return {"sent": {}, "seen": {}}
    if isinstance(state.get("sent"), dict) and isinstance(state.get("seen"), dict):
        return state
    return {"sent": state, "seen": {}}


def write_state(records: Path, state: dict) -> None:
    where = state_path(records)
    where.parent.mkdir(parents=True, exist_ok=True)
    tmp = where.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
    os.replace(tmp, where)


def log_send(records: Path, moves: List[tuple], now: datetime) -> None:
    line = {"time": now.isoformat(timespec="seconds"), "entries": [{"name": e.name, **snapshot(e)} for e, _ in moves]}
    where = log_path(records)
    where.parent.mkdir(parents=True, exist_ok=True)
    with where.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(line) + "\n")


def changed(entries: List[Entry], state: dict) -> List[tuple]:
    """Each entry whose state differs from the last sent one and matches the previous run's (a FAIL needs no second run), with its old verdict; an OK entry never sent is no change."""
    out = []
    for e in entries:
        old = state["sent"].get(e.name)
        now = snapshot(e)
        if old is None and e.verdict == OK:
            continue
        if old != now and (e.verdict == FAIL or state["seen"].get(e.name) == now):
            out.append((e, old.get("verdict", "?") if isinstance(old, dict) else "new"))
    return out


def coordinator_lines(projects_file: Path) -> List[str]:
    """One line per project with a coordinator and transcript folders (task_tokens.transcripts): the newest session named as its
    coordinator, searched over every transcript there, newest first, and stopping at the first, with its messages, cache-read tokens
    per message and last message's context, by the context warning's reader. No line when no session has the name or it has no
    messages, and none for a project whose transcripts cannot be read (an added line never stops the digest)."""
    try:
        found = json.loads(Path(projects_file).read_text(encoding="utf-8")).get("projects", {})
    except (OSError, ValueError, AttributeError):
        return []
    out = []
    for name, entry in found.items() if isinstance(found, dict) else ():
        entry = entry if isinstance(entry, dict) else {}
        coord, tokens = entry.get("coordination"), entry.get("task_tokens")
        who = coord.get("coordinator") if isinstance(coord, dict) else None
        folders = tokens.get("transcripts") if isinstance(tokens, dict) else None
        if not isinstance(who, str) or not isinstance(folders, list):
            continue
        try:
            path = next((p for p in lane_session.transcript_files([f for f in folders if isinstance(f, str)], limit=None)
                         if lane_session.session_name(p).replace("-", "") == who), None)
            turns, cache, read = context_warn.advance(path) if path else (0, 0, {})
        except OSError:
            continue
        if turns:
            out.append(f"{name} {who}: {turns} messages, {cache // turns:,} cache-read tokens per message, "
                       f"{read.get('size', 0):,} tokens in its last message's context")
    return out


def message(moves: List[tuple], now: datetime, coordinators: List[str] = ()) -> str:
    lines = [f"health digest {now.strftime('%Y-%m-%d %H:%M')}"]
    for e, was in moves:
        n = len(e.problems)
        lines.append(f"{e.name} {e.verdict} (was {was}): " + (f"{n} problem{'' if n == 1 else 's'}" if n else "no problems"))
        lines += [f"  {p.level} {p.where}: {p.text} | fix: {p.fix}" for p in e.problems[:PER_ENTRY]]
        lines += [f"  ... {n - PER_ENTRY} more: python -m agent_tools start --health" for _ in e.problems[PER_ENTRY:PER_ENTRY + 1]]
    lines += [f"coordinator {c}" for c in coordinators]
    return "\n".join(lines)


def send(projects_file: Path, to: str, text: str) -> str:
    """Writes the text to the project's session inbox; "" when sent, else why it was not (the next run tries again)."""
    try:
        stop_writes.check("health digest send", to)
        where = pipe_inbox.inbox_path(Path(projects_file), to)
        if where is None:
            return f"project {to!r} has no notify inbox_file"
        inbox, why = pipe_inbox.read_inbox(where)
        if inbox is None:
            return why
        pr_notify.send(inbox["socket"], pr_notify.texts(inbox["token"], [text]))
    except stop_writes.WritesStopped as exc:
        return str(exc)
    except (ProjectError, OSError) as exc:
        return f"the inbox pipe is closed ({type(exc).__name__}): {exc}"
    return ""


def run(records: Path, projects_file: Path, to: str, now: datetime, probe: Optional[Callable] = None,
        registered: Optional[set] = None, dry_run: bool = False, deliver: Callable = send,
        disabled: Optional[set] = None) -> List[str]:
    """The lines to print: none when nothing changed, the digest once it is sent (state and log saved), the reason too when it was not; each run records the problem set it saw."""
    entries = collect(records, projects_file, now, probe, registered, disabled)
    state = read_state(records)
    moves = changed(entries, state)
    text = message(moves, now, coordinator_lines(projects_file)) if moves else ""
    why = deliver(projects_file, to, text) if moves and not dry_run else ""
    if not dry_run:
        sent = state["sent"]
        if moves and not why:
            sent = {**sent, **{e.name: snapshot(e) for e in entries if e.name not in sent and e.verdict == OK},
                    **{e.name: snapshot(e) for e, _ in moves}}
            log_send(records, moves, now)
        write_state(records, {"sent": sent, "seen": {e.name: snapshot(e) for e in entries}})
    if why:
        return [f"health digest unsent: {why}", text]
    return [text] if moves else []
