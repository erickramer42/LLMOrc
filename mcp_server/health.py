"""Liveness and readiness probes for the HTTP server, without a token: they reveal no review data."""

from typing import Callable, List

import anyio

from llmorch import agent_client
from llmorch.config import ROLE_PROVIDERS


def readiness(store_ok: Callable[[], None]) -> List[str]:
    """Why the server cannot take a review now: the job store, then each role's provider."""
    problems = []
    try:
        store_ok()
    except Exception as exc:  # noqa: BLE001 - any store fault means not ready
        problems.append(f"job store: {type(exc).__name__}")
    for role in ROLE_PROVIDERS:
        why = agent_client.provider_ready(role)
        if why:
            problems.append(why)
    return problems


class HealthEndpoints:
    """ASGI wrapper: GET /healthz answers 200 while the process serves;
    GET /readyz answers 200, or 503 with one line per problem."""

    def __init__(self, app, store_ok: Callable[[], None]):
        self.app = app
        self.store_ok = store_ok

    async def __call__(self, scope, receive, send):
        path = scope.get("path") if scope.get("type") == "http" else None
        if path not in ("/healthz", "/readyz"):
            return await self.app(scope, receive, send)
        if scope.get("method") != "GET":
            return await self._send(send, 405, "GET only\n")
        if path == "/healthz":
            return await self._send(send, 200, "ok\n")
        problems = await anyio.to_thread.run_sync(readiness, self.store_ok)
        await self._send(send, 503 if problems else 200,
                         "".join(p + "\n" for p in problems) or "ready\n")

    @staticmethod
    async def _send(send, status: int, body: str) -> None:
        data = body.encode("utf-8")
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"text/plain; charset=utf-8"),
                                (b"content-length", str(len(data)).encode())]})
        await send({"type": "http.response.body", "body": data})
