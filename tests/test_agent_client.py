"""Tests of agent_client and eval_harness.raw_call against the fake HTTP layer.

Run from the repo root:
    python -m unittest discover -s tests -v
"""

import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import agent_client  # noqa: E402
from adjudication import normalize_agent_output  # noqa: E402
from agent_client import FAILURE_SENTINEL, call_agent, failure_result  # noqa: E402
from eval_harness import bakeoff, probe, raw_call, runaway  # noqa: E402
from support import FakeResp, HttpErrorResp, NoSleep, REVIEWER_CLEAN, fake_ollama  # noqa: E402


# agent_client

class AgentClientTests(NoSleep):
    validate = staticmethod(lambda raw: normalize_agent_output(raw, "reviewer"))

    def test_schema_violation_is_retried_with_correction(self):
        with fake_ollama({"verdict": "reject", "issues": ["x"]}, REVIEWER_CLEAN) as post:
            out = call_agent("m", "sys", "t", 0.7, validate=self.validate)
        self.assertEqual(out["blockers"], [])
        self.assertNotEqual(out.get("verdict"), "PARSE_FAILURE")
        retry_messages = post.call_args_list[1].kwargs["json"]["messages"]
        self.assertIn("missing required keys", retry_messages[-1]["content"])

    def test_persistent_schema_violation_fails_closed_with_reason(self):
        bad = {"verdict": "approve", "review": {}}
        with fake_ollama(bad, bad, bad):
            out = call_agent("m", "sys", "t", 0.7, validate=self.validate)
        self.assertEqual(out["verdict"], "PARSE_FAILURE")
        self.assertIn("schema violation", out["failure_reason"])

    def test_timeout_reason_and_no_sleep_after_last_attempt(self):
        t = requests.exceptions.Timeout()
        with fake_ollama(t, t, t), self.assertLogs("agent_client", "WARNING") as notes:
            out = call_agent("m", "sys", "t", 0.7)
        self.assertTrue(out["failure_reason"].startswith("timeout"))
        self.assertEqual(self.sleep.call_count, 2)
        # retry notes are log records, so callers can silence or capture them
        self.assertEqual(len(notes.records), 3)
        self.assertIn("m attempt 0: timeout", notes.output[0])

    def test_truncated_output_points_at_num_ctx(self):
        cut = FakeResp('{"verdict": "reject", "blockers": ["unterminated',
                       done_reason="length", prompt_eval_count=9000,
                       eval_count=7384)
        with fake_ollama(cut, cut, cut):
            out = call_agent("m", "sys", "t", 0.7)
        self.assertIn("NUM_CTX", out["failure_reason"])
        self.assertIn("9000 prompt + 7384 output tokens", out["failure_reason"])

    def test_non_string_content_fails_closed(self):
        # json.loads raised a TypeError
        # out of call_agent, so the debate died without a record.
        null = FakeResp("")
        null._body["message"]["content"] = None
        with fake_ollama(null, null, null):
            out = call_agent("m", "sys", "t", 0.7)
        self.assertEqual(out["verdict"], "PARSE_FAILURE")
        self.assertIn("malformed Ollama response: TypeError", out["failure_reason"])

    # ---- telemetry ----

    def test_every_attempt_is_recorded_successful_or_not(self):
        calls = []
        bad = FakeResp({"verdict": "reject", "issues": ["x"]},
                       prompt_eval_count=120, eval_count=30)
        good = FakeResp(REVIEWER_CLEAN, prompt_eval_count=140, eval_count=25)
        with fake_ollama(requests.exceptions.Timeout(), bad, good):
            out = call_agent("m", "sys", "t", 0.7, validate=self.validate,
                             telemetry=calls)
        self.assertEqual(out["blockers"], [])
        self.assertEqual([c["attempt"] for c in calls], [0, 1, 2])
        self.assertEqual([c["temperature"] for c in calls],
                         [0.7, agent_client.TEMPERATURE_RETRY,
                          agent_client.TEMPERATURE_RETRY])
        timeout, schema, ok = calls
        self.assertIsNone(timeout["prompt_eval_count"])
        self.assertTrue(timeout["outcome"].startswith("timeout"))
        self.assertEqual((schema["prompt_eval_count"], schema["eval_count"]), (120, 30))
        self.assertIn("schema violation", schema["outcome"])
        self.assertEqual((ok["prompt_eval_count"], ok["done_reason"], ok["outcome"]),
                         (140, "stop", "ok"))
        # the retry carries the corrective message, so its prompt is longer
        self.assertEqual(schema["prompt_chars"], len("sys") + len("t"))
        self.assertGreater(ok["prompt_chars"], schema["prompt_chars"])

    def test_runaway_keeps_the_tail_of_its_thinking(self):
        calls = []
        loop = "Wait, let me re-check the frame counter. " * 300
        runaway = FakeResp("", done_reason="length", thinking=loop,
                           prompt_eval_count=10075, eval_count=14501)
        good = FakeResp(REVIEWER_CLEAN, thinking="Short check.")
        with fake_ollama(runaway, good):
            call_agent("m", "sys", "t", 0.05, validate=self.validate,
                       telemetry=calls)
        failed, ok = calls
        self.assertEqual(failed["thinking_chars"], len(loop))
        self.assertEqual(failed["content_chars"], 0)
        self.assertEqual(failed["thinking_tail"],
                         loop[-agent_client.FAILURE_TAIL_CHARS:])
        self.assertEqual(failed["content_tail"], "")
        # successful attempts keep sizes and the reply (v12), never thinking
        self.assertEqual(ok["thinking_chars"], len("Short check."))
        self.assertNotIn("thinking_tail", ok)
        self.assertEqual(json.loads(ok["reply"]), REVIEWER_CLEAN)
        self.assertNotIn("reply", failed)
        # backlog #19: a runaway keeps its whole thinking, a short reply none
        self.assertEqual(failed["thinking"], loop)
        self.assertNotIn("thinking", ok)

    def test_a_long_accepted_reply_keeps_its_thinking(self):
        # The control for a repetition rule (#19): long replies that finished.
        calls = []
        long_ok = FakeResp(REVIEWER_CLEAN, thinking="Let me check. " * 50,
                           eval_count=agent_client.LONG_THINKING_TOKENS)
        short_ok = FakeResp(REVIEWER_CLEAN, thinking="Short check.",
                            eval_count=agent_client.LONG_THINKING_TOKENS - 1)
        for resp in (long_ok, short_ok):
            with fake_ollama(resp):
                call_agent("m", "sys", "t", 0.7, validate=self.validate,
                           telemetry=calls)
        self.assertEqual(calls[0]["thinking"], "Let me check. " * 50)
        self.assertNotIn("thinking", calls[1])

    def test_every_request_caps_output(self):
        with fake_ollama(REVIEWER_CLEAN) as post:
            call_agent("m", "sys", "t", 0.7, validate=self.validate)
        options = post.call_args.kwargs["json"]["options"]
        self.assertEqual(options["num_predict"], agent_client.NUM_PREDICT)
        self.assertLess(options["num_predict"], options["num_ctx"])

    def test_telemetry_is_optional(self):
        with fake_ollama(REVIEWER_CLEAN):
            out = call_agent("m", "sys", "t", 0.7, validate=self.validate)
        self.assertEqual(out["blockers"], [])

    def test_failure_results_do_not_share_lists(self):
        a = failure_result("x")
        a["blockers"].append("mutated")
        self.assertEqual(FAILURE_SENTINEL["blockers"], [])
        self.assertEqual(failure_result("y")["blockers"], [])


class RawCallTests(unittest.TestCase):
    """The probe's and the bake-off's shared call."""

    def post(self, *replies):
        return mock.patch.object(raw_call.requests, "post", side_effect=list(replies))

    def test_settings_stay_as_measured(self):
        # probe_logs/ and ADR-0001 were measured with these settings.
        bad = FakeResp("not json")
        with self.post(bad, bad, FakeResp(REVIEWER_CLEAN)) as post, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(bakeoff.call("m", "int x;", True), (REVIEWER_CLEAN, None))
        payloads = [c.kwargs["json"] for c in post.call_args_list]
        self.assertEqual([p["options"] for p in payloads],
                         [{"temperature": 0.2, "num_ctx": 16384},
                          {"temperature": 0.05, "num_ctx": 16384},
                          {"temperature": 0.05, "num_ctx": 16384}])
        self.assertTrue(all(len(p["messages"]) == 2 for p in payloads))  # no correction
        self.assertEqual({c.kwargs["timeout"] for c in post.call_args_list}, {600})

    def test_http_error_keeps_ollamas_message(self):
        # The probe read a missing model as "malformed Ollama response: KeyError".
        missing = HttpErrorResp("model 'm' not found")
        with self.post(missing, missing, missing):
            out = probe.call("m", "int x;")
        self.assertEqual(out["verdict"], "PARSE_FAILURE")
        self.assertIn("HTTPError", out["failure_reason"])
        self.assertIn("model 'm' not found", out["failure_reason"])

    def test_timeout_is_not_retried(self):
        timeout = requests.exceptions.Timeout()
        with self.post(timeout, timeout) as post:
            self.assertEqual(probe.call("m", "int x;")["verdict"], "TIMEOUT")
            self.assertEqual(bakeoff.call("m", "int x;", False), ({}, "timeout"))
        self.assertEqual(post.call_count, 2)  # one request per call


if __name__ == "__main__":
    unittest.main()
