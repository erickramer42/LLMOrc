"""The server over Streamable HTTP (ADR-0004): bearer tokens on every
request, DNS rebinding protection always on, refused requests audited.

It binds to loopback unless told otherwise; another host needs TLS or an
explicit --insecure-http, and the server refuses to start without tokens.
"""

import ipaddress
import os
from dataclasses import dataclass
from typing import List, Optional

from mcp.server.transport_security import TransportSecuritySettings

from mcp_server.guard import AuditLog, HttpRefusals
from mcp_server.health import HealthEndpoints
from mcp_server.metrics import MetricsEndpoint
from mcp_server.server import Settings, build_server
from mcp_server.tokens import TokenStore

LOOPBACK_NAMES = ("localhost",)


@dataclass(frozen=True)
class HttpOptions:
    host: str = "127.0.0.1"
    port: int = 8765
    certfile: Optional[str] = None
    keyfile: Optional[str] = None
    insecure_http: bool = False


def is_loopback(host: str) -> bool:
    if host in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _env_list(name: str) -> List[str]:
    return [v.strip() for v in (os.environ.get(name) or "").split(",") if v.strip()]


def check_options(opts: HttpOptions, settings: Settings) -> None:
    """Refuse a configuration that would serve without protection."""
    if bool(opts.certfile) != bool(opts.keyfile):
        raise ValueError("--certfile and --keyfile go together")
    if not is_loopback(opts.host) and not opts.certfile and not opts.insecure_http:
        raise ValueError(f"{opts.host} is not a loopback address: serve it with --certfile "
                         "and --keyfile, or pass --insecure-http to send tokens in clear text")
    if not TokenStore(settings.tokens_path).entries():
        raise ValueError(f"no tokens in {settings.tokens_path}: add one with "
                         "python -m mcp_server token add <id> --scope review")


def security_settings(opts: HttpOptions) -> TransportSecuritySettings:
    """Host and Origin checks for this binding, plus LLMORCH_ALLOWED_HOSTS
    and LLMORCH_ALLOWED_ORIGINS. A request without an Origin passes."""
    hosts = [f"{opts.host}:{opts.port}"]
    origins = []
    if is_loopback(opts.host):
        hosts += [f"127.0.0.1:{opts.port}", f"localhost:{opts.port}", f"[::1]:{opts.port}"]
        origins += [f"http://127.0.0.1:{opts.port}", f"http://localhost:{opts.port}"]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=sorted(set(hosts + _env_list("LLMORCH_ALLOWED_HOSTS"))),
        allowed_origins=sorted(set(origins + _env_list("LLMORCH_ALLOWED_ORIGINS"))))


def build_app(opts: HttpOptions, settings: Optional[Settings] = None, queue=None, limiter=None):
    """The ASGI app: the MCP endpoint at /mcp behind the token check,
    /metrics for a read token, and the /healthz and /readyz probes, wrapped
    to audit refused requests. Returns (app, server)."""
    settings = settings or Settings.from_env()
    check_options(opts, settings)
    scheme = "https" if opts.certfile else "http"
    server = build_server(settings, queue, transport="http",
                          base_url=f"{scheme}://{opts.host}:{opts.port}", limiter=limiter)
    app = server.streamable_http_app(host=opts.host, transport_security=security_settings(opts))
    app = MetricsEndpoint(app, server.tribunal.metrics, TokenStore(settings.tokens_path))
    app = HttpRefusals(app, server.guard.audit)
    app = _with_web(app, server, settings, security_settings(opts).allowed_hosts)
    store = server.tribunal.queue.store
    return HealthEndpoints(app, lambda: store.in_states("queued")), server


async def _misdirected(scope, receive, send):
    await send({"type": "http.response.start", "status": 421,
                "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
    await send({"type": "http.response.body", "body": b"misdirected\n"})


class WebRoutes:
    """ASGI dispatch: /api and /ui go to the web app (ADR-0015) after the
    same Host check the MCP endpoint makes; everything else to the MCP app.
    A Host refused here is written to audit as an http_refused line, as one
    refused before MCP is; the web app audits its own 401 and 403."""

    def __init__(self, mcp_app, web_app, allowed_hosts: List[str], audit: AuditLog):
        self.mcp_app, self.web_app = mcp_app, web_app
        self.allowed = set(allowed_hosts)
        self.refuse = HttpRefusals(_misdirected, audit)

    async def __call__(self, scope, receive, send):
        path = scope.get("path") or ""
        if scope.get("type") != "http" or not path.startswith(("/api/", "/ui")):
            return await self.mcp_app(scope, receive, send)
        host = dict(scope.get("headers") or []).get(b"host", b"").decode("latin-1")
        if host not in self.allowed:
            return await self.refuse(scope, receive, send)
        await self.web_app(scope, receive, send)


def _with_web(app, server, settings: Settings, allowed_hosts: List[str]):
    """The app with the web API when the web extra is installed; unchanged otherwise."""
    try:
        from mcp_server.web import build_web_app
    except ImportError:
        return app
    return WebRoutes(app, build_web_app(server, TokenStore(settings.tokens_path),
                                        settings.transcripts_dir), allowed_hosts,
                     server.guard.audit)


def serve(opts: HttpOptions) -> None:
    import uvicorn

    app, _ = build_app(opts)
    uvicorn.run(app, host=opts.host, port=opts.port, ssl_certfile=opts.certfile,
                ssl_keyfile=opts.keyfile, access_log=False, log_level="warning")
