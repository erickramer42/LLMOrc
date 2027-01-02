"""The routes block each project needs for what it sends today (`python -m tasks routes`), from config, board and environment; no model, nothing written."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from tasks import routes
from tasks.board import Board
from tasks.projects import projects_path

NO_MODEL = "<the --model its command names>"


@dataclass(frozen=True)
class Project:
    """What a project's sources read: its name and entry in the projects file at where, the board and the queue reader."""
    name: str
    entry: dict
    where: Path
    board: Board
    queued: Callable


def _dispatch(p: Project):
    """The project's dispatch config, None when its entry has no dispatch block; raises when it cannot be read."""
    from tasks import dispatch_config

    try:
        return dispatch_config.load(p.name, p.where)
    except dispatch_config.NoDispatch:
        return None


def _client_lines(p: Project) -> List[str]:
    """The headless client's lines for fix_models, the saver and the fix model arm (a job's), and the reads that are on (a
    read's), each on the host the client is sent to (routes.client_lines)."""
    cfg = _dispatch(p)
    if cfg is None:
        return []
    jobs = [*cfg.fix_models, *([cfg.saver.model] if cfg.saver and cfg.saver.model else []),
            *([cfg.fix_model_arm.model] if getattr(cfg, "fix_model_arm", None) else [])]
    reads = [r.model for r in (cfg.pre_read, cfg.safety_read, cfg.hand_read, cfg.headless_check) if r is not None and getattr(r, "on", True)]
    return [*(x for m in jobs if m for x in routes.client_lines(cfg, m)),
            *(x for m in reads if m for x in routes.client_lines(cfg, m, read=True))]


def queued_models(cfg) -> List[str]:
    """The models the project's queued items name; raises when the queue cannot be read."""
    from tasks import dispatch

    return [item.model for item in dispatch.queue_of(cfg).items]


def _queue_lines(p: Project) -> List[str]:
    """The headless client's line for each model a queued item names."""
    cfg = _dispatch(p)
    return [] if cfg is None else [x for m in p.queued(cfg) if m for x in routes.client_lines(cfg, m)]


def _pool_spec(p: Project):
    """The project's pool, None when its entry has none; raises ProjectError when it cannot be read."""
    from tasks import pool_budget

    return pool_budget.pool_spec(p.board, p.name) if "pool" in p.entry else None


def _pool_route(spec, model: str) -> str:
    """The line of the pool's command (worker_pool.pool_argv) on the model."""
    from tasks import worker_pool

    return routes.entry(routes.command_route(worker_pool.pool_argv(spec, model))[0], model)


def _pool_lines(p: Project) -> List[str]:
    """worker:<family> of the pool's worker names and its command on the strong and the light model."""
    spec = _pool_spec(p)
    if spec is None:
        return []
    return [*routes.worker_line(spec.prefix), *(_pool_route(spec, m) for m in dict.fromkeys((spec.strong, spec.light)))]


def _side_lines(p: Project) -> List[str]:
    """The pool's side route (pool.route): its command on its model, which worker_pool.route_spec reads and credit_check
    sends on."""
    from tasks import worker_pool

    spec = _pool_spec(p)
    if spec is None or spec.route is None:
        return []
    return [_pool_route(worker_pool.route_spec(spec), spec.route.model)]


def _board_lines(p: Project) -> List[str]:
    """worker:<family> of each worker that claimed one of the project's board tasks and of each family an open one is held
    for."""
    out: List[str] = []
    for path in sorted(p.board.dir.glob("task_*.json")) if p.board.dir.is_dir() else []:
        try:
            task = json.loads(path.read_text(encoding="utf-8"))
            mine = task.get("project") == p.name
            worker = (task.get("claim") or {}).get("worker") if mine else None
            held = (task.get("workers") or []) if mine else []
        except (OSError, ValueError, AttributeError):
            continue
        for name in [worker, *held] if isinstance(held, list) else [worker]:
            out += routes.worker_line(name) if isinstance(name, str) else []
    return out


def _escape_lines(p: Project) -> List[str]:
    """The escape labeler's command (escape_loop.label.lumo_command) when it is on with the lumo route."""
    from tasks import escape_loop

    cfg = escape_loop.settings(p.board, p.name)
    if not cfg["on"] or not cfg["lumo_command"] or "lumo" not in cfg["routes"]:
        return []
    return [_command_line(cfg["lumo_command"])]


def _repro_lines(p: Project) -> List[str]:
    """M-63's repro worker (eval_harness/m63_repro.worker_command) for a project with a repro rule, once the verifier's
    command names its program."""
    from llmorch import config

    if "repro" not in p.entry or not config.VERIFY_COMMAND:
        return []
    from eval_harness import m63_repro

    return [_command_line(m63_repro.worker_command())]


def _command_line(command) -> str:
    route, model = routes.command_route(command)
    return routes.entry(route, model or NO_MODEL)


def _provider_lines() -> List[str]:
    """Each model of config.MODELS on its reader provider's host (agent_client), none for a loopback host."""
    from llmorch import agent_client, config

    return [line for model in dict.fromkeys(config.MODELS.values()) for line in _local_line(agent_client, model)]


def _local_line(agent_client, model: str) -> List[str]:
    return _url_line(agent_client.PROVIDERS[agent_client.provider_for(model)]["url"], model)


def _url_line(url: str, model: str) -> List[str]:
    route = routes.local_route(url)
    return [] if routes.is_loopback(route[len(routes.LOCAL) + 1:]) else [routes.entry(route, model)]


def _review_host_lines(p: Project) -> List[str]:
    """The local shadow check's model on each model server a hosts.json host the profile's lanes.json hosts.steps.review
    may send it to names by model_url_env (ADR-0242 step 6, host_place.model_server), when local is a shadow checker;
    none for a loopback server."""
    import os

    from agent_tools import host_place, hosts
    from llmorch import config

    profile = p.entry.get("profile")
    if "local" not in config.SHADOW_CHECKERS or not isinstance(profile, str) or not profile.strip():
        return []
    lanes = p.where.parent / profile / "lanes.json"
    if not lanes.is_file():
        return []
    data = json.loads(lanes.read_text(encoding="utf-8"))
    spec = host_place.steps(data.get("hosts") if isinstance(data, dict) else None).get("review")
    filed = hosts.load(p.where.parent / hosts.FILE) if spec is not None else []
    return [line for h in filed if h.model_url_env and host_place.holds(h, spec) and not host_place.server_why(h, os.environ)
            for line in _url_line(os.environ[h.model_url_env].strip(), config.SHADOW_LOCAL_MODEL)]


def _local_shadow_lines() -> List[str]:
    """The local shadow check's model on its provider's host, when local is a shadow checker."""
    from llmorch import agent_client, config

    return _local_line(agent_client, config.SHADOW_LOCAL_MODEL) if "local" in config.SHADOW_CHECKERS else []


def _lumo_lines() -> List[str]:
    """The Lumo shadow check's two lines (pr_shadow.LUMO_FAMILIES), when lumo is a shadow checker."""
    from llmorch import config
    from tasks import pr_shadow

    return [routes.entry(routes.WORKER, f) for f in pr_shadow.LUMO_FAMILIES] if "lumo" in config.SHADOW_CHECKERS else []


def _env_command(name: str) -> Callable[[], List[str]]:
    def lines() -> List[str]:
        from llmorch import config

        command = getattr(config, name)
        return [_command_line(command)] if command else []
    lines.__doc__ = f"The line of config.{name}, when it is set."
    return lines


PROJECT_SOURCES: Dict[str, Callable[[Project], List[str]]] = {
    "dispatch client": _client_lines,
    "queue": _queue_lines,
    "pool": _pool_lines,
    "pool side route": _side_lines,
    "board": _board_lines,
    "escape labeler": _escape_lines,
    "m63 repro": _repro_lines,
    "review host": _review_host_lines,
}
ENV_SOURCES: Dict[str, Callable[[], List[str]]] = {
    "reader providers": _provider_lines,
    "local shadow": _local_shadow_lines,
    "lumo shadow": _lumo_lines,
    "hosted check": _env_command("HOSTED_CHECK_COMMAND"),
    "verifier": _env_command("VERIFY_COMMAND"),
    "m54 labeler": _env_command("M54_LABELER_COMMAND"),
}
SOURCES = (*PROJECT_SOURCES, *ENV_SOURCES)


def _read(sources: Iterable[Tuple[str, Callable[[], List[str]]]]) -> Tuple[List[str], List[str]]:
    """The lines of each source, and `<source>: <error>` for each that could not be read."""
    lines: List[str] = []
    unread: List[str] = []
    for name, source in sources:
        try:
            lines += source()
        except Exception as exc:  # noqa: BLE001 - any failure leaves the block short, so it is named, never dropped
            unread.append(f"{name}: {' '.join(str(exc).split())[:300] or type(exc).__name__}")
    return lines, unread


def plan(path: Optional[Path] = None, board: Optional[Board] = None, queued: Callable = queued_models,
         shared: Optional[Iterable[str]] = None) -> Dict[str, dict]:
    """Per project in the projects file: the block that lists what it sends now and what its block lists already
    (`routes`), the lines it lacks (`missing`, empty when its block covers it), each source that could not be read with
    its error (`unread`, so the block is short) and why its block is refused when it is. shared stands in for the
    environment's sources."""
    where = Path(path or projects_path())
    board = board or Board(projects_file=where)
    data = json.loads(where.read_text(encoding="utf-8"))
    common, common_unread = _read(ENV_SOURCES.items()) if shared is None else (list(shared), [])
    out: Dict[str, dict] = {}
    for name, entry in sorted((data.get("projects") or {}).items()):
        p = Project(name, entry if isinstance(entry, dict) else {}, where, board, queued)
        need, unread = _read((source, lambda f=f, p=p: f(p)) for source, f in PROJECT_SOURCES.items())
        need += common
        unread += common_unread
        try:
            have: Optional[tuple] = routes.block(name, where)
            why = ""
        except routes.RouteRefused as exc:
            have, why = None, str(exc)
        kept: Set[str] = set(have or ())
        out[name] = {"routes": {"allow": sorted(set(need) | kept)}, "missing": sorted(set(need) - kept),
                     **({"unread": unread} if unread else {}), **({"refused": why} if why else {}),
                     **({"no_block": True} if have is None and not why else {})}
    return out


def command(board: Board, queued: Callable = queued_models) -> int:
    """Prints the plan; 1 when a project names a source that could not be read, or the projects file cannot be."""
    try:
        out = plan(board.projects_file, board, queued)
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": f"the projects file cannot be read: {exc}"}))
        return 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 1 if any(p.get("unread") for p in out.values()) else 0
