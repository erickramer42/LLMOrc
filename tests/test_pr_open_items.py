"""pr-watch's APPROVE held, withdrawn and posted again by the must-fix items open at the head, and the concerns it lists (ADR-0175), on a fake gh."""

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

from tasks import dispatch_config, dispatch_state, pr_hand_check, pr_open_items, pr_review, pr_watch  # noqa: E402
from tasks.pr_review import APPROVE, COMMENT, REQUEST_CHANGES  # noqa: E402
from test_pr_review import PullTestCase, blocker  # noqa: E402

CONCERN = blocker(severity="concern", claim="tick() caps at 10 with no word to the caller.")


class GateTests(PullTestCase):

    def reviewed(self, items=(), arrange=None) -> dict:
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        if arrange:
            arrange()
        self.answer(rec["task_id"], list(items))
        return pr_review.review(self.board, "demo", 5, self.gh, require_checks=True)["review"]

    def hand_blocker(self):
        pr_hand_check.record(self.board, "owner/demo", 5, self.head, "Read core/a.cpp by hand.",
                             ["core/a.cpp:2: the count wraps past 10"])

    def unread_threads(self):
        self.fake.review_threads = None

    def open_thread(self):
        self.fake.review_threads = [{"resolved": False, "author": "someone"}]

    def resolved_thread(self):
        self.fake.review_threads = [{"resolved": True}]

    def test_a_must_fix_item_or_a_failed_read_turns_the_approve_into_a_comment_naming_it(self):
        cases = [("clean", (), None, APPROVE, None),
                 ("resolved thread", (), self.resolved_thread, APPROVE, None),
                 ("open thread", (), self.open_thread, COMMENT,
                  "- `core/a.cpp:2` (thread): a review thread someone opened is not resolved"),
                 ("held item", (), self.hand_blocker, COMMENT,
                  "- `hand check` (blocker): core/a.cpp:2: the count wraps past 10"),
                 ("read failure", (), self.unread_threads, COMMENT, "could not be read (TaskError: gh api graphql"),
                 ("read failure beside a concern", [CONCERN], self.unread_threads, COMMENT,
                  "could not be read (TaskError: gh api graphql")]
        for name, items, arrange, event, named in cases:
            with self.subTest(name):
                self.setUp()
                got = self.reviewed(items, arrange)
                self.assertEqual(got["event"], event)
                self.assertEqual(self.fake.posted[-1]["event"], event)
                if named:
                    self.assertIn(named, got["body"])
                    self.assertTrue(got["body"].startswith("Not an approval:"))
                    self.assertIn("approve_body", got["items_hold"])
                else:
                    self.assertNotIn("items_hold", got)

    def test_a_concern_alone_at_the_head_approves_with_the_concern_named(self):
        got = self.reviewed([CONCERN])
        self.assertEqual((got["event"], self.fake.posted[-1]["event"]), (APPROVE, APPROVE))
        self.assertNotIn("items_hold", got)
        self.assertEqual(got["body"].count(CONCERN["claim"]), 1)

    def test_a_concern_beside_a_must_fix_item_is_named_under_the_hold(self):
        got = self.reviewed([CONCERN], self.open_thread)
        self.assertEqual(got["event"], COMMENT)
        self.assertEqual(len(got["items_hold"]["items"]), 1)
        self.assertTrue(got["items_hold"]["items"][0].startswith("thread "))

    def test_a_concern_of_an_earlier_head_is_a_follow_up_there_and_a_later_full_read_approves(self):
        first = self.reviewed([CONCERN])
        self.assertEqual(first["event"], APPROVE)
        self.assertEqual([f["claim"] for f in first["followups"]], [CONCERN["claim"]])
        self.fake.pull["head"]["sha"] = self.head = self.commit_on(self.head, "core/a.cpp", "int later = 1;\n")
        with mock.patch.object(pr_review.pr_rules, "plan", return_value={"read": "full", "round": 2}):
            got = self.reviewed()
        self.assertEqual(got["event"], APPROVE)
        self.assertNotIn(pr_open_items.LISTED, got["body"])
        self.assertNotIn("items_hold", got)


class AfterTests(PullTestCase):

    def approved(self) -> tuple:
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [])
        out = pr_review.review(self.board, "demo", 5, self.gh, require_checks=True)
        self.assertEqual(out["review"]["event"], APPROVE)
        path = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        return path, json.loads(path.read_text(encoding="utf-8"))

    def test_an_item_opened_after_the_approve_withdraws_it_and_its_close_posts_it_again(self):
        path, record = self.approved()
        approve_id = record["review"]["id"]
        self.assertEqual(pr_open_items.withdraw(self.board, self.project(), self.gh, 5, self.head, path, record), "")
        self.fake.review_threads = [{"resolved": False}]
        line = pr_open_items.withdraw(self.board, self.project(), self.gh, 5, self.head, path, record)
        self.assertTrue(line.startswith(f"posted: COMMENT at {self.head[:12]}, dismissing APPROVE {approve_id}"))
        self.assertEqual([d[0] for d in self.fake.dismissed], [approve_id])
        record = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((record["review"]["event"], record["earlier"][-1]["id"]), (COMMENT, approve_id))
        self.assertEqual(pr_open_items.reapprove(self.board, self.project(), self.gh, 5, self.head, path, record), "")
        self.fake.review_threads = [{"resolved": True}]
        line = pr_open_items.reapprove(self.board, self.project(), self.gh, 5, self.head, path, record)
        self.assertTrue(line.startswith(f"reapproved: {self.head[:12]} again"))
        self.assertEqual(self.fake.posted[-1]["event"], APPROVE)
        self.assertTrue(self.fake.posted[-1]["body"].startswith(pr_open_items.CLOSED))

    def test_a_failed_dismissal_requests_changes_so_no_approval_stands(self):
        path, record = self.approved()
        self.fake.review_threads = [{"resolved": False}]
        self.fake.dismiss_error = "HTTP 403: forbidden"
        line = pr_open_items.withdraw(self.board, self.project(), self.gh, 5, self.head, path, record)
        self.assertIn("dismissal failed", line)
        self.assertEqual([p["event"] for p in self.fake.posted[-2:]], [COMMENT, REQUEST_CHANGES])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["review"]["event"], REQUEST_CHANGES)

    def test_a_pass_withdraws_the_approve_once_a_thread_opens(self):
        self.approved()
        self.fake.review_threads = [{"resolved": False}]
        line, = pr_watch.watch_once(self.board, "demo", self.gh)
        self.assertIn("dismissing APPROVE", line)

    def test_an_approve_posted_before_the_gate_stands_until_the_next_head_is_gated(self):
        path, record = self.approved()
        del record["review"]["items_gate"]
        path.write_text(json.dumps(record), encoding="utf-8")
        self.fake.review_threads = [{"resolved": False}]
        pr_watch.watch_once(self.board, "demo", self.gh)
        self.assertEqual((self.fake.dismissed, self.fake.posted[-1]["event"]), ([], APPROVE))
        self.fake.pull["head"]["sha"] = self.head = self.commit_on(self.head, "core/a.cpp", "int later = 1;\n")
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [])
        got = pr_review.review(self.board, "demo", 5, self.gh, require_checks=True)["review"]
        self.assertEqual((got["event"], got["items_gate"]), (COMMENT, "g1"))
        self.assertIn("(thread): a review thread someone opened is not resolved", got["body"])

    def test_a_concern_opening_after_the_approve_withdraws_nothing(self):
        path, record = self.approved()
        with mock.patch.object(pr_open_items, "held", return_value=[pr_open_items.Item("concern", "core/a.cpp:2", "x")]):
            self.assertEqual(pr_open_items.withdraw(self.board, self.project(), self.gh, 5, self.head, path, record), "")
            self.assertEqual(pr_open_items.refusal(self.board, self.project(), self.gh, 5, self.head), "")
        self.assertEqual((self.fake.dismissed, self.fake.posted[-1]["event"]), ([], APPROVE))

    def test_a_shadow_reads_concerns_hold_nothing(self):
        path, record = self.approved()
        row = {**CONCERN, "finding": 1, "route": "lumo", "verdict": "upheld"}
        record["shadow"] = {"version": "sh1", "items": [row]}
        record["shadow_copies"] = [{"pattern": "stdio*", "task_id": "task_copy", "eligible": True,
                                    "answer": {"blockers": [], "concerns": [CONCERN]}}]
        path.write_text(json.dumps(record), encoding="utf-8")
        self.assertEqual(pr_open_items.open_items(self.board, self.project(), self.gh, 5, self.head), [])
        self.assertEqual(pr_open_items.withdraw(self.board, self.project(), self.gh, 5, self.head, path, record), "")

    def project(self):
        return pr_review.github_project(self.board, "demo")


class RunningTests(PullTestCase):

    def test_a_live_dispatcher_job_of_the_pull_request_is_an_open_item(self):
        state = self.tmp / "dispatch"
        jobs = dispatch_state.jobs_dir(state)
        jobs.mkdir(parents=True)
        (jobs / "fix-1.json").write_text(json.dumps({"item": "fix", "round": 3, "state": "running", "kind": "fix",
                                                     "pr": 5}), encoding="utf-8")
        proj = pr_review.github_project(self.board, "demo")
        with mock.patch.object(dispatch_config, "load", return_value=SimpleNamespace(state_dir=state)):
            for live, count in ((True, 1), (False, 0)):
                with self.subTest(live=live), mock.patch.object(dispatch_state, "live", return_value=live):
                    self.assertEqual(len(pr_open_items.running(self.board, proj, 5)), count)


if __name__ == "__main__":
    unittest.main()
