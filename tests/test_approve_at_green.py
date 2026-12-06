"""Tests of scripts/approve_at_green.py (ADR-0044) against a fake gh and a real git project."""

import contextlib
import importlib.util
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import pr_review  # noqa: E402
from tasks.pr_review import APPROVE, COMMENT, REQUEST_CHANGES  # noqa: E402
from test_pr_review import PullTestCase  # noqa: E402
from test_tasks import _git  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "approve_at_green", TESTS.parent / "scripts" / "approve_at_green.py")
aag = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(aag)

BODY = "Hand-checked: the change only moves lines."
ERRORS = "ci-result: FAILED test_tick"


class ApproveAtGreenTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.body = self.tmp / "body.md"
        self.body.write_text(BODY + "\n", encoding="utf-8")
        self.session, self.author = self.tmp / "reviewer.json", self.tmp / "author.json"
        self.sent, self.watches, self.on_watch = [], 0, []

    def wait(self, repo, number):
        self.watches += 1
        if self.on_watch:
            self.on_watch.pop(0)()

    def send(self, inbox, text):
        self.sent.append((inbox.name, text))
        return ""

    def go(self, *extra):
        with contextlib.redirect_stdout(io.StringIO()):
            return aag.main(["5", "--head", self.head, "--body-file", str(self.body),
                             "--session", str(self.session), "--project", "demo", *extra],
                            board=self.board, gh=self.gh, wait=self.wait,
                            errors=lambda repo, number: ERRORS, send=self.send)

    def status(self, state):
        self.fake.status = {"statuses": [{"context": "ci-result", "state": state}]}

    def move(self, sha, state="success"):
        def moved():
            self.fake.pull["head"]["sha"] = sha
            self.status(state)
        return moved

    def merge(self, first, second, tree=None):
        root = self.tmp / "proj"
        tree = tree or _git(root, "merge-tree", "--write-tree", first, second)
        return _git(root, "commit-tree", tree, "-p", first, "-p", second, "-m", "merge main")

    def record(self, head):
        path = pr_review.record_path(self.board, "owner/demo", 5, head)
        return json.loads(path.read_text(encoding="utf-8"))

    def test_green_at_the_checked_head_approves_it_with_the_body_and_records_it(self):
        self.assertEqual(self.go(), 0)
        [posted] = self.fake.posted
        self.assertEqual((posted["commit_id"], posted["event"]), (self.head, APPROVE))
        self.assertTrue(posted["body"].startswith(BODY))
        self.assertIn("Every check at this head passed (1 check).", posted["body"])
        record = self.record(self.head)
        self.assertEqual(record["review"]["event"], APPROVE)
        self.assertEqual(record["approved_at_green"],
                         {"checked_head": self.head, "merged_main": None})
        self.assertEqual((self.sent, self.watches), ([], 1))

    def test_red_sends_the_ci_errors_to_the_author_else_calls_back(self):
        for extra, inbox, code in (
                (["--author-session", str(self.tmp / "author.json")], "author.json", 0),
                ([], "reviewer.json", 1)):
            with self.subTest(inbox=inbox):
                self.status("failure")
                self.sent = []
                self.assertEqual(self.go(*extra), code)
                self.assertEqual(self.fake.posted, [])
                [(to, text)] = self.sent
                self.assertEqual(to, inbox)
                self.assertIn("ci-result=failure", text)
                self.assertIn(ERRORS, text)

    def test_a_clean_merge_of_main_into_the_checked_head_is_approved_at_the_merge(self):
        merged = self.merge(self.head, self.main_tip)
        self.on_watch = [self.move(merged)]
        self.assertEqual(self.go(), 0)
        [posted] = self.fake.posted
        self.assertEqual(posted["commit_id"], merged)
        self.assertIn(f"it merges main {self.main_tip[:12]} into the checked head", posted["body"])
        self.assertEqual(self.record(merged)["approved_at_green"],
                         {"checked_head": self.head, "merged_main": self.main_tip})
        self.assertEqual(self.sent, [])

    def test_checks_still_running_get_another_watch_at_the_checked_or_merged_head(self):
        for name, merged in (("the checked head", False), ("a merged head", True)):
            with self.subTest(name):
                self.setUp()
                head = self.merge(self.head, self.main_tip) if merged else self.head
                self.on_watch = [self.move(head, "pending"), lambda: self.status("success")]
                self.assertEqual(self.go(), 0)
                self.assertEqual(self.watches, 2)
                self.assertEqual([p["commit_id"] for p in self.fake.posted], [head])
                self.assertEqual(self.sent, [])

    def test_checks_pending_through_every_watch_call_back(self):
        self.status("pending")
        self.assertEqual(self.go(), 1)
        self.assertEqual((self.watches, self.fake.posted), (aag.MAX_WATCHES, []))
        [(to, text)] = self.sent
        self.assertEqual(to, "reviewer.json")
        self.assertIn("pending", text)

    def test_any_other_head_move_calls_back_and_approves_nothing(self):
        root = self.tmp / "proj"
        side = _git(root, "commit-tree", f"{self.main_tip}^{{tree}}", "-p", self.base,
                    "-m", "not on main")
        moves = {
            "a new commit": self.unchecked_out(self.head),
            "a merge with edits": self.merge(self.head, self.main_tip, f"{self.head}^{{tree}}"),
            "a merge of a commit not on main": self.merge(self.head, side),
        }
        for name, sha in moves.items():
            with self.subTest(name):
                self.fake.pull["head"]["sha"], self.sent = self.head, []
                self.on_watch = [self.move(sha)]
                self.assertEqual(self.go(), 1)
                self.assertEqual(self.fake.posted, [])
                self.assertEqual([to for to, _ in self.sent], ["reviewer.json"])

    def test_unknown_states_and_errors_call_back_and_approve_nothing(self):
        def raises():
            raise RuntimeError("gh exploded")

        def moved_at_post(*args):
            self.fake.pull["head"]["sha"] = self.unchecked_out(self.head)
            return ""

        def changes_requested():
            pr_review._save(pr_review.record_path(self.board, "owner/demo", 5, self.head),
                            {"head": self.head, "review": {"event": REQUEST_CHANGES}})

        def nothing():
            return None

        cases = {
            "an error in the watch": (nothing, raises, None, "gh exploded"),
            "a REQUEST_CHANGES at the head": (changes_requested, nothing, None, REQUEST_CHANGES),
            "an empty body": (lambda: self.body.write_text(" \n", encoding="utf-8"), nothing,
                              None, "empty"),
            "a move before the post": (nothing, nothing, moved_at_post, "before the approval"),
        }
        for name, (prepare, on_watch, attribution, said) in cases.items():
            with self.subTest(name):
                self.setUp()
                prepare()
                self.on_watch = [on_watch]
                patch = (mock.patch.object(aag, "check_attribution", side_effect=attribution)
                         if attribution else contextlib.nullcontext())
                with patch:
                    self.assertEqual(self.go(), 1)
                self.assertEqual(self.fake.posted, [])
                [(to, text)] = self.sent
                self.assertEqual(to, "reviewer.json")
                self.assertIn(said, text)

    def test_a_comment_at_the_head_is_kept_under_the_approval(self):
        path = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        pr_review._save(path, {"repo": "owner/demo", "pr": 5, "head": self.head,
                               "base": self.base, "task_id": "task_x",
                               "review": {"event": COMMENT, "id": 3}})
        self.assertEqual(self.go(), 0)
        record = self.record(self.head)
        self.assertEqual(record["task_id"], "task_x")
        self.assertEqual(record["earlier"], [{"event": COMMENT, "id": 3}])
        self.assertEqual(record["review"]["event"], APPROVE)


if __name__ == "__main__":
    unittest.main()
