"""A handover the dispatcher continues by itself sends report_to nothing; one that does not continue, a wall stop and a denial with a long command send the report with each quoted note and denial cut to 300 characters and the job record's path, which keeps all of it."""

import clean_env  # noqa: F401  # isort: skip
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_end, dispatch_job, dispatch_retry, dispatch_run, dispatch_state  # noqa: E402
from tests import dispatch_fakes  # noqa: E402
from tests.dispatch_fakes import FakeHub, raw_pull  # noqa: E402
from tests.test_dispatch_owns import Base, job  # noqa: E402

HEAD = "a" * 40
HANDOVER = "done: " + "x" * 1900 + "; open: PR 7 waits on CI"


class HandoverLine(Base):
    def handover(self, **kw):
        fields = dict(round=1, state="stopped", stop="fresh", paused=True, head=HEAD, worktree=str(self.tree), resume_note=HANDOVER,
                      note=f"handed over to a fresh round; left: {HANDOVER}", tokens=10, cost=0.1, wall_min=5.0)
        return job(**{**fields, **kw})

    def test_a_handover_that_continues_sends_nothing_and_one_that_does_not_sends_its_report_cut_with_the_record_path(self):
        gone = str(self.root / "gone")
        cases = [("a task with no pull request", {}, False),
                 ("a fix on a non-safety pull request", {"kind": "fix", "pr": 7}, False),
                 ("its worktree is gone", {"worktree": gone}, True),
                 ("a safety job with a pull request, which is not continued", {"kind": "fix", "pr": 7, "safety": True}, True),
                 ("an adopted pull request", {"kind": "fix", "pr": 7, "adopted": [HEAD]}, True),
                 ("the trunk moved", {"trunk_moved": ["a.py"]}, True),
                 ("no worktree recorded", {"worktree": None}, True)]
        for name, extra, sends in cases:
            with self.subTest(name):
                self.sent.clear()
                rec = self.handover(**extra)
                dispatch_run.notice(self.cfg, rec, self.notify)
                self.assertEqual(len(self.sent), int(sends))
                if sends:
                    text = self.sent[0]
                    path = dispatch_state.record_path(self.cfg.state_dir, rec)
                    self.assertIn(f"stopped: handed over to a fresh round; left: done: {'x' * 20}", text)
                    self.assertIn(f"(all of it: {path})", text)
                    self.assertLess(len(text), 600)
                    self.assertTrue(text.endswith("next: read the job log and decide"))
                    self.assertEqual(len(rec["resume_note"]), len(HANDOVER))

    def test_the_continued_round_starts_with_the_whole_handover_and_says_nothing_while_a_wall_stop_still_says_its_line(self):
        for stop in ("fresh", "wall"):
            with self.subTest(stop):
                self.sent.clear()
                rec = self.handover(stop=stop, round=0, state="stopped")
                recs = self.retry([rec])
                new = recs[-1]
                self.assertEqual((new["state"], new["resume_note"], new["continued"]), ("running", HANDOVER, stop))
                self.assertEqual(self.sent, [] if stop == "fresh" else [f"x continues as {new['lane']} in its worktree after its "
                                                                        "wall budget: one automatic round, nothing to do"])
                self.assertIn(dispatch_job.LEFT.format(left=HANDOVER), dispatch_job.continued_note(new))

    def test_a_handover_whose_round_cannot_start_is_reported(self):
        rec = self.handover(kind="fix", pr=7, head=HEAD)
        with mock.patch("tasks.dispatch_end.disarm_confirmed", side_effect=dispatch_end.NotUnarmed("still armed")):
            self.retry([rec], FakeHub(raw_pull(armed=True)))
        self.assertEqual((len(self.sent), self.popen.call_count), (1, 0))
        self.assertIn("(all of it: ", self.sent[0])

    def test_a_handover_whose_round_never_comes_is_reported_once_it_stops_qualifying_or_has_waited_too_long(self):
        old = (datetime.now().astimezone() - timedelta(minutes=dispatch_retry.HELD_REPORT_MIN + 1)).isoformat(timespec="seconds")
        cases = [("still waiting for its round", None, None, 0),
                 ("its worktree was removed", "remove", None, 1),
                 ("its pull request was adopted by a push on top", "adopt", None, 1),
                 ("it has waited past the bound", None, old, 1)]
        for name, change, held, sends in cases:
            with self.subTest(name):
                self.sent.clear()
                tree = self.root / name.replace(" ", "-")
                tree.mkdir()
                rec = self.handover(kind="fix", pr=7, worktree=str(tree))
                dispatch_run.notice(self.cfg, rec, self.notify)
                self.assertEqual((self.sent, bool(rec.get("held_report"))), ([], True))
                if held:
                    rec["held_report"] = held
                if change == "remove":
                    tree.rmdir()
                if change == "adopt":
                    rec["adopted"] = [HEAD]
                dispatch_retry.release_held(self.cfg, [rec], self.notify, self.said.append)
                dispatch_retry.release_held(self.cfg, [rec], self.notify, self.said.append)
                self.assertEqual((len(self.sent), "held_report" in rec), (sends, not sends))

    def test_a_handover_whose_disarm_fails_is_reported_once_and_not_continued_again(self):
        rec = self.handover(kind="fix", pr=7, head=HEAD)
        records = [rec]
        with mock.patch("tasks.dispatch_end.disarm_confirmed", side_effect=dispatch_end.NotUnarmed("still armed")) as disarm:
            for _ in range(3):
                self.retry(records, FakeHub(raw_pull(armed=True)))
        self.assertEqual((len(self.sent), disarm.call_count, self.popen.call_count), (1, 1, 0))
        self.assertTrue(rec["unstarted"])
        self.assertEqual(dispatch_retry.paused(records), [])


class QuotedText(Base):
    def test_a_note_and_a_first_denial_are_quoted_whole_to_300_characters_and_cut_past_it_with_the_record_path(self):
        command = "Bash " + '{"command": "' + "git -C tree log --format=%H " * 40 + '"}'
        path = dispatch_state.record_path(self.cfg.state_dir, job())
        cut = lambda text: f"{text[:300].rstrip()}... (all of it: {path})"  # noqa: E731
        cases = [("a note of 300", {"note": "n" * 300}, "n" * 300, None),
                 ("a note of 301", {"note": "n" * 301}, cut("n" * 301), None),
                 ("a denial with a long command", {"note": "n", "denials": 3, "first_denial": command}, "n", f"3 denied: {cut(command)}"),
                 ("a denial of 300", {"note": "n", "denials": 1, "first_denial": "d" * 300}, "n", f"1 denied: {'d' * 300}"),
                 ("no denial", {"note": "n"}, "n", None)]
        for name, extra, note, denied in cases:
            with self.subTest(name):
                text = dispatch_end.report(job(state="blocked", tokens=1, cost=0.1, wall_min=1.0, **extra), self.cfg)
                lines = text.splitlines()
                self.assertEqual((lines[3], lines[-1]), (f"blocked: {note}", "next: read the job log and decide"))
                self.assertEqual("denied" in lines[4], denied is not None)
                if denied:
                    self.assertIn(denied, lines[4])

    def test_a_wall_stop_reports_its_note_cut_and_the_record_keeps_it_whole(self):
        note = "paused near its wall budget; left: " + "y" * 800
        rec = job(state="stopped", stop="wall", paused=True, note=note, tokens=1, cost=0.1, wall_min=1.0)
        dispatch_run.notice(self.cfg, rec, self.notify)
        self.assertEqual(len(self.sent), 1)
        self.assertIn(f"(all of it: {dispatch_state.record_path(self.cfg.state_dir, rec)})", self.sent[0])
        self.assertNotIn("y" * 301, self.sent[0])
        self.assertEqual(rec["note"], note)


def setUpModule():
    dispatch_fakes.unguarded()


if __name__ == "__main__":
    unittest.main()
