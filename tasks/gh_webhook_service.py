"""One supervisor that keeps the gh-webhook listener and gh webhook forward running with a saved secret, and the scheduled tasks that start it (ADR-0085); no model."""

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from agent_tools import schedule_os
from tasks import (
    dispatch_detach,
    gh_webhook,
    github_host,
    hidden_console,
    pr_ci,
    pr_notify,
    pr_review,
    pr_service,
    services_install,
    stop_writes,
)
from tasks.board import Board, TaskError

EVENTS = "workflow_run,check_suite,pull_request,pull_request_review,push"
LINE_EVENTS = "workflow_run,pull_request"
BACKOFF_FIRST = 5
BACKOFF_MAX = 300
STEADY = 120
BEAT = 30
TAIL = 1200
STALE_HOOK = "Hook already exists on this repository"
HOOK_NAME = "cli"
GH_TIMEOUT = 30
DOWN_MINUTES = 15
REPEAT_MINUTES = 10
FALLBACK_MINUTES = 15
FRESH_MINUTES = 2
REPO = Path(__file__).resolve().parent.parent
RUN_TASKS = REPO / "scripts" / "run_tasks.py"
CODE_GLOB = "tasks/gh_webhook*.py"
SETTLE = 60
FLAP_MINUTES = 30
FLAP_EXITS = 2
EXIT_LINE = re.compile(r"^(\S+) exit forwarder code (\S+) after (\d+)s")
RESTART_LINE = re.compile(r"^(\S+) restart: .* changed on disk")
LISTENER, FORWARDER = "listener", "forwarder"
WINDOWS = os.name == "nt"


def _file(board: Board, project: str, suffix: str) -> Path:
    return pr_ci._file(board, project, suffix)


def secret_path(board: Board, project: str) -> Path:
    return _file(board, project, "webhook.secret")


def state_path(board: Board, project: str) -> Path:
    return _file(board, project, "webhook_service.json")


def restart_command(project: str) -> str:
    """The command that restarts the project's webhook through its scheduled task; without --apply --reason it is a dry run."""
    return f'python -m tasks service-restart --project {project} --service webhook --apply --reason "<why>"'


def log_path(board: Board, project: str) -> Path:
    return _file(board, project, "webhook_service.log")


def _stamp(now: datetime) -> str:
    return now.astimezone().isoformat(timespec="seconds")


def secret(path: Path) -> str:
    """The signing secret kept in the file, written once from the system's random source."""
    try:
        got = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        got = ""
    if got:
        return got
    got = secrets.token_hex(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(got + "\n")
    return got


@dataclass
class Child:
    name: str
    argv: List[str]
    env: Dict[str, str]
    out: Path
    host: str = github_host.DEFAULT_HOST
    proc: Optional[object] = None
    started: Optional[datetime] = None
    due: Optional[datetime] = None
    failures: int = 0
    restarts: int = 0
    last_exit: Optional[int] = None
    since: Optional[datetime] = None
    outage: Optional[datetime] = None


def repo_of(argv: List[str]) -> str:
    return next((a.split("=", 1)[1] for a in argv if a.startswith("--repo=")), "")


def stale_hook_ids(hooks: object, forwarding: str = github_host.DEFAULT_HOST) -> List[int]:
    """The ids of the hooks a gh webhook forward made: name cli, config.url on the forwarder's host for the repository's
    host (github_host.forwarder_host), and no other."""
    ids = []
    for hook in hooks if isinstance(hooks, list) else []:
        if not isinstance(hook, dict) or hook.get("name") != HOOK_NAME or type(hook.get("id")) is not int:
            continue
        url = (hook.get("config") or {}).get("url")
        try:
            host = urlsplit(url).hostname if isinstance(url, str) else None
        except ValueError:
            host = None
        if host == github_host.forwarder_host(forwarding):
            ids.append(hook["id"])
    return ids


def forwarder_pids(listing: str, repo: str, own: int) -> List[int]:
    """The ids of the gh webhook forward processes for the repository in a listing of `pid command line` rows."""
    pids = []
    for row in listing.splitlines():
        head, _, line = row.strip().partition(" ")
        words = line.split()
        if not head.isdigit() or int(head) == own or "forward" not in words:
            continue
        if any("webhook" in w.lower() for w in words[:3]) and f"--repo={repo}".lower() in (w.lower() for w in words):
            pids.append(int(head))
    return pids


class Supervisor:
    """Starts each child, restarts one that exits after a delay that doubles while it keeps
    exiting soon, logs every start and exit, and keeps a state file the health check reads;
    run returns when a module it loaded has changed on disk and sat unchanged SETTLE seconds
    with no delivery in hand, and returns True so serve starts a successor on the new code at once (ADR-0120); the repeating task is the backstop."""

    def __init__(self, children: List[Child], state: Path, log: Path, redact: List[str],
                 popen: Callable = subprocess.Popen,
                 now: Callable[[], datetime] = lambda: datetime.now().astimezone(),
                 job: Optional[Callable[[object], None]] = None,
                 run: Callable = subprocess.run, busy: Optional[Path] = None, repo: Optional[Path] = None):
        self.children, self.state, self.log, self.redact = children, state, log, redact
        self.popen, self.now, self.job, self.sh = popen, now, job, run
        self.busy, self.repo = busy, repo
        self.beat: Optional[datetime] = None
        self.began = self.now()
        self.code = loaded_code(repo)

    def _say(self, now: datetime, line: str) -> None:
        for text in self.redact:
            line = line.replace(text, "[secret]")
        pr_service.append_log(self.log, [f"{_stamp(now)} {pr_service.redact(line, '')}"])

    def _tail(self, child: Child) -> str:
        """The child's last output lines before any usage text, joined on one line, with the fix for a known error."""
        try:
            lines = child.out.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return ""
        if "Usage:" in lines:
            lines = lines[:len(lines) - lines[::-1].index("Usage:") - 1]
        tail = " | ".join(x.strip() for x in lines if x.strip())[-TAIL:]
        repo = repo_of(child.argv)
        if repo and STALE_HOOK in tail:
            tail += (f" (a stale cli hook from an earlier forwarder holds {repo}: find its id with gh api repos/{repo}/hooks"
                     f" and delete it with gh api -X DELETE repos/{repo}/hooks/<id>)")
        return tail

    def _start(self, child: Child, now: datetime) -> None:
        try:
            child.out.parent.mkdir(parents=True, exist_ok=True)
            with open(child.out, "wb") as out:
                child.proc = self.popen(
                    child.argv, env=child.env, stdin=subprocess.DEVNULL, stdout=out,
                    stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            child.proc = None
            self._down(child, now, None, f"start {child.name} failed: {exc}")
            return
        child.started, child.since = now, now
        self._say(now, f"start {child.name} pid {getattr(child.proc, 'pid', 0)}")
        if self.job is not None:
            try:
                self.job(child.proc)
            except OSError as exc:
                self._say(now, f"job assign {child.name} failed, it outlives a killed service: {exc}")
        self._write(now)

    def _down(self, child: Child, now: datetime, code: Optional[int], line: str) -> None:
        ran = (now - child.started).total_seconds() if child.started else 0
        child.failures = 0 if ran >= STEADY else child.failures
        child.outage = now if ran >= STEADY or child.outage is None else child.outage
        delay = min(BACKOFF_FIRST * 2 ** child.failures, BACKOFF_MAX)
        child.failures += 1
        child.restarts += 1
        child.last_exit, child.proc, child.started = code, None, None
        child.due, child.since = now + timedelta(seconds=delay), now
        tail = self._tail(child)
        self._say(now, f"{line}; restart in {delay}s" + (f": {tail}" if tail else ""))
        if child.name == FORWARDER and STALE_HOOK in tail and self._clear_stale_hooks(child, now):
            child.due = now
        self._write(now)

    def _gh(self, child: Child, args: List[str]):
        return self.sh([child.argv[0], *args], env=child.env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=GH_TIMEOUT, stdin=subprocess.DEVNULL)

    def _clear_stale_hooks(self, child: Child, now: datetime) -> bool:
        """Deletes the repository's own stale forwarder hooks through gh with the forwarder's login (ADR-0085); True when one was deleted and the forwarder can start at once."""
        repo = repo_of(child.argv)
        if not repo:
            return False
        try:
            stop_writes.check("webhook stale hook delete", repo=repo)
            got = self._gh(child, ["api", f"repos/{repo}/hooks?per_page=100"])
            if got.returncode:
                raise OSError((got.stderr or got.stdout or "gh failed").strip()[:200])
            ids = stale_hook_ids(json.loads(got.stdout or "[]"), child.host)
            if not ids:
                self._say(now, f"no stale {HOOK_NAME} hook on {repo} to delete")
                return False
            for hook in ids:
                gone = self._gh(child, ["api", "-X", "DELETE", f"repos/{repo}/hooks/{hook}"])
                if gone.returncode:
                    raise OSError((gone.stderr or gone.stdout or "gh failed").strip()[:200])
                self._say(now, f"deleted stale {HOOK_NAME} hook {hook} on {repo}; restart forwarder now")
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            self._say(now, f"delete of the stale {HOOK_NAME} hook on {repo} failed, retried at the backoff: {exc}")
            return False
        return True

    def end_orphans(self) -> None:
        """Ends each gh webhook forward process for a repository of this supervisor's forwarders, left by a killed supervisor, before the first start."""
        now = self.now()
        for child in self.children:
            repo = repo_of(child.argv) if child.name == FORWARDER else ""
            if not repo:
                continue
            for pid in self._orphans(repo):
                try:
                    ended = self.sh(["taskkill", "/F", "/PID", str(pid)] if WINDOWS else ["kill", "-9", str(pid)],
                                    capture_output=True, text=True, timeout=GH_TIMEOUT, stdin=subprocess.DEVNULL)
                    said = "ended" if not ended.returncode else f"could not end ({(ended.stderr or ended.stdout).strip()[:120]})"
                except (OSError, subprocess.SubprocessError) as exc:
                    said = f"could not end ({exc})"
                self._say(now, f"orphan forwarder pid {pid} for {repo} {said}")

    def _orphans(self, repo: str) -> List[int]:
        argv = (["powershell", "-NoProfile", "-Command",
                 "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*forward*' } | "
                 "ForEach-Object { \"$($_.ProcessId) $($_.CommandLine)\" }"]
                if WINDOWS else ["ps", "-eo", "pid=,args="])
        try:
            got = self.sh(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=GH_TIMEOUT, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            self._say(self.now(), f"process list for orphan forwarders failed: {exc}")
            return []
        return forwarder_pids(got.stdout or "", repo, os.getpid()) if not got.returncode else []

    def step(self) -> None:
        """Notices each exit and starts each child that is due; writes the state every BEAT seconds."""
        now = self.now()
        for child in self.children:
            if child.proc is not None:
                code = child.proc.poll()
                if code is None:
                    if child.outage and child.started and (now - child.started).total_seconds() >= STEADY:
                        child.outage = None
                    continue
                ran = int((now - child.started).total_seconds()) if child.started else 0
                self._down(child, now, code, f"exit {child.name} code {code} after {ran}s")
            if child.proc is None and (child.due is None or now >= child.due):
                self._start(child, now)
        if self.beat is None or (now - self.beat).total_seconds() >= BEAT:
            self._write(now)

    def _write(self, now: datetime) -> None:
        self.beat = now
        kids = {c.name: {"state": "up" if c.proc is not None else "down", "since": _stamp(c.since or now),
                         "restarts": c.restarts, "last_exit": c.last_exit,
                         "outage": _stamp(c.outage) if c.outage else None} for c in self.children}
        self.state.parent.mkdir(parents=True, exist_ok=True)
        pr_ci.write_file(self.state, json.dumps({"supervisor": _stamp(now), "pid": os.getpid(),
                                                 "started": _stamp(self.began), "code": self.code, "children": kids}, indent=2))

    def stop(self) -> None:
        """Ends each running child, kills one that ignores it, and removes the state file: a clean stop is a deliberate one."""
        now = self.now()
        for child in self.children:
            if child.proc is None:
                continue
            child.proc.terminate()
            try:
                child.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.proc.kill()
            self._say(now, f"stop {child.name}")
            child.proc = None
        self.state.unlink(missing_ok=True)

    def outdated(self) -> Optional[str]:
        """The file whose change ends this run, else None: a loaded module is newer than the code loaded, its newest mtime is SETTLE seconds old (an edit under way keeps it fresh), and the listener holds no delivery."""
        changed = loaded_code_changed({"code": self.code}, self.repo)
        if changed is None or (self.now() - changed[0]).total_seconds() < SETTLE:
            return None
        listener = next((c for c in self.children if c.name == LISTENER), None)
        if listener is not None and listener.proc is not None and self.busy is not None and self.busy.exists():
            return None
        return changed[1]

    def run(self, sleep: Callable[[float], None] = time.sleep) -> bool:
        """Supervises until interrupted or until a loaded module changed; True after that change, when a successor is due on the new code."""
        changed = False
        try:
            self.end_orphans()
            while True:
                self.step()
                name = self.outdated()
                if name:
                    self._say(self.now(), f"restart: {name} changed on disk after this supervisor loaded it; "
                                          f"stopping and starting the successor on the new code")
                    changed = True
                    break
                sleep(1.0)
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()
        return changed


def children(board: Board, project: str, github: str, port: int, key: str, gh: str,
             host: str = github_host.DEFAULT_HOST) -> List[Child]:
    """The listener and the forwarder; the forwarder's gh runs for the host (github_host.gh_env): an enterprise server
    may have no forwarder, then it exits at each start and the supervisor backs off and reports it down (docs/usage.md)."""
    base = dict(os.environ, NO_COLOR="1")
    listener = [sys.executable, str(RUN_TASKS), "gh-webhook", "--project", project, "--port", str(port)]
    events = LINE_EVENTS if pr_notify.ci_line_on(board, project) else EVENTS
    forward = [gh, "webhook", "forward", f"--events={events}", f"--repo={github}",
               f"--url=http://{gh_webhook.HOST}:{port}/", f"--secret={key}"]
    return [Child(LISTENER, listener, dict(base, **{gh_webhook.SECRET_VAR: key}),
                  _file(board, project, "webhook_listener.out")),
            Child(FORWARDER, forward, github_host.gh_env(host, base), _file(board, project, "webhook_forwarder.out"), host)]


def _job() -> Optional[Callable[[object], None]]:
    """The assign hook of one kill-on-close job on Windows; None elsewhere, or when the job cannot be made (the children then end only by stop).
    A process the listener starts with breakaway (a dispatch fill and the runners it starts) leaves the job, so a restart on changed code does not end it."""
    if not WINDOWS:
        return None
    try:
        from tasks import job_object
        return job_object.KillOnClose(breakaway=True).assign
    except (OSError, ImportError):
        return None


def start_successor(board: Board, project: str, port: int) -> Optional[int]:
    """The pid of a new supervisor started detached, with breakaway as a dispatch runner is (#265), so it outlives this one and any job this one runs in; None when the start failed, which the log says (the repeating task is the backstop).
    Called after this supervisor released the service lock, so the successor takes it and the repeating task finds the service running."""
    log = log_path(board, project)
    argv = service_argv(project, port)
    try:
        pid = dispatch_detach.start(argv, _file(board, project, "webhook_successor.out"), str(REPO), dict(os.environ),
                                    hidden_console.flags(new_group=True, breakaway=True), hidden_console.flags(new_group=True))
    except OSError as exc:
        pr_service.append_log(log, [f"{_stamp(datetime.now().astimezone())} successor start failed, the repeating task starts it: {exc}"])
        return None
    pr_service.append_log(log, [f"{_stamp(datetime.now().astimezone())} started successor pid {pid}"])
    return pid


def serve(board: Board, project: str, port: int) -> int:
    """Supervises until interrupted; a second copy finds the lock held and exits at once. A run that ended on changed code
    starts its successor once the lock is free, so nothing waits for the repeating task."""
    again = False
    try:
        with pr_service.lock(_file(board, project, "webhook_service.lock")):
            proj = pr_review.github_project(board, project)
            gh = shutil.which("gh")
            if not gh:
                raise TaskError("gh is not on PATH; install it and its webhook extension "
                                "(gh extension install cli/gh-webhook)")
            key = secret(secret_path(board, project))
            token = pr_service.token(proj.github_host)
            print(json.dumps({"supervising": proj.github, "port": port, "log": str(log_path(board, project))}),
                  flush=True)
            again = Supervisor(children(board, project, proj.github, port, key, gh, proj.github_host), state_path(board, project),
                               log_path(board, project), [key, token] if token else [key], job=_job(),
                               busy=gh_webhook.busy_path(board, project)).run()
    except pr_service.Busy as exc:
        print(json.dumps({"skipped": str(exc)}))
    if again is True:
        start_successor(board, project, port)
    return 0


def forwarder_outage(board: Board, project: str, now: datetime,
                     minutes: float = DOWN_MINUTES) -> Optional[Tuple[str, str]]:
    """The outage's key (its start) and why the forwarder has been down more than the minutes, with the fix, else None; None when no supervisor ever ran."""
    state = pr_ci.read_json(state_path(board, project))
    if not state:
        return None
    where = log_path(board, project).name
    try:
        beat = datetime.fromisoformat(str(state.get("supervisor")))
        fwd = (state.get("children") or {}).get(FORWARDER) or {}
        began = fwd.get("outage") or (fwd.get("since") if fwd.get("state") == "down" else None)
        went = datetime.fromisoformat(str(began)) if began else None
    except ValueError:
        return "unreadable", (f"{state_path(board, project).name} is unreadable: delete it and run "
                              f"{restart_command(project)}")
    if now - beat > timedelta(minutes=minutes):
        return f"supervisor silent since {_stamp(beat)}", (
            f"the webhook supervisor wrote nothing for {int((now - beat).total_seconds() // 60)} minutes "
            f"(last at {_stamp(beat)}), so the gh webhook forwarder is down: start it with "
            f"{restart_command(project)}")
    if went is not None and now - went > timedelta(minutes=minutes):
        return f"forwarder down since {_stamp(went)}", (
            f"the gh webhook forwarder has been down {int((now - went).total_seconds() // 60)} minutes "
            f"(since {_stamp(went)}, last exit {fwd.get('last_exit')}); {where} says why")
    return None


def short_exits(board: Board, project: str, now: datetime, minutes: float = FLAP_MINUTES) -> List[Tuple[datetime, str]]:
    """The forwarder exits in the log within the minutes that came before it had run STEADY seconds, as (time, code)."""
    try:
        lines = log_path(board, project).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    found = []
    for line in lines:
        hit = EXIT_LINE.match(line)
        try:
            when = datetime.fromisoformat(hit.group(1)) if hit else None
        except ValueError:
            continue
        if when and int(hit.group(3)) < STEADY and timedelta(0) <= now - when <= timedelta(minutes=minutes):
            found.append((when, hit.group(2)))
    return found


def restart_since(board: Board, project: str, now: datetime) -> Optional[datetime]:
    """When the supervisor stopped on changed code, if that is the log's last line and the repeating task is still due within REPEAT_MINUTES, else None."""
    try:
        lines = [x for x in log_path(board, project).read_text(encoding="utf-8", errors="replace").splitlines() if x.strip()]
    except OSError:
        return None
    hit = RESTART_LINE.match(lines[-1]) if lines else None
    try:
        when = datetime.fromisoformat(hit.group(1)) if hit else None
    except ValueError:
        return None
    return when if when and timedelta(0) <= now - when <= timedelta(minutes=REPEAT_MINUTES) else None


def forwarder_flap(board: Board, project: str, now: datetime) -> Optional[str]:
    """Why a forwarder that exits soon after each start is not healthy though its row reads up, with the fix, else None once it has stayed up STEADY seconds since the last short exit."""
    exits = short_exits(board, project, now)
    if len(exits) < FLAP_EXITS:
        return None
    last, code = exits[-1]
    fwd = ((pr_ci.read_json(state_path(board, project)).get("children") or {}).get(FORWARDER) or {})
    try:
        since = datetime.fromisoformat(str(fwd.get("since")))
    except ValueError:
        since = None
    up = fwd.get("state") == "up" and since is not None
    if up and since > last and (now - since).total_seconds() >= STEADY:
        return None
    now_up = f"up {int((now - since).total_seconds())}s now" if up else "down now"
    return (f"the gh webhook forwarder exited {len(exits)} times in {FLAP_MINUTES} minutes without staying up {STEADY}s "
            f"(last exit {code} at {_stamp(last)}, {now_up}): {log_path(board, project).name} says why; for Hook already exists "
            f"restart the service so it runs the stale-hook self-heal, else delete the hook with gh api -X DELETE repos/<repo>/hooks/<id>")


def process_started(pid: object, run: Callable = subprocess.run) -> Optional[datetime]:
    """When the process began, from the system, else None. On Windows from Win32_Process: Get-Process gives no StartTime
    for a process of another session (a scheduled task's python in session 0), Win32_Process gives its CreationDate."""
    if type(pid) is not int or pid <= 0:
        return None
    argv = (["powershell", "-NoProfile", "-Command",
             f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CreationDate.ToString('o')"]
            if WINDOWS else ["ps", "-o", "lstart=", "-p", str(pid)])
    try:
        got = run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                  timeout=GH_TIMEOUT, stdin=subprocess.DEVNULL, **({} if WINDOWS else {"env": {**os.environ, "LC_ALL": "C"}}))
        text = (got.stdout or "").strip()
        when = datetime.fromisoformat(text) if WINDOWS else datetime.strptime(text, "%a %b %d %H:%M:%S %Y")
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return when if when.tzinfo else when.astimezone()


def code_changed(repo: Optional[Path] = None) -> Optional[Tuple[datetime, str]]:
    """When the newest webhook code file in the checkout last changed on disk, and its name, else None."""
    stamps = []
    for path in (repo or REPO).glob(CODE_GLOB):
        try:
            stamps.append((path.stat().st_mtime, path.name))
        except OSError:
            continue
    if not stamps:
        return None
    when, name = max(stamps)
    return datetime.fromtimestamp(when).astimezone(), name


def loaded_code(repo: Optional[Path] = None) -> dict:
    """The repo modules this process has loaded, as paths relative to the repo, and the mtime and path of the newest."""
    root = (repo or REPO).resolve()
    stamps = {}
    for module in list(sys.modules.values()):
        try:
            path = Path(module.__file__).resolve()
            stamps[path.relative_to(root).as_posix()] = path.stat().st_mtime
        except (AttributeError, TypeError, ValueError, OSError):
            continue
    if not stamps:
        return {}
    path = max(stamps, key=stamps.__getitem__)
    return {"files": sorted(stamps), "newest": stamps[path], "path": path}


def loaded_code_changed(state: dict, repo: Optional[Path] = None) -> Optional[Tuple[datetime, str]]:
    """When a module the supervisor loaded changed on disk after the newest one it loaded, with that file's path, else None."""
    code = state.get("code")
    if not isinstance(code, dict) or not isinstance(code.get("newest"), (int, float)):
        return None
    stamps = []
    for name in code.get("files") or []:
        try:
            stamps.append((((repo or REPO) / str(name)).stat().st_mtime, str(name)))
        except OSError:
            continue
    when, name = max(stamps, default=(0.0, ""))
    return (datetime.fromtimestamp(when).astimezone(), name) if when > code["newest"] else None


def code_stale(board: Board, project: str, repo: Optional[Path] = None, run: Callable = subprocess.run) -> Optional[str]:
    """Why a running supervisor holds code older than the webhook code on disk, with the restart command, else None when it is current or its start is unknown."""
    state = pr_ci.read_json(state_path(board, project))
    if not state:
        return None
    try:
        began = datetime.fromisoformat(str(state["started"])) if state.get("started") else process_started(state.get("pid"), run)
    except ValueError:
        began = None
    pid = state.get("pid")
    fix = (f"end its task's run and run it again with {restart_command(project)} "
           f"(the repeating task also starts it within {REPEAT_MINUTES} minutes)")
    loaded = loaded_code_changed(state, repo)
    if loaded:
        return (f"the webhook supervisor (pid {pid}) loaded {loaded[1]} before it changed on disk "
                f"({_stamp(loaded[0])}), so it runs old code: {fix}")
    changed = code_changed(repo) if began else None
    if began is None or changed is None or began >= changed[0]:
        return None
    return (f"the webhook supervisor (pid {pid}) started {_stamp(began)}, before {changed[1]} changed on disk "
            f"({_stamp(changed[0])}), so it runs old code: {fix}")


def forwarder_problem(board: Board, project: str, now: datetime, minutes: float = DOWN_MINUTES) -> Optional[str]:
    """Why the forwarder has been down more than the minutes, with the fix, else None; None when no supervisor ever ran."""
    found = forwarder_outage(board, project, now, minutes)
    return found[1] if found else None


def tell_outage(board: Board, project: str, now: datetime) -> str:
    """Tells the project's notify.inbox_file session once per outage that the forwarder is down (pr_notify.note); the pass's line, or "" when none was due."""
    found = forwarder_outage(board, project, now)
    return pr_notify.note(board, project, found[0], f"gh webhook {project}: {found[1]}") if found else ""


def pass_path(board: Board, project: str) -> Path:
    return _file(board, project, "ci_watch.json")


def last_pass(board: Board, project: str) -> Optional[datetime]:
    """When the last complete ci-watch pass began, else None."""
    try:
        return datetime.fromisoformat(str(pr_ci.read_json(pass_path(board, project)).get("last")))
    except ValueError:
        return None


def covered(board: Board, project: str, now: datetime, last: Optional[datetime]) -> Optional[str]:
    """Why a ci-watch pass can wait for the webhook events (ADR-0085), else None when it must run: a
    complete pass within FALLBACK_MINUTES, the supervisor's beat within FRESH_MINUTES, the listener
    and the forwarder both up since before that pass, and no waiter registered after it."""
    if last is None or now - last >= timedelta(minutes=FALLBACK_MINUTES):
        return None
    state = pr_ci.read_json(state_path(board, project))
    try:
        if now - datetime.fromisoformat(str(state.get("supervisor"))) > timedelta(minutes=FRESH_MINUTES):
            return None
        kids = state.get("children") or {}
        for name in (LISTENER, FORWARDER):
            kid = kids.get(name) or {}
            if kid.get("state") != "up" or datetime.fromisoformat(str(kid.get("since"))) > last:
                return None
        if pr_ci.waiters_path(board, project).stat().st_mtime > last.timestamp():
            return None
    except FileNotFoundError:
        pass
    except (ValueError, OSError):
        return None
    return f"webhook events cover this pass; the fallback pass is due by {_stamp(last + timedelta(minutes=FALLBACK_MINUTES))}"


def install_commands(project: str, xml: str = "gh-webhook.xml") -> List[List[str]]:
    """The schtasks commands: the one task from its XML file, the delete of the old repeat task, and a first run."""
    name = f"llmorch gh-webhook {project}"
    return [["schtasks", "/Create", "/F", "/TN", name, "/XML", xml],
            ["schtasks", "/Delete", "/F", "/TN", f"llmorch gh-webhook-repeat {project}"],
            ["schtasks", "/Run", "/TN", name]]


def service_argv(project: str, port: int = gh_webhook.PORT, python: str = sys.executable) -> List[str]:
    run = [python, str(RUN_TASKS), "gh-webhook-service", "--project", project]
    return run + (["--port", str(port)] if port != gh_webhook.PORT else [])


def task_xml(project: str, port: int = gh_webhook.PORT, python: str = sys.executable) -> str:
    """The one task's XML, the shape of the lumo-keeper and mcp-http tasks: a logon trigger and a time trigger repeating every REPEAT_MINUTES with no end, one instance, so a start while the lock is held is a no-op."""
    return services_install.task_xml(service_argv(project, port, python), repeat=f"PT{REPEAT_MINUTES}M")


def install(project: str, port: int, apply: bool, run: Callable = subprocess.run, os_name: Optional[str] = None,
            home: Optional[Path] = None, which: Callable = shutil.which) -> List[str]:
    """The job for `os_name` (default this OS) as lines. On Windows the schtasks commands and the task XML; with apply,
    writes the XML (UTF-16) and runs each command, and a failure is raised after the rest ran; the old repeat task is
    deleted only after the create passed, and a delete that finds no such task is not a failure, any other delete
    failure is. Elsewhere the systemd user timer and crontab line or the launchd plist of the same job, every
    REPEAT_MINUTES from logon, registered here through schedule_os only with apply; the timer and the agent start it
    when registered."""
    os_name = os_name or schedule_os.current_os()
    if os_name != "windows":
        argv = service_argv(project, port, schedule_os.python_for(os_name))
        plans = [schedule_os.plan(os_name, f"llmorch gh-webhook {project}", argv, None, REPO, every=REPEAT_MINUTES)]
        lines = schedule_os.describe(plans)
        if apply:
            try:
                schedule_os.check_apply(os_name)
                lines += schedule_os.register(plans, os_name, run, home, which)
            except schedule_os.ScheduleError as exc:
                raise TaskError(str(exc)) from None
        return lines
    lines, failed = [], []
    xml = task_xml(project, port)
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "gh-webhook.xml"
        for argv in install_commands(project, str(path)):
            lines.append(subprocess.list2cmdline(argv))
            if argv[1] == "/Create":
                lines.append(xml)
            if not apply:
                continue
            if not WINDOWS:
                raise TaskError("--apply runs schtasks, which is Windows only")
            if argv[1] == "/Create":
                path.write_text(xml, encoding="utf-16")
            if argv[1] == "/Delete" and failed:
                continue
            got = run(argv, capture_output=True, text=True)
            lines += (got.stdout or "").strip().splitlines()
            if got.returncode:
                detail = (got.stderr or got.stdout or "").strip()
                if argv[1] == "/Delete":
                    lines += (got.stderr or "").strip().splitlines()
                if argv[1] != "/Delete" or "cannot find the file specified" not in detail:
                    failed.append(f"{argv[argv.index('/TN') + 1]}: {detail}")
    if failed:
        raise TaskError("schtasks failed for " + "; ".join(failed))
    return lines


def command(board: Board, project: str, port: int, do_install: bool, apply: bool, os_name: Optional[str] = None) -> int:
    try:
        if (apply or os_name) and not do_install:
            raise TaskError("--apply and --os go with --install")
        if do_install:
            pr_review.github_project(board, project)
            print("\n".join(install(project, port, apply, os_name=os_name)))
            return 0
        return serve(board, project, port)
    except (TaskError, OSError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 1
