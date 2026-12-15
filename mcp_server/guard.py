"""Scopes, limits and the audit log around every tool call and resource
read, on both transports (ADR-0004).

One server middleware: it names the caller (the token's id over HTTP,
`stdio` otherwise), refuses a call outside the caller's scopes or over a
limit, runs the call, and appends one audit line. The diff, context,
proposal, findings and a task answer's items never reach the log: only their SHA-256 and size
do, and a caller is named by its token's id, never the token.
"""

import contextvars
import hashlib
import json
import threading
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional, Tuple

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.shared.exceptions import MCPError
from mcp_types import (
    CLIENT_CAPABILITIES_META_KEY,
    CLIENT_INFO_META_KEY,
    INVALID_REQUEST,
    PROTOCOL_VERSION_META_KEY,
    CallToolResult,
    TextContent,
)
from pydantic import BaseModel

from mcp_server import __version__
from mcp_server.tokens import ADMIN, DEFAULT_TENANT, LOCAL_TENANT, READ, REVIEW, SCOPES

REDACTED_ARGS = ("proposal", "diff", "context", "findings", "items", "note")
# Tools that need the review scope, and of those the ones that run the GPU
REVIEW_TOOLS = ("review_diff", "cancel_review", "verify_findings", "claim_task",
                "submit_result")
GPU_TOOLS = ("review_diff",)
AUDITED = ("tools/call", "resources/read")
MAX_CLIENT_FIELD_CHARS = 200
MAX_CAPABILITIES_CHARS = 2000
MAX_CLIENTS_SEEN = 1000
STDIO_CALLER = "stdio"
STDIO_WORKER = f"{STDIO_CALLER}-{uuid.uuid4().hex[:8]}"

# The caller of the request being handled, for the tools (review_diff
# records who submitted a review)
current_caller: contextvars.ContextVar[str] = contextvars.ContextVar("caller", default=STDIO_CALLER)
current_request: contextvars.ContextVar[str] = contextvars.ContextVar("request", default="")
current_transport: contextvars.ContextVar[str] = contextvars.ContextVar("transport",
                                                                       default="stdio")
current_tenant: contextvars.ContextVar[str] = contextvars.ContextVar("tenant",
                                                                    default=LOCAL_TENANT)
current_admin: contextvars.ContextVar[bool] = contextvars.ContextVar("admin", default=True)
audit_extra: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar("audit_extra",
                                                                            default=None)


def note_audit(**fields) -> None:
    """Add fields to the audit line of the request being handled."""
    extra = audit_extra.get()
    if extra is not None:
        extra.update(fields)


def _short(value) -> Optional[str]:
    return None if value is None else str(value)[:MAX_CLIENT_FIELD_CHARS]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def redact(arguments: dict) -> dict:
    """Arguments for the log: reviewed text, and findings that quote it,
    by hash and size only."""
    out = {}
    for key, value in (arguments or {}).items():
        if key in REDACTED_ARGS and isinstance(value, str):
            out[key] = {"sha256": hashlib.sha256(value.encode("utf-8")).hexdigest(),
                        "chars": len(value)}
        elif key in REDACTED_ARGS and isinstance(value, list):
            text = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
            out[key] = {"sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                        "items": len(value)}
        elif key in REDACTED_ARGS:
            out[key] = {"type": type(value).__name__}
        else:
            out[key] = value
    return out


class AuditLog:
    """Append-only JSON lines; one write per line under a lock."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def write(self, entry: dict) -> None:
        line = json.dumps({"time_utc": _now(), "server_version": __version__, **entry},
                          ensure_ascii=False, default=str)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(line + "\n")


class RateLimiter:
    """Sliding windows per caller: calls a minute and review submissions an
    hour. In memory: a restart resets them."""

    def __init__(self, calls_per_min: int, reviews_per_hour: int,
                 clock: Callable[[], float] = time.monotonic):
        self.calls_per_min = calls_per_min
        self.reviews_per_hour = reviews_per_hour
        self.clock = clock
        self._calls = defaultdict(deque)
        self._reviews = defaultdict(deque)
        self._tenant_reviews = defaultdict(deque)
        self._lock = threading.Lock()

    @staticmethod
    def _take(window: deque, limit: int, span: float, now: float) -> Optional[float]:
        """None if a slot was taken, else seconds until one frees."""
        while window and window[0] <= now - span:
            window.popleft()
        if len(window) >= limit:
            return window[0] + span - now if window else span  # a limit of 0 refuses all
        window.append(now)
        return None

    def take_call(self, caller: str) -> Optional[float]:
        with self._lock:
            return self._take(self._calls[caller], self.calls_per_min, 60.0, self.clock())

    def take_review(self, caller: str) -> Optional[float]:
        with self._lock:
            return self._take(self._reviews[caller], self.reviews_per_hour, 3600.0, self.clock())

    def take_tenant_review(self, tenant: str, limit: int) -> Optional[float]:
        with self._lock:
            return self._take(self._tenant_reviews[tenant], limit, 3600.0, self.clock())


def _as_dict(result) -> dict:
    if isinstance(result, BaseModel):
        return result.model_dump(by_alias=True, exclude_none=True)
    return dict(result or {})


def _first_line(result: dict) -> str:
    for block in result.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "text":
            return (block.get("text") or "").splitlines()[0][:200] if block.get("text") else ""
    return ""


class Guard:
    """The server middleware. transport is "stdio" or "http"; over HTTP a
    request without an accepted token never reaches here (the SDK's bearer
    middleware answers 401), and one that does anyway is refused."""

    def __init__(self, transport: str, audit: AuditLog, limiter: RateLimiter,
                 active_reviews: Callable[[str], int], max_reviews_per_caller: int,
                 metrics=None, tenant_quota: Callable[[str], dict] = lambda _t: {},
                 tenant_active: Callable[[str], int] = lambda _t: 0):
        self.metrics = metrics
        self.tenant_quota = tenant_quota
        self.tenant_active = tenant_active
        self.transport = transport
        self.audit = audit
        self.limiter = limiter
        self.active_reviews = active_reviews
        self.max_reviews_per_caller = max_reviews_per_caller
        self._clients: set = set()

    def _caller(self):
        token = get_access_token()
        if token is not None:
            tenant = str((token.claims or {}).get("tenant") or DEFAULT_TENANT)
            return token.client_id, set(token.scopes), tenant
        if self.transport == "stdio":
            return STDIO_CALLER, set(SCOPES), LOCAL_TENANT
        return None, set(), None

    def _tenant_refusal(self, tenant: str) -> Optional[str]:
        """Why the tenant's quota refuses another review, or None."""
        quota = self.tenant_quota(tenant)
        most = quota.get("max_active")
        if isinstance(most, int) and self.tenant_active(tenant) >= most:
            return (f"rate_limited: tenant {tenant} has {most} reviews queued or running, "
                    "its limit; retry when one finishes")
        hourly = quota.get("reviews_per_hour")
        if isinstance(hourly, int):
            wait = self.limiter.take_tenant_review(tenant, hourly)
            if wait is not None:
                return (f"rate_limited: tenant {tenant} is over {hourly} reviews an hour; "
                        f"retry in {wait:.0f} s")
        return None

    def admit(self, caller: Optional[str], scopes: set, tenant: Optional[str],
              tool: Optional[str], label: str) -> Optional[Tuple[str, str]]:
        """(outcome, message) refusing a call, or None: the scope the tool
        needs, the call rate, and for a GPU tool the caller's and the
        tenant's review limits. Shared by the MCP middleware and the web API."""
        if caller is None:
            return "unauthenticated", "unauthenticated: no accepted token"
        needed = REVIEW if tool in REVIEW_TOOLS else READ
        if needed not in scopes:
            return "insufficient_scope", f"insufficient_scope: {label} needs the {needed!r} scope"
        wait = self.limiter.take_call(caller)
        if wait is not None:
            return "rate_limited", (f"rate_limited: over {self.limiter.calls_per_min} "
                                    f"calls a minute; retry in {wait:.0f} s")
        if tool in GPU_TOOLS:
            active = self.active_reviews(caller)
            if active >= self.max_reviews_per_caller:
                return "rate_limited", (f"rate_limited: {active} of your reviews are queued or "
                                        f"running (limit {self.max_reviews_per_caller}); "
                                        "retry when one finishes")
            wait = self.limiter.take_review(caller)
            if wait is not None:
                return "rate_limited", (f"rate_limited: over {self.limiter.reviews_per_hour} "
                                        f"reviews an hour; retry in {wait:.0f} s")
            refusal = self._tenant_refusal(tenant)
            if refusal is not None:
                return "rate_limited", refusal
        return None

    def _audit_client(self, event: str, info, caps, protocol_version) -> None:
        info = info if isinstance(info, dict) else {}
        caps = caps if isinstance(caps, dict) else {}
        if len(json.dumps(caps, default=str)) > MAX_CAPABILITIES_CHARS:
            caps = {"keys": sorted(caps)}
        caller, _scopes, tenant = self._caller()
        fields = {"client_name": _short(info.get("name")),
                  "client_version": _short(info.get("version")),
                  "protocol_version": _short(protocol_version)}
        if event == "client_envelope":
            seen = json.dumps([caller, fields, caps], sort_keys=True, default=str)
            if seen in self._clients:
                return
            if len(self._clients) >= MAX_CLIENTS_SEEN:
                self._clients.clear()
            self._clients.add(seen)
        self.audit.write({"transport": self.transport, "caller": caller, "tenant": tenant,
                          "event": event, **fields, "sampling": "sampling" in caps,
                          "capabilities": caps})

    def _audit_handshake(self, ctx) -> None:
        """The client's identity and capabilities: an `initialize` request each
        time, a per-request `_meta` envelope (2026 protocol) the first time a
        caller sends that client and capability set."""
        params = ctx.params or {}
        if ctx.method == "initialize":
            self._audit_client("initialize", params.get("clientInfo"), params.get("capabilities"),
                               params.get("protocolVersion"))
            return
        meta = params.get("_meta")
        if isinstance(meta, dict) and PROTOCOL_VERSION_META_KEY in meta:
            self._audit_client("client_envelope", meta.get(CLIENT_INFO_META_KEY),
                               meta.get(CLIENT_CAPABILITIES_META_KEY),
                               meta.get(PROTOCOL_VERSION_META_KEY))

    async def __call__(self, ctx, call_next):
        if ctx.request_id is not None:
            self._audit_handshake(ctx)
        if ctx.request_id is None or ctx.method not in AUDITED:
            return await call_next(ctx)
        started = time.monotonic()
        params = dict(ctx.params or {})
        is_tool = ctx.method == "tools/call"
        name = params.get("name") if is_tool else None
        caller, scopes, tenant = self._caller()
        request_id = uuid.uuid4().hex[:16]
        entry = {"transport": self.transport, "caller": caller, "tenant": tenant,
                 "method": ctx.method, "request_id": request_id}
        extra: dict = {}
        if is_tool:
            entry.update(tool=name, arguments=redact(params.get("arguments") or {}))
        else:
            entry["uri"] = params.get("uri")

        def done():
            entry["duration_ms"] = round((time.monotonic() - started) * 1000)
            entry.update(extra)
            self.audit.write(entry)
            if self.metrics is not None:
                self.metrics.call(name or ctx.method, entry["outcome"],
                                  entry["duration_ms"] / 1000)

        def refuse(outcome: str, message: str):
            entry.update(outcome=outcome, error=message)
            done()
            if is_tool:
                return CallToolResult(content=[TextContent(type="text", text=message)],
                                      is_error=True)
            raise MCPError(code=INVALID_REQUEST, message=message)

        refusal = self.admit(caller, scopes, tenant, name, name or ctx.method)
        if refusal is not None:
            return refuse(*refusal)

        resets = [(current_caller, current_caller.set(caller)),
                  (current_request, current_request.set(request_id)),
                  (current_transport, current_transport.set(self.transport)),
                  (current_tenant, current_tenant.set(tenant)),
                  (current_admin, current_admin.set(ADMIN in scopes)),
                  (audit_extra, audit_extra.set(extra))]
        try:
            result = await call_next(ctx)
        except Exception as exc:
            entry.update(outcome="error", error=f"{type(exc).__name__}: "
                         f"{str(exc).splitlines()[0][:200] if str(exc) else ''}")
            done()
            raise
        finally:
            for var, token in reversed(resets):
                var.reset(token)
        data = _as_dict(result)
        if is_tool and data.get("isError"):
            entry.update(outcome="tool_error", error=_first_line(data))
        else:
            entry["outcome"] = "ok"
            structured = data.get("structuredContent") or {}
            for key in ("record_id", "status", "final_verdict", "model_tokens", "counts"):
                if structured.get(key) is not None:
                    entry[key] = structured[key]
        done()
        return result


class HttpRefusals:
    """ASGI wrapper that writes an audit line for each HTTP request refused
    before MCP: 401 (no accepted token), 403 (an Origin not allowed), 421
    (a Host not allowed). Lifespan and other scopes pass through."""

    REFUSED = (401, 403, 421)

    def __init__(self, app, audit: AuditLog):
        self.app = app
        self.audit = audit

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        async def watch(message):
            # The line is written before the response starts, so no client sees a refusal
            # that the log does not yet hold.
            if message.get("type") == "http.response.start" and \
                    message.get("status") in self.REFUSED:
                client = scope.get("client")
                self.audit.write({"transport": "http", "caller": None, "event": "http_refused",
                                  "status": message["status"], "method": scope.get("method"),
                                  "path": scope.get("path"),
                                  "client": client[0] if client else None})
            await send(message)
        await self.app(scope, receive, watch)
