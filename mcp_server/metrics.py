"""Counters and histograms in the Prometheus text format, standard library only (ADR-0010)."""

import json
import threading
from collections import defaultdict
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple

from mcp_server.tokens import READ, TokenStore, effective_scopes

BUCKETS = (0.1, 0.5, 1, 5, 15, 60, 300, 900, 1800, 3600)
ROLES = {"reviewer": "code_reviewer", "auto_engineer": "auto_engineer"}
HELP = {
    "llmorch_tool_calls_total": ("counter", "MCP tool calls and resource reads by outcome"),
    "llmorch_tool_call_seconds": ("histogram", "MCP call duration"),
    "llmorch_reviews_total": ("counter", "Finished reviews by state and final verdict"),
    "llmorch_review_seconds": ("histogram", "Review run time, start to finish"),
    "llmorch_model_attempts_total": ("counter", "Model call attempts by role, provider and outcome"),
    "llmorch_model_call_seconds": ("histogram", "Model call attempt duration"),
    "llmorch_model_tokens_total": ("counter", "Model tokens by role, provider and kind"),
    "llmorch_queue_jobs": ("gauge", "Reviews queued or running now"),
}
Labels = Tuple[Tuple[str, str], ...]


def attempt_class(outcome: str) -> str:
    """One label value per failure class in agent_client's vocabulary."""
    if outcome == "ok":
        return "ok"
    for prefix, label in (("timeout", "timeout"), ("request failed", "request_failed"),
                          ("malformed", "malformed"), ("schema violation", "schema")):
        if outcome.startswith(prefix):
            return label
    if "done_reason=length" in outcome:
        return "output_cap"
    return "invalid_json"


def _labels(**labels) -> Labels:
    return tuple(sorted((k, str(v)) for k, v in labels.items()))


class Metrics:
    def __init__(self):
        self._lock = threading.Lock()
        self._counters: Dict[str, Dict[Labels, float]] = defaultdict(lambda: defaultdict(float))
        self._hists: Dict[str, Dict[Labels, list]] = defaultdict(dict)
        self._gauges: Dict[str, Callable[[], Dict[Labels, float]]] = {}

    def inc(self, name: str, value: float = 1, **labels) -> None:
        with self._lock:
            self._counters[name][_labels(**labels)] += value

    def observe(self, name: str, value: float, **labels) -> None:
        with self._lock:
            hist = self._hists[name].setdefault(_labels(**labels),
                                                [[0] * len(BUCKETS), 0.0, 0])
            for i, bound in enumerate(BUCKETS):
                if value <= bound:
                    hist[0][i] += 1
            hist[1] += value
            hist[2] += 1

    def gauge(self, name: str, read: Callable[[], Dict[Labels, float]]) -> None:
        self._gauges[name] = read

    def call(self, tool: str, outcome: str, seconds: float) -> None:
        self.inc("llmorch_tool_calls_total", tool=tool, outcome=outcome)
        self.observe("llmorch_tool_call_seconds", seconds, tool=tool)

    def review(self, state: str, record_path: Optional[str],
               seconds: Optional[float] = None) -> None:
        """A finished review, with its record's model telemetry when it has one."""
        record = {}
        if record_path:
            try:
                record = json.loads(Path(record_path).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                record = {}
        verdict = (record.get("outputs") or {}).get("final_verdict") or "none"
        self.inc("llmorch_reviews_total", state=state, verdict=verdict)
        if seconds is not None:
            self.observe("llmorch_review_seconds", seconds)
        for entry in (record.get("outputs") or {}).get("round_history") or []:
            for key, attempts in (entry.get("telemetry") or {}).items():
                for a in attempts or []:
                    self._attempt(ROLES.get(key, key), a)

    def _attempt(self, role: str, a: dict) -> None:
        provider = a.get("provider") or "ollama"
        self.inc("llmorch_model_attempts_total", role=role, provider=provider,
                 outcome=attempt_class(a.get("outcome") or "ok"))
        if isinstance(a.get("wall_s"), (int, float)):
            self.observe("llmorch_model_call_seconds", a["wall_s"], role=role,
                         provider=provider)
        for kind, key in (("prompt", "prompt_eval_count"), ("output", "eval_count")):
            if isinstance(a.get(key), int):
                self.inc("llmorch_model_tokens_total", a[key], role=role,
                         provider=provider, kind=kind)

    def render(self) -> str:
        lines = []
        with self._lock:
            series = {n: dict(v) for n, v in self._counters.items()}
            hists = {n: {k: [list(h[0]), h[1], h[2]] for k, h in v.items()}
                     for n, v in self._hists.items()}
        gauges = {n: read() for n, read in self._gauges.items()}
        for name, (kind, text) in HELP.items():
            lines += [f"# HELP {name} {text}", f"# TYPE {name} {kind}"]
            for labels, value in sorted((series.get(name) or gauges.get(name) or {}).items()):
                lines.append(f"{name}{_fmt(labels)} {_num(value)}")
            for labels, (counts, total, count) in sorted((hists.get(name) or {}).items()):
                for bound, n in zip(BUCKETS, counts):
                    lines.append(f"{name}_bucket{_fmt(labels + (('le', _num(bound)),))} {n}")
                lines.append(f"{name}_bucket{_fmt(labels + (('le', '+Inf'),))} {count}")
                lines.append(f"{name}_sum{_fmt(labels)} {_num(total)}")
                lines.append(f"{name}_count{_fmt(labels)} {count}")
        return "\n".join(lines) + "\n"


def _fmt(labels: Labels) -> str:
    if not labels:
        return ""
    esc = (lambda v: v.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"'))
    return "{" + ",".join(f'{k}="{esc(v)}"' for k, v in labels) + "}"


def _num(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else repr(float(value))


class MetricsEndpoint:
    """ASGI wrapper serving GET /metrics to a bearer token with the read scope."""

    PATH = "/metrics"

    def __init__(self, app, metrics: Metrics, tokens: TokenStore):
        self.app = app
        self.metrics = metrics
        self.tokens = tokens

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("path") != self.PATH:
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        auth = headers.get(b"authorization", b"").decode("latin-1")
        entry = self.tokens.verify(auth[7:]) if auth.startswith("Bearer ") else None
        if entry is None or READ not in effective_scopes(entry.get("scopes") or []):
            return await self._send(send, 401, "unauthorized\n")
        if scope.get("method") != "GET":
            return await self._send(send, 405, "GET only\n")
        await self._send(send, 200, self.metrics.render(),
                         "text/plain; version=0.0.4; charset=utf-8")

    @staticmethod
    async def _send(send, status: int, body: str,
                    content_type: str = "text/plain; charset=utf-8") -> None:
        data = body.encode("utf-8")
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", content_type.encode()),
                                (b"content-length", str(len(data)).encode())]})
        await send({"type": "http.response.body", "body": data})
