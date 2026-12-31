"""Tests of the Ninety-Second Measurement's Opus baseline: its cost cap, resume, dry run and reply shape; no model, no call."""

import clean_env  # noqa: F401  # isort: skip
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

from eval_harness import m92_opus  # noqa: E402


def fixtures(n):
    return [{"id": f"f{i}", "manifest": "m.json"} for i in range(n)]


class BaselineTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "rows.jsonl"
        self.said = []

    def reader(self, cost=0.5, record="r.json", error=False):
        self.calls = []

        def read(fixture, budget):
            self.calls.append((fixture["id"], budget))
            return {"called": True, "cost_usd": cost, "error": error, "record": record}
        return read

    def run_all(self, listed, read, cap=m92_opus.CAP_USD):
        return m92_opus.run_all(listed, self.out, read, cap, self.said.append)

    def test_the_cap_is_six_dollars_and_the_estimate_is_m44s_price_a_read(self):
        self.assertEqual((m92_opus.CAP_USD, m92_opus.CALL_USD), (6.0, 0.30))
        self.assertAlmostEqual(m92_opus.estimate_usd(67), 5.658, places=3)

    def test_no_call_starts_when_the_spend_plus_one_call_cap_would_pass_the_cap(self):
        rows = self.run_all(fixtures(10), self.reader(cost=1.0), cap=3.2)
        self.assertEqual(len(rows), 3)
        self.assertIn("stopped", self.said[-1])

    def test_a_call_that_reported_no_cost_counts_at_its_cap(self):
        rows = [{"called": True, "cost_usd": None}, {"called": True, "cost_usd": 0.25}, {"called": False, "cost_usd": None}]
        self.assertEqual(m92_opus.spent_usd(rows), 0.55)

    def test_a_finished_read_is_not_made_again_and_a_fault_is(self):
        self.run_all(fixtures(2), self.reader(), cap=10)
        self.run_all(fixtures(3), self.reader(), cap=10)
        self.assertEqual([c[0] for c in self.calls], ["f2"])
        self.out.unlink()
        self.run_all(fixtures(1), self.reader(error=True), cap=10)
        self.run_all(fixtures(1), self.reader(), cap=10)
        self.assertEqual([c[0] for c in self.calls], ["f0"])

    def test_the_spend_of_earlier_rows_counts_toward_the_cap_on_a_resume(self):
        self.run_all(fixtures(3), self.reader(cost=1.0), cap=3.2)
        self.run_all(fixtures(5), self.reader(cost=1.0), cap=3.2)
        self.assertEqual(self.calls, [])

    def test_a_dry_run_names_counts_and_cost_and_makes_no_row(self):
        m92_opus.dry_run(fixtures(67), self.out, say=self.said.append)
        self.assertIn("67 left", self.said[0])
        self.assertIn("$5.66", self.said[1])
        self.assertFalse(self.out.exists())

    def test_one_wrapping_fence_is_stripped_and_nothing_else(self):
        self.assertEqual(m92_opus.unfenced("```json\n{\"a\": 1}\n```"), "{\"a\": 1}")
        self.assertEqual(m92_opus.unfenced("{\"a\": \"```\"}"), "{\"a\": \"```\"}")

    def test_the_command_has_tools_off_one_turn_and_the_call_cap(self):
        cmd = m92_opus.client_command("client", "model-x", 0.3, "s.txt")
        self.assertEqual(cmd[cmd.index("--model") + 1], "model-x")
        self.assertEqual(cmd[cmd.index("--tools") + 1], "")
        self.assertEqual(cmd[cmd.index("--max-budget-usd") + 1], "0.30")
        self.assertIn("--no-session-persistence", cmd)

    def test_a_failed_call_is_an_error_entry_and_a_reply_becomes_an_ollama_body(self):
        with mock.patch.object(m92_opus.subprocess, "run", return_value=mock.Mock(stdout="not json", stderr="boom")):
            self.assertTrue(m92_opus.headless("s", "u", 0.3, "client", "model-x")["is_error"])
        body = m92_opus.reply_body({"result": "```json\n{}\n```", "usage": {"input_tokens": 3, "output_tokens": 2}})
        self.assertEqual(json.dumps(body["message"]["content"]), "\"{}\"")
        self.assertEqual((body["prompt_eval_count"], body["eval_count"]), (3, 2))


if __name__ == "__main__":
    unittest.main()
