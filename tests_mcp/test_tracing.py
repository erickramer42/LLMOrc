"""Tests of the optional review traces (ADR-0010): the span tree of a faked job, and no extra, no tracing."""

import test_00_clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from mcp_server import tracing  # noqa: E402
from mcp_server.jobs import ReviewQueue  # noqa: E402
from test_server import DIFF  # noqa: E402

ATTEMPT = {"attempt": 0, "prompt_eval_count": 900, "eval_count": 120, "done_reason": "stop",
           "outcome": "ok", "provider": "ollama"}


@unittest.skipUnless(tracing.available(), "the opentelemetry extra is not installed")
class JobTraceTests(unittest.TestCase):

    def test_a_job_is_one_trace_of_its_rounds_and_agent_calls(self):
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        records = Path(tmp.name)
        exporter = InMemorySpanExporter()
        tracer = tracing.JobTracer(exporter, SimpleSpanProcessor(exporter))

        def run(*_a, debate_id, records_dir, on_progress, **_k):
            on_progress({"round": 1, "agent": "reviewer"})
            on_progress({"round": 1, "agent": "auto_engineer"})
            path = Path(records_dir) / f"decision_{debate_id}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({
                "metadata": {"models_used": {"code_reviewer": "laguna", "auto_engineer": "gemma"}},
                "outputs": {"final_verdict": "APPROVED_FOR_MERGE", "round_history": [
                    {"round": 1, "telemetry": {"reviewer": [ATTEMPT, ATTEMPT],
                                               "auto_engineer": [ATTEMPT]}}]}}),
                encoding="utf-8")
            return {"decision_record_path": str(path)}
        queue = ReviewQueue(records, {"name": "mcp"}, run=run, on_trace=tracer.job_done)
        rid = queue.submit("p", DIFF, request_id="req1", tenant="red")
        queue.start()
        self.addCleanup(queue.stop)
        queue.join()
        spans = {s.name: s for s in exporter.get_finished_spans()}
        self.assertEqual(sorted(spans), ["call auto_engineer", "call reviewer", "review",
                                         "round 1"])
        root, rnd = spans["review"], spans["round 1"]
        self.assertEqual({k: root.attributes[k] for k in ("llmorch.record_id",
                          "llmorch.request_id", "llmorch.tenant", "llmorch.final_verdict")},
                         {"llmorch.record_id": rid, "llmorch.request_id": "req1",
                          "llmorch.tenant": "red", "llmorch.final_verdict": "APPROVED_FOR_MERGE"})
        self.assertEqual(rnd.parent.span_id, root.context.span_id)
        call = spans["call reviewer"]
        self.assertEqual(call.parent.span_id, rnd.context.span_id)
        self.assertEqual({k: call.attributes[k] for k in (
            "gen_ai.request.model", "gen_ai.system", "llmorch.attempts",
            "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens")},
            {"gen_ai.request.model": "laguna", "gen_ai.system": "ollama",
             "llmorch.attempts": 2, "gen_ai.usage.input_tokens": 1800,
             "gen_ai.usage.output_tokens": 240})
        self.assertLessEqual(call.end_time, spans["call auto_engineer"].start_time)
        self.assertEqual(len({s.context.trace_id for s in spans.values()}), 1)


class SwitchTests(unittest.TestCase):

    def test_no_setting_or_no_extra_is_no_tracing_and_a_bad_setting_is_refused(self):
        self.assertIsNone(tracing.exporter_from_env({}))
        with mock.patch.object(tracing, "trace", None):
            self.assertIsNone(tracing.exporter_from_env({"LLMORCH_OTEL": "otlp"}))
        if tracing.available():
            with self.assertRaisesRegex(ValueError, "use otlp or console"):
                tracing.exporter_from_env({"LLMORCH_OTEL": "jaeger"})


if __name__ == "__main__":
    unittest.main()
