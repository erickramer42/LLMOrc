"""Tests of the pool-read hold: pr-watch submits no read while a hold, a dispatcher job or fix round, a confirmed blocker or red or running checks stand on the head, and reads it once when all clear."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import unittest
from contextlib import ExitStack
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

SWEEP = "Scheduled sweep branch `sweep/x`: a nightly pass."


class PoolHoldTests(PullTestCase):

    def watch(self):
        return pr_watch.watch_once(self.board, "demo", self.gh)

    def job(self, kind="fix", pr=5, live=True):
        state = self.tmp / "dispatch"
        jobs = dispatch_state.jobs_dir(state)
        jobs.mkdir(parents=True, exist_ok=True)
        (jobs / "fix-1.json").write_text(json.dumps({"item": "fix", "round": 3, "state": "running", "kind": kind,
                                                     "pr": pr, "branch": "dispatch/fix"}), encoding="utf-8")
        return (mock.patch.object(dispatch_config, "load", return_value=SimpleNamespace(state_dir=state)),
                mock.patch.object(dispatch_state, "live", return_value=live),
                mock.patch.object(dispatch_event, "step", return_value=""))

    def fix_round(self, live=True):
        return self.job("fix", 5, live)

    def read_at_head(self):
        return pr_review.record_path(self.board, "owner/demo", 5, self.fake.pull["head"]["sha"]).is_file()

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
        pull = {"number": 5, "head": self.head, "body": ""}
        with mock.patch.object(pr_hand_check, "read", return_value=check):
            self.assertEqual(pr_pool_hold.reason(self.board, proj, self.gh, pull), "")

    def test_a_head_that_is_not_final_gets_no_read_and_names_why(self):
        head = self.head[:12]
        job = "#5 skipped: no pool read: dispatcher job fix runs; the read waits for its push"
        cases = [
            ("red checks", "failure", None, "feature",
             f"#5 skipped: no pool read: checks failed at {head} (ci-result=failure); the read waits for the push that fixes them"),
            ("running checks", "pending", None, "feature",
             f"#5 skipped: no pool read: checks running at {head} (1 pending); the read waits for them to finish green"),
            ("a dispatcher job on the pull request", "success", 5, "feature", job),
            ("a job that has not recorded its pull request yet", "success", None, "dispatch/fix", job),
        ]
        for name, state, pr, branch, line in cases:
            with self.subTest(name):
                self.fake.status["statuses"] = [{"context": "ci-result", "state": state}]
                self.fake.pull["head"]["ref"] = branch
                with ExitStack() as stack:
                    if "job" in line:
                        for patch in self.job("task", pr):
                            stack.enter_context(patch)
                    self.assertEqual(self.watch(), [line])
                self.assertFalse(self.read_at_head())

    def test_a_person_s_hold_gets_no_read_either(self):
        pr_watch.hold(self.board, "demo", 5, "owner is looking")
        self.assertEqual(self.watch(), ["#5 held: owner is looking"])
        self.assertFalse(self.read_at_head())

    def test_a_sweep_branch_is_read_once_when_its_hold_lifts(self):
        self.fake.pull["body"] = SWEEP
        self.assertRegex(self.watch()[0], r"^#5 skipped: no pool read: held: a sweep's pull request")
        with mock.patch.object(pr_hand_check, "recorded", return_value=True):
            self.assertRegex(self.watch()[0], r"^#5 submitted: read ")
            self.assertRegex(self.watch()[0], r"^#5 waiting: read ")

    def test_a_head_is_read_once_when_its_checks_turn_green(self):
        self.fake.status["statuses"] = [{"context": "ci-result", "state": "failure"}]
        self.assertRegex(self.watch()[0], r"^#5 skipped: no pool read: checks failed")
        self.fake.status["statuses"] = [{"context": "ci-result", "state": "success"}]
        self.assertRegex(self.watch()[0], r"^#5 submitted: read ")
        self.assertRegex(self.watch()[0], r"^#5 waiting: read ")

    def test_a_head_with_no_check_at_all_is_read(self):
        self.fake.status["statuses"] = []
        self.assertRegex(self.watch()[0], r"^#5 submitted: read ")

    def test_the_skip_shows_in_the_round_digest_as_the_authors_move(self):
        cases = [
            ("a fix round", "fix round 3 runs; the read waits for its push", pr_actions.AUTHOR, "fix round's push"),
            ("red checks", "checks failed at abc (ci=failure); the read waits", pr_actions.AUTHOR, "fix the failed checks"),
            ("running checks", "checks running at abc (1 pending); the read waits", pr_actions.CHECKS, "wait for its checks"),
            ("a hold", "held: a person; the read goes when the hold lifts", pr_actions.REVIEWER, "release the hold"),
        ]
        for name, rest, move, need in cases:
            with self.subTest(name):
                got, why = pr_actions.classify(f"skipped: no pool read: {rest}")
                self.assertEqual(got, move)
                self.assertIn(need, why)


if __name__ == "__main__":
    unittest.main()
