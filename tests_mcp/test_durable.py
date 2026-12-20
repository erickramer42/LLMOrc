"""Durable review jobs (ADR-0009) and metrics (ADR-0010)."""

import test_00_clean_env  # noqa: F401  # isort: skip
import json
import threading

import anyio

from llmorch import debate
from mcp_server.jobs import MAX_STARTS, ReviewQueue, versions
from mcp_server.metrics import Metrics, MetricsEndpoint, attempt_class
from mcp_server.tokens import TokenStore
from test_server import DIFF, ENGINEER_CLEAN, QUOTE, REVIEWER_CLEAN, ServerTestCase, fake_ollama

BLOCKER = {"verdict": "reject", "questions": [], "nits": [], "blockers": [
    {"claim": "memcpy copies msg->len bytes into buf with no bound on its size",
     "file": "core/src/x.cpp", "quote": QUOTE}]}


class Crash(BaseException):
    """Stands in for the process dying: nothing in the queue catches it."""


def stored_job(**fields):
    job = {"record_id": debate.new_debate_id(), "state": "running", "caller": "stdio",
           "submitted_utc": "2026-12-02T20:00:00+00:00", "versions": versions(),
           "args": ["p", DIFF, "", False, None]}
    job.update(fields)
    return job


class DurableJobTests(ServerTestCase):

    def queue(self, run=debate.run_debate, **kw):
        return ReviewQueue(self.records, {"name": "mcp"}, run=run, **kw)

    def test_a_crash_after_round_one_resumes_at_round_two_with_one_record(self):
        crashed = threading.Event()

        def crash_after_checkpoint(*a, **k):
            save = k["on_round"]

            def on_round(rounds):
                save(rounds)
                crashed.set()
                raise Crash()
            return debate.run_debate(*a, **{**k, "on_round": on_round})

        first = self.queue(crash_after_checkpoint, holder="w1")
        with fake_ollama(BLOCKER, ENGINEER_CLEAN):
            first.start()
            rid = first.submit("p", DIFF)
            self.assertTrue(crashed.wait(30))
        self.assertEqual(first.store.get(rid)["state"], "running")

        second = self.queue(holder="w1")
        with fake_ollama(REVIEWER_CLEAN, ENGINEER_CLEAN) as post:
            second.start()
            second.join()
        self.assertEqual(post.call_count, 2)
        self.assertIn("CRITIQUES", post.call_args_list[0].kwargs["json"]["messages"][1]["content"])
        self.assertEqual(second.status(rid)["state"], "done")
        records = list(self.records.rglob("decision_*.json"))
        self.assertEqual(len(records), 1)
        rec = json.loads(records[0].read_text(encoding="utf-8"))
        self.assertEqual(len(rec["outputs"]["round_history"]), 2)
        self.assertEqual(rec["outputs"]["final_verdict"], "APPROVED_FOR_MERGE")
        self.assertEqual(rec["metadata"]["interface"]["resumed_after_round"], 1)
        self.assertIsNone(second.store.get(rid)["args"])

    def test_recovery_by_stored_state(self):
        cases = [
            ("versions changed: start over", {"versions": {"prompt": "old"},
                                              "rounds": [{"round": 1}]}, "done", None),
            ("restarted too often: fail", {"starts": MAX_STARTS}, "failed", "interrupted"),
            ("no input kept: fail", {"args": None}, "failed", "not kept"),
        ]
        for label, fields, state, error in cases:
            with self.subTest(label):
                seen = []

                def run(*a, **k):
                    seen.append(k["resume_rounds"])  # noqa: B023
                    return {}
                q = self.queue(run)
                job = stored_job(**fields)
                q.store.insert(job)
                q.start()
                q.join()
                stored = q.store.get(job["record_id"])
                self.assertEqual(stored["state"], state)
                if error:
                    self.assertIn(error, stored["error"])
                    self.assertEqual(seen, [])
                else:
                    self.assertEqual(seen, [None])

    def test_an_idempotency_key_returns_the_callers_earlier_review(self):
        q = self.queue(lambda *a, **k: {})
        first = q.submit("p", DIFF, idempotency_key="k1")
        self.assertEqual(q.submit("p", DIFF, idempotency_key="k1"), first)
        self.assertNotEqual(q.submit("p", DIFF, caller="other", idempotency_key="k1"), first)
        self.assertNotEqual(q.submit("p", DIFF), first)

    def test_cancel(self):
        started, proceed = threading.Event(), threading.Event()

        def run(*a, **k):
            started.set()
            proceed.wait(10)
            k["on_round"]([{"round": 1}])
            return {}
        q = self.queue(run)
        q.start()
        running = q.submit("p", DIFF)
        queued = q.submit("p", DIFF)
        self.assertTrue(started.wait(10))
        self.assertIsNone(q.cancel(running, "someone-else"))
        self.assertEqual(q.cancel(queued, "stdio"), "canceled")
        self.assertEqual(q.cancel(running, "stdio"), "running")
        proceed.set()
        q.join()
        for rid in (running, queued):
            self.assertEqual(q.status(rid)["state"], "canceled")
        self.assertEqual(list(self.records.rglob("decision_*.json")), [])

    def test_cancel_review_tool_and_the_listing(self):
        hold = threading.Event()
        q = self.queue(lambda *a, **k: hold.wait(10) or {})
        server = self.server(q)
        self.addCleanup(q.join)
        self.addCleanup(hold.set)
        first = self.call(server, "review_diff", {"proposal": "p", "diff": DIFF})
        second = self.call(server, "review_diff", {"proposal": "p", "diff": DIFF})
        rid = second.structured_content["record_id"]
        res = self.call(server, "cancel_review", {"record_id": rid})
        self.assertEqual(res.structured_content["status"], "canceled")
        listed = self.call(server, "list_decisions", {}).structured_content["reviews"]
        self.assertIn((rid, "canceled"), [(r["record_id"], r["status"]) for r in listed])
        self.assertFalse(first.is_error)


class MetricsTests(ServerTestCase):

    def test_a_review_and_its_calls_are_counted(self):
        server = self.server()
        with fake_ollama(REVIEWER_CLEAN, ENGINEER_CLEAN):
            _, final = self.review(server, {"proposal": "p", "diff": DIFF})
        text = server.tribunal.metrics.render()
        self.assertIn('llmorch_reviews_total{state="done",verdict="APPROVED_FOR_MERGE"} 1', text)
        self.assertIn('llmorch_model_attempts_total{outcome="ok",provider="ollama",'
                      'role="code_reviewer"} 1', text)
        self.assertIn('llmorch_tool_calls_total{outcome="ok",tool="review_diff"} 1', text)
        self.assertIn("llmorch_review_seconds_count 1", text)
        self.assertIn('llmorch_queue_jobs{state="queued"} 0', text)

    def test_a_finished_job_is_seen_only_after_its_metrics(self):
        counted = []

        def slow_metrics(job, result):
            threading.Event().wait(0.3)
            counted.append(job["state"])
        queue = ReviewQueue(self.records, {"name": "mcp"}, on_finish=slow_metrics,
                            run=lambda *a, **k: {"final_verdict": "APPROVED_FOR_MERGE"})
        queue.start()
        record_id = queue.submit("p", DIFF)
        for _ in range(50):
            seen = queue.status(record_id)["state"]
            if seen == "done":
                break
            queue.wait_for_change(record_id, (seen, None, None), 1)
        self.assertEqual((seen, counted), ("done", ["done"]))

    def test_attempt_classes(self):
        for outcome, label in (
                ("ok", "ok"), ("timeout after 600s", "timeout"),
                ("request failed: HTTPError 429", "request_failed"),
                ("malformed provider response: KeyError", "malformed"),
                ("schema violation: missing blockers", "schema"),
                ("reply was not valid JSON (done_reason=length: ...)", "output_cap"),
                ("reply was not valid JSON", "invalid_json")):
            self.assertEqual(attempt_class(outcome), label, outcome)

    def test_the_endpoint_needs_a_read_token(self):
        store = TokenStore(self.tmp / "tokens.json")
        token = store.add("scraper", ["read"])
        metrics = Metrics()
        metrics.inc("llmorch_tool_calls_total", tool="x", outcome="ok")

        async def other(scope, receive, send):
            raise AssertionError("only /metrics is answered here")
        app = MetricsEndpoint(other, metrics, store)

        def get(auth):
            sent = []

            async def send(message):
                sent.append(message)
            headers = [(b"authorization", auth.encode())] if auth else []
            anyio.run(app, {"type": "http", "path": "/metrics", "method": "GET",
                            "headers": headers}, None, send)
            return sent[0]["status"], sent[1]["body"].decode()
        self.assertEqual(get("")[0], 401)
        self.assertEqual(get("Bearer wrong")[0], 401)
        status, body = get(f"Bearer {token}")
        self.assertEqual(status, 200)
        self.assertIn('llmorch_tool_calls_total{outcome="ok",tool="x"} 1', body)
