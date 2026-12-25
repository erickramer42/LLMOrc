"""Tests of a review carried to a rebased head with the same patch-id (ADR-0095) on a scratch clone and a fake gh."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import pr_patch_id, pr_reapprove, pr_review, pr_watch  # noqa: E402
from tasks.board import OPEN  # noqa: E402
from tasks.pr_github import NotGreen  # noqa: E402
from tasks.pr_review import APPROVE, REQUEST_CHANGES  # noqa: E402
from test_pr_review import PullTestCase, blocker  # noqa: E402
from test_tasks import _git  # noqa: E402


class RebaseTests(PullTestCase):
    """A review at self.head, then a head that is the same change on a moved main."""

    def setUp(self):
        super().setUp()
        self.root = self.tmp / "proj"
        self.read = pr_review.submit(self.board, "demo", 5, self.gh)

    def review_as(self, items):
        self.answer_decided(self.read["task_id"], items)
        return pr_review.review(self.board, "demo", 5, self.gh)["review"]

    def rebased(self, extra=None):
        _git(self.root, "checkout", "-q", "-B", "fix", self.main_tip)
        _git(self.root, "cherry-pick", self.head)
        for path, text in (extra or {}).items():
            (self.root / path).write_text(text, encoding="utf-8")
            _git(self.root, "add", path)
            _git(self.root, "commit", "-qm", "another push")
        head = _git(self.root, "rev-parse", "HEAD")
        self.fake.pull["head"]["sha"] = head
        self.fake.pull["base"]["sha"] = self.main_tip
        return head

    def step(self):
        return pr_watch.watch_once(self.board, "demo", self.gh)[0]

    def test_a_rebased_approved_head_is_approved_at_once_and_says_so(self):
        self.review_as([blocker(severity="concern")])
        head = self.rebased()
        self.assertRegex(self.step(), "^" + (
                         f"#5 reapproved: {head[:12]}, carried by patch-id from {self.head[:12]}"))
        record = json.loads(pr_review.record_path(self.board, "owner/demo", 5, head)
                            .read_text(encoding="utf-8"))
        self.assertEqual((record["review"]["event"], record["reapproved_from"],
                          record["carried"]["rule"], record["carried"]["from"]),
                         (APPROVE, self.head, pr_patch_id.PATCH_ID, self.head))
        self.assertEqual(record["route"], {"class": "small", "reader": "none", "model": None})
        self.assertIn("git patch-id --stable over the change against main is the same",
                      self.fake.posted[-1]["body"])
        self.assertEqual(self.fake.posted[-1]["commit_id"], head)

    def test_a_head_that_does_not_match_or_is_not_green_is_not_approved_by_patch_id(self):
        self.review_as([blocker(severity="concern")])
        cases = [
            ("a push on top", lambda: self.rebased({"core/b.cpp": "int b;\n"}), None),
            ("the same change reverted", lambda: self.rebased(
                {"core/a.cpp": "int count = 0;\n"}), None),
            ("a red check", self.rebased, {"statuses": [{"context": "ci-result",
                                                         "state": "failure"}]}),
        ]
        for name, build, status in cases:
            with self.subTest(name):
                self.fake.status = status or self.fake.status
                build()
                with self.assertRaises(NotGreen if status else pr_reapprove.NotEligible):
                    pr_reapprove.reapprove(self.board, "demo", 5, self.gh)
        self.assertEqual(len(self.fake.posted), 1)

    def test_a_review_contested_at_the_approved_head_stops_the_carry(self):
        self.review_as([blocker(severity="concern")])
        self.rebased()
        self.fake.threads["pulls/5/reviews"].append(
            {"id": 90, "user": {"login": "someone"}, "commit_id": self.head,
             "state": "CHANGES_REQUESTED"})
        with self.assertRaisesRegex(pr_reapprove.NotEligible,
                                    "same patch-id, and does not carry: review 90 requests"):
            pr_reapprove.reapprove(self.board, "demo", 5, self.gh)
        self.assertEqual(len(self.fake.posted), 1)

    def test_a_rebased_head_keeps_the_requested_changes_and_is_not_read_again(self):
        review = self.review_as([blocker()])
        self.assertEqual(review["event"], REQUEST_CHANGES)
        head = self.rebased()
        self.assertEqual(self.step(), f"#5 REQUEST_CHANGES kept, no new read: {head[:12]}, "
                                      f"carried by patch-id from {self.head[:12]}")
        record = json.loads(pr_review.record_path(self.board, "owner/demo", 5, head)
                            .read_text(encoding="utf-8"))
        self.assertEqual((record["review"]["id"], record["task_id"], record["head"]),
                         (review["id"], self.read["task_id"], head))
        self.assertEqual(record["route"], {"class": "small", "reader": "any", "model": None})
        self.assertEqual(len(self.fake.posted), 1)
        self.assertEqual([r["task_id"] for r in self.board.list(state=OPEN)], [])

    def test_a_review_github_no_longer_lists_as_standing_takes_the_normal_read(self):
        self.review_as([blocker()])
        head = self.rebased()
        self.fake.threads["pulls/5/reviews"][0]["state"] = "DISMISSED"
        self.assertRegex(self.step(), rf"^#5 submitted: read task_\S+ at {head[:12]}")
        self.assertEqual(len(self.fake.posted), 1)


if __name__ == "__main__":
    unittest.main()
