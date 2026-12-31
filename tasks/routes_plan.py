"""The routes block each project needs for what it sends today (`python -m tasks routes`), from config, board and environment; no model, nothing written."""

import json
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Set

from tasks import routes
from tasks.board import Board
from tasks.projects import ProjectError, projects_path


def _client_lines(name: str, path: Path, queued: Callable) -> List[str]:
    """The headless client's lines: each model a queued item, fix_models, the reads and the saver name on dispatch.client."""
    from tasks import dispatch_config

    try:
        cfg = dispatch_config.load(name, path)
    except (dispatch_config.DispatchError, ProjectError, OSError, ValueError, KeyError, TypeError):
        return []
    models = [*queued(cfg), *cfg.fix_models, *(r.model for r in (cfg.pre_read, cfg.safety_read, cfg.hand_read,
                                                                cfg.headless_check) if r is not None and getattr(r, "on", True)),
              *([cfg.saver.model] if cfg.saver and cfg.saver.model else [])]
    route = routes.client_route(cfg.client)
    return [routes.entry(route, m) for m in models if m]


def queued_models(cfg) -> List[str]:
    """The models the project's queued items name; none when the queue cannot be read."""
    from tasks import dispatch

    try:
        return [item.model for item in dispatch.queue_of(cfg).items]
    except Exception:  # noqa: BLE001 - an unreadable queue only leaves its models out
        return []


def _pool_lines(board: Board, name: str) -> List[str]:
    from tasks import pool_budget

    try:
        spec = pool_budget.pool_spec(board, name)
    except ProjectError:
        return []
    out = [routes.entry(routes.WORKER, routes.worker_family(spec.prefix))] if routes.worker_family(spec.prefix) else []
    for model in dict.fromkeys((spec.strong, spec.light)):
        route = routes.command_route([a.replace(pool_budget.MODEL_SLOT, model) for a in spec.command])[0]
        out.append(routes.entry(route, model))
    return out


def _board_lines(board: Board, name: str) -> List[str]:
    """worker:<family> of each worker that claimed one of the project's board tasks."""
    out: List[str] = []
    for path in sorted(board.dir.glob("task_*.json")) if board.dir.is_dir() else []:
        try:
            task = json.loads(path.read_text(encoding="utf-8"))
            worker = (task.get("claim") or {}).get("worker") if task.get("project") == name else None
        except (OSError, ValueError, AttributeError):
            continue
        out += routes.worker_line(worker) if isinstance(worker, str) else []
    return out


def _model_lines() -> List[str]:
    """The reader providers, the hosted check and the shadow checks this process's environment names: a loopback host
    needs no line."""
    from llmorch import agent_client, config

    out: List[str] = []
    for model in dict.fromkeys((*config.MODELS.values(), config.SHADOW_LOCAL_MODEL)):
        route = routes.local_route(config.PROVIDERS[agent_client.provider_for(model)]["url"])
        if not routes.is_loopback(route[len(routes.LOCAL) + 1:]):
            out.append(routes.entry(route, model))
    if config.HOSTED_CHECK_COMMAND:
        route, model = routes.command_route(config.HOSTED_CHECK_COMMAND)
        out.append(routes.entry(route, model or "<the --model its command names>"))
    if "lumo" in config.SHADOW_CHECKERS:
        out.append(routes.entry(routes.WORKER, "stdio"))
    return out


def _escape_lines(board: Board, name: str) -> List[str]:
    from tasks import escape_loop

    try:
        cfg = escape_loop.settings(board, name)
    except ProjectError:
        return []
    if not cfg["on"] or not cfg["lumo_command"] or "lumo" not in cfg["routes"]:
        return []
    route, model = routes.command_route(cfg["lumo_command"])
    return [routes.entry(route, model or "<the --model its command names>")]


def plan(path: Optional[Path] = None, board: Optional[Board] = None, queued: Callable = queued_models,
         shared: Optional[Iterable[str]] = None) -> Dict[str, dict]:
    """Per project in the projects file: the block that lists what it sends now and what its block lists already
    (`routes`), the lines it lacks (`missing`, empty when its block covers it) and why its block is refused when it is."""
    where = Path(path or projects_path())
    board = board or Board(projects_file=where)
    data = json.loads(where.read_text(encoding="utf-8"))
    common = list(_model_lines() if shared is None else shared)
    out: Dict[str, dict] = {}
    for name in sorted((data.get("projects") or {})):
        need = [*_client_lines(name, where, queued), *_pool_lines(board, name), *_board_lines(board, name),
                *_escape_lines(board, name), *common]
        try:
            have: Optional[tuple] = routes.block(name, where)
            why = ""
        except routes.RouteRefused as exc:
            have, why = None, str(exc)
        kept: Set[str] = set(have or ())
        out[name] = {"routes": {"allow": sorted(set(need) | kept)}, "missing": sorted(set(need) - kept),
                     **({"refused": why} if why else {}), **({"no_block": True} if have is None and not why else {})}
    return out
