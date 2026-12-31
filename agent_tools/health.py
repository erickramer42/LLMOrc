"""One read-only health digest of the review loop from the records' health and log files: no model, no session (ADR-0120)."""

import json
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

from agent_tools import lane_doc_sync, state_backup_record
from tasks import (
    gh_webhook_service,
    keeper,
    pool_budget,
    pr_notify,
    pr_service,
    pr_watch,
    profile_pin,
    stop_writes,
    tribunal_worker,
    worker_pool,
)
from tasks.board import Board, TaskError
from tasks.board_records import SHADOW_CALLER
from tasks.projects import ProjectError, load_project, projects_path

OK, WARN, FAIL = "OK", "WARN", "FAIL"
PR_WATCH, POOL, TRIBUNAL, CI_WATCH, WEBHOOK, KEEPER, MCP = (
    "pr-watch", "worker-pool", "tribunal-worker", "ci-watch", "webhook", "lumo-keeper", "mcp-http")
SERVICES = (PR_WATCH, POOL, TRIBUNAL, CI_WATCH, WEBHOOK, KEEPER, MCP)
PERIODS = {PR_WATCH: 20, POOL: 20, TRIBUNAL: 60, CI_WATCH: 20, WEBHOOK: 5, KEEPER: 30}
CRITICAL = (PR_WATCH, POOL)
DEMAND = (TRIBUNAL, KEEPER)
READ_MINUTES = 45
MCP_URL = "http://127.0.0.1:8765"
UNCAPPED_USD = 100_000
STATE_OK, STATE_STALE, STATE_STOPPED, STATE_ABSENT, STATE_IDLE, STATE_OFF = "ok", "stale", "stopped", "absent", "idle", "off"
KNOWN = {"service_minutes", "read_minutes", "skip", "routes", "mcp_http_url"}
PREFIX = "llmorch "
TASKS = {
    PR_WATCH: ("pr-watch {p}",),
    POOL: ("worker-pool {p}",),
    TRIBUNAL: ("tribunal-worker {p}",),
    CI_WATCH: ("ci-watch {p}",),
    WEBHOOK: ("gh-webhook {p}", "gh-webhook-repeat {p}"),
    KEEPER: ("lumo-keeper",),
    MCP: ("mcp-http",),
}
SWITCHABLE = (TRIBUNAL, MCP)
TASK_DISABLED = "its task is disabled"


@dataclass
class Config:
    periods: dict = field(default_factory=lambda: dict(PERIODS))
    read_minutes: float = READ_MINUTES
    skip: tuple = ()
    routes: dict = field(default_factory=dict)
    mcp_url: str = MCP_URL


@dataclass
class Row:
    service: str
    state: str
    last: Optional[datetime] = None
    result: str = ""
    period: Optional[float] = None
    detail: str = ""


@dataclass
class Problem:
    level: str
    where: str
    text: str
    file: str
    fix: str


@dataclass
class Report:
    project: str
    now: datetime
    rows: list
    reads: list
    keeper_stop: Optional[dict]
    stop_writes: Optional[str]
    budget: Optional[dict]
    holds: dict
    cfg: Config
    records: Path
    problems: list = field(default_factory=list)
    unnamed_tools: list = field(default_factory=list)
    shadow_cap: Optional[dict] = None
    state_backup: Optional[str] = None
    stuck_held: list = field(default_factory=list)

    @property
    def verdict(self) -> str:
        levels = {p.level for p in self.problems}
        return FAIL if FAIL in levels else WARN if WARN in levels else OK

    @property
    def code(self) -> int:
        return {OK: 0, WARN: 1, FAIL: 2}[self.verdict]


def config(entry: dict, project: str) -> Config:
    """The project's health block over the defaults; raises ProjectError on an unknown key or a bad value."""
    block = entry.get("health", {})
    if not isinstance(block, dict) or set(block) - KNOWN:
        raise ProjectError(f"project {project!r}: health takes {sorted(KNOWN)}")
    cfg = Config()
    minutes = block.get("service_minutes", {})
    good = isinstance(minutes, dict) and set(minutes) <= set(PERIODS)
    if not good or not all(isinstance(v, (int, float)) and v > 0 for v in minutes.values()):
        raise ProjectError(f"project {project!r}: health.service_minutes takes minutes by service in {sorted(PERIODS)}")
    cfg.periods.update(minutes)
    cfg.read_minutes = block.get("read_minutes", READ_MINUTES)
    cfg.skip = tuple(block.get("skip", ()))
    cfg.routes = dict(block.get("routes", {}))
    cfg.mcp_url = block.get("mcp_http_url", MCP_URL)
    if not isinstance(cfg.read_minutes, (int, float)) or cfg.read_minutes <= 0 or set(cfg.skip) - set(SERVICES):
        raise ProjectError(f"project {project!r}: health.read_minutes takes a positive number and skip names services")
    if set(cfg.routes.values()) - set(SERVICES):
        raise ProjectError(f"project {project!r}: health.routes maps a worker pattern to one of {sorted(SERVICES)}")
    return cfg


def _when(text) -> Optional[datetime]:
    try:
        when = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return when if when.tzinfo else when.astimezone()


def _age(now: datetime, then: Optional[datetime]) -> Optional[int]:
    return int((now - then).total_seconds() // 60) if then else None


def _stamped(path: Path) -> Optional[datetime]:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).astimezone()
    except OSError:
        return None


def _newest(folder: Path, pattern: str) -> Optional[datetime]:
    stamps = [t for t in (_stamped(p) for p in folder.glob(pattern)) if t]
    return max(stamps, default=None)


def _last_line_time(path: Path, key: str) -> Optional[datetime]:
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 4096))
            lines = f.read().decode("utf-8", errors="replace").splitlines()
        return _when(json.loads(lines[-1]).get(key, "").replace("Z", "+00:00"))
    except (OSError, ValueError, IndexError, AttributeError):
        return None


def _pass_row(service: str, health: Optional[dict], now: datetime, period: float) -> Row:
    last = (health or {}).get("last_pass") or {}
    when = _when(last.get("finished"))
    if when is None:
        return Row(service, STATE_ABSENT, period=period, detail="no pass has written a health file")
    stale = (_age(now, when) or 0) > period and not (health or {}).get("running")
    failed = int((health or {}).get("errors_in_a_row", 0))
    detail = f"{failed} passes in a row failed" if failed else ""
    return Row(service, STATE_STALE if stale else STATE_OK, when, str(last.get("result")), period, detail)


def _pr_watch_row(board: Board, project: str, now: datetime, period: float, entry: dict) -> Row:
    where = pr_service.paths(board, project).health
    if not entry.get("watch_task") and not where.exists():
        return Row(PR_WATCH, STATE_OFF, period=period, detail="no watch_task in projects.json and no pass has run")
    health = pr_service.read_health(where)
    row = _pass_row(PR_WATCH, health, now, period)
    found = pr_service.problems(health, now, period, expiry_days=0) if health else []
    row.detail = row.detail or "; ".join(found)
    return row


def _pool_row(board: Board, project: str, now: datetime, period: float) -> Row:
    return _pass_row(POOL, pr_service.read_health(worker_pool.paths(board, project).health), now, period)


def _ci_row(board: Board, project: str, now: datetime, period: float) -> Row:
    when = gh_webhook_service.last_pass(board, project)
    if when is None:
        covered = pr_notify.ci_line_on(board, project)
        return Row(CI_WATCH, STATE_IDLE if covered else STATE_ABSENT, period=period,
                   detail="webhook events cover CI (ci_line)" if covered else "no pass has been recorded")
    stale = (_age(now, when) or 0) > period
    return Row(CI_WATCH, STATE_STALE if stale else STATE_OK, when, "ran", period)


def _webhook_row(board: Board, project: str, now: datetime, period: float) -> Row:
    path = gh_webhook_service.state_path(board, project)
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        began = gh_webhook_service.restart_since(board, project, now)
        if began is not None:
            return Row(WEBHOOK, STATE_IDLE, began, f"restarting on new code since {began.astimezone():%H:%M}", period)
        return Row(WEBHOOK, STATE_ABSENT, period=period, detail=f"{path.name} is missing")
    beat = _when(state.get("supervisor"))
    down = sorted(k for k, v in (state.get("children") or {}).items() if v.get("state") != "up")
    flap = gh_webhook_service.forwarder_flap(board, project, now)
    found = [x for x in (gh_webhook_service.forwarder_problem(board, project, now, period), flap,
                         gh_webhook_service.code_stale(board, project)) if x]
    stale = beat is None or (_age(now, beat) or 0) > period
    result = "down: " + ", ".join(down) if down else "restarting" if flap else "up"
    kids = state.get("children") or {}
    named = "; ".join(f"{k} down, {kids[k].get('restarts', 0)} restarts, last exit {kids[k].get('last_exit')}" for k in down)
    return Row(WEBHOOK, STATE_STALE if stale or found or down else STATE_OK, beat, result, period, "; ".join(found) or named)


def _tribunal_row(board: Board, project: str, now: datetime, period: float) -> Row:
    when = _newest(tribunal_worker.folder(board), "decision_debate_*.json")
    return Row(TRIBUNAL, STATE_IDLE, when, "answered" if when else "none", period)


def _keeper_row(board: Board, now: datetime, period: float) -> Row:
    directory = board.dir.parent / "keeper"
    when = _last_line_time(directory / "actions.jsonl", "utc")
    try:
        state = json.loads((directory / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    return Row(KEEPER, STATE_IDLE, when, str(state.get("last_reason") or state.get("last_action") or ""), period)


def _mcp_row(board: Board, cfg: Config, probe: Callable[[str], bool]) -> Row:
    when = _stamped(board.dir.parent / "audit.jsonl")
    up = probe(cfg.mcp_url.rstrip("/") + "/healthz")
    return Row(MCP, STATE_OK if up else STATE_STALE, when, "answers /healthz" if up else "no answer", None)


def http_probe(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=2) as reply:
            return reply.status == 200
    except (OSError, ValueError):
        return False


def keeper_stop(board: Board) -> Optional[dict]:
    """The keeper's STOP file: its text and the reader route (worker pattern) it takes out, else None."""
    try:
        cfg = keeper.load_config()
    except (OSError, ValueError):
        cfg = keeper.Config()
    path = Path(cfg.kill_switch) if cfg.kill_switch else board.dir.parent / "keeper" / "STOP"
    try:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    return {"file": str(path), "text": text, "route": cfg.worker_pattern, "service": KEEPER}


def _route(pattern: str, cfg: Config, pool_workers: Optional[str]) -> Optional[str]:
    for prefix, service in cfg.routes.items():
        if pattern.startswith(prefix):
            return service
    if pattern.startswith("tribunal"):
        return TRIBUNAL
    if pattern.startswith("stdio"):
        return KEEPER
    return POOL if pool_workers and pattern.startswith(pool_workers) else None


def reads(board: Board, project: str, now: datetime, cfg: Config, pool_workers: Optional[str]) -> list:
    """The project's open reads with their age in minutes and the services they wait on."""
    rows, _ = pr_service.waiting(board, project)
    out = []
    for r in rows:
        when = _when(str(r["created_utc"]).replace("Z", "+00:00"))
        services = sorted({s for p in r["workers"] if (s := _route(p, cfg, pool_workers))})
        out.append({**r, "age_minutes": _age(now, when), "services": services,
                    "shadow": SHADOW_CALLER.fullmatch(str(r.get("poster") or "")) is not None})
    return out


def keeper_cap(board: Board, now: datetime) -> dict:
    """The stdio route's hourly cap: the keeper's actions in the last hour against its max_per_hour."""
    try:
        cfg = keeper.load_config()
    except (OSError, ValueError):
        cfg = keeper.Config()
    try:
        state = json.loads((board.dir.parent / "keeper" / "state.json").read_text(encoding="utf-8"))
        stamps = [_when(a) for a in state.get("actions", [])]
    except (OSError, ValueError, AttributeError):
        stamps = []
    used = sum(1 for t in stamps if t and timedelta(0) <= now - t < timedelta(hours=1))
    return {"route": cfg.worker_pattern, "used": used, "max": cfg.max_per_hour, "at_cap": used >= cfg.max_per_hour}


def budget(board: Board, project: str, now: datetime) -> Optional[dict]:
    """Today's pool spend, the cap and what is left, or None when the project has no pool."""
    try:
        spec = pool_budget.pool_spec(board, project)
        today = pool_budget.today(pool_budget.ledger_path(board, project), now, spec.limits)
    except (ProjectError, OSError, ValueError, KeyError, TaskError):
        return None
    cap = spec.limits.cap_usd
    left = None if cap >= UNCAPPED_USD else round(cap - today["spent_usd"], 4)
    cap_text = "no cap" if left is None else f"of ${cap:g} cap, ${left:.2f} left"
    line = f"pool budget {today['stage']}: ${today['spent_usd']:.2f} spent {today['day']}, {today['reads']} reads, {cap_text}"
    return {**today, "cap_usd": cap, "left_usd": left, "line": line, "pr_daily_usd": spec.limits.pr_daily_usd}


def _services(board: Board, project: str, now: datetime, cfg: Config, entry: dict, probe) -> list:
    p = cfg.periods
    rows = [_pr_watch_row(board, project, now, p[PR_WATCH], entry),
            _pool_row(board, project, now, p[POOL]) if entry.get("pool") else None,
            _tribunal_row(board, project, now, p[TRIBUNAL]) if entry.get("tribunal_task") else None,
            _ci_row(board, project, now, p[CI_WATCH]), _webhook_row(board, project, now, p[WEBHOOK]),
            _keeper_row(board, now, p[KEEPER]), _mcp_row(board, cfg, probe)]
    return [r for r in rows if r and r.service not in cfg.skip]


def task_names(service: str, project: str, entry: dict) -> list:
    """The scheduled task names that start the service: the project's own watch_task or tribunal_task, else the llmorch defaults."""
    own = entry.get({PR_WATCH: "watch_task", TRIBUNAL: "tribunal_task"}.get(service, ""))
    return [own] if isinstance(own, str) and own else [PREFIX + t.format(p=project) for t in TASKS[service]]


def _apply_disabled(rows: list, project: str, entry: dict, disabled: Optional[set]) -> None:
    """The tribunal worker and mcp-http are off, not faulted, when their own scheduled task is registered and disabled;
    `disabled` is the lower-cased names of the disabled tasks, None when the task list could not be read."""
    for row in rows:
        if row.service in SWITCHABLE and any(n.lower() in (disabled or ()) for n in task_names(row.service, project, entry)):
            row.state, row.result, row.detail = STATE_OFF, TASK_DISABLED, TASK_DISABLED


def _apply_demand(rows: list, waiting: list, now: datetime, stop: Optional[dict]) -> None:
    """A service that logs only when it answers is stale when a read held for it has outwaited its period with no answer since."""
    for row in rows:
        if row.service == KEEPER and stop:
            row.state = STATE_STOPPED
        if row.service not in DEMAND or row.state in (STATE_STOPPED, STATE_OFF):
            continue
        held = [r for r in waiting if not r["shadow"] and row.service in r["services"] and (r["age_minutes"] or 0) > (row.period or 0)]
        silent = [r for r in held if row.last is None or row.last < now - timedelta(minutes=r["age_minutes"])]
        row.state = STATE_STALE if silent else STATE_IDLE if not waiting else STATE_OK


def build(name: str, records: Path, projects_file: Optional[Path] = None, now: Optional[datetime] = None,
          probe: Optional[Callable[[str], bool]] = None, disabled: Optional[set] = None) -> Report:
    """The project's report; raises ProjectError on a bad project entry. `disabled` names the disabled scheduled tasks (lower case)."""
    now = (now or datetime.now()).astimezone()
    path = Path(projects_file or projects_path())
    board = Board(records / "tasks", projects_file=path)
    proj = load_project(name, path)
    entry = json.loads(profile_pin.read_path(path).read_text(encoding="utf-8"))["projects"][name]
    cfg = config(entry, name)
    rows = _services(board, name, now, cfg, entry, probe or http_probe)
    _apply_disabled(rows, name, entry, disabled)
    waiting = reads(board, name, now, cfg, proj.pool_workers)
    stop = keeper_stop(board)
    _apply_demand(rows, waiting, now, stop)
    try:
        holds = pr_watch.holds(board, name)
    except (OSError, ValueError, AttributeError):
        holds = {}
    return Report(name, now, rows, waiting, stop, stop_writes.reason(project=name, records=records),
                  budget(board, name, now), holds, cfg, records,
                  unnamed_tools=lane_doc_sync.missing(proj.root, proj.lane_docs) if proj.lane_docs else [],
                  shadow_cap=keeper_cap(board, now),
                  state_backup=state_backup_record.health_problem(entry, name, records, now),
                  stuck_held=pr_notify.stuck_held(board, name, now))
