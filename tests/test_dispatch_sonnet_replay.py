"""M-95's Sonnet run over M-89's heads: the sample and its dry run, the model, resume and the 30 USD hard cap."""

import clean_env  # noqa: F401  # isort: skip
import re
import sys
import unittest
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_hand_read as hr  # noqa: E402
from tasks import dispatch_hand_replay as m89  # noqa: E402
from tasks import dispatch_sonnet_replay as sr  # noqa: E402
from tests.test_dispatch_hand_replay import H1, H3, HEAD_AT, Base, data, replay_git  # noqa: E402

H4 = "4" * 40
NOW = lambda: datetime.fromisoformat(HEAD_AT)  # noqa: E731


class Sample(Base):
    def test_the_dry_run_lists_33_reads_non_safety_then_the_first_10_controls_and_calls_no_model(self):
        calls, patch = self.stub()
        with patch:
            self.assertEqual(sr.dry_run(m89.load(), self.out, self.said.append, []), 0)
        self.assertEqual(calls, [])
        listed = [m.group(1) for m in (re.match(r"\s*\d+\. (\S+)", line) for line in self.said) if m]
        self.assertEqual(listed, [m89.NON_SAFETY] * 23 + [m89.CONTROL] * 10)
        said = "\n".join(self.said)
        for line in ("33 reads by sonnet, effort high", "$30.00 in all", "at $0.30 a read: $9.90 in all",
                     "at $0.70 a read: $23.10 in all", "spent so far: $0.00", "#368 ", "#574 "):
            with self.subTest(line=line):
                self.assertIn(line, said)
        self.assertNotIn("#603 ", said, "no safety head is read")
        self.assertEqual(sr.counts_wrong(m89.load()), [])
        self.assertFalse(self.out.exists())

    def test_each_head_is_read_once_by_sonnet_and_a_rerun_reads_only_what_is_not_over(self):
        calls, patch = self.stub(*[(hr.DONE, 1.0, [])] * 3)
        with patch:
            self.assertEqual(sr.run_all(self.cfg, data(controls=(H3, H4)), self.out, self.reviews, self.said.append,
                                        replay_git(), self.client, NOW), 0)
            sr.run_all(self.cfg, data(controls=(H3, H4)), self.out, self.reviews, self.said.append, replay_git(),
                       self.client, NOW)
        self.assertEqual([(m, pr) for m, pr, _ in calls], [("sonnet", 1), ("sonnet", 3), ("sonnet", 4)])
        self.assertEqual(self.said[-1], "every head read: $3.00 spent")


class Cap(Base):
    def test_no_attempt_starts_that_could_pass_30_usd(self):
        """Each case: spend before the run, earlier attempts of the first head, answers, reads made, exit, spend after."""
        for before, first, answers, made, code, after in (
                (26.0, None, [(hr.DONE, 4.0, [])] * 3, [1], 2, 30.0),
                (26.01, None, [], [], 2, 26.01),
                (18.0, None, [(hr.DONE, 4.0, [])] * 3, [1, 3, 4], 0, 30.0),
                (22.0, None, [(hr.FAILED, 4.0, []), (hr.DONE, 4.0, [])], [1, 1], 2, 30.0),
                (26.5, [{"state": hr.RUNNING, "pid": 0, "cost": 0.0, "at": HEAD_AT}], [], [], 2, 30.5)):
            with self.subTest(before=before, first=first):
                self._tmp.cleanup()
                self.setUp()
                self.put({"pr": 9, "head": "9" * 40}, "sonnet", [{"state": hr.DONE, "cost": before, "at": HEAD_AT}])
                if first:
                    self.put({"pr": 1, "head": H1}, "sonnet", first)
                calls, patch = self.stub(*answers)
                with patch:
                    got = sr.run_all(self.cfg, data(controls=(H3, H4)), self.out, self.reviews, self.said.append,
                                     replay_git(), self.client, NOW)
                self.assertEqual(([pr for _, pr, _ in calls], got), (made, code))
                self.assertAlmostEqual(m89.spent(self.out), after)
                if code == 2:
                    self.assertIn("stopped at the cap", self.said[-1])
                    with patch:
                        self.assertEqual(sr.run_all(self.cfg, data(controls=(H3, H4)), self.out, self.reviews,
                                                    self.said.append, replay_git(), self.client, NOW), 2)
                    self.assertEqual(len(calls), len(made), "a rerun past the cap starts nothing")


if __name__ == "__main__":
    unittest.main()
