"""Tests of concurrent model calls (ADR-0017) against a fake HTTP layer that answers by model."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from llmorch import agent_client, config, debate  # noqa: E402
from llmorch.adjudication import AGENT_FAILURE_VERDICT  # noqa: E402
from llmorch.agent_client import call_agent  # noqa: E402
from llmorch.config import MODELS  # noqa: E402
from support import ENGINEER_CLEAN, QUOTED_DIFF, REVIEWER_CLEAN, FakeResp, NoSleep  # noqa: E402


def inflight(n):
    return mock.patch.multiple(agent_client, MAX_INFLIGHT_CALLS=n,
                               SLOTS=threading.BoundedSemaphore(n))


class Server:
    """A fake requests.post that answers each model from its own queue and
    counts the requests in flight. Each request waits up to hold_s for a
    second one to arrive, so two requests sent together overlap."""

    def __init__(self, replies, hold_s):
        self.replies = {m: list(r) for m, r in replies.items()}
        self.hold_s = hold_s
        self.lock = threading.Lock()
        self.in_flight = 0
        self.peak = 0
        self.pair = threading.Event()
        self.payloads = []

    def __call__(self, url, json=None, timeout=None, **_kw):
        with self.lock:
            self.payloads.append(json)
            self.in_flight += 1
            self.peak = max(self.peak, self.in_flight)
            if self.in_flight > 1:
                self.pair.set()
            reply = self.replies[json["model"]].pop(0)
        self.pair.wait(self.hold_s)
        with self.lock:
            self.in_flight -= 1
        if isinstance(reply, Exception):
            raise reply
        return FakeResp(reply)


class RoundTests(NoSleep):
    def setUp(self):
        super().setUp()
        self._cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(os.chdir, self._cwd)

    def run_debate(self, n, reviewer, engineer):
        server = Server({MODELS["code_reviewer"]: reviewer, MODELS["auto_engineer"]: engineer},
                        hold_s=5 if n > 1 else 0.05)
        with inflight(n), mock.patch.object(agent_client.requests, "post", side_effect=server):
            result = debate.run_debate("p", QUOTED_DIFF, "")
        record = json.loads(Path(result["decision_record_path"]).read_text(encoding="utf-8"))
        return result, record, server

    def test_calls_overlap_above_one_and_send_the_same_requests(self):
        runs = {n: self.run_debate(n, [REVIEWER_CLEAN], [ENGINEER_CLEAN]) for n in (1, 2)}
        for n, (result, record, server) in runs.items():
            with self.subTest(n=n):
                self.assertEqual(server.peak, n)
                self.assertEqual(result["final_verdict"], "APPROVED_FOR_MERGE")
                self.assertEqual(record["metadata"]["max_inflight_calls"], n)
                self.assertIsInstance(record["outputs"]["round_history"][0]["wall_s"], float)
        one, two = (runs[n][2].payloads for n in (1, 2))
        self.assertEqual(sorted(map(json.dumps, one)), sorted(map(json.dumps, two)))
        self.assertEqual(runs[1][1]["metadata"]["prompt_fingerprint"],
                         runs[2][1]["metadata"]["prompt_fingerprint"])

    def test_a_failed_side_fails_closed_at_once(self):
        t = requests.exceptions.Timeout()
        for name, reviewer, engineer, failed in (
                ("reviewer times out", [t, t, t], [ENGINEER_CLEAN], "reviewer"),
                ("engineer times out", [REVIEWER_CLEAN], [t, t, t], "auto_engineer")):
            with self.subTest(name):
                result, record, server = self.run_debate(2, reviewer, engineer)
                self.assertEqual(result["final_verdict"], AGENT_FAILURE_VERDICT)
                self.assertEqual(server.peak, 2)
                rnd = record["outputs"]["round_history"][0]
                self.assertEqual(rnd[failed]["verdict"], "PARSE_FAILURE")
                self.assertNotIn("not called", rnd["auto_engineer"].get("failure_reason", ""))
                self.assertEqual(len(rnd["telemetry"][failed]), 3)


class SlotTests(NoSleep):
    def test_the_slots_cap_requests_in_flight(self):
        for n in (1, 2):
            with self.subTest(n=n):
                server = Server({"m": [REVIEWER_CLEAN] * 3}, hold_s=5 if n > 1 else 0.05)
                with inflight(n), mock.patch.object(agent_client.requests, "post",
                                                    side_effect=server):
                    threads = [threading.Thread(target=call_agent, args=("m", "s", "t", 0.7))
                               for _ in range(3)]
                    for th in threads:
                        th.start()
                    for th in threads:
                        th.join()
                self.assertEqual((server.peak, len(server.payloads)), (n, 3))

    def test_a_call_deadline_fails_closed(self):
        clock = [0.0]
        fake_time = types.SimpleNamespace(monotonic=lambda: clock[0], sleep=mock.Mock())

        def slow_timeout(*_a, **_k):
            clock[0] += 2
            raise requests.exceptions.Timeout()

        with inflight(1), mock.patch.object(agent_client, "time", fake_time), \
                mock.patch.object(agent_client, "CALL_TIMEOUT_S", 1.5):
            with mock.patch.object(agent_client.requests, "post",
                                   side_effect=slow_timeout) as post:
                out = call_agent("m", "s", "t", 0.7)
            self.assertEqual(post.call_count, 1)
            self.assertEqual(post.call_args.kwargs["timeout"], 1.5)
            self.assertEqual(out["verdict"], "PARSE_FAILURE")
            self.assertEqual(out["failure_reason"],
                             "call timeout after 1.5s; last attempt: timeout after 1.5s")

            clock[0] = 0.0
            full = mock.Mock()
            full.acquire.side_effect = lambda timeout: clock.__setitem__(0, timeout) or False
            calls = []
            with mock.patch.object(agent_client, "SLOTS", full),                     mock.patch.object(agent_client.requests, "post") as post:
                out = call_agent("m", "s", "t", 0.7, telemetry=calls)
        post.assert_not_called()
        self.assertEqual(out["failure_reason"], "call timeout after 1.5s; last attempt: "
                                                "call timeout: no model slot free within 1.5s")
        self.assertEqual([c["slot_wait_s"] for c in calls], [1.5])
        full.release.assert_not_called()

    def test_backoff_doubles_to_its_cap_with_jitter(self):
        for end, scale in (("low", 0.0), ("high", 1.0)):
            jitter = mock.Mock(uniform=lambda lo, hi, s=scale: lo + (hi - lo) * s)
            with self.subTest(end), mock.patch.object(agent_client, "_JITTER", jitter):
                self.assertEqual([agent_client.backoff_s(r) for r in range(6)],
                                 [b * (1 + scale) for b in (5, 10, 20, 40, 60, 60)])
        t = requests.exceptions.Timeout()
        with mock.patch.object(agent_client.requests, "post", side_effect=[t, t, t]):
            call_agent("m", "s", "t", 0.7)
        first, second = (c.args[0] for c in self.sleep.call_args_list)
        self.assertTrue(5 <= first <= 10 and 10 <= second <= 20, (first, second))


class ConfigTests(unittest.TestCase):
    def test_bad_settings_are_refused(self):
        for raw, cast, why in (("0", int, "below 1"), ("x", int, "not a number"),
                               ("nan", float, "below 1"), ("0.5", float, "below 1")):
            with self.subTest(raw), mock.patch.dict(os.environ, {"LLMORCH_T": raw}):
                with self.assertRaisesRegex(ValueError, f"LLMORCH_T='{raw}': {why}"):
                    config._env_number("LLMORCH_T", cast, None, 1)
        with mock.patch.dict(os.environ, {"LLMORCH_T": ""}):
            self.assertIsNone(config._env_number("LLMORCH_T", float, None, 1))


if __name__ == "__main__":
    unittest.main()
