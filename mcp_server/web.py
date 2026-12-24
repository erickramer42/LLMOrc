"""The optional web API and dashboard beside the MCP endpoint (ADR-0015): same queue, tokens, tenants and audit log."""

import json
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

import anyio
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from mcp_server import __version__
from mcp_server.guard import audit_extra
from mcp_server.jobs import FINISHED
from mcp_server.server import MAX_LIST, Tribunal, _parse_time
from mcp_server.tokens import ADMIN, TokenStore, effective_scopes, tenant_of
from tasks import cost_view
from tasks.board import Board

DIST = Path(__file__).resolve().parent.parent / "web" / "dist"
SRC = Path(__file__).resolve().parent.parent / "web" / "src"
EVENT_WAIT_S = 15.0
STATUS_FOR = {"unauthenticated": 401, "insufficient_scope": 403, "rate_limited": 429}
MAX_COST_DAYS = 60


class Submit(BaseModel):
    proposal: str
    diff: str = ""
    context: str = ""
    header: bool = False
    index_name: Optional[str] = None
    idempotency_key: Optional[str] = Field(default=None, max_length=128)


class Caller:
    def __init__(self, entry: Optional[dict]):
        self.id = entry["id"] if entry else None
        self.scopes = set(effective_scopes(entry.get("scopes") or [])) if entry else set()
        self.tenant = tenant_of(entry) if entry else None
        self.admin = ADMIN in self.scopes


def build_web_app(server, tokens: TokenStore, transcripts: Optional[Path] = None) -> FastAPI:
    """The API under /api and the built dashboard under /ui, for an MCP
    server built by build_server; every call is admitted by its guard and
    written to its audit log. The cost view reads session transcripts from
    transcripts when given."""
    guard = server.guard
    app = FastAPI(title="llm-orchestrator", version=__version__, docs_url=None,
                  redoc_url=None, openapi_url="/api/openapi.json")

    def caller(request: Request) -> Caller:
        auth = request.headers.get("authorization", "")
        return Caller(tokens.verify(auth[7:]) if auth.startswith("Bearer ") else None)

    def admitted(tool: str):
        def check(request: Request, who: Caller = Depends(caller)) -> Caller:
            refusal = guard.admit(who.id, who.scopes, who.tenant, tool,
                                  f"{request.method} {request.url.path}")
            request.state.audit = {"transport": "web", "caller": who.id, "tenant": who.tenant,
                                   "method": request.method, "path": request.url.path,
                                   "tool": tool, "request_id": uuid.uuid4().hex[:16]}
            if refusal is not None:
                _audit(guard, request, refusal[0], refusal[1])
                raise HTTPException(STATUS_FOR.get(refusal[0], 400), refusal[1])
            return who
        return check

    def admin_only(tool: str):
        def check(request: Request, who: Caller = Depends(admitted(tool))) -> Caller:
            if not who.admin:
                message = f"insufficient_scope: {request.url.path} needs the {ADMIN!r} scope"
                _audit(guard, request, "insufficient_scope", message)
                raise HTTPException(403, message)
            return who
        return check

    _review_routes(app, server.tribunal, guard, admitted)
    _cost_routes(app, server, guard, admin_only, transcripts)
    _dashboard_route(app)
    return app


def _review_routes(app: FastAPI, tribunal: Tribunal, guard, admitted) -> None:
    """Submit, list, read, cancel and follow reviews under /api/reviews."""

    @app.post("/api/reviews", status_code=202)
    async def submit(body: Submit, request: Request, who: Caller = Depends(admitted("review_diff"))):
        state = await _answer(guard, request, lambda: tribunal.submit(
            body.proposal, body.diff, body.context, body.header, body.index_name,
            body.idempotency_key, who.id, who.tenant, who.admin,
            request.state.audit["request_id"]))
        return state

    @app.get("/api/reviews")
    async def listing(request: Request, limit: int = 20, since: Optional[str] = None,
                      who: Caller = Depends(admitted("list_decisions"))):
        since_dt = _parse_time(since) if since else None
        rows = await _answer(guard, request, lambda: tribunal.list_reviews(
            max(1, min(limit, MAX_LIST)), since_dt, who.tenant, who.admin))
        return {"reviews": rows, "server_version": __version__}

    @app.get("/api/reviews/{record_id}")
    async def review(record_id: str, request: Request, record: bool = False,
                     who: Caller = Depends(admitted("get_decision"))):
        return await _answer(guard, request, lambda: tribunal.describe(
            record_id, record, who.tenant, who.admin))

    @app.post("/api/reviews/{record_id}/cancel")
    async def cancel(record_id: str, request: Request,
                     who: Caller = Depends(admitted("cancel_review"))):
        def run() -> dict:
            if tribunal.queue.cancel(record_id, who.id) is None:
                raise ToolError(f"no review {record_id} submitted by you on this server")
            return tribunal.describe(record_id, tenant=who.tenant, admin=who.admin)
        return await _answer(guard, request, run)

    @app.get("/api/reviews/{record_id}/events")
    async def events(record_id: str, request: Request,
                     who: Caller = Depends(admitted("get_decision"))):
        first = await _answer(guard, request, lambda: tribunal.describe(
            record_id, tenant=who.tenant, admin=who.admin))
        if isinstance(first, JSONResponse):
            return first
        return StreamingResponse(_stream(tribunal, record_id, who, first, request),
                                 media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store"})


def _cost_routes(app: FastAPI, server, guard, admin_only,
                 transcripts: Optional[Path]) -> None:
    """The admin's project names and cost views under /api."""
    board = Board(server.board_code.directory, server.board_code.projects_file)
    sessions = cost_view.Sessions(Path(transcripts)) if transcripts else None

    @app.get("/api/projects")
    async def project_names(request: Request, who: Caller = Depends(admin_only("cost_view"))):
        return await _answer(guard, request, _cost_call(lambda: cost_view.projects(board)))

    @app.get("/api/costs")
    async def costs(request: Request, project: str, days: int = 14,
                    who: Caller = Depends(admin_only("cost_view"))):
        span = max(1, min(days, MAX_COST_DAYS))
        return await _answer(guard, request, _cost_call(
            lambda: cost_view.view(board, project, span, datetime.now().astimezone())))

    @app.get("/api/costs/sessions")
    async def session_costs(request: Request, days: int = 7,
                            who: Caller = Depends(admin_only("cost_view"))):
        if sessions is None:
            message = "no transcript folder: the server reads one from LLMORCH_TRANSCRIPTS_DIR"
            _audit(guard, request, "not_found", message)
            raise HTTPException(404, message)
        span = max(1, min(days, MAX_COST_DAYS))
        return await _answer(guard, request, _cost_call(
            lambda: sessions.view(span, datetime.now().astimezone())))


def _dashboard_route(app: FastAPI) -> None:
    """The built dashboard under /ui, with a warning when it is behind its sources."""
    behind = stale_dist(DIST, SRC)
    if behind:
        logging.warning(behind)

    @app.get("/ui/{path:path}")
    async def dashboard(path: str = ""):
        target = (DIST / path).resolve()
        if not DIST.is_dir():
            raise HTTPException(404, "the dashboard is not built: npm run build in web/")
        if not target.is_file() or DIST.resolve() not in target.parents:
            target = DIST / "index.html"
        return FileResponse(target)


def stale_dist(dist: Path, src: Path) -> Optional[str]:
    """Why the built dashboard is behind its sources, None when it is not or
    there is nothing to compare."""
    try:
        built = min(p.stat().st_mtime for p in dist.rglob("*") if p.is_file())
        edited = max((p for p in src.rglob("*") if p.is_file()), key=lambda p: p.stat().st_mtime)
    except (OSError, ValueError):
        return None
    if edited.stat().st_mtime <= built:
        return None
    return (f"web/dist is older than web/src/{edited.relative_to(src).as_posix()}: the dashboard "
            "served at /ui is out of date; run npm run build in web/")


def _cost_call(work):
    """work with a damaged or missing ledger, task record, prices or
    savings file as a ToolError, which _answer turns into a 400 naming it."""
    def run():
        try:
            return work()
        except (ValueError, OSError, KeyError) as exc:
            raise ToolError(f"cost view: {exc}") from None
    return run


def _audit(guard, request: Request, outcome: str, error: Optional[str] = None,
           **fields) -> None:
    entry = dict(getattr(request.state, "audit", {}) or {})
    entry.update(outcome=outcome, **fields)
    if error:
        entry["error"] = error[:200]
    guard.audit.write(entry)


async def _answer(guard, request: Request, work):
    """Run work off the event loop; a ToolError is a 404 (an unknown or
    another tenant's review) or a 400, audited either way."""
    extra: dict = {}

    def run():
        token = audit_extra.set(extra)
        try:
            return work()
        finally:
            audit_extra.reset(token)
    try:
        result = await anyio.to_thread.run_sync(run)
    except ToolError as exc:
        message = str(exc)
        _audit(guard, request, "tool_error", message, **extra)
        status = 404 if message.startswith(("unknown review", "no review")) else 400
        return JSONResponse({"detail": message}, status_code=status)
    _audit(guard, request, "ok", **extra, **{k: result[k] for k in ("record_id", "status")
                                             if isinstance(result, dict) and k in result})
    return result


async def _stream(tribunal: Tribunal, record_id: str, who: Caller, state, request: Request):
    """Server-sent events: one status event per change of state, round or
    agent, a comment every EVENT_WAIT_S to keep the connection, and a done
    event with the verdict."""
    last = None
    while True:
        key = (state["status"], state.get("round"), state.get("agent"))
        if key != last:
            name = "done" if state["status"] in FINISHED else "status"
            yield f"event: {name}\ndata: {json.dumps(state, default=str)}\n\n"
            if name == "done":
                return
            last = key
        else:
            yield ": waiting\n\n"
        if await request.is_disconnected():
            return
        await anyio.to_thread.run_sync(tribunal.queue.wait_for_change, record_id, key,
                                       EVENT_WAIT_S)
        state = await anyio.to_thread.run_sync(
            lambda: tribunal.describe(record_id, tenant=who.tenant, admin=who.admin))
