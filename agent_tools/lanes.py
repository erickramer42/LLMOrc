"""Every lane's worktree state through lane_status, plus uncommitted changes, the newest log and one gh pr list, read only (ADR-0079)."""

import json
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from agent_tools import bounded, lane_config, lane_status, owner
from agent_tools.logtext import shorten
from tasks import github_host

MAX_PULLS = 100
WORKERS = 8
TASK_CHARS = 70
ACTIVE_SECS = 600
QUIET_HOURS = 3
LOGS_SHOWN = 3
NO_ROW = "(no row)"
KEY_CHARS = re.compile(r"[^A-Za-z0-9.-]")
PASSED = {"SUCCESS", "NEUTRAL", "SKIPPED"}
FAILING = {"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"}


@dataclass
class Row:
    status: lane_status.Status
    changes: int | None = None
    queued: int | None = None
    log_dir: str = ""
    logs: list = field(default_factory=list)
    pr: dict | None = None
    primary: bool = True


@dataclass
class Lanes:
    project: str
    rows: list[Row] = field(default_factory=list)
    table: int = 0
    unnamed: int = 0
    hidden: int = 0
    lock: str = ""
    waiting: list[str] = field(default_factory=list)
    pulls: int | None = None
    pulls_note: str = ""
    seconds: float = 0.0


def open_pulls(github: str, run=None, host: str = github_host.DEFAULT_HOST) -> list[dict]:
    """Every open pull request's number, head branch and check rollup, in one gh pr list call."""
    args = ["gh", "pr", "list", "--repo", github, "--state", "open", "--limit", str(MAX_PULLS),
            "--json", "number,headRefName,statusCheckRollup"]
    try:
        out = (run or bounded.run)(args, capture_output=True, check=False, timeout=bounded.GH_SECS,
                                   **github_host.gh_kwargs(host))
    except subprocess.TimeoutExpired:
        raise owner.OwnerError(bounded.gave_no_answer("gh pr list", bounded.GH_SECS, "gh")) from None
    except OSError as exc:
        raise owner.OwnerError(f"gh could not run: {exc}") from None
    if out.returncode != 0:
        detail = (out.stderr or b"").decode("utf-8", "replace").strip()
        raise owner.OwnerError(f"gh pr list failed: {detail[:300] or out.returncode}")
    return json.loads(out.stdout.decode("utf-8") or "[]")


def ci(pull: dict) -> str:
    """The head's checks as failing, pending and total; a check in no known state counts as pending, never passed."""
    checks = pull.get("statusCheckRollup") or []
    if not checks:
        return "no checks"
    failing = pending = 0
    for check in checks:
        state = str(check.get("conclusion") or check.get("state") or "").upper()
        running = str(check.get("status") or "COMPLETED").upper() != "COMPLETED"
        if state in FAILING and not running:
            failing += 1
        elif running or state not in PASSED:
            pending += 1
    parts = [f"{failing} failing"] * bool(failing) + [f"{pending} pending"] * bool(pending)
    return f"{', '.join(parts)} of {len(checks)}" if parts else f"{len(checks)} passed"


def changes(path: str, run=None) -> int | None:
    code, out = lane_status._git(path, ["status", "--porcelain"], run)
    return len(out.splitlines()) if code == 0 else None


def recent_logs(folder: Path | None, now: float) -> list[tuple[str, float]]:
    """The .log files in the worktree's log folder or one folder below it written in the last ACTIVE_SECS,
    newest first, else the newest one; names are relative to the folder."""
    if folder is None:
        return []
    found = []
    for path in [*folder.glob("*.log"), *folder.glob("*/*.log")]:
        try:
            found.append((path.stat().st_mtime, path.relative_to(folder).as_posix()))
        except (OSError, ValueError):
            continue
    found.sort(reverse=True)
    recent = [(name, when) for when, name in found if now - when <= ACTIVE_SECS]
    return recent or [(name, when) for when, name in found[:1]]


def _pull_of(status: lane_status.Status, by_branch: dict, by_number: dict, primary: bool = True) -> dict | None:
    """The open pull request on the worktree's branch, else, for the row's own match, the first one the row names."""
    if status.tree and status.tree.branch in by_branch:
        return by_branch[status.tree.branch]
    if not primary:
        return None
    for number in lane_status.PR_REF.findall(status.task):
        if int(number) in by_number:
            return by_number[int(number)]
    return None


def _detail(proj, row: Row, run, now: float, is_alive, refs, halted: threading.Event) -> Row:
    if row.status.tree is None or halted.is_set():
        return row
    path = row.status.tree.path
    try:
        lane_status.fill(proj, row.status, run, now, is_alive, refs, name_lock=False)
        row.changes = changes(path, run)
    except lane_status.LaneStatusError:
        halted.set()
        raise
    row.queued = lane_status.place(lane_status.verify_dir(proj), path, is_alive)
    folder = lane_status.configured_dir(proj, "log_dir", KEY_CHARS.sub("_", path))
    row.log_dir = folder.as_posix() if folder else ""
    row.logs = recent_logs(folder, now)
    return row


def _groups(proj, table, trees, branch_of, run, top) -> tuple[list[list[Row]], list[Row]]:
    """Each Sessions row with its worktrees (lane_status.holdings) and those stacked on its own, then the
    worktrees no lane holds."""
    marks = lane_status.lane_marks(trees)
    held = lane_status.holdings(table, trees, marks, branch_of)
    groups = []
    for key, text in table:
        status = lane_status.holding(key, text, held[key])
        groups.append([Row(status)] + [Row(s, primary=False) for s in status.stacked])
    taken = {t.path for got in held.values() for t, _, _ in got}
    spare = [t for t in trees[1:] if not t.prunable and t.path not in taken]
    for group in groups:
        base = group[0].status
        if base.tree is None or top is None:
            continue
        for tree in lane_status.stacked(proj.root, base.tree, [t for t in spare if t.path not in marks], run, top):
            group.append(Row(lane_status.Status(base.lane, base.task, tree=tree, how=lane_status.on(base.tree)),
                             primary=False))
            spare.remove(tree)
    return groups, [Row(lane_status.Status(NO_ROW, "", tree=t, how="worktree list")) for t in spare]


def busy(row: Row, now: float, hours: float, trunk: str = "") -> bool:
    """A job running (a verify slot or queue place, a precheck, a fresh log), uncommitted work, commits ahead of
    an upstream other than the trunk, unread changes, or a commit in the last `hours`."""
    status = row.status
    return (status.verify not in ("verify: none", "") and not status.verify.startswith("verify: not configured")
            or status.precheck.startswith("precheck: running") or row.changes != 0 or bool(status.ahead) and status.upstream != trunk
            or any(now - when <= ACTIVE_SECS for _, when in row.logs)
            or status.committed is None or now - status.committed <= hours * 3600)


def read(proj, run=None, pulls=None, now: float | None = None, is_alive=lane_status.alive,
         show_all: bool = False) -> Lanes:
    """Each Sessions row and its worktrees (newest commit first), then each worktree no lane holds (newest commit
    first; only the busy ones unless show_all), with the open pull requests."""
    started = time.monotonic()
    now = time.time() if now is None else now
    answer = Lanes(proj.name)
    _, table = lane_status.table(proj)
    answer.table = len(table)
    trees = owner.parse_trees(owner.git_read(proj.root, ("worktree", "list", "--porcelain"), run))
    try:
        found = (pulls or (lambda: open_pulls(proj.github, run, proj.github_host)))()
        answer.pulls = len(found)
    except (owner.OwnerError, ValueError, TypeError) as exc:
        found, answer.pulls_note = [], str(exc)
    by_number = {p["number"]: p for p in found}
    by_branch = {p["headRefName"]: p for p in found}
    trunk = lane_status.trunk(proj.root, run)
    groups, spare = _groups(proj, table, trees, {n: p["headRefName"] for n, p in by_number.items()}.get, run, trunk)
    refs = lane_status.read_refs(proj.root, run)
    halted = threading.Event()
    with ThreadPoolExecutor(WORKERS) as pool:
        list(pool.map(lambda r: _detail(proj, r, run, now, is_alive, refs, halted),
                      [r for g in groups for r in g] + spare))
    answer.unnamed = len(spare)
    hours = float(lane_config.status(proj).get("quiet_hours", QUIET_HOURS))
    top = lane_status.trunk_name(proj.root, run, trunk)
    shown = spare if show_all else [r for r in spare if busy(r, now, hours, top)]
    answer.hidden = len(spare) - len(shown)
    answer.rows = [r for g in groups for r in _newest(g)] + _newest(shown)
    for row in answer.rows:
        row.pr = _pull_of(row.status, by_branch, by_number, row.primary)
    vdir = lane_status.verify_dir(proj)
    answer.waiting = lane_status.waiting(vdir, is_alive, now)
    answer.lock = lane_status.lock_line(vdir, now)
    answer.seconds = time.monotonic() - started
    return answer


def _newest(rows: list[Row]) -> list[Row]:
    return sorted(rows, key=lambda r: -(r.status.committed or 0))


def header(answer: Lanes) -> str:
    pulls = (f"{answer.pulls} open pull requests" if answer.pulls is not None
             else f"pull requests not read ({shorten(answer.pulls_note, 120)})")
    blank = sum(not t for t in answer.waiting)
    queue = f"verify queue {len(answer.waiting)}" + (f" ({blank} naming no tree)" if blank else "")
    return (f"lanes of {answer.project}: {answer.table} rows, {answer.unnamed} worktrees no lane holds, "
            f"newest commit first; ahead and behind as of the last fetch; {answer.lock}; {queue}; {pulls}; "
            f"read in {answer.seconds:.1f}s")


def _pr_text(pull: dict | None) -> str:
    return f"#{pull['number']} CI {ci(pull)}" if pull else "no pull request"


def line(row: Row, now: float | None = None) -> str:
    status = row.status
    if status.tree is None:
        return f"{status.lane}: no worktree | {_pr_text(row.pr)} | task: {shorten(status.task, TASK_CHARS)}"
    now = time.time() if now is None else now
    tree = status.tree
    committed = (f"last commit {lane_status.age(now - status.committed)} ago" if status.committed is not None
                 else "last commit unread")
    edits = "changes unread" if row.changes is None else (f"{row.changes} uncommitted" if row.changes else "clean")
    shown = [f"{name} {lane_status.age(now - when)} ago" for name, when in row.logs[:LOGS_SHOWN]]
    more = f" +{len(row.logs) - LOGS_SHOWN} more" if len(row.logs) > LOGS_SHOWN else ""
    log = f"logs in {row.log_dir}: {', '.join(shown)}{more}" if row.logs else "no log"
    how = f" ({status.how})" if status.how.startswith("stacked") or status.how == lane_status.BY_FILE else ""
    return (f"{status.lane}: {tree.branch or 'detached'}@{tree.head[:8]} in {status.shown_path}{how} | {committed} | "
            f"{lane_status.pushed(status)} | {edits} | {status.verify} | {log} | {status.precheck} | "
            f"{_pr_text(row.pr)}")


def once(rows: list[Row], now: float | None = None) -> list[str]:
    """Each row's line, a worktree already shown by an earlier row named there instead of repeated."""
    seen: dict = {}
    out = []
    for row in rows:
        tree = row.status.tree
        if tree is not None and tree.path in seen:
            out.append(f"{row.status.lane}: same worktree as {seen[tree.path]} | task: {shorten(row.status.task, TASK_CHARS)}")
            continue
        if tree is not None:
            seen[tree.path] = row.status.lane
        out.append(line(row, now))
    return out


def describe(answer: Lanes, now: float | None = None) -> list[str]:
    hidden = [f"{answer.hidden} quiet worktrees hidden (--all)"] if answer.hidden else []
    return [header(answer)] + once(answer.rows, now) + hidden


def as_json(answer: Lanes, now: float | None = None) -> dict:
    lanes = []
    for row in answer.rows:
        entry = lane_status.as_json(row.status, now) | {"line": line(row, now)}
        entry.pop("stacked")
        lanes.append(entry | {"uncommitted": row.changes, "queue_place": row.queued, "log_dir": row.log_dir or None,
                              "logs": [{"name": n, "unix": w} for n, w in row.logs],
                              "pr": row.pr["number"] if row.pr else None, "ci": ci(row.pr) if row.pr else None})
    return {"project": answer.project, "as_of": "the last fetch", "unnamed": answer.unnamed,
            "hidden": answer.hidden, "test_lock": answer.lock,
            "verify_queue": answer.waiting, "open_pulls": answer.pulls, "pulls_note": answer.pulls_note or None,
            "seconds": round(answer.seconds, 2), "lanes": lanes, "digest": describe(answer, now)}
