"""Optional OpenTelemetry traces of review jobs (ADR-0010); without the extra or LLMORCH_OTEL, none."""

import json
import os
from pathlib import Path
from typing import List, Optional, Tuple

try:
    from opentelemetry import trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import (BatchSpanProcessor, ConsoleSpanExporter,
                                                SpanExporter)
except ImportError:
    trace = None

from mcp_server import __version__

ROLES = {"reviewer": "code_reviewer", "auto_engineer": "auto_engineer"}
Event = Tuple[int, int, str]


def available() -> bool:
    return trace is not None


def exporter_from_env(env=os.environ) -> Optional["SpanExporter"]:
    """LLMORCH_OTEL=otlp (to OTEL_EXPORTER_OTLP_ENDPOINT, by default
    http://localhost:4318) or console; unset, or the extra missing, is no tracing."""
    kind = (env.get("LLMORCH_OTEL") or "").strip().lower()
    if not kind or trace is None:
        return None
    if kind == "console":
        return ConsoleSpanExporter()
    if kind == "otlp":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        return OTLPSpanExporter()
    raise ValueError(f"LLMORCH_OTEL is {kind!r}: use otlp or console")


class JobTracer:
    """One trace per finished review job: the job, its rounds and each agent
    call, built when the job ends from the times the queue saw each call
    start and from the decision record's telemetry."""

    def __init__(self, exporter: "SpanExporter", processor=None):
        provider = TracerProvider(resource=Resource.create(
            {"service.name": "llm-orchestrator", "service.version": __version__}))
        provider.add_span_processor(processor or BatchSpanProcessor(exporter))
        self.provider = provider
        self.tracer = provider.get_tracer("llmorch.jobs", __version__)

    def job_done(self, job: dict, events: List[Event], started_ns: int, ended_ns: int,
                 result: Optional[dict]) -> None:
        record = _record(result)
        meta = record.get("metadata") or {}
        outputs = record.get("outputs") or {}
        attrs = {"llmorch.record_id": job["record_id"], "llmorch.state": job["state"],
                 "llmorch.caller": job.get("caller") or "", "llmorch.tenant": job.get("tenant")
                 or "", "llmorch.request_id": job.get("request_id") or ""}
        if outputs.get("final_verdict"):
            attrs["llmorch.final_verdict"] = outputs["final_verdict"]
        if job.get("error"):
            attrs["llmorch.error"] = str(job["error"])[:200]
        root = self.tracer.start_span("review", start_time=started_ns, attributes=attrs)
        context = trace.set_span_in_context(root)
        rounds = {h.get("round"): h for h in outputs.get("round_history") or []}
        ends = [t for t, _, _ in events[1:]] + [ended_ns]
        by_round: dict = {}
        for (start, round_num, agent), end in zip(events, ends):
            by_round.setdefault(round_num, []).append((start, end, agent))
        for round_num, calls in by_round.items():
            history = rounds.get(round_num) or {}
            span = self.tracer.start_span(f"round {round_num}", context=context,
                                          start_time=calls[0][0],
                                          attributes={"llmorch.round": round_num})
            inner = trace.set_span_in_context(span)
            for start, end, agent in calls:
                self.tracer.start_span(
                    f"call {agent}", context=inner, start_time=start,
                    attributes=_call_attributes(agent, history, meta)).end(end_time=end)
            span.end(end_time=calls[-1][1])
        root.end(end_time=ended_ns)

    def shutdown(self) -> None:
        self.provider.shutdown()


def _record(result: Optional[dict]) -> dict:
    path = (result or {}).get("decision_record_path")
    try:
        return json.loads(Path(path).read_text(encoding="utf-8")) if path else {}
    except (OSError, ValueError):
        return {}


def _call_attributes(agent: str, history: dict, meta: dict) -> dict:
    attempts = ((history.get("telemetry") or {}).get(agent)) or []
    model = (meta.get("models_used") or {}).get(ROLES.get(agent, agent))
    attrs = {"llmorch.agent": agent, "llmorch.attempts": len(attempts)}
    if model:
        attrs["gen_ai.request.model"] = model
    if attempts:
        last = attempts[-1]
        attrs["llmorch.outcome"] = str(last.get("outcome"))
        for key, name in (("provider", "gen_ai.system"), ("done_reason", "llmorch.stop_reason")):
            if last.get(key):
                attrs[name] = str(last[key])
        for key, name in (("prompt_eval_count", "gen_ai.usage.input_tokens"),
                          ("eval_count", "gen_ai.usage.output_tokens")):
            attrs[name] = sum(a.get(key) or 0 for a in attempts)
    return attrs
