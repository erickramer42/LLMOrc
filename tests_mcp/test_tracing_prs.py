"""Tests of the optional pull request traces (ADR-0010): the span tree of a faked board's head, and which heads are exported."""

import test_00_clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from mcp_server import tracing, tracing_prs  # noqa: E402
from tasks.board import Board  # noqa: E402

HEAD = "f04f2f410b097e0dab9807286831ece12b7237cc"
FIRST, PAIR, FULL = ("task_20261213_185911_2f39a4", "task_20261213_185911_48322e",
                     "task_20261213_190500_aaaaaa")


def task(task_id, created, claims, attempt, finished, state="done", **extra):
    return {"task_id": task_id, "kind": "large_diff_read", "state": state, "created_utc": created,
            "claim": claims[-1] if claims else None, "claims": claims[:-1],
            "attempts": [{"submitted_utc": attempt}] if attempt else [],
            "result": {"blockers": [], "concerns": [{}, {}]}, "finished_utc": finished,
            "cost": {"claim_chars": 6771, "worker_chars": 3196}, **extra}


def ledger_row(task_id, **extra):
    return {"time": "2026-12-13T13:01:24-06:00", "day": "2026-12-13", "task_id": task_id,
            "pr": 274, "worker": "havne-sub-pool", "model": "hosted-model",
            "outcome": "done", "calls": 2, "turns": 3, "cost_usd": 1.2542, "estimated": False,
            "duration_ms": 24288, **extra}


def fake_board(root: Path) -> Board:
    tasks, pulls, pool = root / "tasks", root / "pr_reviews", root / "worker_pool"
    for folder in (tasks, pulls, pool):
        folder.mkdir()
    lapsed = {"worker": "w0", "claimed_utc": "2026-12-13T18:59:30Z",
              "expired_utc": "2026-12-13T19:00:30Z"}
    claim = {"worker": "havne-sub-pool-2f39a4", "claimed_utc": "2026-12-13T19:00:50Z"}
    made = [task(FIRST, "2026-12-13T18:59:11Z", [lapsed, claim], "2026-12-13T19:01:11Z",
                 "2026-12-13T19:01:17Z"),
            task(PAIR, "2026-12-13T18:59:11Z", [], None, None, state="withdrawn",
                 withdrawn={"withdrawn_utc": "2026-12-13T19:02:00Z"}),
            task(FULL, "2026-12-13T19:05:00Z", [{**claim, "claimed_utc": "2026-12-13T19:05:20Z"}],
                 "2026-12-13T19:06:00Z", "2026-12-13T19:06:05Z")]
    for t in made:
        (tasks / f"{t['task_id']}.json").write_text(json.dumps(t), encoding="utf-8")
    rows = [ledger_row(FIRST, route="uncopied"), ledger_row(FULL, cost_usd=0.5, turns=1)]
    (pool / "havne.costs.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return Board(tasks)


RECORD = {"repo": "o/havne", "pr": 274, "head": HEAD, "base": "8808f1c", "labels": ["safety"],
          "created_utc": "2026-12-13T18:59:10Z", "task_id": FIRST, "pair_task": PAIR,
          "full_read": {"task_id": FULL}, "read": "full", "round": 1, "worker": "stdio",
          "earlier": [{"event": "COMMENT", "id": 1, "posted_utc": "2026-12-13T19:01:30Z"}],
          "review": {"event": "APPROVE", "id": 2, "posted_utc": "2026-12-13T19:06:30Z"}}


@unittest.skipUnless(tracing.available(), "the opentelemetry extra is not installed")
class PullTraceTests(unittest.TestCase):

    def export(self, record):
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        board = fake_board(Path(tmp.name))
        exporter = InMemorySpanExporter()
        tracer = tracing_prs.PullTracer(exporter, SimpleSpanProcessor(exporter))
        tracer.head(record, tracing_prs.collect(board, "havne", record))
        return exporter.get_finished_spans()

    def test_a_head_is_one_trace_of_its_reads_claims_and_reviews(self):
        spans = self.export(RECORD)
        by_name = {}
        for s in spans:
            by_name.setdefault(s.name, []).append(s)
        self.assertEqual({k: len(v) for k, v in by_name.items()},
                         {"pull request head": 1, "read read": 1, "read pair": 1, "read full": 1,
                          "queued": 3, "claim": 3, "review posted": 2})
        self.assertEqual(len({s.context.trace_id for s in spans}), 1)
        root = by_name["pull request head"][0]
        self.assertEqual(root.attributes["llmorch.final_verdict"], "APPROVE")
        self.assertEqual(root.attributes["llmorch.labels"], "safety")
        read = by_name["read read"][0]
        self.assertEqual(read.parent.span_id, root.context.span_id)
        self.assertEqual({k: read.attributes[k] for k in (
            "llmorch.reader", "gen_ai.request.model", "llmorch.route", "llmorch.turns",
            "llmorch.calls", "llmorch.cost_usd", "llmorch.concerns")},
            {"llmorch.reader": "havne-sub-pool-2f39a4", "gen_ai.request.model": "hosted-model",
             "llmorch.route": "uncopied", "llmorch.turns": 3, "llmorch.calls": 2,
             "llmorch.cost_usd": 1.2542, "llmorch.concerns": 2})
        self.assertNotIn("llmorch.cost_usd", by_name["read pair"][0].attributes)
        ends = sorted(s.attributes["llmorch.claim_end"] for s in by_name["claim"])
        self.assertEqual(ends, ["answered", "answered", "expired"])
        queued = [s for s in by_name["queued"] if s.parent.span_id == read.context.span_id][0]
        self.assertEqual(queued.end_time - queued.start_time, 19_000_000_000)
        posted = sorted(by_name["review posted"], key=lambda s: s.start_time)
        self.assertEqual([s.attributes["llmorch.verdict"] for s in posted], ["COMMENT", "APPROVE"])
        self.assertEqual(root.end_time, posted[-1].start_time)

    def test_the_same_head_exported_twice_is_the_same_trace_and_spans(self):
        first = {(s.context.trace_id, s.context.span_id) for s in self.export(RECORD)}
        again = {(s.context.trace_id, s.context.span_id) for s in self.export(RECORD)}
        self.assertEqual(first, again)


class SelectTests(unittest.TestCase):

    def test_which_reviewed_heads_are_exported(self):
        def rec(pr, head, posted):
            return {"pr": pr, "head": head, "review": {"posted_utc": posted} if posted else None}
        records = [rec(1, "aaa1", "2026-12-13T10:00:00Z"), rec(1, "aaa2", None),
                   rec(2, "bbb2", "2026-12-13T12:00:00Z"), rec(2, "bbb1", "2026-12-13T11:00:00Z")]
        heads = lambda chosen: [r["head"] for r in chosen]  # noqa: E731
        self.assertEqual(heads(tracing_prs.select(records)), ["bbb2"])
        self.assertEqual(heads(tracing_prs.select(records, number=1)), ["aaa1"])
        self.assertEqual(heads(tracing_prs.select(records, number=2)), ["bbb2"])
        self.assertEqual(heads(tracing_prs.select(records, head="bbb")), ["bbb2", "bbb1"])
        self.assertEqual(heads(tracing_prs.select(
            records, seen={"aaa1": "2026-12-13T10:00:00Z", "bbb1": "old"})), ["bbb2", "bbb1"])


if __name__ == "__main__":
    unittest.main()
