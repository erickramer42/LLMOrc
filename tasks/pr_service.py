"""pr-watch as a scheduled job (ADR-0013): one locked pass, a rotating log and a health file."""

import faulthandler
import json
import os
import re
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterator, List, NamedTuple, Optional

from agent_tools import schedule_os
from tasks import github_host, pool_budget, pool_live, pr_actions, pr_notify, pr_review, pr_stale, pr_watch
from tasks.board import OPEN, POSTED_BY_PR, Board, TaskError
from tasks.board import _now as board_now
from tasks.pr_github import JOB_VAR, TOKEN_VAR, GitHub
from tasks.projects import ProjectError

if os.name == "nt":
    import winreg

LOG_BYTES = 1_000_000
LOG_KEEP = 5
STALE_MINUTES = 20
STACKS_AFTER_S = 900.0
ERRORS_IN_A_ROW = 3
EXPIRY_DAYS = 7
SETTLE_RETRIES_IN_A_ROW = 6
SETTLE_RETRY = "roadmap settle: retry next pass:"
OK, ERROR, TOKEN_MISSING, TOKEN_REJECTED = "ok", "error", "token_missing", "token_rejected"
REJECTED = re.compile(r"HTTP 40[13]\b")
TOKEN_SHAPES = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})")
ACTED = re.compile(r"^(?:#\d+ (?:posted|reapproved|submitted):|removed )|\(withdrew ")
MACHINE_ENV = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"


class Busy(TaskError):
    """Another pass holds the project's lock."""


class Paths(NamedTuple):
    lock: Path
    log: Path
    health: Path
    stacks: Path


def paths(board: Board, project: str) -> Paths:
    folder = board.dir.parent / "pr_watch"
    return Paths(folder / f"{project}.lock", folder / f"{project}.log",
                 folder / f"{project}.health.json", folder / f"{project}.stacks.txt")


@contextmanager
def stacks_after(path: Path, seconds: float) -> Iterator[None]:
    """Appends every thread's stack to the file each `seconds` the block runs past,
    so a pass that hangs names the call it waits in (ADR-0106)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        faulthandler.dump_traceback_later(seconds, repeat=True, file=handle)
        try:
            yield
        finally:
            faulthandler.cancel_dump_traceback_later()


@contextmanager
def lock(path: Path) -> Iterator[None]:
    """Holds an operating-system lock on the file for one pass; the system frees
    it when the process ends, so a crashed pass never blocks the next."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as handle:
        try:
            _lock(handle, True)
        except OSError:
            raise Busy(f"another pass holds {path.name}") from None
        try:
            yield
        finally:
            _lock(handle, False)


_lock = pool_live.flock


def in_job() -> bool:
    """Whether this process runs under a dispatcher job, whose environment names its deny file."""
    return bool(os.environ.get(JOB_VAR, "").strip())


def token(host: str = github_host.DEFAULT_HOST) -> str:
    """The review account's token for the host (github_host.token_var: LLMORC_GH_TOKEN for the default host, LLMORC_GH_TOKEN_<HOST>
    for another), never another host's. From this process's environment; else on Windows from the
    stored user environment, then the machine's, where setx puts it, and off
    Windows from the env file a job register stores (schedule_os.ENV_FILE). Inside a
    dispatcher job, none from anywhere: the review account only reviews."""
    if in_job():
        return ""
    var = github_host.token_var(host)
    value = os.environ.get(var, "").strip()
    if value:
        return value
    if os.name != "nt":
        return schedule_os.stored_token(var)
    for hive, key in ((winreg.HKEY_CURRENT_USER, "Environment"),
                      (winreg.HKEY_LOCAL_MACHINE, MACHINE_ENV)):
        try:
            with winreg.OpenKey(hive, key) as opened:
                value = str(winreg.QueryValueEx(opened, var)[0]).strip()
        except OSError:
            continue
        if value:
            return value
    return ""


def redact(text: str, secret: str) -> str:
    """The text with the token, and anything shaped like a GitHub token, replaced."""
    if secret:
        text = text.replace(secret, "[token]")
    return TOKEN_SHAPES.sub("[token]", text)


def append_log(path: Path, lines: List[str], max_bytes: int = LOG_BYTES,
               keep: int = LOG_KEEP) -> None:
    """Appends the lines; a log at max_bytes or over first moves to .1, the
    older ones up by one, and the one past keep is dropped."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file() and path.stat().st_size >= max_bytes:
        for n in range(keep - 1, 0, -1):
            older = path.with_name(f"{path.name}.{n}")
            if older.is_file():
                os.replace(older, path.with_name(f"{path.name}.{n + 1}"))
        os.replace(path, path.with_name(f"{path.name}.1"))
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.writelines(f"{line}\n" for line in lines)


def read_health(path: Path) -> Optional[dict]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _write_health(path: Path, health: dict) -> None:
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(health, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(part, path)


def _stamp(now: Callable[[], datetime]) -> str:
    return now().astimezone().isoformat(timespec="seconds")


def _sayer(where: Paths, prior: dict, running: dict, secret: str,
           now: Callable[[], datetime], log_bytes: int, log_keep: int) -> Callable[[List[str]], None]:
    """Logs a step's lines as the step ends and stamps the running marker's
    step_at, so the health check tells a slow pass from a silent one (ADR-0106)."""
    def say(lines: List[str]) -> None:
        if not lines:
            return
        stamp = _stamp(now)
        append_log(where.log, [f"{stamp} {redact(line, secret)}" for line in lines],
                   log_bytes, log_keep)
        _write_health(where.health, {**prior, "running": {**running, "step_at": stamp}})
    return say


def _host_of(board: Board, project: str) -> str:
    """The project's github_host; the default host when the project cannot be read, which the pass then reports."""
    try:
        return pr_review.github_project(board, project).github_host
    except (TaskError, ProjectError, OSError):
        return github_host.DEFAULT_HOST


def _watch(board: Board, project: str, gh: Optional[GitHub], secret: str,
           drafts: bool, steps: dict, say: Callable[[List[str]], None]) -> tuple:
    """The pass's result, its lines, each given to say as it is made, and
    the token's expiry (None when unread); steps gets each pull request's step."""
    if gh is None and not secret:
        var = github_host.token_var(_host_of(board, project))
        say([f"error: {var} is not set"])
        return TOKEN_MISSING, [f"error: {var} is not set"], None
    expiry = None
    try:
        proj = pr_review.github_project(board, project)
        gh = gh or GitHub(proj.github, token=secret, host=proj.github_host)
        expiry = gh.token_expiry()
        lines = pr_watch.watch_once(board, project, gh, drafts=drafts, fetch=True,
                                     steps=steps, say=say)
    except (TaskError, ProjectError, OSError, json.JSONDecodeError) as exc:
        lines = [f"error: {exc}"]
        say(lines)
    errors = [line for line in lines if " error: " in f" {line}"]
    if any(REJECTED.search(e) and "rate limit" not in e.lower() for e in errors):
        return TOKEN_REJECTED, lines, expiry
    return (ERROR if errors else OK), lines, expiry


def finished(board: Board, project: str, since: Optional[str]) -> List[str]:
    """One line per task of the project finished at or after since, oldest posted first."""
    if not since:
        return []
    try:
        rows = board.list(limit=1_000_000, finished_since=since)
    except (TaskError, OSError, json.JSONDecodeError) as exc:
        return [f"error: finished tasks: {exc}"]
    return [f"finished: {r['task_id']} {r['state']}, posted by {r['poster']}"
            + (f", side {r['side']}" if "side" in r else "")
            for r in reversed(rows) if r["project"] == project]


def _waiting_line(read: dict) -> str:
    who = f"#{read['pr']}" if read["pr"] is not None else f"posted by {read['poster']}"
    side = f", side {read['side']}" if read["side"] else ""
    held = f"held for {', '.join(read['workers'])}" if read["workers"] else "any worker"
    return f"waiting: {read['task_id']} {who} at {read['head']}{side}, {held}"


def waiting(board: Board, project: str) -> tuple:
    """The project's open tasks, oldest first, as rows for the health file
    and one log line each; an error line instead when the listing fails."""
    try:
        rows = board.list(OPEN, limit=1_000_000)
    except (TaskError, OSError, json.JSONDecodeError) as exc:
        return [], [f"error: waiting reads: {exc}"]
    reads = []
    for r in reversed(rows):
        if r["project"] != project:
            continue
        pr = POSTED_BY_PR.fullmatch(r["poster"])
        read = {"task_id": r["task_id"], "pr": int(pr[1]) if pr else None, "poster": r["poster"],
                "head": r["commit"], "side": r.get("side"), "workers": r.get("workers") or [],
                "created_utc": r["created_utc"]}
        reads.append(read)
    return reads, [_waiting_line(read) for read in reads]


def _actions(board: Board, project: str, steps: Optional[dict], reads: List[dict],
             now: Callable[[], datetime]) -> List[str]:
    """Rewrites the action list; one line per item turned red, or an error line."""
    try:
        return pr_actions.update(board, project, steps, reads, now().astimezone())
    except (TaskError, ProjectError, OSError, ValueError, KeyError) as exc:
        return [f"error: action list: {exc}"]


def _notify(board: Board, project: str, prior: dict) -> tuple:
    """Lines naming each pull request sent to the project's session, the line
    saying why some stay unsent when the reason differs from the last pass's,
    and that reason for the health file."""
    try:
        sent, unsent = pr_notify.notify(board, project,
                                        pr_actions.read(pr_actions.path(board, project)))
    except (ProjectError, OSError) as exc:
        return [f"error: notify: {exc}"], None
    return sent + ([unsent] if unsent and unsent != prior.get("notify_unsent") else []), unsent


def _stale(board: Board, project: str, steps: dict, now: Callable[[], datetime]) -> List[str]:
    """Lines for each pull request left waiting on its author with no lane or job on it (pr_stale)."""
    try:
        return pr_stale.step(board, project, pr_actions.read(pr_actions.path(board, project)),
                             now().astimezone(), {n: s.get("branch") or "" for n, s in steps.items()})
    except (TaskError, ProjectError, OSError, ValueError, KeyError) as exc:
        return [f"stale: {exc}"]


def _stage_key(pool: Optional[dict]) -> Optional[str]:
    return f"{pool['day']} {pool['stage']}" if pool else None


def _pool_budget(board: Board, project: str, prior: dict,
                 now: Callable[[], datetime]) -> tuple:
    """The pool's budget when today's spend is past the warning share, and
    its line, logged only when the day or stage differs from the last pass's."""
    pool = pool_budget.current(board, project, now())
    changed = pool and _stage_key(pool) != prior.get("pool_budget")
    return pool, [pool_budget.describe(pool)] if changed else []


def run_pass(board: Board, project: str, drafts: bool = False, gh: Optional[GitHub] = None,
             secret: Optional[str] = None, now: Callable[[], datetime] = datetime.now,
             log_bytes: int = LOG_BYTES, log_keep: int = LOG_KEEP,
             stacks_after_s: float = STACKS_AFTER_S) -> dict:
    """One pr-watch pass under the project's lock, logged, with the health file
    rewritten; raises Busy when another pass is running. The log names
    each task of the project finished since the last pass's cursor and each
    step's lines, each logged as it is made, then each open read waiting
    for a claim, the pool's budget once its stage
    changes past the warning share, each action turned red (pr_actions), then
    each pull request sent to the project's session (pr_notify). A pass past
    stacks_after_s appends its stacks to the stacks file."""
    where = paths(board, project)
    secret = token(_host_of(board, project)) if secret is None else secret
    with lock(where.lock), stacks_after(where.stacks, stacks_after_s):
        started = _stamp(now)
        prior = read_health(where.health) or {}
        running = {"pid": os.getpid(), "started": started}
        _write_health(where.health, {**prior, "running": running})
        say = _sayer(where, prior, running, secret, now, log_bytes, log_keep)
        cursor = board_now()
        done = finished(board, project, prior.get("finished_cursor"))
        say(done)
        if any(line.startswith("error: ") for line in done):
            cursor = prior["finished_cursor"]
        steps: dict = {}
        result, lines, expiry = _watch(board, project, gh, secret, drafts, steps, say)
        reads, open_lines = waiting(board, project)
        turned = _actions(board, project, steps if steps or result == OK else None, reads, now)
        notified, unsent = _notify(board, project, prior)
        notified += _stale(board, project, steps, now)
        pool, pool_lines = _pool_budget(board, project, prior, now)
        rest = [redact(line, secret) for line in open_lines + pool_lines + turned + notified]
        lines = [redact(line, secret) for line in done + lines] + rest
        errors = [line for line in lines if " error: " in f" {line}"]
        result = ERROR if result == OK and errors else result
        ended = _stamp(now)
        health = {
            "project": project,
            "last_pass": {"started": started, "finished": ended, "result": result,
                          "actions": [line for line in lines if ACTED.search(line)],
                          "errors": errors,
                          "finished_tasks": [line for line in done if line not in errors],
                          "waiting_reads": reads,
                          "turned_red": [line for line in lines if line.startswith("red: ")],
                          "notified": [line for line in lines if line.startswith("notified: ")],
                          "pool_budget": pool_budget.describe(pool) if pool else None},
            "last_ok": ended if result == OK else prior.get("last_ok"),
            "errors_in_a_row": 0 if result == OK else int(prior.get("errors_in_a_row", 0)) + 1,
            **_settle_streak(prior, result, lines),
            "token_expires": expiry or prior.get("token_expires"),
            "finished_cursor": cursor,
            "pool_budget": _stage_key(pool),
            "notify_unsent": unsent,
        }
        append_log(where.log, [f"{ended} {line}" for line in rest] + [f"{ended} pass {result}"],
                   log_bytes, log_keep)
        _write_health(where.health, health)
    return health


def _settle_streak(prior: dict, result: str, lines: list) -> dict:
    """The settle-retry count and line after a pass: a retry line adds one; a pass that
    ended without OK and has no retry line may have failed before the merged step, so
    it keeps the prior count; any other pass resets it."""
    retry = next((line for line in lines if line.startswith(SETTLE_RETRY)), None)
    before = int(prior.get("settle_retries_in_a_row", 0))
    if retry:
        return {"settle_retries_in_a_row": before + 1, "settle_retry": retry}
    if result != OK:
        return {"settle_retries_in_a_row": before, "settle_retry": prior.get("settle_retry")}
    return {"settle_retries_in_a_row": 0, "settle_retry": None}


def _expires_at(text: str) -> Optional[datetime]:
    try:
        return datetime.strptime(text.replace(" UTC", ""), "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc)
    except ValueError:
        return None


def problems(health: Optional[dict], now: datetime, stale_minutes: float = STALE_MINUTES,
             errors_in_a_row: int = ERRORS_IN_A_ROW,
             expiry_days: float = EXPIRY_DAYS, actions: Optional[dict] = None,
             in_progress: bool = False) -> List[str]:
    """Why the reviewer needs attention, or an empty list, red actions last;
    now is timezone-aware. A pass in progress is not a stale one."""
    if not health:
        return ["no pass has written a health file yet"]
    out, last = [], health.get("last_pass") or {}
    if last.get("result") == TOKEN_MISSING:
        out.append(f"{TOKEN_VAR} is not set in the pass's environment")
    elif last.get("result") == TOKEN_REJECTED:
        out.append(f"GitHub rejected the token in {TOKEN_VAR} (401 or 403): replace it")
    ok = health.get("last_ok")
    if not ok:
        out.append("no pass has succeeded yet")
    elif not in_progress and now - datetime.fromisoformat(ok) > timedelta(minutes=stale_minutes):
        minutes = int((now - datetime.fromisoformat(ok)).total_seconds() // 60)
        out.append(f"the last good pass was {minutes} minutes ago, at {ok}")
    failed = int(health.get("errors_in_a_row", 0))
    if failed >= errors_in_a_row:
        out.append(f"{failed} passes in a row failed; the last: "
                   f"{'; '.join(last.get('errors') or []) or last.get('result')}")
    stuck = int(health.get("settle_retries_in_a_row", 0))
    if stuck >= SETTLE_RETRIES_IN_A_ROW:
        out.append(f"the roadmap settle failed {stuck} passes in a row; the last: {health.get('settle_retry')}")
    expires = _expires_at(health.get("token_expires") or "")
    if expires and expires - now <= timedelta(days=expiry_days):
        out.append(f"the token expires at {health['token_expires']}")
    return out + pr_actions.red_lines(actions, now)
