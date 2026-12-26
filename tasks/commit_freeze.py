"""`commit-freeze freeze|thaw|status`: one command stops every automated commit and pull request for all projects and restores them later (ADR-0177). Freezing sets each dispatch project's `hold-arm` and `hold-fill` and disables each scheduled task that commits, pushes or opens a pull request (the `llmorch ` kinds below and any task a project's `freeze.tasks` globs name); the state each had before goes to one record, and thawing restores exactly that record."""

import csv
import fnmatch
import io
import json
import os
import subprocess
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from tasks import dispatch_hold, services_install
from tasks.board import records_dir
from tasks.dispatch_config import Config, DispatchError
from tasks.projects import projects_path

UNTIL = "2027-01-25"
FILE = "commit_freeze.json"
PREFIX = "llmorch "
COMMITTING = ("dispatch-fill", "dispatch-nightly", "dispatch-resume", "drift-prs", "prune", "sweep")
WATCHING = ("pr-watch", "pr-watch-health", "gh-webhook", "gh-webhook-repeat")
KINDS = dispatch_hold.KINDS
TIMEOUT_S = 60
Say = Callable[[str], None]


class FreezeError(Exception):
    """The freeze or the thaw cannot go on; the message names the fix."""


class Scheduler:
    """The OS's scheduled tasks: each task's name and whether it is enabled, and a way to set that."""

    def tasks(self) -> Dict[str, bool]:
        raise NotImplementedError

    def set_enabled(self, name: str, enabled: bool) -> None:
        raise NotImplementedError


class NoScheduler(Scheduler):
    def tasks(self) -> Dict[str, bool]:
        raise FreezeError("this OS has no scheduler backend here: only Windows scheduled tasks are read and set")

    def set_enabled(self, name: str, enabled: bool) -> None:
        self.tasks()


class Schtasks(Scheduler):
    """Windows scheduled tasks through schtasks, in the root folder under the `llmorch ` prefix."""

    def __init__(self, run: Callable = subprocess.run):
        self.run = run

    def _call(self, *argv: str) -> str:
        try:
            done = self.run(["schtasks", *argv], capture_output=True, text=True, timeout=TIMEOUT_S)
        except (OSError, subprocess.SubprocessError) as exc:
            raise FreezeError(f"schtasks {argv[0]} failed: {type(exc).__name__}") from None
        if done.returncode:
            raise FreezeError(f"schtasks {' '.join(argv[:3])} failed: {(done.stderr or done.stdout or '').strip()[:200]}")
        return done.stdout or ""

    def tasks(self) -> Dict[str, bool]:
        """Task name to enabled, for the root-folder tasks; a task with several triggers lists once, enabled unless every row says Disabled."""
        out: Dict[str, bool] = {}
        for row in csv.reader(io.StringIO(self._call("/Query", "/FO", "CSV", "/NH"))):
            if len(row) < 3 or not row[0].startswith("\\") or "\\" in row[0][1:]:
                continue
            name, off = row[0][1:], row[-1].strip().lower() == "disabled"
            out[name] = out.get(name, False) or not off
        return out

    def set_enabled(self, name: str, enabled: bool) -> None:
        self._call("/Change", "/TN", name, "/ENABLE" if enabled else "/DISABLE")


def default_scheduler() -> Scheduler:
    return Schtasks() if os.name == "nt" else NoScheduler()


def kind_of(name: str) -> Optional[str]:
    """The kind word of an `llmorch <kind> ...` task name, or None for any other task."""
    if not name.startswith(PREFIX):
        return None
    word = name[len(PREFIX):].split(" ", 1)[0]
    return word if word in COMMITTING + WATCHING else None


def task_globs(path: Optional[Path] = None) -> List[str]:
    """The task-name globs from every project's `freeze.tasks` key in the projects file, in file order and without repeats;
    none when the file cannot be read. Any project may name them, with or without a dispatch block."""
    try:
        entries = json.loads(Path(path or projects_path()).read_text(encoding="utf-8"))["projects"]
        found = [g for e in entries.values() if isinstance(e, dict) and isinstance(e.get("freeze"), dict)
                 for g in (e["freeze"].get("tasks") or []) if isinstance(g, str) and g]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []
    return list(dict.fromkeys(found))


def select(names: List[str], everything: bool, globs: Sequence[str] = ()) -> Tuple[List[str], List[str]]:
    """The tasks the freeze disables and the ones it keeps running, each sorted; --all moves the watching tasks into the
    first, and a task whose name matches a `freeze.tasks` glob is always in the first."""
    def listed(n: str) -> bool:
        return any(fnmatch.fnmatchcase(n, g) for g in globs)

    frozen = [n for n in names if kind_of(n) in COMMITTING or listed(n) or (everything and kind_of(n) in WATCHING)]
    kept = [n for n in names if kind_of(n) in WATCHING and n not in frozen]
    return sorted(frozen), sorted(kept)


@dataclass
class Env:
    """What the freeze acts on, each part replaceable: the scheduler, the projects with a dispatch block, how a project's
    config loads, and how a hold command is run for one (the settle and disarm calls it needs)."""
    scheduler: Scheduler
    projects: Callable[[], List[str]]
    load: Callable[[str], Config]
    hold: Callable[[Config, str, str, str, Say], None]
    record: Path
    now: Callable[[], str]
    globs: Callable[[], List[str]] = list


def live_env() -> Env:
    from tasks import dispatch, dispatch_config, dispatch_env

    def load(name: str) -> Config:
        cfg = dispatch_config.load(name)
        dispatch_env.apply(cfg)
        return cfg

    return Env(default_scheduler(), services_install.dispatch_projects, load, dispatch.hold_command,
               records_dir() / FILE, lambda: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), task_globs)


def read_record(env: Env) -> Optional[dict]:
    try:
        rec = json.loads(env.record.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise FreezeError(f"the freeze record {env.record} cannot be read ({type(exc).__name__}): fix or delete it") from None
    if not isinstance(rec, dict) or not isinstance(rec.get("tasks"), dict) or not isinstance(rec.get("holds"), dict):
        raise FreezeError(f"the freeze record {env.record} is not a freeze record: fix or delete it")
    return rec


def _write_record(env: Env, rec: dict) -> None:
    env.record.parent.mkdir(parents=True, exist_ok=True)
    tmp = env.record.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(rec, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, env.record)


def _why(until: str) -> str:
    return f"commit freeze, freeze date {until}: `commit-freeze thaw` lifts it"


def _check_date(until: str) -> str:
    try:
        return date.fromisoformat(until).isoformat()
    except ValueError:
        raise FreezeError(f"--until takes a date as YYYY-MM-DD, not {until!r}") from None


def plan(env: Env, until: str, everything: bool) -> dict:
    """The record a freeze would write: each committing task with whether it is enabled now, and each dispatch
    project's two holds as they stand (a hold entry, or None for none); reads, writes nothing."""
    tasks = env.scheduler.tasks()
    names, kept = select(list(tasks), everything, env.globs())
    holds: Dict[str, dict] = {}
    for project in env.projects():
        try:
            cfg = env.load(project)
        except DispatchError as exc:
            holds[project] = {"skipped": str(exc)}
            continue
        now = dispatch_hold.read(cfg)
        if any(h.get("unread") for h in now.values()):
            holds[project] = {"skipped": now[KINDS[0]]["why"]}
        else:
            holds[project] = {kind: now.get(kind) for kind in KINDS}
    return {"until": _check_date(until), "all": everything, "frozen_at": env.now(),
            "tasks": {n: {"enabled": tasks[n]} for n in names}, "kept": kept, "holds": holds}


def freeze_lines(rec: dict) -> List[str]:
    lines = [f"freeze, freeze date {rec['until']}{' (--all)' if rec['all'] else ''}:"]
    for name, prior in rec["tasks"].items():
        lines.append(f"  task {name}: {'enabled' if prior['enabled'] else 'disabled'} -> disabled")
    lines += [f"  task {name}: stays (--all freezes it)" for name in rec["kept"]]
    for project, prior in rec["holds"].items():
        if "skipped" in prior:
            lines.append(f"  project {project}: skipped, {prior['skipped']}")
            continue
        lines += [f"  hold-{kind} {project}: {'on (' + _brief(prior[kind]) + ')' if prior[kind] else 'none'} -> on" for kind in KINDS]
    return lines


def _brief(hold: dict) -> str:
    return f"since {hold.get('since')}: {' '.join(str(hold.get('why')).split())}"


def thaw_lines(rec: dict) -> List[str]:
    """What thawing this record sets back, one line each."""
    lines = ["thaw restores:"]
    for name, prior in rec["tasks"].items():
        lines.append(f"  task {name}: -> {'enabled' if prior['enabled'] else 'disabled'}")
    for project, prior in rec["holds"].items():
        if "skipped" in prior:
            continue
        for kind in KINDS:
            lines.append(f"  hold-{kind} {project}: -> " + (f"as it was ({_brief(prior[kind])})" if prior[kind] else "off"))
    return lines


def freeze(env: Env, until: str = UNTIL, everything: bool = False, dry_run: bool = False, say: Say = print) -> int:
    if read_record(env) is not None:
        raise FreezeError(f"already frozen (record {env.record}): `commit-freeze thaw` first, so the record keeps the state before the freeze")
    rec = plan(env, until, everything)
    for line in freeze_lines(rec) + thaw_lines(rec):
        say(line)
    if dry_run:
        say(f"dry run: nothing changed, the record would go to {env.record}")
        return 0
    _write_record(env, rec)
    failed: List[str] = []
    for name in rec["tasks"]:
        try:
            env.scheduler.set_enabled(name, False)
        except FreezeError as exc:
            failed.append(f"task {name}: {exc}")
    for project, prior in rec["holds"].items():
        if "skipped" in prior:
            continue
        try:
            cfg = env.load(project)
        except DispatchError as exc:
            failed.append(f"project {project}: {exc}")
            continue
        for kind in KINDS:
            try:
                env.hold(cfg, kind, "on", _why(rec["until"]), say)
            except (DispatchError, OSError) as exc:
                failed.append(f"hold-{kind} {project}: {exc}")
    for line in failed:
        say(f"not frozen: {line}")
    say(f"frozen: record {env.record}" + ("; fix the lines above, then run freeze again after `thaw`" if failed else ""))
    return 1 if failed else 0


def thaw(env: Env, dry_run: bool = False, say: Say = print) -> int:
    rec = read_record(env)
    if rec is None:
        raise FreezeError(f"not frozen: no record at {env.record}")
    for line in thaw_lines(rec):
        say(line)
    if dry_run:
        say("dry run: nothing changed")
        return 0
    failed: List[str] = []
    now = env.scheduler.tasks()
    for name, prior in rec["tasks"].items():
        if name not in now:
            say(f"task {name}: gone since the freeze, skipped")
        elif now[name] != prior["enabled"]:
            try:
                env.scheduler.set_enabled(name, prior["enabled"])
            except FreezeError as exc:
                failed.append(f"task {name}: {exc}")
    for project, prior in rec["holds"].items():
        if "skipped" in prior:
            continue
        try:
            cfg = env.load(project)
        except DispatchError as exc:
            failed.append(f"project {project}: {exc}")
            continue
        for kind in KINDS:
            try:
                if prior[kind]:
                    dispatch_hold.restore(cfg, kind, prior[kind])
                else:
                    env.hold(cfg, kind, "off", "", say)
            except (DispatchError, OSError) as exc:
                failed.append(f"hold-{kind} {project}: {exc}")
    for line in failed:
        say(f"not restored: {line}")
    if failed:
        say(f"record kept at {env.record}: fix the lines above, then run thaw again")
        return 1
    env.record.unlink(missing_ok=True)
    say("thawed: every task and hold is as the record had it; record removed")
    return 0


def status(env: Env, say: Say = print) -> int:
    rec = read_record(env)
    if rec is None:
        say("not frozen")
        return 0
    say(f"frozen since {rec['frozen_at']}, freeze date {rec['until']}, record {env.record}")
    for line in thaw_lines(rec):
        say(line)
    return 0


def command(args, env: Optional[Env] = None, say: Say = print) -> int:
    try:
        env = env or live_env()
        if args.action == "freeze":
            return freeze(env, args.until, args.all, args.dry_run, say)
        if args.action == "thaw":
            return thaw(env, args.dry_run, say)
        return status(env, say)
    except (FreezeError, DispatchError) as exc:
        say(json.dumps({"error": str(exc)}))
        return 1


def add_parser(sub) -> None:
    cf = sub.add_parser("commit-freeze", help="Freeze every automated commit and pull request for all projects, and thaw it later (ADR-0177)")
    cf.add_argument("action", choices=("freeze", "thaw", "status"))
    cf.add_argument("--until", default=UNTIL, help=f"freeze: the freeze date kept in the record and in each hold's reason (default {UNTIL})")
    cf.add_argument("--all", action="store_true", help="freeze: also disable pr-watch, its health check and the webhook")
    cf.add_argument("--dry-run", action="store_true", help="print the freeze and the thaw that restores it, change nothing")
