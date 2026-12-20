"""Tests of the Sixty-Second Measurement's classification, runs, spend cap and score; stand-in worker and runner, no model."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from eval_harness import m62_repro  # noqa: E402

FAIL_LOG = "FAIL: test_x\nRan 1 test in 0.01s\n\nFAILED (failures=1)\n"
PASS_LOG = "Ran 1 test in 0.01s\n\nOK\n"
IMPORT_LOG = "ImportError: Failed to import test module: test_repro_probe\nRan 1 test in 0.00s\n\nFAILED (errors=1)\n"


class Proj:
    def git(self, *args):
        return "diff text"


def result(status, log=""):
    return {"status": status, "exit": 1 if status == "fails" else 0, "log_tail": log}


def unit(n):
    return {"head": f"h{n}", "fixture": f"f{n}", "subject": "s", "id": f"bug{n}", "file": "a.py",
            "summary": "the claim", "fixed_by": f"x{n}"}


class ClassifyTests(unittest.TestCase):

    def test_only_a_test_that_ran_and_failed_is_a_fail(self):
        for res, want in [(result("fails", FAIL_LOG), "fails"), (result("fails", IMPORT_LOG), "broken"),
                          (result("fails", "SyntaxError: bad\nRan 0 tests in 0.0s\nNO TESTS RAN"), "broken"),
                          (result("fails", "Traceback only"), "broken"), (result("passes", PASS_LOG), "passes"),
                          (result("timeout"), "infra"), (result("refused"), "infra"), (result("error"), "infra")]:
            self.assertEqual(m62_repro.classify(res), want, res)


class RunTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "runs.jsonl"
        self.calls = []

    def runner(self, at_head, at_fix=PASS_LOG):
        def run(proj, rule, head, command, **kw):
            self.calls.append(head)
            return at_head if head.startswith("h") else result("passes", at_fix)
        return run

    def worker(self, probe="def test(): pass", cost=0.1, error=None):
        def work(proj, head, subject, diff, **kw):
            self.assertEqual(kw["probe_file"], m62_repro.PROBE)
            self.assertIn("claim: the claim; file: a.py", kw["preface"])
            return {"probe": probe, "cost_usd": cost, **({"error": error} if error else {})}
        return work

    def test_a_failing_repro_is_run_at_the_fix_and_a_passing_or_missing_one_is_not(self):
        quiet = lambda s: None
        rows = m62_repro.run_all(Proj(), [unit(1)], self.out, worker=self.worker(), say=quiet,
                                 runner=self.runner(result("fails", FAIL_LOG)))
        self.assertEqual((rows[0]["outcome"], self.calls), ("fails", ["h1", "x1"]))
        self.calls.clear()
        m62_repro.run_all(Proj(), [unit(2)], self.out, worker=self.worker(), say=quiet,
                          runner=self.runner(result("passes", PASS_LOG)))
        m62_repro.run_all(Proj(), [unit(3)], self.out, worker=self.worker(probe=None), say=quiet,
                          runner=self.runner(result("fails", FAIL_LOG)))
        self.assertEqual(self.calls, ["h2"])
        self.assertEqual([r["outcome"] for r in m62_repro.done(self.out)], ["fails", "passes", "no file"])

    def test_no_run_starts_when_the_spend_plus_one_call_passes_the_cap_and_a_done_head_is_skipped(self):
        said = []
        rows = m62_repro.run_all(Proj(), [unit(n) for n in range(1, 6)], self.out, cap_usd=1.0, call_usd=0.6,
                                 worker=self.worker(cost=0.5), say=said.append, runner=self.runner(result("fails", FAIL_LOG)))
        self.assertEqual(len(rows), 1)
        self.assertIn("stopped", said[-1])
        again = m62_repro.run_all(Proj(), [unit(1), unit(2)], self.out, cap_usd=9.0, worker=self.worker(),
                                  say=lambda s: None, runner=self.runner(result("fails", FAIL_LOG)))
        self.assertEqual([r["head"] for r in again], ["h1", "h2"])

    def test_a_worker_error_is_listed_in_infra(self):
        rows = m62_repro.run_all(Proj(), [unit(1)], self.out, worker=self.worker(probe=None, error="over 1200 seconds"),
                                 say=lambda s: None, runner=self.runner(result("fails", FAIL_LOG)))
        self.assertEqual((rows[0]["outcome"], len(rows[0]["infra"])), ("no file", 1))


class ScoreTests(unittest.TestCase):

    def row(self, n, outcome, fix=None, cost=0.1):
        return {"head": f"h{n}", "outcome": outcome, "fix_run": fix, "infra": [], "cost_usd": cost, "wall_s": 60}

    def test_the_gate_needs_six_failing_at_the_head_and_ninety_percent_passing_at_the_fix(self):
        listing = [unit(n) for n in range(1, 11)]
        fixed = result("passes", PASS_LOG)
        unfixed = result("fails", FAIL_LOG)
        sound = [self.row(n, "fails", fixed) for n in range(1, 7)]
        met = m62_repro.score(sound + [self.row(n, "passes") for n in range(7, 11)], listing, {"h1": True})
        self.assertEqual((met["fails"], met["sound"], met["named"], met["labeled"], len(met["unlabeled"])), (6, 6, 1, 1, 5))
        self.assertTrue(met["ship"].startswith("register"))
        drift = m62_repro.score([*sound[:5], self.row(6, "fails", unfixed)] + [self.row(7, "passes")], listing, {})
        self.assertEqual((drift["sound"], len(drift["missing"])), (5, 3))
        self.assertTrue(drift["ship"].startswith("that measurement is not run"))
        few = m62_repro.score(sound[:5] + [self.row(n, "broken") for n in range(6, 11)], listing, {})
        self.assertTrue(few["ship"].startswith("that measurement is not run"))

    def test_units_take_each_heads_first_known_bug(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "heads.json"
            path.write_text(json.dumps({"buggy": [{"head": "h", "fixture": "f", "subject": "s", "known_bugs": [
                {"id": "a", "file": "x.py", "summary": "one", "fixed_by": "x1"},
                {"id": "b", "file": "y.py", "summary": "two", "fixed_by": "x2"}]}]}), encoding="utf-8")
            self.assertEqual([(u["id"], u["fixed_by"]) for u in m62_repro.units(path)], [("a", "x1")])


if __name__ == "__main__":
    unittest.main()
