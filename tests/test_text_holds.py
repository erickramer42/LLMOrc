"""A text the text check holds, as pr-watch and the dispatcher keep it held, release it and take back an approval."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from agent_tools import prose_tells, review  # noqa: E402
from tasks import dispatch_end, dispatch_state, post_text, pr_labels, pr_review, pr_watch  # noqa: E402
from tasks.pr_review import APPROVE, REQUEST_CHANGES  # noqa: E402
from test_pr_review import PullTestCase, blocker  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402

WORDY = "tick() stops at 10, a robust counter would report the dropped ticks."
REFUSED = ["Generated with"]
ATTRIBUTED = "Generated " + "with an AI tool"
TORN = [("cut", b"{\"demo\": {\"5\": {\"head\""), ("a list", b"[]"), ("a number for a project", b"{\"demo\": 3}"),
        ("bad bytes", b"\xff\xfe{}"), ("empty", b"")]


def held_error(text="A robust fix."):
    return post_text.TextHeld("the comment", text, prose_tells.check_review(text))


class HeldTexts(PullTestCase):
    def watch(self):
        return pr_watch.watch_once(self.board, "demo", self.gh)

    def held_blocker(self):
        first, = self.watch()
        self.answer(first.split()[3], [blocker(claim=WORDY)])
        line, = self.watch()
        self.assertIn("held: text check: the REQUEST_CHANGES review", line)
        return line

    def test_a_torn_held_texts_file_becomes_a_hold_and_is_kept_aside(self):
        first, = self.watch()
        self.answer(first.split()[3], [blocker(claim=WORDY)])
        target = post_text.path(self.board.dir.parent)
        for name, raw in TORN:
            with self.subTest(name):
                target.write_bytes(raw)
                line, = self.watch()
                self.assertTrue(line.startswith("#5 held: text check: the REQUEST_CHANGES review"), line)
                self.assertIn("kept as text_holds.json.bad", line)
                self.assertIn(5, pr_watch.holds(self.board, "demo"))
                self.assertEqual(target.with_name("text_holds.json.bad").read_bytes(), raw)
                self.assertEqual(list(post_text.load(self.board.dir.parent)["demo"]), ["5"])
                pr_watch.holds_path(self.board).unlink()
        self.assertEqual(self.fake.posted, [])

    def test_a_release_posts_the_held_text_once_and_a_new_head_starts_fresh(self):
        self.held_blocker()
        pr_watch.hold(self.board, "demo", 5, None)
        line, = self.watch()
        self.assertTrue(line.startswith(f"#5 posted: REQUEST_CHANGES at {self.head[:12]}"), line)
        self.watch()
        self.assertEqual([p["event"] for p in self.fake.posted], [REQUEST_CHANGES])
        self.assertIn("a robust counter", self.fake.posted[0]["body"])
        with post_text.released(self.board.dir.parent, "demo", 5, self.head), self.assertRaises(post_text.TextHeld):
            post_text.check("another text", "A robust other text.")

    def test_a_text_hold_at_an_old_head_lifts_at_a_new_head_and_keeps_a_hand_reason(self):
        self.held_blocker()
        why = pr_watch.holds(self.board, "demo")[5]
        pr_watch._set_hold(self.board, "demo", 5, "wait for the merge; " + why)
        self.fake.pull["head"]["sha"] = self.commit_on(self.head, "core/a.cpp", "int fixed = 1;\n")
        line, = self.watch()
        self.assertTrue(line.startswith("#5 held: wait for the merge"), line)
        self.assertIn(f"text hold at {self.head[:12]} lifted, a new head", line)
        self.assertEqual(pr_watch.holds(self.board, "demo"), {5: "wait for the merge"})
        pr_watch.hold(self.board, "demo", 5, None)
        line, = self.watch()
        self.assertIn("submitted: read", line)

    def test_a_text_hold_keeps_the_hand_reason_in_front_and_a_release_lifts_both(self):
        pr_watch.hold(self.board, "demo", 5, "wait for the merge")
        pull = {"number": 5, "head": self.head}
        line = pr_watch._text_held(self.board, pr_review.github_project(self.board, "demo"), pull, held_error())
        why = pr_watch.holds(self.board, "demo")[5]
        self.assertTrue(why.startswith("wait for the merge; text check: the comment held for a person"), why)
        self.assertEqual(line, f"held: {why[len('wait for the merge; '):]}")
        pr_watch._text_held(self.board, pr_review.github_project(self.board, "demo"), pull, held_error())
        self.assertEqual(pr_watch.holds(self.board, "demo")[5], why)
        self.assertEqual(pr_watch.hold(self.board, "demo", 5, None), {})
        self.assertEqual(post_text.entry(self.board.dir.parent, "demo", 5)["released"],
                         post_text.digest("A robust fix."))

    def test_label_answers_wait_on_a_text_held_pull_request(self):
        self.configure(pr_labels={"hold": "pr:hold", "release": "pr:release", "reread": "pr:reread"})
        proj = pr_review.github_project(self.board, "demo")
        held = {5: "label pr:hold; text check: the comment held for a person"}
        pull = {"number": 5, "head": self.head, "labels": ["pr:release", "pr:reread"]}
        gh, hold = mock.Mock(), mock.Mock()
        out = pr_labels.handle(self.board, proj, gh, pull, held, False, hold)
        self.assertEqual(out, "; labels pr:release, pr:reread wait: a held text holds every comment until a person "
                              "releases it")
        self.assertEqual((gh.mock_calls, hold.mock_calls), ([], []))

    def test_a_retracting_review_after_an_approval_never_leaves_the_approval_standing(self):
        self.configure(refuse_pr_text=REFUSED)
        first, = self.watch()
        self.answer(first.split()[3], [])
        self.watch()
        for name, title, quoted in (("a title in backticks", "Count `ticks`, " + ATTRIBUTED, True),
                                    ("a held quote", "Count ticks, " + ATTRIBUTED, False)):
            with self.subTest(name):
                self.fake.pull["title"] = title
                held = contextlib.nullcontext() if quoted else mock.patch.object(
                    pr_review, "post_attribution", side_effect=held_error())
                with held:
                    line, = self.watch()
                self.assertIn("posted: REQUEST_CHANGES", line)
                self.assertEqual(self.fake.posted[-1]["event"], REQUEST_CHANGES)
                self.assertEqual(title in self.fake.posted[-1]["body"], quoted)
                record = pr_review.pr_records(self.board, "owner/demo", 5)[0][1]
                self.assertIn("attribution_hold", record)
                self.fake.pull["title"] = "Count ticks"
                self.assertIn("reapproved", self.watch()[0])
        self.assertEqual([p["event"] for p in self.fake.posted], [APPROVE, REQUEST_CHANGES, APPROVE, REQUEST_CHANGES,
                                                                  APPROVE])


class DispatchHold(PullTestCase):
    def test_a_job_whose_review_was_held_for_its_text_is_never_armed(self):
        cfg = make_config(self.tmp / "disp", github="owner/demo", project="demo")
        rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None)
        rec.update({"pr": 5, "head": self.head, "lane": "dispatch1", "state": "ready", "intent": "keep it small."})
        records = self.board.dir.parent
        pr_watch._text_held(self.board, pr_review.github_project(self.board, "demo"),
                            {"number": 5, "head": self.head}, held_error())
        cases = [("held in pr-watch", None), ("the pr-watch hold gone, the text not released", "release"),
                 ("a torn held texts file", b"[]"), ("a torn holds file", "torn holds")]
        for name, change in cases:
            with self.subTest(name):
                if change == "release":
                    pr_watch._set_hold(self.board, "demo", 5, None)
                elif change == "torn holds":
                    pr_watch.holds_path(self.board).write_bytes(b"[1]")
                elif change:
                    post_text.path(records).write_bytes(change)
                hub = FakeHub(raw_pull(number=5, head=self.head, review=""))
                with mock.patch.object(dispatch_end, "records_dir", return_value=records), \
                        mock.patch.object(review, "posted", return_value=[]):
                    out = dispatch_end.handle(cfg, hub, rec, [])
                self.assertEqual(out["state"], "held")
                self.assertNotIn("arm 5", hub.calls)
        pr_watch.holds_path(self.board).unlink()
        post_text.path(records).write_text(json.dumps({"demo": {}}), encoding="utf-8")
        hub = FakeHub(raw_pull(number=5, head=self.head, review=""))
        with mock.patch.object(dispatch_end, "records_dir", return_value=records), \
                mock.patch.object(review, "posted", return_value=[]):
            self.assertEqual(dispatch_end.handle(cfg, hub, rec, [])["state"], "armed")


if __name__ == "__main__":
    unittest.main()
