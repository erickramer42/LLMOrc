"""A text the text check holds, as pr-watch and the dispatcher keep it held, release it and take back an approval."""

import clean_env  # noqa: F401  # isort: skip
import itertools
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
from tasks import (  # noqa: E402
    dispatch_end,
    dispatch_state,
    post_text,
    pr_armed_approval,
    pr_github,
    pr_hand_check,
    pr_labels,
    pr_review,
    pr_watch,
)
from tasks.pr_review import APPROVE, COMMENT, REQUEST_CHANGES  # noqa: E402
from tasks.projects import load_project  # noqa: E402
from test_pr_labels import NAMES, LabelGh  # noqa: E402
from test_pr_review import PullTestCase, blocker  # noqa: E402
from test_tasks import _git  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402

WORDY = "tick() stops at 10, a robust counter would report the dropped ticks."
REFUSED = ["Generated with"]
ATTRIBUTED = "Generated " + "with an AI tool"
RED = {"statuses": [{"context": "ci-result", "state": "failure"}]}
TORN = [("cut", b"{\"demo\": {\"5\": {\"head\""), ("a list", b"[]"), ("a number for a project", b"{\"demo\": 3}"),
        ("bad bytes", b"\xff\xfe{}"), ("empty", b"")]
FIXED_ITEM = {"earlier": 0, "verdict": "fixed", "file": "core/a.cpp", "quote": "int fixed = 1;",
              "reason": "fixed bounds every tick."}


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

    def posted(self):
        return [(p["event"], p["body"]) for p in self.fake.posted]

    def dispatch(self, armed=False):
        cfg = make_config(self.tmp / "disp", github="owner/demo", project="demo")
        rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None)
        rec.update({"pr": 5, "head": self.fake.pull["head"]["sha"], "lane": "dispatch1", "state": "ready",
                    "intent": "keep it small."})
        hub = FakeHub(raw_pull(number=5, head=rec["head"], review="", armed=armed))
        with mock.patch.object(dispatch_end, "records_dir", return_value=self.board.dir.parent), \
                mock.patch.object(review, "posted", return_value=[]):
            return dispatch_end.handle(cfg, hub, rec, []), hub.calls

    def test_a_torn_held_texts_file_becomes_a_hold_kept_aside_that_holds_every_pull_request(self):
        first, = self.watch()
        self.answer(first.split()[3], [blocker(claim=WORDY)])
        records = self.board.dir.parent
        for n, (name, raw) in enumerate(TORN, 1):
            with self.subTest(name):
                post_text.path(records).write_bytes(raw)
                line, = self.watch()
                self.assertTrue(line.startswith("#5 held: text check: the REQUEST_CHANGES review"), line)
                self.assertIn("kept as text_holds.json.bad", line)
                self.assertIn(5, pr_watch.holds(self.board, "demo"))
                bad = post_text.bad_files(records)
                self.assertEqual((len(bad), bad[-1].read_bytes()), (n, raw))
                self.assertEqual(list(post_text.load(records)["demo"]), ["5"])
                pr_watch.holds_path(self.board).unlink()
                for number in (5, 6):
                    with self.assertRaisesRegex(ValueError, "text_holds.json.bad keeps held texts"):
                        post_text.holding(records, "demo", number, self.head)
        self.assertEqual(self.posted(), [(REQUEST_CHANGES, post_text.fixed(5))])

    def test_a_held_request_for_changes_posts_fixed_words_and_a_release_holds_until_the_review_posts(self):
        line = self.held_blocker()
        self.assertIn("a REQUEST_CHANGES in fixed words is posted in its place", line)
        self.assertEqual(self.posted(), [(REQUEST_CHANGES, post_text.fixed(5))])
        self.assertEqual(pr_watch.hold(self.board, "demo", 5, None), {})
        records = self.board.dir.parent
        self.assertIn("released, held until that review posts", post_text.holding(records, "demo", 5, self.head))
        out, calls = self.dispatch()
        self.assertEqual(out["state"], "held")
        self.assertNotIn("arm 5", calls)
        line, = self.watch()
        self.assertTrue(line.startswith(f"#5 posted: REQUEST_CHANGES at {self.head[:12]}"), line)
        self.watch()
        self.assertEqual([e for e, _ in self.posted()], [REQUEST_CHANGES, REQUEST_CHANGES])
        self.assertIn("a robust counter", self.posted()[1][1])
        self.assertEqual((post_text.holding(records, "demo", 5, self.head), post_text.entry(records, "demo", 5)),
                         (None, None))
        with post_text.released(records, "demo", 5, self.head), self.assertRaises(post_text.TextHeld):
            post_text.check("another text", "A robust other text.")

    def test_a_released_hold_whose_clear_fails_as_its_review_posts_clears_on_the_next_pass(self):
        self.held_blocker()
        pr_watch.hold(self.board, "demo", 5, None)
        with mock.patch.object(post_text, "_write", side_effect=PermissionError(13, "in use")):
            self.assertIn("posted: REQUEST_CHANGES", self.watch()[0])
        records = self.board.dir.parent
        self.assertIn("released", post_text.holding(records, "demo", 5, self.head))
        self.watch()
        self.assertEqual((post_text.entry(records, "demo", 5), post_text.holding(records, "demo", 5, self.head)),
                         (None, None))
        self.assertEqual([e for e, _ in self.posted()], [REQUEST_CHANGES, REQUEST_CHANGES])

    def test_a_text_hold_stays_at_a_new_head_and_a_release_keeps_the_hand_reason(self):
        self.held_blocker()
        why = pr_watch.holds(self.board, "demo")[5]
        pr_watch._set_hold(self.board, "demo", 5, "wait for the merge; " + why)
        self.fake.pull["head"]["sha"] = self.commit_on(self.head, "core/a.cpp", "int fixed = 1;\n")
        line, = self.watch()
        self.assertTrue(line.startswith("#5 held: wait for the merge; text check: the REQUEST_CHANGES"), line)
        self.assertEqual(pr_watch.holds(self.board, "demo"), {5: "wait for the merge; " + why})
        self.assertEqual(self.dispatch()[0]["state"], "held")
        self.assertEqual(pr_watch.hold(self.board, "demo", 5, None), {5: "wait for the merge"})
        line, = self.watch()
        self.assertEqual(line, "#5 held: wait for the merge")
        self.assertIsNone(post_text.entry(self.board.dir.parent, "demo", 5))
        pr_watch.hold(self.board, "demo", 5, None)
        line, = self.watch()
        self.assertIn("submitted: read", line)

    def test_a_text_hold_keeps_the_hand_reason_in_front_and_a_release_lifts_the_text_part_first(self):
        pr_watch.hold(self.board, "demo", 5, "wait for the merge")
        pull = {"number": 5, "head": self.head}
        line = pr_watch._text_held(self.board, pr_review.github_project(self.board, "demo"), pull, held_error())
        why = pr_watch.holds(self.board, "demo")[5]
        self.assertTrue(why.startswith("wait for the merge; text check: the comment held for a person"), why)
        self.assertEqual(line, f"held: {why[len('wait for the merge; '):]}")
        pr_watch._text_held(self.board, pr_review.github_project(self.board, "demo"), pull, held_error())
        self.assertEqual(pr_watch.holds(self.board, "demo")[5], why)
        self.assertEqual(pr_watch.hold(self.board, "demo", 5, None), {5: "wait for the merge"})
        self.assertEqual(post_text.entry(self.board.dir.parent, "demo", 5)["released"],
                         post_text.digest("A robust fix."))
        self.assertEqual(pr_watch.hold(self.board, "demo", 5, None), {})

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
        self.fake.pull["title"] = "Count `ticks`, " + ATTRIBUTED
        self.assertIn("posted: REQUEST_CHANGES", self.watch()[0])
        self.assertIn(self.fake.pull["title"], self.posted()[-1][1])
        self.fake.pull["title"] = "Count ticks"
        self.assertIn("reapproved", self.watch()[0])
        self.fake.pull["title"] = "Count ticks, " + ATTRIBUTED
        with mock.patch.object(pr_review, "_code", side_effect=str):
            line, = self.watch()
            self.assertIn("held: text check: the REQUEST_CHANGES review", line)
            self.assertEqual(self.posted()[-1], (REQUEST_CHANGES, post_text.fixed(5)))
            pr_watch.hold(self.board, "demo", 5, None)
            self.assertIn("posted: REQUEST_CHANGES", self.watch()[0])
        self.assertIn(self.fake.pull["title"], self.posted()[-1][1])
        self.fake.pull["title"] = "Count ticks"
        self.assertIn("reapproved", self.watch()[0])
        self.assertEqual([e for e, _ in self.posted()], [APPROVE, REQUEST_CHANGES, APPROVE, REQUEST_CHANGES,
                                                         REQUEST_CHANGES, APPROVE])

    def push(self, sha):
        self.fake.pull["head"]["sha"] = sha
        self.fake.commits = [{"sha": sha, "commit": {"message": "a fix"}}]

    def test_a_held_request_for_changes_is_the_review_at_its_head_so_no_older_approval_carries_past_it(self):
        root = self.tmp / "proj"
        first, = self.watch()
        self.answer_decided(first.split()[3], [blocker(severity="concern")])
        self.assertIn("posted: APPROVE", self.watch()[0])
        self.commit_on(self.head, "core/a.cpp", "int a2 = 1;\n")
        (root / "other.txt").write_text("other\n", encoding="utf-8")
        _git(root, "add", "other.txt")
        _git(root, "commit", "-qm", "more")
        a = _git(root, "rev-parse", "HEAD")
        self.push(a)
        line, = self.watch()
        task = line.split()[3]
        self.board.claim(task, "lumo")
        item = blocker(quote="int a2 = 1;", claim=WORDY)
        for _ in range(2):
            if self.board.submit_result(task, "lumo", [item], "Read core/a.cpp (full) and other.txt (full).").get(
                    "state") == "done":
                break
        self.assertIn("held: text check: the REQUEST_CHANGES review", self.watch()[0])
        fixed_id = self.fake.threads["pulls/5/reviews"][-1]["id"]
        _git(root, "rm", "-q", "other.txt")
        _git(root, "commit", "-qm", "drop other")
        self.push(_git(root, "rev-parse", "HEAD"))
        pr_watch.hold(self.board, "demo", 5, None)
        line, = self.watch()
        self.assertNotIn("reapproved", line)
        self.assertIn("submitted: read", line)
        self.assertEqual([e for e, _ in self.posted()], [APPROVE, REQUEST_CHANGES])
        saved = json.loads(pr_review.record_path(self.board, "owner/demo", 5, a).read_text(encoding="utf-8"))
        self.assertEqual({k: saved["review"][k] for k in ("event", "id", "body", "text_held")},
                         {"event": REQUEST_CHANGES, "id": fixed_id, "body": post_text.fixed(5), "text_held": True})

    def held_then_pushed(self):
        clock = (f"2026-12-24T00:{i // 60 % 60:02d}:{i % 60:02d}Z" for i in itertools.count())
        self.enterContext(mock.patch.object(pr_review, "_now", side_effect=clock))
        self.held_blocker()
        fixed_id = self.fake.threads["pulls/5/reviews"][-1]["id"]
        self.push(self.commit_on(self.head, "core/a.cpp", "int fixed = 1;\n"))
        self.watch()
        pr_watch.hold(self.board, "demo", 5, None)
        line, = self.watch()
        self.assertIn("submitted: read", line)
        return fixed_id, line.split()[3]

    def test_a_blocker_held_at_one_head_stands_in_the_next_heads_delta_read(self):
        self.held_then_pushed()
        saved = json.loads(pr_review.record_path(self.board, "owner/demo", 5, self.fake.pull["head"]["sha"])
                           .read_text(encoding="utf-8"))
        self.assertEqual((saved["read"], [f["claim"] for f in saved["earlier_findings"]]), ("delta", [WORDY]))

    def test_a_released_request_for_changes_and_its_fixed_words_are_both_dismissed_by_a_later_clean_head(self):
        clock = (f"2026-12-24T00:{i // 60 % 60:02d}:{i % 60:02d}Z" for i in itertools.count())
        self.enterContext(mock.patch.object(pr_review, "_now", side_effect=clock))
        self.held_blocker()
        pr_watch.hold(self.board, "demo", 5, None)
        self.watch()
        self.push(self.commit_on(self.head, "core/a.cpp", "int fixed = 1;\n"))
        line, = self.watch()
        self.answer(line.split()[3], [FIXED_ITEM], note="Read core/a.cpp (full).")
        self.watch()
        pr_watch.hold(self.board, "demo", 5, None)
        self.assertIn("posted: APPROVE", self.watch()[0])
        self.assertIn("(dismissed 7, 8)", self.watch()[0])
        self.assertEqual([e for e, _ in self.posted()], [REQUEST_CHANGES, REQUEST_CHANGES, APPROVE])
        self.assertEqual((self.posted()[0][1], "a robust counter" in self.posted()[1][1]), (post_text.fixed(5), True))

    def test_the_fixed_words_review_is_dismissed_once_a_later_head_reads_clean(self):
        fixed_id, task = self.held_then_pushed()
        self.answer(task, [FIXED_ITEM], note="Read core/a.cpp (full).")
        self.assertIn("held: text check: the APPROVE review", self.watch()[0])
        pr_watch.hold(self.board, "demo", 5, None)
        self.assertIn("posted: APPROVE", self.watch()[0])
        self.assertIn(f"(dismissed {fixed_id})", self.watch()[0])
        self.assertEqual([d[0] for d in self.fake.dismissed], [fixed_id])

    def test_a_reason_given_over_a_text_hold_keeps_the_text_part(self):
        self.held_blocker()
        why = pr_watch.holds(self.board, "demo")[5]
        self.assertEqual(pr_watch.hold(self.board, "demo", 5, "wait for the build box"),
                         {5: "wait for the build box; " + why})
        self.assertEqual(pr_watch.hold(self.board, "demo", 5, "wait for the merge"),
                         {5: "wait for the merge; " + why})
        self.assertEqual(pr_watch.hold(self.board, "demo", 5, None), {5: "wait for the merge"})

    def test_a_released_approval_runs_the_refused_text_check_a_first_approval_runs(self):
        self.configure(refuse_pr_text=REFUSED)
        first, = self.watch()
        self.answer_decided(first.split()[3], [blocker(severity="concern", claim=WORDY)])
        self.assertIn("held: text check: the APPROVE review", self.watch()[0])
        self.fake.pull["title"] = "Count ticks, " + ATTRIBUTED
        pr_watch.hold(self.board, "demo", 5, None)
        self.assertIn("blocked: refused text in title", self.watch()[0])
        self.assertIn("blocked: refused text in title", self.watch()[0])
        self.assertNotIn(APPROVE, [e for e, _ in self.posted()])
        self.fake.pull["title"] = "Count ticks"
        records = self.board.dir.parent
        self.assertIn("posted: APPROVE", self.watch()[0])
        self.assertEqual(([e for e, _ in self.posted()][-1], post_text.holding(records, "demo", 5, self.head)),
                         (APPROVE, None))

    def test_a_released_review_waits_under_the_threads_only_mode_and_posts_once_the_mode_drives(self):
        self.configure(pr_modes={"check": "m:check", "threads_only": "m:threads", "drive": "m:drive"})
        self.held_blocker()
        self.fake.pull["labels"] = [{"name": "m:threads"}]
        pr_watch.hold(self.board, "demo", 5, None)
        self.assertIn("threads-only: no new reply", self.watch()[0])
        self.assertEqual([e for e, _ in self.posted()], [REQUEST_CHANGES])
        self.fake.pull["labels"] = []
        self.assertIn("posted: REQUEST_CHANGES", self.watch()[0])
        self.assertIn("a robust counter", self.posted()[1][1])
        records = self.board.dir.parent
        self.assertEqual((post_text.entry(records, "demo", 5), post_text.holding(records, "demo", 5, self.head)),
                         (None, None))


    def held_approve(self):
        first, = self.watch()
        self.answer_decided(first.split()[3], [blocker(severity="concern", claim=WORDY)])
        self.assertIn("held: text check: the APPROVE review", self.watch()[0])

    def record(self):
        path = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        return json.loads(path.read_text(encoding="utf-8"))

    def test_a_released_approval_waits_on_the_heads_step_run_again_and_posts_when_that_step_does(self):
        self.held_approve()
        self.fake.pull["auto_merge"] = None
        pr_watch.hold(self.board, "demo", 5, None)
        records, green = self.board.dir.parent, self.fake.status
        self.fake.status = RED
        line, = self.watch()
        self.assertIn("checks failed, the approval is not posted", line)
        self.assertNotIn("ready", line)
        said = post_text.holding(records, "demo", 5, self.head)
        self.assertIn("released, not posted, the step at this head said: ", said)
        self.assertIn("pr-hold --project demo --pr 5 --release` again, once no hand or label reason is left, ends",
                      said)
        self.assertEqual((self.record()["review"], self.record()["held"]["event"]), (None, APPROVE))
        self.assertEqual((self.dispatch()[0]["state"], self.posted()), ("held", []))
        self.fake.status = green
        self.assertIn("posted: APPROVE", self.watch()[0])
        self.assertEqual(([e for e, _ in self.posted()], post_text.entry(records, "demo", 5)), ([APPROVE], None))

    def test_a_released_approval_the_heads_step_now_decides_otherwise_is_not_posted_and_that_step_holds_its_own(self):
        changes = [("a draft", lambda: self.fake.pull.update(draft=True)),
                   ("a label since", lambda: self.fake.pull.update(labels=[{"name": "safety"}]))]
        for name, change in changes:
            with self.subTest(name):
                self.doCleanups()
                self.setUp()
                self.held_approve()
                pr_watch.hold(self.board, "demo", 5, None)
                change()
                line, = pr_watch.watch_once(self.board, "demo", self.gh, drafts=True)
                self.assertIn("held: text check: the COMMENT review", line)
                self.assertEqual(self.posted(), [])
                self.assertEqual((self.record()["held"]["event"], post_text.entry(self.board.dir.parent, "demo", 5)
                                  .get("released")), (COMMENT, None))

    def test_a_released_approval_whose_blocker_a_hand_check_then_confirms_is_not_posted(self):
        self.configure(hand_check_blockers=True)
        proj = load_project("demo", self.projects)
        first, = self.watch()
        self.answer(first.split()[3], [blocker(claim=WORDY)])
        self.watch()
        pr_hand_check.check_blocker(self.board, proj, 5, self.head, 0, "refuted", "count is bounded by the guard",
                                    "int count = 0;")
        self.assertIn("held: text check: the APPROVE review", self.watch()[0])
        pr_watch.hold(self.board, "demo", 5, None)
        pr_hand_check.check_blocker(self.board, proj, 5, self.head, 0, "confirmed", "count passes the guard",
                                    "int count = 0;")
        self.assertIn("held: text check: the REQUEST_CHANGES review", self.watch()[0])
        self.assertEqual(self.posted(), [(REQUEST_CHANGES, post_text.fixed(5))])

    def test_a_released_owner_armed_approval_waits_once_the_owner_turns_auto_merge_off(self):
        self.configure(owner="the-owner")
        self.fake.pull["auto_merge"] = {"merge_method": "merge", "enabled_by": {"login": "the-owner"}}
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [blocker(severity="concern")])
        pr_review.review(self.board, "demo", 5, self.gh, comment="the label holds it")
        with mock.patch.object(pr_armed_approval, "BODY", pr_armed_approval.BODY + " A robust arming."):
            self.assertIn("held: text check: the APPROVE review", self.watch()[0])
            self.fake.pull["auto_merge"] = None
            pr_watch.hold(self.board, "demo", 5, None)
            self.assertIn("released, not posted, the step at this head said: reviewed: COMMENT", self.watch()[0])
            self.assertEqual([e for e, _ in self.posted()], [COMMENT])
            self.fake.pull["auto_merge"] = {"merge_method": "merge", "enabled_by": {"login": "the-owner"}}
            self.assertIn("owner-armed approval posted at", self.watch()[0])
        self.assertEqual([e for e, _ in self.posted()], [COMMENT, APPROVE])

    def test_a_held_retraction_is_kept_so_a_clean_title_after_its_release_posts_the_approval_again(self):
        self.configure(refuse_pr_text=REFUSED)
        self.fake.pull["auto_merge"] = None
        first, = self.watch()
        self.answer(first.split()[3], [])
        self.assertIn("posted: APPROVE", self.watch()[0])
        self.fake.pull["title"] = "Count ticks, " + ATTRIBUTED
        with mock.patch.object(pr_review, "_code", side_effect=str):
            self.assertIn("held: text check: the REQUEST_CHANGES review", self.watch()[0])
        self.fake.pull["title"] = "Count ticks"
        pr_watch.hold(self.board, "demo", 5, None)
        line, = self.watch()
        self.assertIn("reapproved", line)
        self.assertEqual([r["state"] for r in self.fake.threads["pulls/5/reviews"]][-2:],
                         ["CHANGES_REQUESTED", "APPROVED"])
        self.assertIsNone(post_text.holding(self.board.dir.parent, "demo", 5, self.head))

    def test_a_release_no_step_posts_says_so_and_a_second_release_ends_it(self):
        first, = self.watch()
        self.answer(first.split()[3], [])
        self.assertIn("posted: APPROVE", self.watch()[0])
        records, pull = self.board.dir.parent, {"number": 5, "head": self.head}
        pr_watch._text_held(self.board, pr_review.github_project(self.board, "demo"), pull,
                            held_error("A robust retraction."))
        pr_watch.hold(self.board, "demo", 5, None)
        self.assertIn("released, not posted, the step at this head said: reviewed: APPROVE", self.watch()[0])
        self.assertEqual(pr_watch.hold(self.board, "demo", 5, None), {})
        self.assertEqual((post_text.holding(records, "demo", 5, self.head), [e for e, _ in self.posted()]),
                         (None, [APPROVE]))

    def test_a_second_release_of_a_waiting_approval_ends_its_hold(self):
        self.held_approve()
        pr_watch.hold(self.board, "demo", 5, None)
        self.fake.status = RED
        self.assertIn("checks failed, the approval is not posted", self.watch()[0])
        self.assertEqual(pr_watch.hold(self.board, "demo", 5, None), {})
        self.assertEqual((post_text.entry(self.board.dir.parent, "demo", 5), self.record()["held"]["event"]),
                         (None, APPROVE))
        self.fake.status = {"statuses": [{"context": "ci-result", "state": "success"}]}
        self.assertIn("held: text check: the APPROVE review", self.watch()[0])
        self.assertEqual(self.posted(), [])

    def test_a_released_approval_passes_the_text_check_from_the_snapshot_the_pass_took_at_its_start(self):
        self.held_approve()
        pr_watch.hold(self.board, "demo", 5, None)
        records, real = self.board.dir.parent, pr_labels.handle

        def cleared(board, *args, **kw):
            post_text.clear(records, "demo", 5)
            return real(board, *args, **kw)
        with mock.patch.object(pr_labels, "handle", side_effect=cleared):
            line, = self.watch()
        self.assertIn("posted: APPROVE", line)

    def by_hand(self, **kw):
        try:
            return pr_review.review(self.board, "demo", 5, self.gh, **kw)
        except post_text.TextHeld as held:
            return pr_watch.note_held(self.board, held)

    def test_a_review_by_hand_held_for_its_text_posts_when_the_same_command_runs_once_released(self):
        self.held_blocker()
        pr_watch.hold(self.board, "demo", 5, None)
        self.assertIn("posted: REQUEST_CHANGES", self.watch()[0])
        self.assertIn("held: text check: the APPROVE review", self.by_hand(refuted={0: "the cap is the spec"}))
        pr_watch.hold(self.board, "demo", 5, None)
        self.assertEqual(self.by_hand(refuted={0: "the cap is the spec"})["review"]["event"], APPROVE)
        self.assertEqual(([e for e, _ in self.posted()], post_text.holding(self.board.dir.parent, "demo", 5, self.head)),
                         ([REQUEST_CHANGES, REQUEST_CHANGES, APPROVE], None))

    def test_a_held_request_for_changes_keeps_its_one_fixed_words_review_past_a_second_release(self):
        self.held_blocker()
        fixed, saved = self.record()["review"]["id"], self.projects.read_text(encoding="utf-8")
        self.configure(workers=["someone-else"])
        pr_watch.hold(self.board, "demo", 5, None)
        self.assertIn("error: #5 was read by lumo", self.watch()[0])
        pr_watch.hold(self.board, "demo", 5, None)
        self.projects.write_text(saved, encoding="utf-8")
        self.assertIn("held: text check: the REQUEST_CHANGES review", self.watch()[0])
        self.assertEqual((self.posted(), self.record()["review"]["id"]), ([(REQUEST_CHANGES, post_text.fixed(5))], fixed))

    def test_what_the_holding_pass_saved_stays_once_the_released_review_posts(self):
        self.held_approve()
        path = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        pr_watch._entry_saver(path, {"repro": {"version": 1, "items": [{"finding": 0, "ran_utc": "x"}]}}, "repro")()
        pr_watch.hold(self.board, "demo", 5, None)
        self.assertIn("posted: APPROVE", self.watch()[0])
        self.assertEqual(self.record()["repro"]["items"], [{"finding": 0, "ran_utc": "x"}])

    def test_a_draft_made_ready_posts_the_approval_released_after_its_comment_posted(self):
        self.fake.pull["draft"] = True
        first, = pr_watch.watch_once(self.board, "demo", self.gh, drafts=True)
        self.answer_decided(first.split()[3], [blocker(severity="concern", claim=WORDY)])
        self.assertIn("held: text check: the COMMENT review", pr_watch.watch_once(self.board, "demo", self.gh,
                                                                                  drafts=True)[0])
        pr_watch.hold(self.board, "demo", 5, None)
        self.assertIn("posted: COMMENT", pr_watch.watch_once(self.board, "demo", self.gh, drafts=True)[0])
        self.fake.pull["draft"] = False
        self.assertIn("held: text check: the APPROVE review", self.watch()[0])
        pr_watch.hold(self.board, "demo", 5, None)
        self.assertIn("posted: APPROVE", self.watch()[0])
        self.assertEqual([e for e, _ in self.posted()], [COMMENT, APPROVE])

    def test_a_released_approval_whose_reader_left_the_projects_workers_errs_as_a_first_post_does(self):
        self.held_approve()
        self.configure(workers=["someone-else"])
        pr_watch.hold(self.board, "demo", 5, None)
        self.assertIn("error: #5 was read by lumo, not one of demo's workers", self.watch()[0])
        self.assertEqual((self.posted(), self.record()["held"]["event"]), ([], APPROVE))


class LabelHolds(PullTestCase):
    def setUp(self):
        super().setUp()
        self.fake = LabelGh(self.head, self.main_tip)
        self.gh = pr_github.GitHub("owner/demo", token="t", run=self.fake)
        self.configure(pr_labels=NAMES)

    def test_a_released_label_answer_clears_its_hold_once_it_posts(self):
        first, = pr_watch.watch_once(self.board, "demo", self.gh)
        self.answer(first.split()[3], [])
        pr_watch.watch_once(self.board, "demo", self.gh)
        pr_watch.hold(self.board, "demo", 5, "wait until havne2 lands")
        self.fake.pull["labels"] = [{"name": NAMES["reread"]}]
        line, = pr_watch.watch_once(self.board, "demo", self.gh)
        self.assertIn("held: text check: the comment answering label pr:reread", line)
        self.assertEqual(self.fake.comments, [])
        pr_watch.hold(self.board, "demo", 5, None)
        pr_watch.watch_once(self.board, "demo", self.gh)
        self.assertEqual(len(self.fake.comments), 1)
        records = self.board.dir.parent
        self.assertIsNone(post_text.entry(records, "demo", 5))
        pr_watch.hold(self.board, "demo", 5, None)
        self.assertIsNone(post_text.holding(records, "demo", 5, self.head))

    def test_a_released_label_answer_whose_label_is_off_clears_its_hold(self):
        first, = pr_watch.watch_once(self.board, "demo", self.gh)
        self.answer(first.split()[3], [])
        pr_watch.watch_once(self.board, "demo", self.gh)
        pr_watch.hold(self.board, "demo", 5, "wait until havne2 lands")
        self.fake.pull["labels"] = [{"name": NAMES["reread"]}]
        line, = pr_watch.watch_once(self.board, "demo", self.gh)
        self.assertIn("held: text check: the comment answering label", line)
        self.fake.pull["labels"] = []
        self.assertEqual(pr_watch.hold(self.board, "demo", 5, None), {5: "wait until havne2 lands"})
        self.assertEqual(pr_watch.hold(self.board, "demo", 5, None), {})
        self.assertIn("released", post_text.holding(self.board.dir.parent, "demo", 5, self.head))
        line, = pr_watch.watch_once(self.board, "demo", self.gh)
        self.assertIn("is no longer posted (the label pr:reread is off the pull request)", line)
        self.assertEqual((post_text.entry(self.board.dir.parent, "demo", 5), self.fake.comments), (None, []))


class DispatchHold(PullTestCase):
    def test_a_job_whose_review_was_held_for_its_text_is_held_for_a_person_never_armed_or_fixed(self):
        cfg = make_config(self.tmp / "disp", github="owner/demo", project="demo")
        rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None)
        rec.update({"pr": 5, "head": self.head, "lane": "dispatch1", "state": "ready", "intent": "keep it small."})
        records = self.board.dir.parent
        pr_watch._text_held(self.board, pr_review.github_project(self.board, "demo"),
                            {"number": 5, "head": self.head}, held_error())
        cases = [("held in pr-watch", None, False), ("armed", None, True),
                 ("the pr-watch hold gone, the text not cleared", "release", False),
                 ("a torn held texts file", b"[]", False), ("a torn holds file", "torn holds", False)]
        for name, change, armed in cases:
            with self.subTest(name):
                if change == "release":
                    pr_watch._set_hold(self.board, "demo", 5, None)
                elif change == "torn holds":
                    pr_watch.holds_path(self.board).write_bytes(b"[1]")
                elif change:
                    post_text.path(records).write_bytes(change)
                hub = FakeHub(raw_pull(number=5, head=self.head, review="", armed=armed))
                with mock.patch.object(dispatch_end, "records_dir", return_value=records), \
                        mock.patch.object(review, "posted", return_value=[]):
                    out = dispatch_end.handle(cfg, hub, rec, [])
                self.assertEqual(out["state"], "held")
                self.assertTrue(out["note"].startswith(dispatch_end.TEXT_HELD), out["note"])
                self.assertNotIn("trouble", out)
                self.assertNotIn("arm 5", hub.calls)
                self.assertEqual("disarm 5" in hub.calls, armed)
        pr_watch.holds_path(self.board).unlink()
        post_text.path(records).write_text(json.dumps({"demo": {}}), encoding="utf-8")
        hub = FakeHub(raw_pull(number=5, head=self.head, review=""))
        with mock.patch.object(dispatch_end, "records_dir", return_value=records), \
                mock.patch.object(review, "posted", return_value=[]):
            self.assertEqual(dispatch_end.handle(cfg, hub, rec, [])["state"], "armed")

    def test_a_text_hold_disarms_what_a_person_armed_as_a_posted_request_for_changes_does_but_a_safety_one(self):
        cfg = make_config(self.tmp / "disp", github="owner/demo", project="demo", owner="boss")
        records = self.board.dir.parent
        pr_watch._text_held(self.board, pr_review.github_project(self.board, "demo"),
                            {"number": 5, "head": self.head}, held_error())
        cases = [("held", False, (), True), ("released and pending", False, (), True),
                 ("a safety job", True, ("safety",), False), ("a safety label", False, ("safety",), False)]
        for name, safety, labels, disarmed in cases:
            with self.subTest(name):
                if name == "released and pending":
                    pr_watch.hold(self.board, "demo", 5, None)
                    self.assertIn("released", post_text.holding(records, "demo", 5, self.head))
                rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", safety, None)
                rec.update({"pr": 5, "head": self.head, "lane": "dispatch1", "state": "armed",
                            "intent": "keep it small."})
                hub = FakeHub(raw_pull(number=5, head=self.head, armed="boss", labels=labels))
                with mock.patch.object(dispatch_end, "records_dir", return_value=records), \
                        mock.patch.object(review, "posted", return_value=[]):
                    out = dispatch_end.handle(cfg, hub, rec, [])
                self.assertEqual(out["state"], "held")
                self.assertEqual("disarm 5" in hub.calls, disarmed)
                self.assertEqual(out["note"].endswith("; auto-merge off"), disarmed)


if __name__ == "__main__":
    unittest.main()
