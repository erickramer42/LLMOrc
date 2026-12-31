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

from tasks import (  # noqa: E402
    dispatch,
    dispatch_end,
    dispatch_state,
    job_guard,
    post_text,
    pr_check_pass,
    pr_notify,
    pr_ready_merge,
    pr_watch,
)
from tasks.board import Board, TaskError  # noqa: E402
from tasks.projects import load_project  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402

HEAD = "a1b2c3d4e5f6a7b8c9d0a1b2c3d4e5f6a7b8c9d0"
NEW = "f" * 40
REASON = "the merged tree fails on a test the trunk fails too"
SENT = "noted: bug report: "
PIPE = "pipe-llmorc"
PLAIN = {"number": 5, "state": "OPEN", "head": HEAD, "labels": [], "files": ["docs/a.md"]}


class GrantTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.projects = self.tmp / "projects.json"
        self.inbox = self.tmp / "llmorc-inbox.json"
        self.configure(notify=True)
        self.inbox.write_text(json.dumps({"socket": PIPE, "token": "tok"}), encoding="utf-8")
        self.board = Board(self.tmp / "records" / "tasks", self.projects)
        self.records = self.board.dir.parent
        self.sent, self.closed = [], False
        patcher = mock.patch.object(pr_notify, "send", side_effect=self.send)
        patcher.start()
        self.addCleanup(patcher.stop)

    def configure(self, notify):
        llmorc = {"root": str(self.tmp), "github": "owner/llmorch",
                  **({"notify": {"inbox_file": str(self.inbox)}} if notify else {})}
        self.projects.write_text(json.dumps({"projects": {"demo": {
            "root": str(self.tmp), "github": "owner/demo",
            "coordination": {"lane_prefix": "lane", "coordinator": "lane1", "state_dir": str(self.tmp),
                             "safety_globs": ["app/**"], "safety_label": "safety"}}, "llmorch": llmorc}}), encoding="utf-8")

    def send(self, address, data):
        """The LLMOrc coordinator's pipe: each text it takes, or BrokenPipeError while it is closed."""
        if self.closed:
            raise BrokenPipeError("the pipe is closed")
        self.assertEqual(address, PIPE)
        self.sent.append(json.loads(data.splitlines()[1])["message"]["content"])

    def grant(self, check, pull=None, head=HEAD[:12], reason=REASON):
        return pr_check_pass.grant(self.board, "demo", 5, check, reason, head, pull=pull or PLAIN)

    def watch(self):
        """One pr-watch pass over no open pull request, its other steps quiet."""
        quiet = {n: mock.Mock(return_value=[]) for n in ("_withdraw_ended", "_withdraw_old_shadows", "_merged_told",
                                                          "_closed_labels", "shadows", "repros")}
        gh = mock.Mock(pulls=mock.Mock(return_value=[]))
        with mock.patch.multiple(pr_watch, **quiet), mock.patch.object(pr_watch.pr_review, "prune_worktrees", return_value=[]), \
                mock.patch.object(pr_watch.pr_settle, "prune", return_value=[]):
            return pr_watch.watch_once(self.board, "demo", gh)

    def hold_text(self, at=HEAD):
        post_text._write(self.records, {"demo": {"5": {"head": at, "digest": "d1", "text": "the review", "what": "w"}}})
        pr_watch.hold(self.board, "demo", 5, post_text.TEXT + "the review")

    def unreadable_texts(self):
        self.hold_text()
        post_text.path(self.records).write_text("{not json", encoding="utf-8")

    def unreadable_holds(self, text="{not json"):
        self.hold_text()
        pr_watch.holds_path(self.board).write_text(text, encoding="utf-8")

    def test_each_check_passes_or_is_refused_and_only_a_pass_is_logged_sent_and_shown(self):
        cases = [
            ("ready-check", None, None),
            ("overlap", None, None),
            ("text-check", self.hold_text, None),
            ("text-check", None, "no text the text check held"),
            ("text-check", lambda: self.hold_text(NEW), "no text the text check held"),
            ("text-check", self.unreadable_texts, "the held text cannot be released, so nothing passed"),
            ("text-check", self.unreadable_holds, "the held text cannot be released, so nothing passed"),
            ("text-check", lambda: self.unreadable_holds("[]"), "the held text cannot be released, so nothing passed"),
            ("text-check", lambda: self.unreadable_holds('{"demo": []}'),
             "the held text cannot be released, so nothing passed"),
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
                self.assertEqual((out["head"], out["reason"], out["told"][:len(SENT)]), (HEAD, REASON, SENT))
                self.assertFalse({"note", "owed", "owed_sent"} & set(out))
                text, = self.sent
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

    def test_status_says_which_head_a_pass_is_read_at_when_it_is_the_job_records(self):
        self.grant("overlap")
        plain = f"; passed by hand at {HEAD[:7]}: overlap ({REASON})"
        record = f"; passed by hand at {HEAD[:7]}{pr_check_pass.RECORD_HEAD}: overlap ({REASON})"
        self.assertEqual(pr_check_pass.shown(self.records, "demo", 5, HEAD), plain)
        self.assertEqual(pr_check_pass.shown(self.records, "demo", 5, HEAD, pr_check_pass.RECORD_HEAD), record)
        cfg = make_config(self.tmp)
        job = dispatch_state.new_record("one", "task", "t", "sonnet", "low", False, None)
        job.update(state="blocked", note="n", pr=5, head=HEAD)
        dispatch_state.write(cfg.state_dir, job)
        said = []
        with mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(self.records)}):
            dispatch.status(cfg, said.append, alive=lambda pid: True, every=True)
        self.assertIn(record, said[0])

    def test_a_pass_is_taken_only_while_the_pull_request_is_no_safety_one(self):
        self.grant("ready-check")
        proj = load_project("demo", self.projects)
        cases = [("plain", [], ["docs/a.md"], True), ("label", ["safety"], ["docs/a.md"], False),
                 ("path", [], ["docs/a.md", "app/main.cpp"], False), ("too many files", [], None, False),
                 ("unreadable", [], TaskError("HTTP 502"), False)]
        for name, labels, files, taken in cases:
            with self.subTest(name):
                gh = mock.Mock(pull_files=mock.Mock(**({"side_effect": files} if isinstance(files, Exception)
                                                      else {"return_value": files})))
                got = pr_check_pass.taken(self.records, proj, gh, {**PLAIN, "labels": labels}, "ready-check")
                self.assertEqual(bool(got), taken)
        gh = mock.Mock()
        self.assertIsNone(pr_check_pass.taken(self.records, proj, gh, {**PLAIN, "head": NEW}, "ready-check"))
        gh.pull_files.assert_not_called()

    def test_a_text_pass_whose_release_fails_stands_and_says_the_text_is_still_held(self):
        self.hold_text()
        with mock.patch.object(post_text, "release", side_effect=OSError("disk full")):
            out = self.grant("text-check")
        self.assertIn("the pass is recorded but the text is not released: the hold stays: disk full", out["note"])
        self.assertEqual(out["told"][:len(SENT)], SENT)
        self.assertEqual(pr_check_pass.standing(self.records, "demo", 5, "text-check", HEAD)["reason"], REASON)
        self.assertIn(post_text.TEXT, pr_watch.holds(self.board, "demo")[5])

    def test_a_malformed_log_line_passes_nothing_owes_nothing_and_raises_nothing(self):
        line = {"project": "demo", "pr": 5, "check": "overlap", "head": HEAD, "reason": REASON, "utc": "2026-12-28T00:00:00+00:00"}
        for bad in ({k: v for k, v in line.items() if k != "reason"}, {**line, "reason": 3}, {**line, "utc": None}):
            with self.subTest(bad=bad):
                log = pr_check_pass.log_path(self.records)
                log.parent.mkdir(parents=True, exist_ok=True)
                log.write_text(json.dumps(bad) + "\n", encoding="utf-8")
                self.assertIsNone(pr_check_pass.standing(self.records, "demo", 5, "overlap", HEAD))
                self.assertEqual(pr_check_pass.shown(self.records, "demo", 5, HEAD), "")
                self.assertEqual((pr_check_pass.send_owed(self.board), self.sent), ([], []))

    def test_a_safety_pull_request_a_closed_one_and_a_log_that_cannot_be_written_pass_nothing(self):
        log = pr_check_pass.log_path(self.records)
        cases = [({**PLAIN, "labels": ["safety"]}, None, "is a safety pull request"),
                 ({**PLAIN, "files": ["docs/a.md", "app/main.cpp"]}, None, "is a safety pull request"),
                 ({**PLAIN, "state": "MERGED"}, None, "is merged, not open"),
                 (PLAIN, lambda: log.mkdir(parents=True), "the pass could not be logged in .*, so nothing passed")]
        for pull, arrange, why in cases:
            with self.subTest(why=why, pull=pull):
                if arrange:
                    arrange()
                with self.assertRaisesRegex(pr_check_pass.PassError, why):
                    self.grant("ready-check", pull)
                self.assertEqual((pr_check_pass.standing(self.records, "demo", 5, "ready-check", HEAD), self.sent),
                                 (None, []))

    def test_a_report_the_inbox_does_not_take_is_owed_and_sent_once_when_an_inbox_is_back(self):
        sent_line = (f"check pass: the owed bug report on demo #5 ready-check at {HEAD[:12]} was sent to the LLMOrc "
                     "coordinator")
        owed = f"; passed by hand at {HEAD[:7]}: ready-check ({REASON}), {pr_check_pass.OWED}"
        inbox = self.inbox.read_text(encoding="utf-8")
        cases = [("no inbox entry", lambda: self.configure(notify=False), lambda: self.configure(notify=True),
                  "the LLMOrc coordinator has no inbox", "watch"),
                 ("inbox file missing", self.inbox.unlink, lambda: self.inbox.write_text(inbox, encoding="utf-8"),
                  "no inbox file at", "grant"),
                 ("pipe closed", lambda: setattr(self, "closed", True), lambda: setattr(self, "closed", False),
                  f"pipe {PIPE} closed \\(BrokenPipeError\\)", "watch")]
        for name, fault, back, why, later in cases:
            with self.subTest(name):
                pr_check_pass.log_path(self.records).unlink(missing_ok=True)
                pr_notify.noted_path(self.board, pr_check_pass.LLMORC).unlink(missing_ok=True)
                self.sent.clear()
                fault()
                out = self.grant("ready-check")
                self.assertNotIn("told", out)
                self.assertRegex(out["owed"], f"^{pr_check_pass.OWED}: .*{why}.*; {pr_check_pass.LATER}$")
                self.assertEqual(pr_check_pass.standing(self.records, "demo", 5, "ready-check", HEAD)["reason"], REASON)
                self.assertEqual(pr_check_pass.shown(self.records, "demo", 5, HEAD), owed)
                self.assertEqual((self.watch(), self.sent), ([], []))
                back()
                if later == "watch":
                    self.assertEqual(self.watch(), [sent_line])
                else:
                    self.assertEqual(self.grant("overlap")["owed_sent"], [sent_line])
                self.assertEqual((self.watch(), pr_check_pass.send_owed(self.board)), ([], []))
                self.assertEqual(len([t for t in self.sent if t.startswith("bug report: ready-check refused")]), 1)
                self.assertNotIn(pr_check_pass.OWED, pr_check_pass.shown(self.records, "demo", 5, HEAD))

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
                mock.patch.object(dispatch_end.dispatch_hold, "arm_held", return_value=None), \
                mock.patch.object(dispatch_end, "load_project", return_value=load_project("demo", self.projects)), \
                mock.patch.object(pr_ready_merge, "trunk_sha", return_value=""):
            settle = lambda: dispatch_end.settle(cfg, hub, rec, hub.view(5), [hub.view(3)])  # noqa: E731
            held = settle()
            self.assertEqual(held["state"], "held")
            self.assertTrue(held["note"].startswith(
                "overlap: waits for #3, open before it and changing docs/a.md, and the merge of the two on main could not "
                "be read: main's head could not be read; to let #5 go first instead, hold #3 for merge order: "
                "dispatch mark 3 --as held"), held["note"])
            self.grant("overlap", pull={**PLAIN, "head": NEW}, head=NEW)
            self.assertEqual(settle()["state"], "held")
            self.grant("overlap")
            self.assertEqual(settle(), {"state": "armed", "note": f"auto-merge armed; overlap passed by hand: {REASON}"})


if __name__ == "__main__":
    unittest.main()
