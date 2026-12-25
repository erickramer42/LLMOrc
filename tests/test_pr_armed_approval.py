"""Tests of owner-armed approval (ADR-0108): auto-merge armed by the owner approves one head, and each failed condition posts nothing."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import dispatch_acts, pr_owner_approval, pr_review, pr_rules, pr_watch  # noqa: E402
from tasks import pr_armed_approval as armed  # noqa: E402
from tasks.board import TaskError  # noqa: E402
from tasks.projects import load_project  # noqa: E402
from test_pr_review import PullTestCase, blocker  # noqa: E402

OWNER = "the-owner"


class ArmedCase(PullTestCase):

    def setUp(self):
        super().setUp()
        self.configure(owner=OWNER)
        self.proj = load_project("demo", self.projects)
        self.fake.pull["auto_merge"] = {"merge_method": "merge", "enabled_by": {"login": OWNER}}

    def read(self, items, comment="the label holds it"):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], items)
        return pr_review.review(self.board, "demo", 5, self.gh, comment=comment)

    def step(self):
        return armed.step(self.board, self.proj, self.gh, self.gh.pull(5))

    def refused(self, why):
        line = self.step()
        self.assertIn(f"; owner-armed approval refused: {why}", line)
        self.assertEqual([p["event"] for p in self.fake.posted], self.before)
        self.assertIsNone(pr_owner_approval.read(self.board, "owner/demo", 5, self.head))

    def commented(self, items=()):
        self.read(list(items))
        self.before = [p["event"] for p in self.fake.posted]


class ApproveTests(ArmedCase):

    def test_the_owner_s_arming_approves_the_head_the_read_left_a_comment_at(self):
        self.commented([blocker(severity="concern")])
        self.assertEqual(self.before, ["COMMENT"])
        self.assertEqual(self.step(), f"; owner-armed approval posted at {self.head[:12]}, armed by {OWNER}")
        self.assertEqual([(p["event"], p["commit_id"]) for p in self.fake.posted],
                         [("COMMENT", self.head), ("APPROVE", self.head)])
        self.assertIn("armed auto-merge at this head", self.fake.posted[-1]["body"])
        self.assertEqual(pr_owner_approval.read(self.board, "owner/demo", 5, self.head)["armed_by"], OWNER)
        record = json.loads(pr_review.record_path(self.board, "owner/demo", 5, self.head)
                            .read_text(encoding="utf-8"))
        self.assertEqual((record["review"]["event"], record["earlier"][0]["event"], record["review"]["review_rules"]),
                         ("APPROVE", "COMMENT", pr_rules.REVIEW_RULES))
        self.assertEqual(self.step(), "")
        self.assertEqual(len(self.fake.posted), 2)

    def test_the_owner_s_login_matches_in_any_case(self):
        self.commented()
        self.fake.pull["auto_merge"]["enabled_by"]["login"] = OWNER.upper()
        self.assertIn("approval posted", self.step())

    def test_a_pass_of_pr_watch_posts_it_and_says_so(self):
        self.commented()
        line, = pr_watch.watch_once(self.board, "demo", self.gh)
        self.assertEqual(line, f"#5 reviewed: COMMENT at {self.head[:12]}; owner-armed approval "
                               f"posted at {self.head[:12]}, armed by {OWNER}")


class SavedTwiceTests(ArmedCase):

    def test_an_approval_whose_record_was_not_saved_is_found_on_github_not_posted_again(self):
        self.commented()
        with mock.patch.object(pr_review, "_save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.step()
        self.assertEqual([p["event"] for p in self.fake.posted], ["COMMENT", "APPROVE"])
        self.assertIn("approval posted", self.step())
        self.assertEqual([p["event"] for p in self.fake.posted], ["COMMENT", "APPROVE"])
        record = json.loads(pr_review.record_path(self.board, "owner/demo", 5, self.head)
                            .read_text(encoding="utf-8"))
        self.assertEqual((record["review"]["event"], record["review"]["id"]), ("APPROVE", 8))
        self.assertEqual(self.step(), "")

    def test_a_review_the_listing_does_not_show_posts_nothing(self):
        self.commented()
        self.fake.threads["pulls/5/reviews"].clear()
        with self.assertRaisesRegex(TaskError, "is not listed"):
            self.step()
        self.assertEqual([p["event"] for p in self.fake.posted], self.before)


T0 = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)
LATER = "2026-12-24T12:00:00Z"
OURS_WHY = "the dispatcher armed auto-merge under the owner's login, which is not a person's arm"
UNKNOWN_WHY = "the dispatcher's action record cannot say who armed it"


class DispatcherArmTests(ArmedCase):

    def setUp(self):
        super().setUp()
        self.state = self.tmp / "dispatch-state"
        patcher = mock.patch.object(dispatch_acts, "state_dir", return_value=self.state)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.arm_at(LATER)

    def arm_at(self, when):
        patcher = mock.patch.object(self.gh, "armed_at", return_value=when)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fresh(self, number=5, at=None, void=False):
        dispatch_acts.path(self.state).unlink(missing_ok=True)
        mark = dispatch_acts.record(self.state, number, self.head, dispatch_acts.ARM, now=T0)
        if at is not None:
            dispatch_acts.record(self.state, number, self.head, dispatch_acts.CONFIRM, now=T0, ref=mark, at=at)
        if void:
            dispatch_acts.record(self.state, number, self.head, dispatch_acts.VOID, now=T0, ref=mark)
        return mark

    def test_an_arm_time_read_back_after_a_dispatcher_arm_is_its_own_however_late_and_a_disarm_line_does_not_change_it(self):
        self.commented()
        mark = self.fresh(at="2026-12-24T10:06:00Z")
        self.arm_at("2026-12-24T10:06:00Z")
        self.refused(OURS_WHY)
        dispatch_acts.record(self.state, 5, self.head, dispatch_acts.DISARM, ref=mark)
        self.refused(OURS_WHY)
        self.arm_at(LATER)
        self.assertIn("approval posted", self.step())

    def test_an_arm_the_record_cannot_account_for_approves_nothing(self):
        self.commented()
        for name, setup, at in (("no arm time from GitHub", dict(at="2026-12-24T10:00:01Z"), None),
                                ("a live arm with no read-back time, owner arm hours later", {}, LATER),
                                ("a void arm with no read-back time, owner arm 299 s later", dict(void=True),
                                 "2026-12-24T10:04:59Z"),
                                ("a confirm on a void arm", dict(at="2026-12-24T10:00:01Z", void=True), LATER),
                                ("an arm older than the record", dict(number=6), "2026-12-24T08:00:00Z")):
            with self.subTest(name):
                self.fresh(**setup)
                self.arm_at(at)
                self.refused(UNKNOWN_WHY)
        with mock.patch.object(self.gh, "armed_at", side_effect=TaskError("graphql down")):
            self.refused("GitHub could not be read: graphql down")

    def test_an_owner_arm_more_than_the_window_after_a_void_arm_approves(self):
        self.commented()
        self.fresh(void=True)
        self.arm_at("2026-12-24T10:05:01Z")
        self.assertIn("approval posted", self.step())

    def test_the_arm_time_is_githubs_enabled_at_and_none_when_it_names_no_arm(self):
        for answer, want in (({"data": {"repository": {"pullRequest": {"autoMergeRequest": {"enabledAt": "2026-12-24T10:00:00Z"}}}}},
                              "2026-12-24T10:00:00Z"),
                             ({"data": {"repository": {"pullRequest": {"autoMergeRequest": None}}}}, None)):
            run = mock.Mock(return_value=mock.Mock(returncode=0, stdout=json.dumps(answer).encode(), stderr=b""))
            gh = type(self.gh)("owner/demo", token="t", run=run)
            self.assertEqual(gh.armed_at(5), want)
            self.assertIn("n=5", run.call_args.args[0])

    def test_an_arm_on_record_for_another_pull_request_still_lets_the_owners_arm_approve(self):
        self.commented()
        self.fresh(number=6, at="2026-12-24T10:00:01Z")
        self.assertIn("approval posted", self.step())

    def test_a_missing_record_approves_nothing_and_an_unreadable_line_refuses_only_the_pull_request_it_may_be(self):
        self.commented()
        self.refused("the dispatcher's action record is missing")
        dispatch_acts.record(self.state, 6, self.head, dispatch_acts.CREATE, now=T0)
        begin = dispatch_acts.path(self.state).read_bytes().splitlines()[0]
        for text in (begin + b"\nnot json", begin + b'\n{"pr": 5, "action": "arm"', begin + b"\n\xff", begin + b"\n" + begin,
                     b'{"pr": 0, "head": null, "action": "begin", "utc": "2020-01-01T00:00:00Z", "id": "x"}', b""):
            with self.subTest(text):
                dispatch_acts.path(self.state).write_bytes(text + b"\n")
                self.refused(UNKNOWN_WHY)
        dispatch_acts.path(self.state).write_bytes(begin + b'\n{"pr": 7, "action": "arm", "utc": "not a time"}\n')
        self.assertIn("approval posted", self.step())


class RefusalTests(ArmedCase):

    def test_an_arming_by_someone_else_approves_nothing(self):
        self.commented()
        self.fake.pull["auto_merge"]["enabled_by"]["login"] = "dev-a"
        self.refused(f"auto-merge was armed by dev-a, not the owner {OWNER}")

    def test_an_arming_with_no_armer_named_approves_nothing(self):
        self.commented()
        del self.fake.pull["auto_merge"]["enabled_by"]
        self.refused("GitHub names no one who armed auto-merge")

    def test_a_head_that_moved_since_the_pass_read_the_pull_request_approves_nothing(self):
        self.commented()
        pull = self.gh.pull(5)
        self.fake.pull["head"]["sha"] = "c" * 40
        line = armed.step(self.board, self.proj, self.gh, pull)
        self.assertIn(f"the head moved to {'c' * 12}", line)
        self.assertEqual([p["event"] for p in self.fake.posted], self.before)

    def test_an_arming_taken_back_before_the_post_approves_nothing(self):
        self.commented()
        pull = self.gh.pull(5)
        self.fake.pull["auto_merge"] = None
        line = armed.step(self.board, self.proj, self.gh, pull)
        self.assertIn("GitHub names no one who armed auto-merge", line)
        self.assertEqual([p["event"] for p in self.fake.posted], self.before)

    def test_a_standing_blocker_approves_nothing(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [blocker()])
        pr_review.review(self.board, "demo", 5, self.gh)
        self.before = ["REQUEST_CHANGES"]
        self.refused("a REQUEST_CHANGES stands at this head")

    def test_a_blocker_in_the_record_of_a_comment_approves_nothing(self):
        self.commented([blocker(severity="concern")])
        where = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        record = json.loads(where.read_text(encoding="utf-8"))
        record["standing"] = [{"severity": "blocker", "file": "core/a.cpp", "quote": "q", "claim": "c"}]
        where.write_text(json.dumps(record), encoding="utf-8")
        self.refused("a blocker stands at this head")

    def test_a_record_with_no_standing_list_approves_nothing(self):
        self.commented()
        where = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        record = json.loads(where.read_text(encoding="utf-8"))
        del record["standing"]
        where.write_text(json.dumps(record), encoding="utf-8")
        self.refused("the record lists no standing items")

    def test_a_review_under_older_review_rules_or_none_named_approves_nothing(self):
        self.commented([blocker(severity="concern")])
        where = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        record = json.loads(where.read_text(encoding="utf-8"))
        for rules in ("r18", None):
            with self.subTest(rules=rules):
                if rules:
                    record["review"]["review_rules"] = rules
                else:
                    del record["review"]["review_rules"]
                where.write_text(json.dumps(record), encoding="utf-8")
                self.refused("the review predates review rules r19, so a read under them comes first")

    def test_an_escalated_comment_approves_nothing(self):
        self.commented()
        where = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        record = json.loads(where.read_text(encoding="utf-8"))
        record["review"]["escalated"] = {"rounds": ["a" * 40]}
        where.write_text(json.dumps(record), encoding="utf-8")
        self.refused("the review is an escalation whose blockers may stand")

    def test_refused_text_held_at_the_head_approves_nothing(self):
        self.commented()
        where = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        record = json.loads(where.read_text(encoding="utf-8"))
        record["attribution_hold"] = {"digest": "d", "matches": []}
        where.write_text(json.dumps(record), encoding="utf-8")
        self.refused("refused text holds the approval of this head")

    def test_a_failed_read_approves_nothing(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.board.claim(rec["task_id"], "lumo")
        for answer in ("nope", [{"verdict": "maybe"}]):
            self.board.submit_result(rec["task_id"], "lumo", answer)
        pr_review.review(self.board, "demo", 5, self.gh)
        self.before = ["COMMENT"]
        self.refused("the read at this head is not done")

    def test_a_check_that_failed_or_is_pending_approves_nothing(self):
        for state, why in (("failure", "failed ci-result=failure"), ("pending", "1 pending")):
            with self.subTest(state):
                self.fake.status = {"statuses": [{"context": "ci-result", "state": state}]}
                if not hasattr(self, "before"):
                    self.commented()
                self.refused(f"the checks at {self.head[:12]} have not all passed: {why}")

    def test_no_review_at_the_head_says_nothing_and_posts_nothing(self):
        pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertEqual(self.step(), "")
        self.assertEqual(self.fake.posted, [])

    def test_no_owner_or_no_arming_says_nothing(self):
        self.commented()
        self.fake.pull["auto_merge"] = None
        self.assertEqual(self.step(), "")
        self.fake.pull["auto_merge"] = {"enabled_by": {"login": OWNER}}
        self.configure(owner=None)
        self.proj = load_project("demo", self.projects)
        self.assertEqual(self.step(), "")
        self.assertEqual([p["event"] for p in self.fake.posted], self.before)


if __name__ == "__main__":
    unittest.main()
