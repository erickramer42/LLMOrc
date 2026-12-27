"""A review the text check held, kept as a stand-in the approve, carry, rebase and dismissal paths read as posted."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import post_text, pr_dismiss, pr_patch_id, pr_reapprove, pr_review, pr_rules, pr_watch, text_stand_in  # noqa: E402,E501
from tasks.pr_review import APPROVE, COMMENT, REQUEST_CHANGES  # noqa: E402
from test_pr_review import PullTestCase, blocker  # noqa: E402
from test_text_holds import ATTRIBUTED, REFUSED  # noqa: E402

WORDY = "tick() stops at 10, a robust counter would report the dropped ticks."
H0, HA, H2 = "0" * 40, "a" * 40, "2" * 40


class StandIns(PullTestCase):
    def save(self, head, **fields):
        record = {"repo": "owner/demo", "pr": 5, "head": head, "base": "b" * 40, "review": None, **fields}
        pr_review._save(pr_review.record_path(self.board, "owner/demo", 5, head), record)

    def held(self, event, standing=None, rules=""):
        text = "A robust review."
        held = post_text.TextHeld(f"the {event} review at {HA[:12]}", text, post_text.prose_tells.check_review(text))
        held.event, held.standing, held.rules = event, standing, rules
        return held

    def stand_in(self, held):
        pr_watch._text_held(self.board, pr_review.github_project(self.board, "demo"), {"number": 5, "head": HA}, held)
        return json.loads(pr_review.record_path(self.board, "owner/demo", 5, HA).read_text(encoding="utf-8"))

    def test_an_older_approval_never_carries_past_a_head_whose_comment_is_held(self):
        self.save(H0, review={"event": APPROVE, "id": 1, "posted_utc": "2026-12-24T00:00:00Z", "body": "ok"})
        self.save(HA)
        pr_watch._text_held(self.board, pr_review.github_project(self.board, "demo"), {"number": 5, "head": HA},
                            self.held(COMMENT))
        counts = {H0: "2", HA: "1"}
        proj = mock.Mock(git=lambda *a: a[1] if a[0] == "merge-base" else counts[a[-1].split("..")[0]])
        with self.assertRaisesRegex(pr_reapprove.NotEligible, "is a COMMENT"):
            pr_reapprove._fix_base(proj, pr_reapprove._posted(self.board, "owner/demo", 5), H2)

    def test_a_rebase_never_carries_a_review_held_for_its_text(self):
        self.save(HA, review={"event": COMMENT, "id": 3, "posted_utc": "2026-12-24T00:00:00Z", "body": "c"})
        pr_watch._text_held(self.board, pr_review.github_project(self.board, "demo"), {"number": 5, "head": HA},
                            self.held(REQUEST_CHANGES, {"event": REQUEST_CHANGES, "id": 9, "posted_utc": "x",
                                                        "body": post_text.fixed(5)}))
        proj = mock.Mock(git=lambda *a: "m", patch_id=lambda base, head: ("p", 1))
        self.assertIsNone(pr_patch_id.match(self.board, proj, "owner/demo", 5, H2, "main"))

    def test_a_stand_in_names_the_review_rules_it_was_held_under_so_its_standing_carries(self):
        self.save(HA)
        record = self.stand_in(self.held(REQUEST_CHANGES, {"event": REQUEST_CHANGES, "id": 9, "posted_utc": "x",
                                                           "body": post_text.fixed(5)}, pr_rules.REVIEW_RULES))
        shown = text_stand_in.as_posted(record)
        self.assertEqual((shown["review"]["review_rules"], pr_rules.stale_rules(shown)), (pr_rules.REVIEW_RULES, False))
        self.assertTrue(pr_rules.stale_rules({"review": {"text_held": True, "review_rules": "r18"}}))

    def test_a_stand_in_that_names_no_review_rules_is_stale(self):
        """A held APPROVE's stand-in that names no rules fails closed, so the next head's delta read
        never carries its standing and no approval is taken from it."""
        self.assertTrue(pr_rules.stale_rules({"review": {"text_held": True}}))
        self.save(HA, review={"event": COMMENT, "id": 3, "posted_utc": "2026-12-24T00:00:00Z", "body": "c",
                              "review_rules": pr_rules.REVIEW_RULES})
        shown = text_stand_in.as_posted(self.stand_in(self.held(APPROVE)))
        self.assertEqual((shown["review"]["event"], pr_rules.stale_rules(shown)), (APPROVE, True))

    def test_a_stand_in_names_only_the_rules_its_review_was_decided_under(self):
        """The stand-in carries the held post's rules, never the current ones stamped over a post that
        named none; the held-texts entry keeps them for the keeper's late write."""
        self.save(HA, review={"event": COMMENT, "id": 3, "posted_utc": "2026-12-24T00:00:00Z", "body": "c"})
        record = self.stand_in(self.held(APPROVE))
        self.assertNotIn("review_rules", record["held"])
        self.assertTrue(pr_rules.stale_rules(text_stand_in.as_posted(record)))
        self.assertEqual(self.stand_in(self.held(APPROVE, rules="r18"))["held"]["review_rules"], "r18")
        self.assertEqual(post_text.load(self.board.dir.parent)["demo"]["5"]["review_rules"], "r18")

    def test_a_held_post_names_the_rules_its_caller_decided_under(self):
        proj = pr_review.github_project(self.board, "demo")
        for given, kwargs in (("", {}), ("r18", {"rules": "r18"})):
            with self.subTest(rules=given), self.assertRaises(post_text.TextHeld) as caught:
                pr_review._post(self.gh, proj, 5, HA, APPROVE, "A robust review.", **kwargs)
            self.assertEqual(caught.exception.rules, given)
        with self.assertRaises(post_text.TextHeld) as caught:
            pr_review._post_standing(self.gh, proj, 5, HA, APPROVE, "A robust review.", [])
        self.assertEqual(caught.exception.rules, pr_rules.REVIEW_RULES)

    def test_the_dismissal_finds_every_nested_fixed_words_review(self):
        nested = {"event": REQUEST_CHANGES, "id": 8, "posted_utc": "2026-12-24T00:00:02Z",
                  "fixed": {"event": REQUEST_CHANGES, "id": 7, "posted_utc": "2026-12-24T00:00:01Z"}}
        self.save(HA, review={"event": COMMENT, "id": 9, "posted_utc": "2026-12-24T00:00:03Z", "fixed": nested})
        self.assertEqual(sorted(pr_dismiss._stale(self.board, "owner/demo", 5,
                                                  {"review": {"posted_utc": "9999"}})), [7, 8])

    def test_a_fixed_words_review_another_account_left_is_never_taken_for_the_held_ones(self):
        first, = pr_watch.watch_once(self.board, "demo", self.gh)
        self.answer(first.split()[3], [blocker(claim=WORDY)])
        self.fake.threads["pulls/5/reviews"].append(
            {"id": 900, "user": {"login": "someone-else"}, "body": post_text.fixed(5),
             "state": "CHANGES_REQUESTED", "submitted_at": "2099-02-01T00:00:00Z", "commit_id": self.head})
        self.assertIn("held: text check: the REQUEST_CHANGES review", pr_watch.watch_once(self.board, "demo", self.gh)[0])
        self.assertEqual([p["event"] for p in self.fake.posted], [REQUEST_CHANGES])

    def watch(self):
        line, = pr_watch.watch_once(self.board, "demo", self.gh)
        return line

    def head_record(self, head=None):
        path = pr_review.record_path(self.board, "owner/demo", 5, head or self.head)
        return json.loads(path.read_text(encoding="utf-8"))

    def test_a_head_record_that_cannot_be_written_leaves_the_text_hold_refusing_the_approval(self):
        self.save(HA)
        proj = pr_review.github_project(self.board, "demo")
        with mock.patch.object(pr_review, "_save", side_effect=PermissionError(13, "in use")):
            line = pr_watch._text_held(self.board, proj, {"number": 5, "head": HA}, self.held(REQUEST_CHANGES))
        name = pr_review.record_path(self.board, "owner/demo", 5, HA).name
        self.assertIn(f"{name} not written: [Errno 13] in use", line)
        records = self.board.dir.parent
        self.assertIn("a text hold stands and the head record keeps no stand-in",
                      text_stand_in.refusal_or_hold(records, "demo", 5, self.head_record(HA)))
        pr_watch.hold(self.board, "demo", 5, None)
        self.assertEqual(pr_watch.holds(self.board, "demo"), {})
        self.assertIn(f"the REQUEST_CHANGES review at {HA[:12]} is held for its text, not yet posted",
                      text_stand_in.refusal_or_hold(records, "demo", 5, self.head_record(HA)))
        with post_text.released(records, "demo", 5, HA):
            post_text.sent("A robust review.", REQUEST_CHANGES)
        self.assertIsNone(text_stand_in.refusal_or_hold(records, "demo", 5, self.head_record(HA)))

    def unwritten_hold(self):
        """A REQUEST_CHANGES held at HA whose stand-in write failed, released once: the held texts alone refuse."""
        self.save(HA)
        proj = pr_review.github_project(self.board, "demo")
        with mock.patch.object(pr_review, "_save", side_effect=PermissionError(13, "in use")):
            pr_watch._text_held(self.board, proj, {"number": 5, "head": HA}, self.held(REQUEST_CHANGES))
        pr_watch.hold(self.board, "demo", 5, None)
        return proj

    def test_a_second_release_after_a_failed_stand_in_write_still_refuses_the_approval(self):
        self.unwritten_hold()
        pr_watch.hold(self.board, "demo", 5, None)
        records = self.board.dir.parent
        self.assertIsNone(post_text.entry(records, "demo", 5))
        self.assertIn(f"the REQUEST_CHANGES review at {HA[:12]} is held for its text",
                      text_stand_in.refusal_or_hold(records, "demo", 5, self.head_record(HA)))

    def test_a_second_release_keeps_the_hold_while_the_stand_in_still_cannot_be_written(self):
        self.unwritten_hold()
        with mock.patch.object(pr_review, "_save", side_effect=PermissionError(13, "in use")):
            with self.assertRaisesRegex(pr_watch.TaskError, "the hold stays"):
                pr_watch.hold(self.board, "demo", 5, None)
        self.assertIsNotNone(post_text.entry(self.board.dir.parent, "demo", 5))

    def test_a_force_push_back_after_a_pass_at_another_head_still_refuses_the_approval(self):
        proj = self.unwritten_hold()
        records = self.board.dir.parent
        with mock.patch.object(pr_watch, "_step", return_value="waits"), \
                mock.patch.object(pr_watch.text_release, "unrouted", return_value=""):
            pr_watch._guarded_step(self.board, proj, self.gh, {"number": 5, "head": H2}, {}, False)
        self.assertIsNone(post_text.entry(records, "demo", 5))
        self.assertIn(f"the REQUEST_CHANGES review at {HA[:12]} is held for its text",
                      text_stand_in.refusal_or_hold(records, "demo", 5, self.head_record(HA)))

    def test_a_failed_first_write_keeps_the_standing_blockers_for_the_next_full_read(self):
        self.save(HA)
        proj = pr_review.github_project(self.board, "demo")
        held = self.held(REQUEST_CHANGES)
        held.items = [{"id": "b1", "claim": "a standing blocker"}]
        with mock.patch.object(pr_review, "_save", side_effect=PermissionError(13, "in use")):
            pr_watch._text_held(self.board, proj, {"number": 5, "head": HA}, held)
        text_stand_in.keeper(self.board, "owner/demo", 5)(post_text.entry(self.board.dir.parent, "demo", 5))
        record = self.head_record(HA)
        self.assertEqual(text_stand_in.held(record)["standing"], held.items)

    def test_a_pass_at_another_head_keeps_the_hold_while_the_stand_in_cannot_be_written(self):
        self.unwritten_hold()
        records = self.board.dir.parent
        keep = text_stand_in.keeper(self.board, "owner/demo", 5)
        with mock.patch.object(pr_review, "_save", side_effect=PermissionError(13, "in use")):
            with post_text.released(records, "demo", 5, H2, None, keep):
                pass
        self.assertIn("keeps no stand-in", text_stand_in.refusal_or_hold(records, "demo", 5, self.head_record(HA)))

    def test_an_attribution_comment_whose_head_record_cannot_be_saved_posts_once(self):
        self.save(HA)
        proj = pr_review.github_project(self.board, "demo")
        posted = {"event": COMMENT, "id": 4, "posted_utc": "2026-12-24T00:00:00Z"}
        with mock.patch.object(pr_review, "post_attribution", return_value=posted) as post, \
                mock.patch.object(pr_review, "_save", side_effect=PermissionError(13, "in use")):
            lines = [pr_watch._attributed(self.board, proj, self.gh, 5, HA, [("title", "x")]) for _ in range(2)]
        self.assertEqual(post.call_count, 1)
        self.assertIn("not written: [Errno 13] in use", lines[0])
        self.assertIn("the comment naming it is posted", lines[1])

    def test_a_held_texts_file_that_cannot_be_written_still_leaves_the_stand_in(self):
        self.save(HA)
        proj = pr_review.github_project(self.board, "demo")
        with mock.patch.object(post_text, "_write", side_effect=PermissionError(13, "in use")):
            line = pr_watch._text_held(self.board, proj, {"number": 5, "head": HA}, self.held(REQUEST_CHANGES))
        self.assertIn(f"{post_text.FILE} not written", line)
        self.assertIn("is held for its text", text_stand_in.refusal(self.head_record(HA)))

    def test_a_review_by_hand_after_the_hold_ended_reuses_the_fixed_words_review(self):
        self.answer(self.watch().split()[3], [blocker(claim=WORDY)])
        self.assertIn("held: text check: the REQUEST_CHANGES review", self.watch())
        pr_watch.hold(self.board, "demo", 5, None)
        pr_watch.hold(self.board, "demo", 5, None)
        for _ in range(2):
            with self.assertRaises(post_text.TextHeld):
                pr_review.review(self.board, "demo", 5, self.gh)
        self.assertEqual([p["event"] for p in self.fake.posted], [REQUEST_CHANGES])

    def test_a_released_attribution_comment_is_saved_and_its_stand_in_drops(self):
        self.configure(refuse_pr_text=REFUSED)
        self.answer(self.watch().split()[3], [])
        self.fake.pull["title"] = "Count ticks, " + ATTRIBUTED
        with mock.patch.object(pr_review, "_code", side_effect=str):
            self.assertIn("held: text check: the COMMENT review", self.watch())
            pr_watch.hold(self.board, "demo", 5, None)
            self.assertIn("posted COMMENT", self.watch())
        rec = self.head_record()
        self.assertEqual(([r["event"] for r in rec["attribution_reviews"]], text_stand_in.held(rec)), ([COMMENT], None))

    def test_a_released_hold_stays_when_only_a_weaker_review_posts(self):
        records = self.board.dir.parent
        post_text.record(records, "demo", 5, self.head, self.held(APPROVE))
        post_text.release(records, "demo", 5)
        with post_text.released(records, "demo", 5, self.head):
            post_text.sent("another comment", COMMENT)
        self.assertIsNotNone(post_text.entry(records, "demo", 5))


if __name__ == "__main__":
    unittest.main()
