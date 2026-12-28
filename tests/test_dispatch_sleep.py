"""The job deny rules for a sleep or a sleep loop that outlasts the tool-call budget and for a sleep that polls a background command's output file."""

import clean_env  # noqa: F401  # isort: skip
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_deny, dispatch_sleep  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

REFUSED = (
    "sleep 2701", "sleep 46m", "sleep 1h", "sleep 3000.5s", "Start-Sleep -Seconds 4000",
    "while true; do sleep 5; done", "until false; do sleep 1; done",
    "for i in $(seq 1 120); do sleep 30; done", "for i in {1..100}; do sleep 60; done",
    "while [ $i -lt 200 ]; do sleep 20; done", "for i in $(seq 1 50); do sleep 120; done",
    "python build.py && sleep 2701",
)
PASSED = (
    "sleep 5", "sleep 2700", "sleep 45m", "sleep 0.5h", "Start-Sleep 5",
    "while true; do if ready; then break; fi; sleep 5; done",
    "for i in $(seq 1 10); do sleep 30; done", "for i in {1..90}; do sleep 30; done",
    "for i in $(seq 1 10); do sleep 120; done", "echo sleep", "sleep 5; python check.py 3000",
)


class LongSleep(unittest.TestCase):
    def rule(self, minutes=45.0):
        cfg = make_config(Path(tempfile.gettempdir()), budgets=(("max_tool_min", minutes),))
        found = [r for r in dispatch_deny.merged(cfg)["rules"] if r["id"] == "job-no-long-sleep"]
        return re.compile(found[0]["match"], re.M), found[0]["message"]

    def test_a_sleep_or_loop_past_the_tool_budget_is_refused_and_a_short_one_passes(self):
        rule, _ = self.rule()
        self.assertEqual([c for c in REFUSED if not rule.search(c)], [])
        self.assertEqual([c for c in PASSED if rule.search(c)], [])

    def test_the_limit_is_the_jobs_own_budget(self):
        rule, message = self.rule(10)
        self.assertTrue(rule.search("sleep 601"))
        self.assertFalse(rule.search("sleep 600"))
        self.assertIn("10 minutes", message)
        self.assertIn("does not count toward your budgets", message)

    def test_no_tool_budget_means_no_rule(self):
        cfg = make_config(Path(tempfile.gettempdir()))
        self.assertNotIn("job-no-long-sleep", [r["id"] for r in dispatch_deny.merged(cfg)["rules"]])

    def test_a_sleep_that_polls_a_background_output_file_is_refused_with_the_blocking_wait_named(self):
        cfg = make_config(Path(tempfile.gettempdir()))
        found = [r for r in dispatch_deny.merged(cfg)["rules"] if r["id"] == "job-no-output-poll"]
        rule = re.compile(found[0]["match"], re.M)
        out = "/tmp/run/tasks/bneds99ps.output"
        for command in (f'sleep 150; wc -c "{out}"', f"sleep 5 && tail -20 {out}", f"cat {out}; sleep 30",
                        f"while ! grep -q passed {out}; do sleep 20; done"):
            self.assertTrue(rule.search(command), command)
        for command in ("sleep 5", f"tail -20 {out}", "sleep 5; cat build.output.txt", "python agent_tools precheck"):
            self.assertFalse(rule.search(command), command)
        self.assertIn(dispatch_sleep.precheck(), found[0]["message"])
        self.assertIn("86400000", found[0]["message"])
        start = time.perf_counter()
        rule.search("sleep 1; echo x; " * 3000)
        self.assertLess(time.perf_counter() - start, 1.0)

    def test_above_matches_exactly_the_numbers_over_the_limit(self):
        for limit in (0, 9, 60, 2700, 3599):
            pattern = re.compile(dispatch_sleep.above(limit))
            with self.subTest(limit=limit):
                wrong = [n for n in range(0, 12000, 7) if bool(pattern.fullmatch(str(n))) != (n > limit)]
                self.assertEqual(wrong, [])

    def test_a_long_command_costs_one_pass(self):
        rule, _ = self.rule()
        start = time.perf_counter()
        rule.search("while true; do echo x; done; " * 300)
        rule.search("for i in {1..3}; do echo x; done; " * 600)
        self.assertLess(time.perf_counter() - start, 1.0)


if __name__ == "__main__":
    unittest.main()
