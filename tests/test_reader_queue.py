"""Tests of the reader queue with no session online (ADR-0096): delta reads claimed first, a stalled read's fallback that never turns into an approval, and the blockers sent to the pull request's lane."""

import clean_env  # noqa: F401  # isort: skip
import json
import re
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import pr_ci, pr_lane, pr_notify, pr_review, pr_watch  # noqa: E402
from tasks.board import OPEN  # noqa: E402
from test_pr_review import PullTestCase, blocker  # noqa: E402
from test_tasks import at  # noqa: E402

POOL = "havne-sub-pool-"
BRANCH = "fix/ticks"
WHEN = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


class DeltaAheadTests(PullTestCase):

    def test_a_delta_read_is_posted_ahead_and_claimed_before_an_older_full_read(self):
        first = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(first["task_id"], [blocker(severity="concern")])
        pr_review.review(self.board, "demo", 5, self.gh)
        other = self.board.submit("large_diff_read", "demo", self.head, {"base": self.base},
                                  caller="pr-6")["task_id"]
        fix = self.commit_on(self.head, "core/a.cpp", "int fixed = 1;\n")
        self.fake.pull["head"]["sha"] = fix
        delta = pr_review.submit(self.board, "demo", 5, self.gh)
        rows = {"full": (first["task_id"], False), "delta": (delta["task_id"], True)}
        self.assertEqual(delta["read"], "delta")
        for kind, (task_id, ahead) in rows.items():
            with self.subTest(kind):
                self.assertEqual(self.record(task_id).get("ahead", False), ahead)
        self.assertEqual([r["task_id"] for r in self.board.list(state=OPEN, worker="lumo")][:2],
                         [delta["task_id"], other])


class StalledReadTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.configure(pool={"workers": POOL})

    def test_a_read_a_session_leaves_unanswered_falls_back_and_posts_no_review(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        with at(0):
            self.board.claim(rec["task_id"], "stdio")
        with at(14):
            self.assertEqual(self.board.peek(rec["task_id"])["state"], "claimed")
        with at(15):
            view = self.board.peek(rec["task_id"])
            listed = [r["task_id"] for r in self.board.list(state=OPEN, worker=POOL + "1")]
            out = pr_review.review(self.board, "demo", 5, self.gh)
        self.assertEqual((view["state"], view["workers"]), ("open", [POOL + "*"]))
        self.assertEqual(listed, [rec["task_id"]])
        self.assertEqual((out["state"], out["review"], self.fake.posted), ("open", None, []))


class LaneTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.fake.pull["head"]["ref"] = BRANCH
        self.sent = []
        self.enterContext(mock.patch.object(
            pr_notify, "send", side_effect=lambda a, d: self.sent.append(
                (a, [json.loads(x)["message"]["content"] for x in d.decode().splitlines()[1:]]))))
        self.inbox = self.tmp / "havne.inbox.json"
        pr_notify.write_inbox(self.inbox, {pr_notify.SOCKET_VAR: "pipe-havne1",
                                           pr_notify.TOKEN_VAR: "tok"}, WHEN)
        self.configure(notify={"inbox_file": str(self.inbox)})

    def watch(self):
        return pr_watch.watch_once(self.board, "demo", self.gh)[0]

    def post(self, items, **config):
        self.configure(**config)
        task = re.search(r"task_\d{8}_\d{6}_[0-9a-f]{6}", self.watch())[0]
        self.answer(task, items)
        return self.watch()

    def register_lane(self):
        lane = self.tmp / "lane.inbox.json"
        pr_notify.write_inbox(lane, {pr_notify.SOCKET_VAR: "pipe-lane", pr_notify.TOKEN_VAR: "t"},
                              datetime(2026, 12, 4, 11, 0, tzinfo=timezone.utc))
        pr_ci.register(self.board, "demo", pr_ci.waiter(str(lane), BRANCH, self.head, None, WHEN))

    def test_a_posted_review_sends_its_blockers_once_to_the_inbox(self):
        line = self.post([blocker(), blocker(finding=1, severity="concern")])
        pattern = (r"^#5 posted: REQUEST_CHANGES at \w+; lane: #5 %s \| REQUEST_CHANGES \| "
                   r"blockers: core/a\.cpp:\d+ tick\(\) stops at 10 and nothing reports the "
                   r"dropped ticks\. \(posted\)$" % self.head[:8])
        self.assertRegex(line, pattern)
        self.assertEqual([addr for addr, _ in self.sent], ["pipe-havne1"])
        self.assertEqual(self.watch(), f"#5 reviewed: REQUEST_CHANGES at {self.head[:12]}")
        self.assertEqual(len(self.sent), 1)

    def test_the_lane_registered_on_the_branch_takes_the_line_instead_of_the_inbox(self):
        self.register_lane()
        self.post([blocker()])
        self.assertEqual([addr for addr, _ in self.sent], ["pipe-lane"])

    def test_a_blocker_held_for_a_hand_check_is_sent_as_held(self):
        line = self.post([blocker()], hand_check_blockers=True)
        self.assertRegex(line, r"waiting: hand check of 1 blockers.*; lane: #5 \w+ \| held for a "
                               r"hand check \| blockers: core/a\.cpp:\d+ .* \(held\)$")
        self.assertEqual(self.fake.posted, [])
        texts = [text for _, sent in self.sent for text in sent]
        self.assertEqual(len(texts), 2)
        self.assertIn("waits on a hand check of findings 0", texts[0])
        self.assertIn("held for a hand check", texts[1])

    def test_a_review_with_no_blocker_sends_nothing(self):
        self.assertNotIn("lane:", self.post([blocker(severity="concern")]))
        self.assertEqual(self.sent, [])

    def test_an_unsent_line_is_tried_again_next_pass(self):
        self.inbox.unlink()
        line = self.post([blocker()])
        self.assertRegex(line, r"; lane: unsent, no inbox file at ")
        pr_notify.write_inbox(self.inbox, {pr_notify.SOCKET_VAR: "pipe-havne1",
                                           pr_notify.TOKEN_VAR: "tok"}, WHEN)
        self.assertRegex(self.watch(), r"; lane: #5 ")
        self.assertEqual(len(self.sent), 1)


class RowTests(unittest.TestCase):

    def test_a_row_names_file_line_and_a_claim_on_one_line_cut_at_the_cap(self):
        long = "word " * 80
        cases = [(("a.cpp", 7, "two\nlines", "posted"), "a.cpp:7 two lines (posted)"),
                 (("a.cpp", None, "no line", "held"), "a.cpp no line (held)"),
                 (("a.cpp", 3, long, "held"), f"a.cpp:3 {(long.strip())[:pr_lane.CLAIM_CHARS - 3].rstrip()}... (held)")]
        for args, want in cases:
            with self.subTest(want=want[:20]):
                self.assertEqual(pr_lane.row(*args), want)
