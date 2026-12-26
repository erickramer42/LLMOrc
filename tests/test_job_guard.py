"""Tests that a dispatcher job cannot write a person's record (a hand check, a decision, a hold clear or a refutation by hand) by any route: the command line, -mtasks, python -c or a direct call."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from plugin.hooks import deny_rules  # noqa: E402
from tasks import (  # noqa: E402
    dispatch_job,
    job_guard,
    post_text,
    pr_decide,
    pr_hand_check,
    pr_hold_clear,
    pr_review,
    pr_rules,
    pr_watch,
)
from tasks.__main__ import main as tasks_main  # noqa: E402
from tasks.projects import load_project  # noqa: E402
from test_pr_review import NEW_LINE, PullTestCase, blocker  # noqa: E402

REFUSED = "is a person's, never a dispatcher job's"


class JobGuardTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.configure(hand_check_blockers=True)
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [blocker()])
        self.env = {"LLMORCH_RECORDS_DIR": str(self.board.dir.parent), "LLMORCH_PROJECTS_FILE": str(self.projects)}
        self.job = {**self.env, job_guard.ENV: str(self.tmp / "deny.json")}

    def test_the_job_marker_is_the_one_the_runner_sets_and_the_hook_reads(self):
        self.assertEqual({job_guard.ENV, dispatch_job.DENY_ENV, deny_rules.JOB_ENV}, {"LLMORCH_JOB_DENY_FILE"})

    def argv(self):
        body = self.tmp / "body.md"
        body.write_text("Hand-checked.", encoding="utf-8")
        common = ["--project", "demo", "--pr", "5"]
        return [["pr-hand-check", *common, "--head", self.head, "--body-file", str(body)],
                ["pr-hand-check-blocker", *common, "--head", self.head, "--finding", "0", "--refute",
                 "--reason", "bounded", "--quote", NEW_LINE],
                ["pr-decide", *common, "--item", "1", "--why", "x"],
                ["pr-hold-clear", *common, "--item", "1", "--reason", "x", "--quote", NEW_LINE],
                ["pr-review", *common, "--refuted", "0=bounded"],
                ["pr-review", *common, "--confirmed", "0=read it"],
                ["pr-review", *common, "--read-in-full", "all", "--how", "read both whole"],
                ["pr-hold", *common, "--release"],
                ["pr-hold", *common, "--reason", "label x"]]

    def test_a_job_releases_no_held_text(self):
        pr_watch.hold(self.board, "demo", 7, post_text.TEXT + "the review")
        with mock.patch.object(post_text, "release") as release, mock.patch.dict(os.environ, self.job):
            with self.assertRaisesRegex(job_guard.JobRefused, REFUSED):
                pr_watch.hold(self.board, "demo", 7, None)
        release.assert_not_called()

    def test_a_job_releases_its_label_hold_but_never_a_text_hold_joined_to_it(self):
        """A label reason in front of a text hold does not let a job release the held text, nor end a
        text hold a person released already; its own label hold it still releases."""
        pr_watch.hold(self.board, "demo", 7, "label x; " + post_text.TEXT + "the review")
        with mock.patch.object(post_text, "release") as release, mock.patch.dict(os.environ, self.job):
            with self.assertRaisesRegex(job_guard.JobRefused, REFUSED):
                pr_watch.hold(self.board, "demo", 7, None)
        release.assert_not_called()
        self.assertIn(post_text.TEXT, pr_watch.holds(self.board, "demo")[7])
        with mock.patch.object(post_text, "load", return_value={"demo": {"8": {"released": "d"}}}), \
                mock.patch.object(post_text, "end_released") as ended, mock.patch.dict(os.environ, self.job):
            with self.assertRaisesRegex(job_guard.JobRefused, REFUSED):
                pr_watch.hold(self.board, "demo", 8, None)
        ended.assert_not_called()
        pr_watch.hold(self.board, "demo", 9, "label x")
        with mock.patch.dict(os.environ, self.job):
            self.assertNotIn(9, pr_watch.hold(self.board, "demo", 9, None))

    def test_every_route_to_a_persons_record_refuses_a_job_and_writes_nothing(self):
        proj = load_project("demo", self.projects)
        pr_watch.hold(self.board, "demo", 5, "owner reads it first")
        pr_watch.hold(self.board, "demo", 6, "label hold")
        direct = [lambda: pr_hand_check.record(self.board, "owner/demo", 5, self.head, "ok", []),
                  lambda: pr_hand_check.check_blocker(self.board, proj, 5, self.head, 0, pr_hand_check.REFUTED,
                                                      "bounded", NEW_LINE),
                  lambda: pr_decide.decide("demo", 5, 1, "x"),
                  lambda: pr_hold_clear.clear("demo", 5, 1, "x", NEW_LINE),
                  lambda: pr_rules.refutations(self.board, {"state": "done"}, {}, {0: "bounded"}, set()),
                  lambda: pr_review.review(self.board, "demo", 5, self.gh, refuted={0: "bounded"}),
                  lambda: pr_review.review(self.board, "demo", 5, self.gh, confirmed={0: "read it"}),
                  lambda: pr_review.review(self.board, "demo", 5, self.gh, read_by_hand=(["all"], "read it")),
                  lambda: pr_rules.hand_read(proj, {}, {}, (["all"], "read it")),
                  lambda: pr_watch.hold(self.board, "demo", 5, None),
                  lambda: pr_watch.hold(self.board, "demo", 5, "another reason"),
                  lambda: (pr_watch.hold(self.board, "demo", 5, "label x"), pr_watch.hold(self.board, "demo", 5, None))]
        for i, call in enumerate(direct):
            with self.subTest(route="direct call", n=i), mock.patch.dict(os.environ, self.job):
                with self.assertRaisesRegex(job_guard.JobRefused, REFUSED):
                    call()
        for argv in self.argv():
            out = io.StringIO()
            with self.subTest(route="the command line", verb=argv[0]), mock.patch.dict(os.environ, self.job), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(tasks_main(argv), 1)
            self.assertIn(REFUSED, json.loads(out.getvalue())["error"])
        env = {**os.environ, **self.job}
        script = (f"from pathlib import Path; from tasks import pr_hand_check; from tasks.board import Board; "
                  f"from tasks.projects import load_project; "
                  f"pr_hand_check.check_blocker(Board(Path({str(self.board.dir)!r})), "
                  f"load_project('demo', Path({str(self.projects)!r})), 5, {self.head!r}, 0, 'refuted', 'x', "
                  f"{NEW_LINE!r})")
        for route, argv, stream in (("-mtasks", ["-mtasks", *self.argv()[1]], "stdout"),
                                    ("python -c", ["-c", script], "stderr")):
            with self.subTest(route=route):
                run = subprocess.run([sys.executable, *argv], cwd=TESTS.parent, env=env, capture_output=True,
                                     text=True, encoding="utf-8", timeout=120)
                self.assertNotEqual(run.returncode, 0)
                self.assertIn(REFUSED, getattr(run, stream))
        with mock.patch.dict(os.environ, self.job):
            self.assertEqual(pr_watch.hold(self.board, "demo", 6, None), {5: "owner reads it first"})
        check = pr_hand_check.read(self.board, "owner/demo", 5, self.head) or {}
        self.assertEqual((check.get("findings"), check.get("body")), (None, None))
        self.assertEqual(self.fake.posted, [])


if __name__ == "__main__":
    unittest.main()
