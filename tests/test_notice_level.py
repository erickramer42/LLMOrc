"""The notify level (ADR-0191): each notice kind sent or kept at `low`, and a failure or a question never dropped."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import ci_line, dispatch_notify, notice_level, pr_actions, pr_notify, pr_review  # noqa: E402
from tasks.notice_level import KEPT, SENT  # noqa: E402

INBOX = "C:/inbox/coord.json"
TABLE = (
    ("hostile-plugin-1223 #577 question: which fixture?\nnext: dispatch answer hostile-plugin-1223 --text \"<answer>\"",
     "question", SENT),
    ("x #9 asked: keep the old flag or drop it?", "question", SENT),
    ("#551 89eb1054 | fix the failed checks and push | checks failed, the approval is not posted: ci-fast=failure",
     "failure", SENT),
    ("CI 50543357098 dev@d42a162f8f3e: red (failure): core (3.13), step Regression tests", "failure", SENT),
    ("item-a lost: its runner died; the worktree and branch are kept", "failure", SENT),
    ("item-a\ndispatch/item-a@1234567\npull request #5\nblocked: round cap\nnext: read the job log and decide",
     "failure", SENT),
    ("item-a\ndispatch/item-a@1234567\npull request #5\nstopped: tool budget\nnext: read the job log and decide",
     "failure", SENT),
    ("item-a not started, stale: its file is gone; drop its line from the roadmap", "failure", SENT),
    ("gh webhook havne: the gh webhook forwarder has been down 20 minutes", "failure", SENT),
    ("notify: the line for x is unsent, no inbox", "failure", SENT),
    ("item-a #5 draft: no cold read at 1234567 after 30 min (no read)", "failure", SENT),
    ("#551 6333cc99 | merge-ready: approved and green | posted: APPROVE at 6333cc99d5f0", "decision", SENT),
    ("#554 da68458d | decide the concerns its review lists; no blocker stands | posted: COMMENT at da68458d901d",
     "decision", SENT),
    ("pr-watch havne: #486 1d69c645 waits on a hand check of findings 0 (pr-hand-check-waiting)", "decision", SENT),
    ("item-a #5 ready, check it", "decision", SENT),
    ("#490 fedcac14 | answer the COMMENT: fix what it names and push | reviewed: COMMENT at fedcac149261; dispatch #490: "
     "dropped: a person or the retry decides, no fix job", "decision", SENT),
    ("CI 49972277769 dev@404922d66b7c: green", "push", SENT),
    ("for lane1 (its inbox is gone): CI 51532286289 dispatch/posted-text-checks@22fcc296141c: green", "push", SENT),
    ("#577 19b94786 | wait for the fix round's push, or settle the confirmed blocker | skipped: no pool read: fix round 1 "
     "runs; the read waits for its push; dispatch #577: its job is still running", "fix-round-wait", KEPT),
    ("#486 1d69c645 | answer the REQUEST_CHANGES: fix what it names and push | posted: REQUEST_CHANGES at 1d69c645fe61; "
     "dispatch #486: its job is still running", "job-running", KEPT),
    ("bug report bug-1a2b3c4d from havne", "unclassified", SENT),
    ("pr-watch havne: #522 c012c83b has waited on its author 21 h 10 min with no lane and no running job on it",
     "unclassified", SENT),
    ("#552 638cb572 | answer the COMMENT: fix what it names and push | posted: COMMENT at 638cb572710f; "
     "dispatch #552: nothing to do", "unclassified", SENT),
    ("item-a #5 draft", "drafted", SENT),
    ("#571 merged at f335dc55", "merged", SENT),
    ("merged #108 fix(mcp): refuse a non-review id by someone", "merged", SENT),
    ("item-a #5 landed after a long wait", "unclassified", SENT),
)
CLEAN = {"need": "answer the COMMENT: fix what it names and push", "clean": True}
CLEAN_LINE = ("#552 638cb572 | answer the COMMENT: fix what it names and push | posted: COMMENT at 638cb572710f; "
              "dispatch #552: nothing to do")
REPEATS = (
    ("item-a #5 draft", "item-a #5 draft", "drafted-repeat"),
    ("batch b1 #7 draft: a, b", "item-a #7 draft", "drafted-repeat"),
    ("#571 merged at f335dc55", "merged: #571 at f335dc55", "merged-repeat"),
    ("#571 merged at f335dc55", "item-a #571 merged: drop its line from the roadmap", "merged-repeat"),
    ("merged #571 feat: x by someone", "#571 merged at f335dc55", "merged-repeat"),
)
FAILS = (" checks failed", " red (failure)", " blocked: round cap", " stopped", " error: gh failed", " question: why?",
         "; next: dispatch answer x", " lost", " refused", " a person decides")


class Table(unittest.TestCase):
    def test_each_notice_kind_is_sent_or_kept(self):
        got = [(text[:50], *notice_level.judge(text, [], INBOX)[:2]) for text, _, _ in TABLE]
        self.assertEqual(got, [(text[:50], kind, verdict) for text, kind, verdict in TABLE])

    def test_the_clean_comment_with_no_findings_is_kept_and_an_unknown_comment_is_sent(self):
        self.assertEqual(notice_level.judge(CLEAN_LINE, [], INBOX, CLEAN)[:2], ("clean-comment", KEPT))
        self.assertEqual(notice_level.judge(CLEAN_LINE, [], INBOX, {**CLEAN, "clean": False})[:2], ("unclassified", SENT))

    def test_a_drafted_or_merged_line_repeating_one_sent_to_that_inbox_is_kept(self):
        for first, then, kind in REPEATS:
            with self.subTest(then):
                marks = notice_level.judge(first, [], INBOX)[2]
                self.assertEqual(notice_level.judge(then, marks, INBOX)[:2], (kind, KEPT))
                self.assertEqual(notice_level.judge(then, marks, "C:/inbox/lane1.json")[1], SENT)

    def test_a_failure_or_a_question_is_never_dropped(self):
        drops = [(t, None) for t, _, v in TABLE if v == KEPT] + [(CLEAN_LINE, CLEAN)]
        for text, item in drops:
            for extra in FAILS:
                with self.subTest(text=text[:30], extra=extra):
                    self.assertEqual(notice_level.judge(text + extra, [], INBOX, item)[1], SENT)
        for first, then, _ in REPEATS:
            marks = notice_level.judge(first, [], INBOX)[2]
            for extra in FAILS:
                with self.subTest(then=then, extra=extra):
                    self.assertEqual(notice_level.judge(then + extra, marks, INBOX)[1], SENT)

    def test_the_level_is_low_only_when_the_entry_says_so(self):
        for entry, want in ((None, "all"), ({}, "all"), ({"level": "all"}, "all"), ({"level": "LOW"}, "all"),
                            ({"level": 3}, "all"), ({"level": "low"}, "low")):
            with self.subTest(entry=entry):
                self.assertEqual(notice_level.level(entry), want)


class Wired(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.board = SimpleNamespace(projects_file=str(self.tmp / "projects.json"), dir=self.tmp / "records" / "board")
        self.sent = []

    def level(self, value=None):
        notify = {"inbox_file": INBOX, **({"level": value} if value else {})}
        Path(self.board.projects_file).write_text(json.dumps({"projects": {"demo": {"notify": notify}}}), encoding="utf-8")

    def patched(self):
        box = mock.patch.object(pr_notify, "read_inbox", return_value=({"socket": "s", "token": "t"}, ""))
        wire = mock.patch.object(pr_notify, "send", side_effect=lambda a, d: self.sent.append(d.decode("utf-8")))
        return box, wire

    def note(self, key, text):
        box, wire = self.patched()
        with box, wire:
            return pr_notify.note(self.board, "demo", key, text)

    def kept_log(self):
        where = pr_notify.kept_log(self.board, "demo")
        return where.read_text(encoding="utf-8") if where.is_file() else ""

    def test_the_default_level_sends_every_line_as_before(self):
        self.level()
        for i, (text, _, _) in enumerate(TABLE):
            self.assertTrue(self.note(f"k{i}", text).startswith("noted: "))
        self.assertEqual(self.note("again", "item-a #5 draft")[:7], "noted: ")
        self.assertEqual(len(self.sent), len(TABLE) + 1)
        self.assertEqual(self.kept_log(), "")

    def test_a_dropped_line_is_not_sent_stays_in_the_kept_log_and_is_not_tried_again(self):
        self.level("low")
        text = next(t for t, kind, _ in TABLE if kind == "job-running")
        said = self.note("job", text)
        self.assertTrue(said.startswith(pr_notify.KEPT) and "job-running" in said, said)
        self.assertEqual(self.sent, [])
        self.assertIn(f"kept (job-running) [job]: {text}", self.kept_log())
        self.assertEqual(self.note("job", text), "")
        self.assertTrue(self.note("q", text + " question: which?").startswith("noted: "))
        self.assertEqual(len(self.sent), 1)

    def test_a_merged_line_told_once_per_inbox_at_the_low_level(self):
        self.level("low")
        self.assertTrue(self.note("#571 f335 merged", "#571 merged at f335dc55").startswith("noted: "))
        self.assertTrue(self.note("dispatch:a:landed", "a #571 merged: drop its line from the roadmap").startswith("kept:"))
        self.assertTrue(self.note("dispatch:a:5:draft", "a #571 draft").startswith("noted: "))
        self.assertEqual(len(self.sent), 2)

    def test_the_dispatcher_notifier_and_the_ci_line_take_the_level(self):
        self.level("low")
        cfg = SimpleNamespace(project="demo", report_to=None)
        box, wire = self.patched()
        with box, wire, mock.patch.object(ci_line, "_lane_of", return_value=None):
            send = dispatch_notify.notifier(cfg, self.board, home=self.tmp)
            self.assertTrue(send("dispatch:a:1:draft", "a #5 draft").startswith("noted: "))
            self.assertTrue(send("dispatch:a:2:draft", "a #5 draft").startswith("kept:"))
            run = (1, "dispatch/a", "abcdef1234567890", "success", 1)
            got = ci_line.to_lane(self.board, "demo", run, "CI 1 dispatch/a@abcdef123456: green", "ci-line run 1 attempt 1")
        self.assertTrue(got.startswith("noted: "), got)
        self.assertEqual(len(self.sent), 2)

    def test_the_action_list_drops_the_wait_lines_and_sends_the_rest(self):
        self.level("low")
        head = "19b94786aaaaaaaa"
        items = [{"what": "pull", "pr": 577, "head": head, "move": pr_actions.AUTHOR,
                  "need": "wait for the fix round's push, or settle the confirmed blocker", "state": "skipped: no pool read"},
                 {"what": "pull", "pr": 552, "head": head, "move": pr_actions.AUTHOR, "clean": True,
                  "need": "answer the COMMENT: fix what it names and push", "state": "posted: COMMENT at 19b94786aaaa"},
                 {"what": "pull", "pr": 551, "head": head, "move": pr_actions.AUTHOR,
                  "need": "fix the failed checks and push", "state": "checks failed: ci-fast=failure"}]
        box, wire = self.patched()
        with box, wire:
            lines, why = pr_notify.notify(self.board, "demo", {"items": items})
            again, _ = pr_notify.notify(self.board, "demo", {"items": items})
        self.assertIsNone(why)
        self.assertEqual([x.split(" ")[0] for x in lines], ["notified:", "kept:", "kept:"])
        self.assertIn("#551", lines[0])
        self.assertEqual((len(self.sent), again), (1, []))
        self.assertIn("(fix-round-wait)", self.kept_log())
        self.assertIn("(clean-comment)", self.kept_log())

    def test_an_item_kept_while_its_job_runs_is_sent_when_the_job_ends_at_the_same_head(self):
        self.level("low")
        item = {"what": "pull", "pr": 486, "head": "1d69c645aaaaaaaa", "move": pr_actions.AUTHOR,
                "need": "answer the REQUEST_CHANGES: fix what it names and push",
                "state": "posted: REQUEST_CHANGES at 1d69c645aaaa; dispatch #486: its job is still running"}
        box, wire = self.patched()
        with box, wire:
            first, _ = pr_notify.notify(self.board, "demo", {"items": [item]})
            still, _ = pr_notify.notify(self.board, "demo", {"items": [item]})
            ended = {**item, "state": "posted: REQUEST_CHANGES at 1d69c645aaaa; dispatch #486: blocked: no push"}
            then, _ = pr_notify.notify(self.board, "demo", {"items": [ended]})
            again, _ = pr_notify.notify(self.board, "demo", {"items": [ended]})
        self.assertEqual([x.split(" ")[0] for x in first], ["kept:"])
        self.assertEqual((still, again), ([], []))
        self.assertEqual([x.split(" ")[0] for x in then], ["notified:"])
        self.assertEqual(len(self.sent), 1)
        self.assertIn("blocked: no push", self.sent[0])
        self.assertEqual(self.kept_log().count("(job-running)"), 1)

    def test_the_action_item_marks_the_clean_draft_comment(self):
        clean = {"event": pr_review.COMMENT, "body": "x " + pr_review.DRAFT_REASON}
        self.assertTrue(pr_actions._clean(clean))
        self.assertFalse(pr_actions._clean({"event": pr_review.COMMENT, "body": "a finding"}))
        self.assertFalse(pr_actions._clean({"event": pr_review.COMMENT}))
        self.assertFalse(pr_actions._clean({}))


if __name__ == "__main__":
    unittest.main()
