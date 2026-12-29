"""The Lumo desktop keeper: launches the app with a loopback debug port, reads its log, the board and the page, and acts through keeper_policy (ADR-0089); no model."""

import json
import os
import random
import socket
import subprocess
import time
from dataclasses import dataclass, field, fields
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from tasks import keeper_cdp, keeper_log, keeper_policy, keeper_shortcut, stop_writes
from tasks.board import STAMP, Board, TaskError
from tasks.keeper_policy import Claim, Decision, Policy, Snapshot

CONFIG_FILE = Path(__file__).resolve().parent.parent / "lumo_keeper.json"
PORT_RANGE = (20000, 60000)
KEEP_ACTIONS = 100


@dataclass
class Config:
    exe: str = "%LOCALAPPDATA%/Lumo/lumo-desktop.exe"
    log: str = "%LOCALAPPDATA%/me.proton.lumo-app/logs/Lumo.log"
    process_name: str = "lumo-desktop.exe"
    worker_pattern: str = "stdio*"
    attribution_seconds: float = 90
    notify_module: str = keeper_log.NOTIFY_MODULE
    log_timezone: str = "utc"
    shortcut: str = "%APPDATA%/Microsoft/Windows/Start Menu/Programs/Lumo (keeper).lnk"
    poll_seconds: float = 30
    kill_switch: str = ""
    page_url_part: str = ""
    input_selector: str = "textarea, [contenteditable='true']"
    reply_selector: str = "[data-role='assistant'], [class*='assistant']"
    generating_selector: str = ""
    notice_selector: str = ""
    message_selector: str = "[data-message-role]"
    user_selector: str = "[data-message-role='user']"
    retry_selector: str = ""
    dismiss_selector: str = ""
    new_chat_selector: str = ""
    new_chat_url: str = ""
    start_presses: int = 1
    settle_seconds: float = Policy.settle_seconds
    idle_minutes: float = Policy.idle_minutes
    stall_minutes: float = Policy.stall_minutes
    max_nudges: int = Policy.max_nudges
    min_gap_seconds: float = Policy.min_gap_seconds
    max_per_hour: int = Policy.max_per_hour
    start_line: str = Policy.start_line
    limit_pattern: str = Policy.limit_pattern
    backoff_start_minutes: float = Policy.backoff_start_minutes
    backoff_cap_minutes: float = Policy.backoff_cap_minutes
    backoff_starts: int = Policy.backoff_starts
    new_chat_before_start: bool = Policy.new_chat_before_start
    default_line: str = Policy.default_line
    classes: List[List[str]] = field(default_factory=lambda: [list(c) for c in Policy.classes])

    def policy(self) -> Policy:
        return Policy(idle_minutes=self.idle_minutes, stall_minutes=self.stall_minutes,
                      max_nudges=self.max_nudges, min_gap_seconds=self.min_gap_seconds,
                      settle_seconds=self.settle_seconds, max_per_hour=self.max_per_hour, start_line=self.start_line,
                      default_line=self.default_line, classes=tuple(tuple(c) for c in self.classes),
                      limit_pattern=self.limit_pattern, backoff_start_minutes=self.backoff_start_minutes,
                      backoff_cap_minutes=self.backoff_cap_minutes, backoff_starts=self.backoff_starts,
                      new_chat_before_start=bool(self.new_chat_before_start))


def load_config(path: Optional[Path] = None) -> Config:
    path = Path(path) if path else CONFIG_FILE
    cfg = Config()
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
        known = {f.name for f in fields(Config)}
        unknown = sorted(set(data) - known)
        if unknown:
            raise ValueError(f"{path}: unknown keys {unknown}")
        for name, value in data.items():
            setattr(cfg, name, value)
    return cfg


def _path(text: str) -> Path:
    return Path(os.path.expandvars(text))


def _utc() -> datetime:
    return datetime.now(timezone.utc)


def process_running(name: str) -> Optional[bool]:
    """Whether the process list holds the name; None when tasklist cannot run, times out or fails, so an unread list is never read as no app."""
    try:
        done = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {name}", "/FO", "CSV", "/NH"],
                              capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return name.lower() in (done.stdout or "").lower()


def free_port() -> int:
    for _ in range(50):
        port = random.randint(*PORT_RANGE)
        with socket.socket() as probe:
            try:
                probe.bind((keeper_cdp.HOST, port))
            except OSError:
                continue
            return port
    raise OSError("no free loopback port found")


def launch(cfg: Config, port: int) -> int:
    """Starts the app with the debug port on 127.0.0.1 only; returns its pid."""
    env = dict(os.environ, WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=f"--remote-debugging-port={port}")
    flags = (getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    proc = subprocess.Popen([str(_path(cfg.exe))], env=env, creationflags=flags, close_fds=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return proc.pid


class Store:
    """The keeper's files beside the board: state.json (port, recent actions, nudges) and actions.jsonl (every decision that acted)."""

    def __init__(self, folder: Path):
        self.dir = Path(folder)
        self.state_file = self.dir / "state.json"
        self.log_file = self.dir / "actions.jsonl"

    def load(self) -> dict:
        try:
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save(self, state: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.replace(tmp, self.state_file)

    def log(self, row: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        with self.log_file.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def _parse(stamp: str) -> datetime:
    return datetime.strptime(stamp, STAMP).replace(tzinfo=timezone.utc)


def _load_limit(state: dict) -> Optional[keeper_policy.Backoff]:
    b = state.get("limit")
    if not b:
        return None
    retried = b.get("retried")
    return keeper_policy.Backoff(b["level"], datetime.fromisoformat(b["at"]),
                                 datetime.fromisoformat(retried) if isinstance(retried, str) else None)


def _load_starts(state: dict) -> Optional[Tuple[int, datetime]]:
    s = state.get("starts")
    return (s["count"], datetime.fromisoformat(s["at"])) if s else None


def lumo_claim(board: Board, events: List[keeper_log.Event], cfg: Config) -> Optional[Claim]:
    """The newest claimed task whose worker matches the pattern and whose claim_task call is in Lumo's log within the slack of the claim."""
    claims = [e.ts for e in events if e.kind == keeper_log.TOOL and e.tool == "claim_task"]
    found = []
    for row in board.list(state="claimed", limit=200):
        if not fnmatchcase(row.get("worker", ""), cfg.worker_pattern):
            continue
        try:
            raw = json.loads((board.dir / f"{row['task_id']}.json").read_text(encoding="utf-8"))
            claimed = _parse(raw["claim"]["claimed_utc"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if any(abs((ts - claimed).total_seconds()) <= cfg.attribution_seconds for ts in claims):
            found.append(Claim(row["task_id"], claimed))
    return max(found, key=lambda c: c.claimed, default=None)


def board_claimable(board: Board, cfg: Config) -> Optional[bool]:
    """Whether the board has an open task the worker pattern's client may claim; None when the board cannot be read."""
    probe = cfg.worker_pattern.replace("*", "-")
    try:
        return bool(board.list(state="open", limit=1, worker=probe))
    except (TaskError, OSError, ValueError):
        return None


class Driver:
    """The page operations the keeper needs; the real one runs over CDP."""

    def __init__(self, cfg: Config, port: int):
        self.cfg, self.port = cfg, port

    def _page(self) -> keeper_cdp.Page:
        return keeper_cdp.connect(self.port, self.cfg.page_url_part)

    def read(self) -> Tuple[Optional[bool], str, str, Optional[str], bool]:
        """Streaming, the last reply, the page's tail, the limit notice (None when no notice selector is set; empty when it is not on the newest request), whether its retry control is up."""
        page = self._page()
        try:
            cfg = self.cfg
            gen = page.evaluate(keeper_cdp.present_script(cfg.generating_selector)) if cfg.generating_selector else None
            reply = page.evaluate(keeper_cdp.last_text_script(cfg.reply_selector)) or ""
            tail = page.evaluate(keeper_cdp.PAGE_TAIL_SCRIPT) or ""
            notice = None
            if cfg.notice_selector:
                notice = page.evaluate(keeper_cdp.notice_script(cfg.notice_selector, cfg.message_selector,
                                                                cfg.user_selector)) or ""
            retry = bool(notice and cfg.retry_selector and page.evaluate(keeper_cdp.present_script(cfg.retry_selector)))
            return gen, reply, tail, notice, retry
        finally:
            page.close()

    def click(self, selector: str) -> bool:
        stop_writes.check("keeper click")
        page = self._page()
        try:
            return bool(selector and page.evaluate(keeper_cdp.click_script(selector)))
        finally:
            page.close()

    def type(self, line: str, presses: int) -> None:
        stop_writes.check("keeper type")
        page = self._page()
        try:
            keeper_cdp.type_line(page, self.cfg.input_selector, line, presses)
        finally:
            page.close()

    def new_chat(self) -> None:
        stop_writes.check("keeper new-chat")
        page = self._page()
        try:
            keeper_cdp.new_chat(page, self.cfg.new_chat_selector, self.cfg.new_chat_url)
        finally:
            page.close()


@dataclass
class Deps:
    now: Callable[[], datetime] = _utc
    process_running: Callable[[str], Optional[bool]] = process_running
    free_port: Callable[[], int] = free_port
    launch: Callable[[Config, int], int] = launch
    version: Callable[[int], Optional[dict]] = keeper_cdp.version
    driver: Callable[[Config, int], Driver] = Driver
    sleep: Callable[[float], None] = time.sleep


class Keeper:
    def __init__(self, cfg: Config, board: Board, store: Optional[Store] = None, deps: Optional[Deps] = None,
                 dry_run: bool = False):
        self.cfg, self.board, self.dry_run = cfg, board, dry_run
        self.store = store or Store(board.dir.parent / "keeper")
        self.deps = deps or Deps()

    def _app(self, state: dict) -> str:
        port = state.get("port")
        if port and self.deps.version(port):
            return keeper_policy.RUNNING
        running = self.deps.process_running(self.cfg.process_name)
        if running is None:
            return keeper_policy.UNKNOWN
        return keeper_policy.NO_PORT if running else keeper_policy.GONE

    def _killed(self) -> bool:
        stop = _path(self.cfg.kill_switch).is_file() if self.cfg.kill_switch else (self.store.dir / "STOP").is_file()
        return stop or stop_writes.reason(records=self.board.dir.parent) is not None

    def snapshot(self, state: dict, now: datetime) -> Snapshot:
        events = keeper_log.parse(keeper_log.tail_text(_path(self.cfg.log)), self.cfg.notify_module, self.cfg.log_timezone)
        app = self._app(state)
        generating, text, page_text, notice, retry = None, "", "", None, False
        if app == keeper_policy.RUNNING and not self._killed():
            try:
                generating, text, page_text, notice, retry = self.deps.driver(self.cfg, state["port"]).read()
            except keeper_cdp.CdpError as err:
                state["read_error"] = str(err)
        return Snapshot(
            now=now, app=app, events=events, generating=generating, reply_text=text,
            claim=lumo_claim(self.board, events, self.cfg), killed=self._killed(),
            actions=[datetime.fromisoformat(a) for a in state.get("actions", [])],
            nudges={k: (v["count"], datetime.fromisoformat(v["at"])) for k, v in state.get("nudges", {}).items()},
            abandoned=set(state.get("abandoned", [])), last_action=state.get("last_action", ""),
            quiet_since=datetime.fromisoformat(state["quiet_since"]) if state.get("quiet_since") else None,
            claimable=board_claimable(self.board, self.cfg), page_text=page_text, limit=_load_limit(state),
            starts=_load_starts(state), notice=notice, retry=retry)

    def _act(self, d: Decision, state: dict) -> Optional[str]:
        """Runs the decision; returns an error text, or None when it worked."""
        if self.dry_run:
            return None
        try:
            if d.action == keeper_policy.RELAUNCH:
                state["port"] = self.deps.free_port()
                state["pid"] = self.deps.launch(self.cfg, state["port"])
            elif d.action == keeper_policy.NEW_CHAT:
                if d.release:
                    try:
                        self.board.release(d.release, "keeper: no progress after the nudges; a new chat re-claims")
                    except TaskError as err:
                        state.setdefault("notes", []).append(str(err))
                self.deps.driver(self.cfg, state["port"]).new_chat()
            elif d.action == keeper_policy.RETRY:
                if not self.deps.driver(self.cfg, state["port"]).click(self.cfg.retry_selector):
                    raise keeper_cdp.CdpError(f"no retry control matches {self.cfg.retry_selector!r}")
            else:
                driver = self.deps.driver(self.cfg, state["port"])
                if self.cfg.dismiss_selector:
                    driver.click(self.cfg.dismiss_selector)
                presses = self.cfg.start_presses if d.action == keeper_policy.START_WORKER else 1
                driver.type(d.line, presses)
        except (keeper_cdp.CdpError, OSError, ValueError) as err:
            return f"{type(err).__name__}: {err}"
        return None

    def run_once(self) -> Decision:
        state = self.store.load()
        now = self.deps.now()
        snap = self.snapshot(state, now)
        d = keeper_policy.decide(snap, self.cfg.policy())
        changed = self._track_quiet(state, snap, now) | self._track_limit(state, snap)
        if d.action == keeper_policy.HOLD:
            if state.get("last_reason") != d.reason:
                self.store.log({"utc": now.strftime(STAMP), "action": "hold", "reason": d.reason})
                state["last_reason"] = d.reason
                changed = True
            if changed:
                self.store.save(state)
            return d
        error = self._act(d, state)
        self.store.log({"utc": now.strftime(STAMP), "action": d.action, "reason": d.reason, "key": d.key,
                        "line": d.line, "class": d.reply_class, "release": d.release,
                        "dry_run": self.dry_run, **({"error": error} if error else {})})
        no_fresh_chat = bool(error) and d.reason == keeper_policy.FRESH_CHAT
        if not self.dry_run and not (error or "").startswith("WritesStopped"):
            if no_fresh_chat:
                self._stamp(state, now)
            else:
                self._record(state, d, now)
        state["last_reason"] = d.reason
        self.store.save(state)
        return d

    @staticmethod
    def _track_quiet(state: dict, snap: Snapshot, now: datetime) -> bool:
        """Keeps the time of the first of the unbroken "not generating" reads; any other read clears it. True when the state changed."""
        before = state.get("quiet_since")
        if snap.generating is False:
            state.setdefault("quiet_since", now.isoformat())
        else:
            state.pop("quiet_since", None)
        return state.get("quiet_since") != before

    def _track_limit(self, state: dict, snap: Snapshot) -> bool:
        """Keeps the rate-limit backoff in the state file. True when it changed."""
        b = keeper_policy.limit_state(snap, self.cfg.policy())
        new = {"level": b.level, "at": b.at.isoformat(), "retried": b.retried.isoformat() if b.retried else None} if b else None
        if new == state.get("limit"):
            return False
        state.pop("limit", None)
        if new:
            state["limit"] = new
        return True

    @staticmethod
    def _stamp(state: dict, now: datetime) -> None:
        """The action's time, for the hourly cap and the minimum gap; a failed fresh chat takes this alone, so the next
        pass still opens a new chat before its start line."""
        cutoff = now - timedelta(hours=1)
        state["actions"] = [a for a in state.get("actions", []) if datetime.fromisoformat(a) > cutoff][-KEEP_ACTIONS:]
        state["actions"].append(now.isoformat())

    def _record(self, state: dict, d: Decision, now: datetime) -> None:
        state.pop("quiet_since", None)
        self._stamp(state, now)
        state["last_action"] = d.action
        nudges = state.setdefault("nudges", {})
        if d.action in (keeper_policy.START_WORKER, keeper_policy.CONTINUE, keeper_policy.RETRY) and state.get("limit"):
            state["limit"]["retried"] = now.isoformat()
        if d.action in (keeper_policy.START_WORKER, keeper_policy.CONTINUE):
            if d.action == keeper_policy.START_WORKER:
                state["starts"] = {"count": d.starts, "at": now.isoformat()}
            nudges[d.key] = {"count": d.count, "at": now.isoformat()}
        elif d.action == keeper_policy.NEW_CHAT:
            nudges.pop(d.key, None)
            if d.release:
                state.setdefault("abandoned", []).append(d.release)
                state["abandoned"] = state["abandoned"][-KEEP_ACTIONS:]

    def _pass_error(self, err: Exception) -> None:
        """A pass that raised acted on nothing; the first error of a run is a hold row with its text."""
        try:
            state = self.store.load()
            if state.get("last_reason") != "pass-error":
                self.store.log({"utc": self.deps.now().strftime(STAMP), "action": "hold", "reason": "pass-error",
                                "error": f"{type(err).__name__}: {err}"})
                state["last_reason"] = "pass-error"
                self.store.save(state)
        except (OSError, ValueError):
            pass

    def watch(self, passes: Optional[int] = None) -> None:
        n = 0
        while passes is None or n < passes:
            try:
                self.run_once()
            except Exception as err:
                self._pass_error(err)
            n += 1
            if passes is None or n < passes:
                self.deps.sleep(self.cfg.poll_seconds)

    def status(self) -> dict:
        state = self.store.load()
        now = self.deps.now()
        snap = self.snapshot(state, now)
        out = {"app": snap.app, "port": state.get("port"), "killed": snap.killed,
               "claim": snap.claim.task_id if snap.claim else None, "generating": snap.generating,
               "reply_class": keeper_policy.classify(snap.page_text or snap.reply_text, self.cfg.policy())[0],
               "decision": keeper_policy.decide(snap, self.cfg.policy()).__dict__,
               "actions_last_hour": len([a for a in snap.actions if now - a < timedelta(hours=1)])}
        if snap.app == keeper_policy.RUNNING:
            try:
                page = keeper_cdp.connect(state["port"], self.cfg.page_url_part)
                try:
                    out["selectors"] = keeper_cdp.selectors_report(page, {
                        "input": self.cfg.input_selector, "reply": self.cfg.reply_selector,
                        "generating": self.cfg.generating_selector, "new_chat": self.cfg.new_chat_selector,
                        "notice": self.cfg.notice_selector, "retry": self.cfg.retry_selector,
                        "dismiss": self.cfg.dismiss_selector})
                finally:
                    page.close()
            except keeper_cdp.CdpError as err:
                out["selectors_error"] = str(err)
        return out

    def start_app(self) -> dict:
        """Launches the app with a debug port; refuses when an app without one is running, so the window is never killed."""
        state = self.store.load()
        app = self._app(state)
        if app == keeper_policy.RUNNING:
            return {"started": False, "why": "already running with a debug port", "port": state["port"]}
        if app == keeper_policy.NO_PORT:
            return {"started": False, "why": "the app is running without a debug port; close it, then run launch again"}
        if app == keeper_policy.UNKNOWN:
            return {"started": False, "why": "the process list could not be read; run launch again"}
        port = self.deps.free_port()
        state.update(port=port, pid=self.deps.launch(self.cfg, port))
        self.store.save(state)
        self.store.log({"utc": self.deps.now().strftime(STAMP), "action": "launch", "port": port})
        return {"started": True, "port": port}


def command(board: Board, mode: str, config: Optional[str], dry_run: bool, passes: Optional[int]) -> int:
    cfg = load_config(Path(config) if config else None)
    keeper = Keeper(cfg, board, dry_run=dry_run)
    if mode == "shortcut":
        print(json.dumps(keeper_shortcut.create(cfg.shortcut, cfg.exe, config, dry_run)))
    elif mode == "launch":
        print(json.dumps(keeper.start_app()))
    elif mode == "status":
        print(json.dumps(keeper.status(), indent=2, default=str))
    elif mode == "once":
        print(json.dumps(keeper.run_once().__dict__))
    else:
        keeper.watch(passes)
    return 0
