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
        self.assertIn("not checked", self.said[0])
        self.assertIn("67 left", self.said[1])
        self.assertIn("$5.66", self.said[2])
        self.assertFalse(self.out.exists())

    def indexed(self, files):
        root = self.out.parent
        listed = []
        for i, text in enumerate(files):
            (root / f"i{i}.json").write_text(text, encoding="utf-8")
            listed.append({"id": f"f{i}", "manifest": "m.json", "index": f"i{i}.json"})
        return root, listed

    def pins(self, root, listed):
        return {f["id"]: m92_opus.index_hash(root / f["index"]) for f in listed}

    def test_a_missing_or_changed_index_is_counted_and_a_dry_run_says_so_without_refusing(self):
        root, listed = self.indexed(["a", "b", "c"])
        shas = self.pins(root, listed)
        self.assertEqual(m92_opus.wrong_indexes(listed, shas, root), 0)
        (root / "i1.json").write_text("changed", encoding="utf-8")
        (root / "i2.json").unlink()
        self.assertEqual(m92_opus.wrong_indexes(listed, shas, root), 2)
        m92_opus.dry_run(listed, self.out, say=self.said.append, shas=shas, root=root)
        self.assertEqual(self.said[0], "2 indexes missing or different")

    def main_with(self, shas, held=None):
        root, listed = self.indexed(["a", "b"])
        sha_file = root / "shas.json"
        sha_file.write_text(json.dumps(shas(root, listed)), encoding="utf-8")
        env = {"LLMORCH_LOCAL_READER_COMBINED": "1", "LLMORCH_PACK_FACTS_REPO": "x"}
        with mock.patch.object(m92_opus, "listing", return_value=listed), \
                mock.patch.object(m92_opus, "READS", 2), mock.patch.object(m92_opus, "REPO_ROOT", root), \
                mock.patch.object(m92_opus, "held_now", return_value=held or m92_opus.HELD), \
                mock.patch.object(m92_opus, "run_all") as run, mock.patch.dict(m92_opus.os.environ, env):
            args = ["--out", str(self.out), "--client", "c", "--model", "m", "--indexes-sha", str(sha_file)]
            try:
                m92_opus.main(args)
                error = None
            except SystemExit as exc:
                error = str(exc)
        return run.call_count, error

    def test_a_run_refuses_before_any_call_on_a_wrong_index_and_names_only_a_count(self):
        calls, error = self.main_with(lambda root, listed: {**self.pins(root, listed), "f1": "0" * 64})
        self.assertEqual(calls, 0)
        self.assertIn("1 indexes missing or different", error)
        self.assertNotIn("f1", error)
        calls, error = self.main_with(self.pins)
        self.assertEqual((calls, error), (1, None))

    def test_a_run_refuses_before_any_call_on_other_limits_or_labels_than_the_entry_names(self):
        for held in ({**m92_opus.HELD, "limits": [24576, 12288, 1200, 24576, 12288, 1]},
                     {**m92_opus.HELD, "limits": [32768, 20480, 1200, 32768, 20480, 3]},
                     {**m92_opus.HELD, "labels": ["other", *m92_opus.HELD["labels"][1:]]}):
            calls, error = self.main_with(self.pins, held=held)
            self.assertEqual(calls, 0)
            self.assertIn("other limits or labels", error)

    def test_the_held_limits_and_labels_are_the_entrys(self):
        self.assertEqual(m92_opus.HELD["limits"], [32768, 20480, 1200, 32768, 20480, 1])
        self.assertEqual(m92_opus.HELD["labels"][0], "v11.4-marked-intent+combined6")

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
