"""The session-start check: where this checkout stands, stale claims in the project's notes, a smoke run and the health verdict, no model (ADR-0122)."""

import json
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from agent_tools import build_lock, health, health_digest, health_report, owner, review, start_notes
from agent_tools.health import FAIL, OK, WARN, Problem
from tasks import github_host, pipe_inbox, profile_pin
from tasks.board import records_dir
from tasks.projects import ProjectError, load_project, projects_path

CONFIG_FILE = ".agent_tools/start.json"
KEYS = {"notes": str, "section": str, "smoke": list, "smoke_seconds": (int, float), "trunk": str,
        "branch_prefixes": list, "max_bytes": int, "health_project": str, "github": str}
SMOKE_SECONDS = 60
FETCH_SECONDS = 30
TAIL_LINES = 15


class StartError(Exception):
    """The repository or the config cannot be used; the message names the fix."""


@dataclass
class Where:
    cwd: str
    root: str
    main_checkout: str
    linked: bool
    branch: str
    head: str
    trunk: str
    trunk_sha: str
    ahead: int
    behind: int
    changed: int
    untracked: int


@dataclass
class Smoke:
    command: list
    code: Optional[int]
    seconds: float
    tail: str


@dataclass
class Report:
    project: str
    now: datetime
    where: Where
    notes: str = ""
    checked: Optional[start_notes.Checked] = None
    stale: list = field(default_factory=list)
    smoke: Optional[Smoke] = None
    health: Optional[dict] = None
    health_more: list = field(default_factory=list)
    problems: list = field(default_factory=list)

    @property
    def verdict(self) -> str:
        levels = {p.level for p in self.problems}
        return FAIL if FAIL in levels else WARN if WARN in levels else OK

    @property
    def code(self) -> int:
        return {OK: 0, WARN: 1, FAIL: 2}[self.verdict]


def _git(cwd: Path, *args: str, timeout: Optional[float] = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", "--no-optional-locks", "-C", str(cwd), *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", check=False, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(args, 1, "", str(exc))


def _out(cwd: Path, *args: str) -> str:
    done = _git(cwd, *args)
    return done.stdout.strip() if done.returncode == 0 else ""


def validate(block, name: str) -> dict:
    """The start block checked; raises StartError naming the key to fix."""
    if not isinstance(block, dict):
        raise StartError(f"{name}: start is an object ({', '.join(KEYS)})")
    for key, value in block.items():
        if key not in KEYS:
            raise StartError(f"{name}: start has {key}; it takes {', '.join(KEYS)}")
        number = KEYS[key] in ((int, float), int)
        good = isinstance(value, KEYS[key]) and not isinstance(value, bool)
        if good and number:
            good = value > 0
        elif good:
            good = bool(value) and (all(isinstance(v, str) and v for v in value) if isinstance(value, list) else True)
        if not good:
            what = "a whole number of bytes above 0" if KEYS[key] is int else "a number above 0" if number else "a list of non-empty strings" if KEYS[key] is list else "a non-empty string"
            raise StartError(f"{name}: start.{key} is {what}")
    if "notes" in block and "section" not in block:
        raise StartError(f"{name}: start.notes needs start.section, the heading to read")
    return block


def _project(root: Path, name: Optional[str]):
    """The named project, else the projects.json entry whose root is this repository, else None."""
    if name:
        try:
            return review.project(name)
        except review.ReviewError as exc:
            raise StartError(str(exc)) from None
    path = projects_path()
    try:
        entries = json.loads(profile_pin.read_path(path).read_text(encoding="utf-8")).get("projects", {}) if path.is_file() else {}
        for entry_name, entry in entries.items():
            if isinstance(entry, dict) and entry.get("root") and Path(entry["root"]).resolve() == root.resolve():
                return load_project(entry_name)
    except (OSError, ValueError, ProjectError):
        return None
    return None


def config(root: Path, proj) -> dict:
    """The start block: the project's lanes.json start section, else .agent_tools/start.json in the worktree or else the main checkout (it is git-ignored)."""
    if proj is not None and proj.profile is not None and (proj.profile / "lanes.json").is_file():
        path = proj.profile / "lanes.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StartError(f"{path.name}: {exc}") from None
        if isinstance(data, dict) and "start" in data:
            return validate(data["start"], path.name)
    path = next((r / CONFIG_FILE for r in (root, _main_checkout(root)) if (r / CONFIG_FILE).is_file()), None)
    if path is None:
        return {}
    try:
        return validate(json.loads(path.read_text(encoding="utf-8")), CONFIG_FILE)
    except (OSError, ValueError) as exc:
        raise StartError(f"{CONFIG_FILE}: {exc}") from None


def _main_checkout(root: Path) -> Path:
    listed = _out(root, "worktree", "list", "--porcelain").splitlines()
    return Path(listed[0].removeprefix("worktree ")) if listed else root


def _trunk(root: Path, cfg: dict) -> str:
    if cfg.get("trunk"):
        return cfg["trunk"]
    head = _out(root, "symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD")
    return head or "origin/main"


def where(cwd: Path, cfg: Optional[dict] = None) -> Where:
    """The checkout's place and state; raises StartError outside a git repository."""
    top = _out(cwd, "rev-parse", "--show-toplevel")
    if not top:
        raise StartError(f"{cwd} is not in a git repository: cd into the repository or its worktree")
    root = Path(top)
    trunk = _trunk(root, cfg or {})
    first = str(_main_checkout(root))
    branch = _out(root, "symbolic-ref", "--short", "-q", "HEAD") or "(detached)"
    trunk_sha = _out(root, "rev-parse", "--short=12", "--verify", "-q", f"{trunk}^{{commit}}")
    counts = _out(root, "rev-list", "--left-right", "--count", f"{trunk}...HEAD").split() if trunk_sha else []
    status = _out(root, "status", "--porcelain").splitlines()
    untracked = sum(1 for line in status if line.startswith("??"))
    return Where(str(cwd), top, first, Path(first).resolve() != root.resolve(), branch,
                 _out(root, "rev-parse", "--short=12", "HEAD"), trunk, trunk_sha,
                 int(counts[1]) if counts else 0, int(counts[0]) if counts else 0, len(status) - untracked, untracked)


def smoke(root: Path, command: list, seconds: float) -> Smoke:
    """The smoke command run in the root; code None when it outlasted its seconds."""
    argv = [sys.executable if command[0] in ("python", "python3") else command[0], *command[1:]]
    began = time.monotonic()
    try:
        done = subprocess.run(argv, cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              check=False, timeout=seconds)
        text, code = (done.stdout or "") + (done.stderr or ""), done.returncode
    except subprocess.TimeoutExpired as exc:
        text, code = "".join(x.decode("utf-8", "replace") if isinstance(x, bytes) else (x or "") for x in (exc.stdout, exc.stderr)), None
    except OSError as exc:
        text, code = str(exc), 127
    tail = "\n".join(text.strip().splitlines()[-TAIL_LINES:])
    return Smoke(command, code, round(time.monotonic() - began, 1), tail)


def _health(name: str, run: Callable) -> tuple:
    try:
        report = health_report.analyze(run(name, records_dir()))
    except (ProjectError, OSError, ValueError, KeyError) as exc:
        return {"project": name, "verdict": None, "problems": 0, "error": str(exc)}, [
            Problem(WARN, "health", f"health of {name} could not be read: {exc}", "python -m agent_tools start --health", "fix the project's entry or its records")]
    n = len(report.problems)
    row = {"project": name, "verdict": report.verdict, "problems": n}
    found = [Problem(WARN, "health", f"{name} {report.verdict}: {n} problem{'' if n == 1 else 's'} in the review loop", "python -m agent_tools start --health",
                     f"python -m agent_tools start --health --project {name}, then each problem's fix")] if report.verdict != OK else []
    return row, found


def _health_reader() -> Callable:
    """health.build with the disabled scheduled tasks, listed on the first read and not again."""
    seen: list = []

    def read(name: str, records: Path):
        if not seen:
            seen.append(health_digest.disabled_tasks())
        return health.build(name, records, disabled=seen[0])
    return read


def ci_line_projects() -> list:
    """The projects whose notify entry has ci_line on: each one's webhook must run for its CI lines to arrive (ADR-0134)."""
    try:
        path = Path(projects_path())
        return [n for n in json.loads(profile_pin.read_path(path).read_text(encoding="utf-8"))["projects"]
                if (pipe_inbox.notify_entry(path, n) or {}).get("ci_line") is True]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def build(cwd: Path, name: Optional[str] = None, fetch: bool = True, now: Optional[datetime] = None,
          gh: Callable = subprocess.run, run_health: Optional[Callable] = None) -> Report:
    """The start report; raises StartError for no repository, a bad config or an unknown project. `run_health(name, records)`
    reads a project's health, by default with the disabled scheduled tasks read once, as `start --health` reads them."""
    run_health = run_health or _health_reader()
    root_guess = _out(cwd, "rev-parse", "--show-toplevel")
    if not root_guess:
        raise StartError(f"{cwd} is not in a git repository: cd into the repository or its worktree")
    root = Path(root_guess)
    proj = _project(root, name)
    cfg = config(root, proj)
    problems = []
    if not cfg:
        problems.append(Problem(WARN, "config", f"no start config for {root.name}", CONFIG_FILE,
                                "copy .agent_tools/start.example.json to .agent_tools/start.json and edit it"))
    if fetch:
        fetched = _git(root, "fetch", "--quiet", "origin", timeout=FETCH_SECONDS)
        if fetched.returncode != 0:
            problems.append(Problem(WARN, "fetch", "git fetch origin failed; the trunk and the claims may be stale", "git fetch origin",
                                    "check the network and the remote, or pass --no-fetch"))
    place = where(cwd, cfg=cfg)
    report = Report(proj.name if proj else root.name, (now or datetime.now()).astimezone(), place, problems=problems)
    if not place.trunk_sha:
        problems.append(Problem(WARN, "trunk", f"no ref {place.trunk}", "git branch -r", "git fetch origin, or set start.trunk in the config"))
    _notes(report, (root, Path(place.main_checkout)), cfg, proj, place.trunk if place.trunk_sha else "HEAD", gh)
    if cfg.get("smoke"):
        report.smoke = smoke(root, cfg["smoke"], cfg.get("smoke_seconds", SMOKE_SECONDS))
        if report.smoke.code != 0:
            why = f"over {cfg.get('smoke_seconds', SMOKE_SECONDS):g} s" if report.smoke.code is None else f"exit {report.smoke.code}"
            problems.append(Problem(FAIL, "smoke", f"{' '.join(cfg['smoke'])}: {why}", " ".join(cfg["smoke"]), "run it and fix the failure before new work"))
    target = (name and proj and proj.name) or cfg.get("health_project") or (proj.name if proj else None)
    if target:
        report.health, found = _health(target, run_health)
        problems += found
    for other in (n for n in ci_line_projects() if n != target):
        row, found = _health(other, run_health)
        report.health_more.append(row)
        problems += found
    return report


def _notes(report: Report, roots: tuple, cfg: dict, proj, trunk: str, gh: Callable) -> None:
    """Check the notes file, read from the worktree or else the main checkout: a local notes file lives only there."""
    root = roots[0]
    if "notes" not in cfg:
        return
    report.notes = f"{cfg['notes']} \"{cfg['section']}\""
    path = next((r / cfg["notes"] for r in roots if (r / cfg["notes"]).is_file()), root / cfg["notes"])
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        report.problems.append(Problem(WARN, "notes", f"{cfg['notes']} cannot be read: {exc.strerror or exc}", cfg["notes"], "create it, or fix start.notes"))
        return
    body = start_notes.section(text, cfg["section"])
    if body is None:
        report.problems.append(Problem(WARN, "notes", f"{cfg['notes']} has no section starting {cfg['section']!r}", cfg["notes"],
                                       "add the section, or fix start.section"))
        return
    states = None
    try:
        states = start_notes.pulls(cfg.get("github") or (proj.github if proj else None), root, gh,
                                  proj.github_host if proj else github_host.DEFAULT_HOST)
    except (OSError, ValueError) as exc:
        report.problems.append(Problem(WARN, "pulls", f"pull request claims not checked: {exc}", "gh auth status", "log in to gh, or ignore"))
    prefixes = tuple(cfg.get("branch_prefixes", start_notes.PREFIXES))
    report.stale, report.checked = start_notes.check(body, root, trunk, states, prefixes, cfg.get("max_bytes"))
    report.problems += [Problem(WARN, f"notes {s.kind}", f"{s.claim}: {s.why}", cfg["notes"], s.fix) for s in report.stale]


def describe(report: Report) -> list:
    """The report's lines; none when every part is OK, so a clean start adds nothing to a session's context."""
    if report.verdict == OK:
        return []
    w = report.where
    kind = f"linked worktree of {w.main_checkout}" if w.linked else "main checkout"
    trunk = f"{w.trunk} {w.trunk_sha}, {w.ahead} ahead {w.behind} behind" if w.trunk_sha else f"{w.trunk} missing"
    lines = [f"start {report.project} {report.now.strftime('%Y-%m-%d %H:%M %z')}",
             f"where: {w.cwd} | repo {w.root} ({kind}) | {w.branch} at {w.head} | {trunk} | {w.changed} changed, {w.untracked} untracked"]
    c = report.checked
    if report.notes and c is not None:
        extra = f"; {c.unchecked} PR numbers not in the last {start_notes.PULLS}" if c.unchecked else ""
        lines.append(f"notes {report.notes}: checked {c.shas} shas, {c.branches} branches, {c.pulls} PRs, {c.paths} paths; "
                     f"{len(report.stale)} stale{extra}" + (f"; {c.note}" if c.note else ""))
    s = report.smoke
    if s:
        result = "ok" if s.code == 0 else "timed out" if s.code is None else f"FAIL exit {s.code}"
        lines.append(f"smoke: {result} in {s.seconds:g} s ({' '.join(s.command)})")
        lines += [f"  {t}" for t in s.tail.splitlines()] if s.code != 0 else []
    lines += [f"health {h['project']}: " + (f"{h['verdict']}, {h['problems']} problems" if h.get("verdict") else f"not read ({h['error']})")
              for h in ([report.health] if report.health else []) + report.health_more]
    lines += [f"{p.level} {p.where}: {p.text} | look: {p.file} | fix: {p.fix}" for p in report.problems]
    n = len(report.problems)
    lines.append(f"{report.verdict}: {n} problem{'' if n == 1 else 's'}")
    return lines


def as_json(report: Report) -> dict:
    return {"project": report.project, "time": report.now.isoformat(), "verdict": report.verdict, "where": report.where.__dict__,
            "notes": {"file": report.notes, **(report.checked.__dict__ if report.checked else {}), "stale": [s.__dict__ for s in report.stale]}
            if report.notes else None,
            "smoke": report.smoke.__dict__ if report.smoke else None, "health": report.health, "health_more": report.health_more,
            "problems": [p.__dict__ for p in report.problems]}


@dataclass
class Owned:
    """What the dispatcher and the run queue of every project have a record of, each path in build_lock.normal's spelling:
    the job records' worktrees, those worktrees' scratch folders, the state folders' runtime folders, the snapshots job
    records name and the run-queue records' paths (their cwd and each word of their cmd)."""
    jobs: set = field(default_factory=set)
    scratch: set = field(default_factory=set)
    runtimes: set = field(default_factory=set)
    snapshots: set = field(default_factory=set)
    queued: set = field(default_factory=set)
    branches: set = field(default_factory=set)


def job_branch(rec: dict) -> str:
    """The branch a job record keeps out of the pause check, or "": a job with a pull request that is not settled, open or
    merged, or a job with no pull request that is still live (an open state or blocked). A job that ended with no pull
    request (failed, lost, stopped, unfinished, settled), one whose pull request was closed or dropped, and a record that
    cannot be read keep the branch named; `done` is a pull request a person made ready, so it counts as open."""
    from tasks import dispatch_state

    branch, state = rec.get("branch"), rec.get("state")
    if not isinstance(branch, str) or not branch or not isinstance(state, str) or state == "unreadable":
        return ""
    if not rec.get("pr"):
        return branch if state in (*dispatch_state.OPEN_STATES, "blocked") else ""
    return branch if state not in dispatch_state.SETTLED or state in ("merged", "done") else ""


def _newest_per_branch(recs: list) -> list:
    """The newest record (dispatch_state.newest) of each branch: a round an answer or a fix round followed is not the
    branch's state, so an answered question or a blocked round does not hide a branch whose newest round was dropped."""
    from tasks import dispatch_state

    found: dict = {}
    for rec in recs:
        branch = rec.get("branch")
        if isinstance(branch, str) and branch and (branch not in found
                                                  or dispatch_state.newest(rec) >= dispatch_state.newest(found[branch])):
            found[branch] = rec
    return list(found.values())


def _under(path: str, folder: str) -> bool:
    return path.startswith(folder.rstrip("/") + "/")


def left_out(tree: owner.Tree, own: Owned) -> str:
    """The kind of dispatcher tree the worktree is, so the pause check leaves it out, or "" when nothing records it: a job
    record's worktree, a worktree in such a worktree's scratch folder (a parent check), a runtime snapshot (in a state
    folder's runtime/ with its marker, or named by a job record), or a detached, locked worktree a run-queue record names."""
    path = build_lock.normal(tree.path)
    if path in own.jobs:
        return "job"
    if any(_under(path, folder) for folder in own.scratch):
        return "scratch"
    if path in own.snapshots or (build_lock.normal(str(Path(tree.path).parent)) in own.runtimes
                                 and (Path(tree.path) / profile_pin.MARKER).is_file()):
        return "runtime"
    if tree.branch is None and tree.locked is not None and any(w == path or _under(w, path) for w in own.queued):
        return "run-queue"
    return ""


def _queue_words(rec: dict) -> set:
    words = [str(rec.get("cwd") or ""), *str(rec.get("cmd") or "").split()]
    return {build_lock.normal(w.strip("\"'")) for w in words if w.strip("\"'")}


def dispatcher_records(project: Optional[str] = None) -> Owned:
    """Owned read from every project of the projects file with a dispatch block and from every project's run-queue
    records; a project or a record that cannot be read adds nothing, so its trees stay named. Branches come only from the
    job records of `project` (every job branch is dispatch/<item>, so another project's would hide this one's)."""
    from tasks import dispatch_config, dispatch_runtime, dispatch_state, scratch_run

    own, path = Owned(), Path(projects_path())
    try:
        names = list(json.loads(profile_pin.read_path(path).read_text(encoding="utf-8"))["projects"])
    except (OSError, ValueError, KeyError, TypeError):
        names = []
    for name in names:
        try:
            cfg = dispatch_config.load(name, path)
            recs = dispatch_state.read_all(cfg.state_dir)
        except (dispatch_config.DispatchError, OSError):
            continue
        own.runtimes.add(build_lock.normal(str(cfg.state_dir / dispatch_runtime.FOLDER)))
        if name == project:
            own.branches |= {job_branch(rec) for rec in _newest_per_branch(recs)} - {""}
        for rec in recs:
            for tree in (rec.get("worktree"), rec.get("prev_worktree")):
                if isinstance(tree, str) and tree:
                    own.jobs.add(build_lock.normal(tree))
                    own.scratch.add(build_lock.normal(str(scratch_run.folder(Path(tree)))))
            if isinstance(rec.get("runtime"), str) and rec["runtime"]:
                own.snapshots.add(build_lock.normal(rec["runtime"]))
    queue_dir = records_dir() / "run_queue"
    for record in sorted(queue_dir.glob("*/*.json")) if queue_dir.is_dir() else []:
        try:
            rec = json.loads(record.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and "cmd" in rec:
            own.queued |= _queue_words(rec)
    return own


@dataclass
class Pause:
    lines: list
    left_out: int = 0
    left_branches: int = 0


def pause(cwd: Path, name: Optional[str] = None, fetch: bool = True) -> list:
    """One line per open worktree or unlanded branch the notes section does not name, a worktree the dispatcher or the run
    queue has a record of left out (pause_check); raises StartError without a notes config."""
    return pause_check(cwd, name, fetch).lines


def pause_check(cwd: Path, name: Optional[str] = None, fetch: bool = True) -> Pause:
    """The pause lines and how many unnamed worktrees (left_out) and branches (left_branches) were left out as the dispatcher's
    or the run queue's own: they come and go with each job, so no notes could name them."""
    root_guess = _out(cwd, "rev-parse", "--show-toplevel")
    if not root_guess:
        raise StartError(f"{cwd} is not in a git repository: cd into the repository or its worktree")
    root = Path(root_guess)
    proj = _project(root, name)
    cfg = config(root, proj)
    if "notes" not in cfg:
        raise StartError("no start.notes in the start config: set start.notes and start.section so there are notes to check")
    if fetch:
        _git(root, "fetch", "--quiet", "origin", timeout=FETCH_SECONDS)
    trunk = _trunk(root, cfg)
    main = Path(_main_checkout(root))
    path = next((r / cfg["notes"] for r in (root, main) if (r / cfg["notes"]).is_file()), root / cfg["notes"])
    try:
        body = start_notes.section(path.read_text(encoding="utf-8"), cfg["section"])
    except OSError as exc:
        raise StartError(f"{cfg['notes']} cannot be read: {exc.strerror or exc}") from None
    if body is None:
        raise StartError(f"{cfg['notes']} has no section starting {cfg['section']!r}: add it, or fix start.section")
    missing = start_notes.unnamed(body, root, trunk)
    trees = {build_lock.normal(t.path): t for t in owner.parse_trees(_out(root, "worktree", "list", "--porcelain"))}
    own = dispatcher_records(proj.name if proj is not None else None) if missing else Owned()
    kept = [s for s in missing if not (s.kind == "worktree" and (tree := trees.get(build_lock.normal(s.claim))) is not None
                                       and left_out(tree, own)) and not (s.kind == "branch" and s.claim in own.branches)]
    dropped = [s for s in missing if s not in kept]
    return Pause([f"{s.kind} {s.claim}: {s.why} | fix: {s.fix}" for s in kept],
                 sum(s.kind == "worktree" for s in dropped), sum(s.kind == "branch" for s in dropped))
