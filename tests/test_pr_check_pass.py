"""pr-check-pass: a coordinator passes one of LLMOrc's own checks for one non-safety pull request at one head, logged, shown and sent to the LLMOrc coordinator; every other check, a safety pull request, a moved head and a job are refused."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import dispatch_end, job_guard, post_text, pr_check_pass, pr_notify, pr_watch  # noqa: E402
from tasks.board import Board  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402

HEAD = "a1b2c3d4e5f6a7b8c9d0a1b2c3d4e5f6a7b8c9d0"
NEW = "f" * 40
REASON = "the merged tree fails on a test the trunk fails too"
SENT = "noted: bug report"
PLAIN = {"number": 5, "state": "OPEN", "head": HEAD, "labels": [], "files": ["docs/a.md"]}


class GrantTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.projects = self.tmp / "projects.json"
        self.projects.write_text(json.dumps({"projects": {"demo": {
            "root": str(self.tmp), "github": "owner/demo",
            "coordination": {"lane_prefix": "lane", "coordinator": "lane1", "state_dir": str(self.tmp),
                             "safety_globs": ["app/**"], "safety_label": "safety"}}}}), encoding="utf-8")
        self.board = Board(self.tmp / "records" / "tasks", self.projects)
        self.records = self.board.dir.parent
        self.sent = []
        patcher = mock.patch.object(pr_notify, "note", side_effect=self.note)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.answer = SENT

    def note(self, board, project, key, text):
        self.sent.append((project, text))
        return self.answer

    def grant(self, check, pull=None, head=HEAD[:12], reason=REASON):
        return pr_check_pass.grant(self.board, "demo", 5, check, reason, head, pull=pull or PLAIN)

    def hold_text(self, at=HEAD):
        post_text._write(self.records, {"demo": {"5": {"head": at, "digest": "d1", "text": "the review", "what": "w"}}})
        pr_watch.hold(self.board, "demo", 5, post_text.TEXT + "the review")

    def unreadable_texts(self):
        self.hold_text()
        post_text.path(self.records).write_text("{not json", encoding="utf-8")

    def test_each_check_passes_or_is_refused_and_only_a_pass_is_logged_sent_and_shown(self):
        cases = [
            ("ready-check", None, None),
            ("overlap", None, None),
            ("text-check", self.hold_text, None),
            ("text-check", None, "no text the text check held"),
            ("text-check", lambda: self.hold_text(NEW), "no text the text check held"),
            ("text-check", self.unreadable_texts, "the held text cannot be released, so nothing passed"),
            ("review-blocker", None, "never passed: a review blocker is a hand check's"),
            ("ci", None, "never passed: a red required CI check"),
            ("push-guard", None, "never passed: the push guards"),
            ("deny-rules", None, "never passed: the deny rules"),
            ("safety", None, "never passed: a safety pull request is the owner's"),
            ("light-check", None, "is no check a pass covers"),
        ]
        for check, arrange, refused in cases:
            with self.subTest(check=check, refused=refused):
                pr_check_pass.log_path(self.records).unlink(missing_ok=True)
                post_text.path(self.records).unlink(missing_ok=True)
                pr_watch.holds_path(self.board).unlink(missing_ok=True)
                self.sent.clear()
                if arrange:
                    arrange()
                if refused:
                    with self.assertRaisesRegex(pr_check_pass.PassError, refused):
                        self.grant(check)
                    self.assertEqual((self.sent, pr_check_pass.log_path(self.records).exists()), ([], False))
                    continue
                out = self.grant(check)
                self.assertEqual((out["head"], out["reason"], out["told"]), (HEAD, REASON, SENT))
                self.assertNotIn("note", out)
                (to, text), = self.sent
                self.assertEqual(to, pr_check_pass.LLMORC)
                self.assertIn(f"bug report: {check} refused demo #5 at {HEAD[:12]} wrongly", text)
                self.assertEqual(pr_check_pass.standing(self.records, "demo", 5, check, HEAD)["reason"], REASON)
                self.assertEqual(pr_check_pass.shown(self.records, "demo", 5, HEAD),
                                 f"; passed by hand at {HEAD[:7]}: {check} ({REASON})")
                others = [c for c in pr_check_pass.PASSABLE if c != check]
                self.assertEqual([pr_check_pass.standing(self.records, "demo", 5, c, HEAD) for c in others], [None, None])
                if check == "text-check":
                    self.assertEqual(post_text.entry(self.records, "demo", 5)["released"], "d1")
                    self.assertNotIn(5, pr_watch.holds(self.board, "demo"))

    def test_a_pass_ends_when_the_head_moves_and_a_head_not_the_pull_requests_is_refused(self):
        self.grant("ready-check")
        self.assertIsNone(pr_check_pass.standing(self.records, "demo", 5, "ready-check", NEW))
        self.assertEqual(pr_check_pass.shown(self.records, "demo", 5, NEW), "")
        for head, why in ((NEW[:12], f"is at {HEAD[:12]}, not {NEW[:12]}"), (HEAD[:6], "not a1b2c3")):
            with self.subTest(head=head), self.assertRaisesRegex(pr_check_pass.PassError, why):
                self.grant("overlap", {**PLAIN, "head": HEAD}, head=head)
        self.assertIsNone(pr_check_pass.standing(self.records, "demo", 5, "overlap", HEAD))

    def test_a_text_pass_whose_release_fails_is_logged_and_says_the_text_is_still_held(self):
        self.hold_text()
        with mock.patch.object(post_text, "release", side_effect=OSError("disk full")):
            out = self.grant("text-check")
        self.assertIn("the pass is recorded but the text is not released: the hold stays: disk full", out["note"])
        logged = json.loads(pr_check_pass.log_path(self.records).read_text(encoding="utf-8"))
        self.assertEqual((logged["note"], logged["told"]), (out["note"], SENT))
        self.assertIn(post_text.TEXT, pr_watch.holds(self.board, "demo")[5])

    def test_a_log_line_without_a_string_reason_passes_nothing_and_raises_nothing(self):
        line = {"project": "demo", "pr": 5, "check": "overlap", "head": HEAD}
        for extra in ({}, {"reason": 3}):
            with self.subTest(extra=extra):
                log = pr_check_pass.log_path(self.records)
                log.parent.mkdir(parents=True, exist_ok=True)
                log.write_text(json.dumps({**line, **extra}) + "\n", encoding="utf-8")
                self.assertIsNone(pr_check_pass.standing(self.records, "demo", 5, "overlap", HEAD))
                self.assertEqual(pr_check_pass.shown(self.records, "demo", 5, HEAD), "")

    def test_a_safety_pull_request_a_closed_one_and_a_report_not_taken_pass_nothing(self):
        cases = [({**PLAIN, "labels": ["safety"]}, SENT, "is a safety pull request"),
                 ({**PLAIN, "files": ["docs/a.md", "app/main.cpp"]}, SENT, "is a safety pull request"),
                 ({**PLAIN, "state": "MERGED"}, SENT, "is merged, not open"),
                 (PLAIN, "", "the LLMOrc coordinator has no inbox"),
                 (PLAIN, "notify: the line for k is unsent, pipe closed", "bug report to the LLMOrc coordinator was not sent"),
                 (PLAIN, f"{pr_notify.KEPT} bug report (notice level low: unclassified)",
                  "bug report to the LLMOrc coordinator was not sent, so nothing passed: kept:")]
        for pull, answer, why in cases:
            self.answer = answer
            with self.subTest(why=why, pull=pull), self.assertRaisesRegex(pr_check_pass.PassError, why):
                self.grant("ready-check", pull)
            self.assertFalse(pr_check_pass.log_path(self.records).exists())

    def test_a_dispatcher_job_is_refused_before_anything_is_read_or_sent(self):
        with mock.patch.dict(os.environ, {job_guard.ENV: str(self.tmp / "deny.json")}), \
                mock.patch.object(pr_check_pass, "_pull") as read:
            with self.assertRaisesRegex(job_guard.JobRefused, "is a person's, never a dispatcher job's"):
                pr_check_pass.grant(self.board, "demo", 5, "ready-check", REASON, HEAD)
        read.assert_not_called()
        self.assertEqual((self.sent, pr_check_pass.log_path(self.records).exists()), ([], False))

    def test_the_dispatcher_arms_past_an_overlap_passed_at_the_head_and_holds_it_at_another(self):
        cfg = make_config(self.tmp)
        hub = FakeHub(raw_pull(5, head=HEAD, files=["docs/a.md"]), raw_pull(3, head=NEW, files=["docs/a.md"]))
        rec = {"head": HEAD, "safety": False, "state": "ready", "item": "x"}
        with mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(self.records)}), \
                mock.patch.object(dispatch_end.dispatch_preread, "unavailable", return_value=None), \
                mock.patch("tasks.dispatch_safety_read.unavailable", return_value=None), \
                mock.patch.object(dispatch_end.dispatch_hold, "arm_held", return_value=None):
            settle = lambda: dispatch_end.settle(cfg, hub, rec, hub.view(5), [hub.view(3)])  # noqa: E731
            self.assertEqual(settle(), {"state": "held", "note": "overlap: shares files with #3, held until it merges"})
            self.grant("overlap", pull={**PLAIN, "head": NEW}, head=NEW)
            self.assertEqual(settle()["state"], "held")
            self.grant("overlap")
            self.assertEqual(settle(), {"state": "armed", "note": f"auto-merge armed; overlap passed by hand: {REASON}"})


if __name__ == "__main__":
    unittest.main()
