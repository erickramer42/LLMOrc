"""Tests of the pool-read hold: pr-watch submits no read while a fix round runs or a confirmed blocker is open."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import (  # noqa: E402
    dispatch_config,
    dispatch_event,
    dispatch_state,
    pr_actions,
    pr_hand_check,
    pr_pool_hold,
    pr_review,
    pr_watch,
)
from test_pr_review import PullTestCase  # noqa: E402


class PoolHoldTests(PullTestCase):

    def watch(self):
        return pr_watch.watch_once(self.board, "demo", self.gh)

    def fix_round(self, live=True):
        state = self.tmp / "dispatch"
        jobs = dispatch_state.jobs_dir(state)
        jobs.mkdir(parents=True, exist_ok=True)
        (jobs / "fix-1.json").write_text(json.dumps({"item": "fix", "round": 3, "state": "running", "kind": "fix",
                                                     "pr": 5}), encoding="utf-8")
        return (mock.patch.object(dispatch_config, "load", return_value=SimpleNamespace(state_dir=state)),
                mock.patch.object(dispatch_state, "live", return_value=live),
                mock.patch.object(dispatch_event, "step", return_value=""))

    def test_a_running_fix_round_skips_the_read_with_one_reason_line(self):
        self.configure(worktrees="trees")
        load, live, quiet = self.fix_round()
        with load, live, quiet:
            line, = self.watch()
            self.assertEqual(line, "#5 skipped: no pool read: fix round 3 runs; the read waits for its push")
            self.assertEqual(self.watch(), [line])
        first, = self.watch()
        self.assertRegex(first, r"^#5 submitted: read ")

    def test_a_finished_fix_round_holds_nothing(self):
        self.configure(worktrees="trees")
        load, live, quiet = self.fix_round(live=False)
        with load, live, quiet:
            first, = self.watch()
        self.assertRegex(first, r"^#5 submitted: read ")

    def test_a_confirmed_blocker_open_skips_the_read_with_one_reason_line(self):
        self.configure(worktrees="trees")
        check = {"repo": "owner/demo", "pr": 5, "head": self.head, "held": [{"finding": 1, "file": "core/a.cpp", "quote": "int a = 1;", "claim": "x"}],
                 "findings": [{"finding": 1, "verdict": pr_hand_check.CONFIRMED}]}
        with mock.patch.object(pr_hand_check, "read", return_value=check):
            line, = self.watch()
        self.assertEqual(line, f"#5 skipped: no pool read: 1 confirmed blocker(s) open at {self.head[:12]}; "
                               f"the read waits for the push that fixes them")

    def test_a_refuted_blocker_holds_nothing(self):
        proj = pr_review.github_project(self.board, "demo")
        check = {"head": self.head, "findings": [{"finding": 1, "verdict": pr_hand_check.REFUTED}]}
        with mock.patch.object(pr_hand_check, "read", return_value=check):
            self.assertEqual(pr_pool_hold.reason(self.board, proj, 5, self.head), "")

    def test_the_skip_shows_in_the_round_digest_as_the_authors_move(self):
        move, need = pr_actions.classify("skipped: no pool read: fix round 3 runs; the read waits for its push")
        self.assertEqual(move, pr_actions.AUTHOR)
        self.assertIn("fix round's push", need)


if __name__ == "__main__":
    unittest.main()
