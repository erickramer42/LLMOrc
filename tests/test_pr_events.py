"""Tests that only a pull request's own workflow runs decide its head (ADR-0118)."""

import clean_env  # noqa: F401  # isort: skip
import sys
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_pr_review import PullTestCase  # noqa: E402

PR_RUN, DISPATCH_RUN = "2026-12-16T01:00:00Z", "2026-12-16T02:00:00Z"


def check(name, suite, conclusion, started=PR_RUN):
    return {"id": suite * 100 + len(name), "name": name, "status": "completed",
            "conclusion": conclusion, "started_at": started,
            "app": {"slug": "github-actions"}, "check_suite": {"id": suite}}


def flow(id_, suite, event, created, conclusion, workflow=1, status="completed"):
    return {"id": id_, "check_suite_id": suite, "workflow_id": workflow, "name": f"wf{workflow}",
            "event": event, "created_at": created, "run_attempt": 1, "status": status,
            "conclusion": conclusion}


class PullRequestEventTests(PullTestCase):

    def test_a_dispatch_run_at_the_head_never_supersedes_the_pull_request_s_own(self):
        pr_green = [flow(1, 10, "pull_request", PR_RUN, "success")]
        cases = [
            ("a newer red dispatch, the pull request green",
             pr_green + [flow(2, 11, "workflow_dispatch", DISPATCH_RUN, "failure")],
             [check("build", 10, "success"), check("mutation-judge", 11, "failure", DISPATCH_RUN)],
             ([], [], ["build=success"])),
            ("a newer pending dispatch",
             pr_green + [flow(2, 11, "workflow_dispatch", DISPATCH_RUN, None, status="in_progress")],
             [check("build", 10, "success")], ([], [], ["build=success"])),
            ("the pull request red, a newer green dispatch",
             [flow(1, 10, "pull_request", PR_RUN, "failure"),
              flow(2, 11, "workflow_dispatch", DISPATCH_RUN, "success")],
             [check("build", 10, "failure"), check("build", 11, "success", DISPATCH_RUN)],
             (["build=failure"], [], [])),
            ("a pull_request_target run counts as the pull request's",
             [flow(1, 10, "pull_request_target", PR_RUN, "failure")],
             [check("build", 10, "failure")], (["build=failure"], [], [])),
            ("a workflow with only a dispatch run still counts, red",
             pr_green + [flow(2, 11, "workflow_dispatch", DISPATCH_RUN, "failure", workflow=2)],
             [check("build", 10, "success"), check("mutants", 11, "failure", DISPATCH_RUN)],
             (["mutants=failure"], [], ["build=success"])),
            ("a workflow with only a push run still counts, red",
             pr_green + [flow(2, 11, "push", DISPATCH_RUN, "failure", workflow=2, status="completed")],
             [check("build", 10, "success"), check("repro", 11, "failure", DISPATCH_RUN)],
             (["repro=failure"], [], ["build=success"])),
            ("runs that name no event keep the rule they had",
             [{**flow(1, 10, None, PR_RUN, "failure"), "event": None},
              {**flow(2, 11, None, DISPATCH_RUN, "success"), "event": None}],
             [check("build", 10, "failure"), check("build", 11, "success", DISPATCH_RUN)],
             ([], [], ["build=success"])),
        ]
        self.fake.status["statuses"] = []
        for name, workflow_runs, runs, (failed, pending, passed) in cases:
            with self.subTest(name), mock.patch.object(self.fake, "workflow_runs", workflow_runs), \
                    mock.patch.dict(self.fake.runs, check_runs=runs):
                got = self.gh.checks(self.head)
                self.assertEqual((got.failed, got.pending, got.passed), (failed, pending, passed))


if __name__ == "__main__":
    unittest.main()
