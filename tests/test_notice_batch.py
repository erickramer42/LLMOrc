"""The notify batch (ADR-0191): each notice kind sent, held or dropped, the held lines sent with the next decision or alone at the time limit, kept across a restart, and two senders at once."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_notify, notice_hold, notice_level, pr_actions, pr_notify  # noqa: E402
from tasks.notice_level import HELD, KEPT, SENT  # noqa: E402

INBOX = "C:/inbox/coord.json"
LANE = "C:/inbox/lane1.json"
START = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
MERGED = "merged: #571 at f335dc55"
DRAFT = "item-a #5 draft"
DONE = "item-a\ndispatch/item-a@1234567\npull request #5\ndone: nothing left\n3 tokens, $0.10, 4 min\nnext: drop its roadmap line"
QUESTION = "hostile-plugin-1223 #577 question: which fixture?"
CLEAN = {"need": "answer the COMMENT: fix what it names and push", "clean": True}
CLEAN_LINE = ("#552 638cb572 | answer the COMMENT: fix what it names and push | posted: COMMENT at 638cb572710f; "
              "dispatch #552: nothing to do")
WAIT_LINE = ("#577 19b94786 | wait for the fix round's push, or settle the confirmed blocker | skipped: no pool read: fix round 1 "
             "runs; the read waits for its push; dispatch #577: its job is still running")
KINDS = (
    ("question", QUESTION, None, SENT, SENT),
    ("failure", "CI 50543357098 dev@d42a162f8f3e: red (failure): core (3.13)", None, SENT, SENT),
    ("failure", "item-a lost: its runner died; the worktree and branch are kept", None, SENT, SENT),
    ("failure", "item-a not started, stale: its file is gone", None, SENT, SENT),
    ("failure", "item-a #5 draft: no cold read at 1234567 after 30 min (no read)", None, SENT, SENT),
    ("failure", "merged: #571 at f335dc55, its checks failed", None, SENT, SENT),
    ("decision", "#551 6333cc99 | merge-ready: approved and green | posted: APPROVE at 6333cc99d5f0", None, SENT, SENT),
    ("decision", "item-a #5 ready, check it", None, SENT, SENT),
    ("push", "CI 49972277769 dev@404922d66b7c: green", None, SENT, SENT),
    ("push", "CI 51532286289 dispatch/safety-x@22fcc296141c: green", None, SENT, SENT),
    ("unclassified", "item-a #5 held: safety: the tag says safety and the files say none; never armed", None, SENT, SENT),
    ("unclassified", "item-a #5 landed after a long wait", None, SENT, SENT),
    ("drafted", DRAFT, None, HELD, HELD),
    ("drafted", "batch b1 #7 draft: a, b", None, HELD, HELD),
    ("drafted", "item-a #5 draft: waits on the owner", None, SENT, SENT),
    ("drafted", "batch b1 #7 draft: a, b; waits on the owner", None, SENT, SENT),
    ("merged", MERGED, None, HELD, HELD),
    ("merged", "merged #108 fix(mcp): refuse a non-review id by someone", None, HELD, HELD),
    ("round-done", DONE, None, HELD, HELD),
    ("failure", DONE + "\nit was stopped", None, SENT, SENT),
    ("clean-comment", CLEAN_LINE, CLEAN, HELD, KEPT),
    ("unclassified", CLEAN_LINE, {**CLEAN, "clean": False}, SENT, SENT),
    ("fix-round-wait", WAIT_LINE, None, SENT, KEPT),
)


def frames(data: bytes) -> list:
    """The texts one write carried, in order."""
    return [json.loads(x)["message"]["content"] for x in data.decode("utf-8").splitlines() if '"type":"user"' in x]


class Table(unittest.TestCase):
    def test_each_notice_kind_is_sent_held_or_dropped(self):
        got = [(text[:40], low, *notice_level.decide(text, [], INBOX, item, low, True)[:2])
               for _, text, item, _, _ in KINDS for low in (False, True)]
        want = [(text[:40], low, kind, verdict) for kind, text, _, alone, beside in KINDS
                for low, verdict in ((False, alone), (True, beside))]
        self.assertEqual(got, want)

    def test_without_the_batch_nothing_is_held(self):
        for _, text, item, _, _ in KINDS:
            with self.subTest(text=text[:40]):
                self.assertNotEqual(notice_level.decide(text, [], INBOX, item, False, False)[1], HELD)
                self.assertNotEqual(notice_level.decide(text, [], INBOX, item, True, False)[1], HELD)

    def test_a_failure_or_a_question_added_to_a_held_kind_is_sent(self):
        for text in (MERGED, DRAFT, DONE, "item-a #5 draft"):
            for extra in (" checks failed", " red (failure)", " blocked", "; next: dispatch answer x", " a person decides"):
                with self.subTest(text=text[:30], extra=extra):
                    self.assertEqual(notice_level.decide(text + extra, [], INBOX, None, True, True)[1], SENT)

    def test_a_repeat_is_held_beside_level_all_and_dropped_beside_low(self):
        marks = notice_level.decide("item-a #571 merged: x", [], INBOX, None, True, True)[2]
        self.assertTrue(marks)
        self.assertEqual(notice_level.decide(MERGED, marks, INBOX, None, False, True)[:2], ("merged-repeat", HELD))
        self.assertEqual(notice_level.decide(MERGED, marks, INBOX, None, True, True)[:2], ("merged-repeat", KEPT))

    def test_the_time_limit_is_a_whole_number_of_minutes_above_zero(self):
        for entry, want in ((None, None), ({}, None), ({"batch_min": 30}, 30), ({"batch_min": 1}, 1), ({"batch_min": 0}, None),
                            ({"batch_min": -5}, None), ({"batch_min": "30"}, None), ({"batch_min": 2.5}, None),
                            ({"batch_min": True}, None), ({"level": "low"}, None), ({"level": "low", "batch_min": 20}, 20)):
            with self.subTest(entry=entry):
                self.assertEqual(notice_level.batch_min(entry), want)

    def test_batch_now_lists_the_kinds_of_holds_and_ignores_the_rest(self):
        for entry, want in ((None, ()), ({}, ()), ({"batch_now": ["merged"]}, ("merged",)), ({"batch_now": []}, ()),
                            ({"batch_now": ["merged", "round-done", "merged"]}, ("merged", "round-done")),
                            ({"batch_now": ["merged", "bogus"]}, ("merged",)), ({"batch_now": ["bogus"]}, ()),
                            ({"batch_now": "merged"}, ()), ({"batch_now": {"merged": 1}}, ()), ({"batch_now": None}, ()),
                            ({"batch_now": [["merged"]]}, ()), ({"batch_now": ["merged", 5]}, ()), ({"batch_now": ["question"]}, ())):
            with self.subTest(entry=entry):
                self.assertEqual(notice_level.batch_now(entry), want)

    def test_a_kind_in_batch_now_is_sent_and_any_other_is_still_held(self):
        for text, now, low, want in ((MERGED, ("merged",), False, SENT), (MERGED, (), False, HELD), (DRAFT, ("merged",), False, HELD),
                                     (DRAFT, ("drafted",), False, SENT), (DONE, ("merged",), False, HELD),
                                     ("item-a #5 draft: waits on the owner", ("merged",), False, SENT)):
            with self.subTest(text=text[:30], now=now):
                self.assertEqual(notice_level.decide(text, [], INBOX, None, low, True, now)[1], want)
        marks = notice_level.decide("item-a #571 merged: x", [], INBOX, None, True, True, ("merged",))[2]
        self.assertEqual(notice_level.decide(MERGED, marks, INBOX, None, True, True, ("merged",))[:2], ("merged-repeat", KEPT))


class Wired(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.board = SimpleNamespace(projects_file=str(self.tmp / "projects.json"), dir=self.tmp / "records" / "board")
        self.writes = []
        self.now = START
        self.down = set()
        self.slow = 0.0
        self.closed, self.alive = set(), set()
        for patch in (mock.patch.object(pr_notify, "read_inbox", side_effect=self.read_inbox),
                      mock.patch.object(pr_notify, "send", side_effect=self.send),
                      mock.patch.object(pr_notify.pipe_inbox, "pipe_alive", side_effect=lambda a: a in self.alive),
                      mock.patch.object(notice_hold, "now", side_effect=lambda: self.now)):
            patch.start()
            self.addCleanup(patch.stop)
        self.config(batch_min=30)

    def config(self, **entry):
        notify = {"inbox_file": INBOX, **entry}
        Path(self.board.projects_file).write_text(json.dumps({"projects": {"demo": {"notify": notify}}}), encoding="utf-8")

    def read_inbox(self, where):
        name = Path(where).as_posix()
        return (None, f"no inbox file at {name}") if name in self.down else ({"socket": name, "token": "t"}, "")

    def send(self, address, data):
        time.sleep(self.slow)
        if address in self.closed:
            raise BrokenPipeError(address)
        self.writes.append((address, frames(data)))

    def note(self, key, text, to=INBOX):
        return pr_notify.note(self.board, "demo", key, text, to=lambda b, p: Path(to))

    def held(self):
        return [e["text"] for e in notice_hold.read(pr_notify.held_path(self.board, "demo"))]

    def kept_log(self):
        where = pr_notify.kept_log(self.board, "demo")
        return where.read_text(encoding="utf-8") if where.is_file() else ""

    def texts(self, to=INBOX):
        return [t for address, lines in self.writes if address == to for t in lines]

    def test_a_line_that_can_wait_is_held_in_the_file_and_the_kept_log_not_sent(self):
        said = self.note("m", MERGED)
        self.assertEqual(said, f"held: {MERGED} (notice batch: merged)")
        self.assertEqual((self.writes, self.held()), ([], [MERGED]))
        self.assertIn(f"held (merged) [m]: {MERGED}", self.kept_log())
        self.assertEqual(self.note("m", MERGED), "")
        self.assertEqual(self.held(), [MERGED])

    def test_held_lines_go_oldest_first_each_once_with_the_next_line_that_needs_a_decision(self):
        for key, text in (("m", MERGED), ("d", DRAFT), ("r", DONE)):
            self.note(key, text)
            self.now += timedelta(minutes=5)
        self.assertEqual(self.writes, [])
        self.assertEqual(self.note("q", QUESTION)[:6], "noted:")
        self.assertEqual(self.writes, [(INBOX, [MERGED, DRAFT, DONE, QUESTION])])
        self.assertEqual(self.held(), [])
        self.assertEqual(self.kept_log().count("released ("), 3)
        self.assertEqual(self.note("q2", QUESTION + " again")[:6], "noted:")
        self.assertEqual(self.writes[-1], (INBOX, [QUESTION + " again"]))

    def test_the_oldest_line_that_waited_the_time_limit_goes_alone_and_once(self):
        self.note("m", MERGED)
        self.now += timedelta(minutes=29, seconds=59)
        self.assertEqual(pr_notify.release(self.board, "demo"), [])
        self.assertEqual(self.writes, [])
        self.now += timedelta(seconds=1)
        self.assertEqual(pr_notify.release(self.board, "demo"), [f"noted: {MERGED}"])
        self.assertEqual(self.writes, [(INBOX, [MERGED])])
        self.assertEqual((pr_notify.release(self.board, "demo"), self.held()), ([], []))
        self.assertEqual(len(self.writes), 1)

    def test_the_time_limit_is_the_oldest_lines_not_the_newest(self):
        self.note("m", MERGED)
        self.now += timedelta(minutes=20)
        self.note("d", DRAFT)
        self.now += timedelta(minutes=10)
        pr_notify.release(self.board, "demo")
        self.assertEqual(self.writes, [(INBOX, [MERGED, DRAFT])])

    def test_a_line_held_after_the_limit_goes_out_with_the_lines_that_waited_it(self):
        self.note("m", MERGED)
        self.now += timedelta(minutes=31)
        self.assertTrue(self.note("d", DRAFT).startswith("held:"))
        self.assertEqual((self.writes, self.held()), ([(INBOX, [MERGED, DRAFT])], []))

    def test_a_line_sent_after_the_limit_takes_the_held_lines_in_the_one_write(self):
        self.note("m", MERGED)
        self.now += timedelta(minutes=31)
        self.assertEqual(self.note("q", QUESTION)[:6], "noted:")
        self.assertEqual(self.writes, [(INBOX, [MERGED, QUESTION])])

    def test_held_lines_wait_in_the_file_across_a_restart_of_the_sender(self):
        self.note("m", MERGED)
        self.note("d", DRAFT)
        saved = json.loads(pr_notify.held_path(self.board, "demo").read_text(encoding="utf-8"))
        self.assertEqual([e["text"] for e in saved["held"]], [MERGED, DRAFT])
        again = SimpleNamespace(projects_file=self.board.projects_file, dir=self.board.dir)
        self.now += timedelta(minutes=45)
        self.assertEqual(len(pr_notify.release(again, "demo")), 2)
        self.assertEqual(self.writes, [(INBOX, [MERGED, DRAFT])])

    def test_lines_held_for_one_inbox_never_go_to_another(self):
        self.note("m", MERGED, to=LANE)
        self.note("d", DRAFT)
        self.note("q", QUESTION)
        self.assertEqual(self.writes, [(INBOX, [DRAFT, QUESTION])])
        self.assertEqual(self.held(), [MERGED])
        self.now += timedelta(minutes=30)
        pr_notify.release(self.board, "demo")
        self.assertEqual(self.writes[-1], (LANE, [MERGED]))

    def test_the_pass_line_of_a_note_carries_the_lines_sent_alone_or_why_they_were_not(self):
        none = lambda b, p: None  # noqa: E731
        for n, (name, down, call, want) in enumerate((
                ("another inbox's line", (), lambda: self.note("q", QUESTION, to=LANE), [f"noted: {QUESTION}", f"noted: {MERGED}"]),
                ("a call with no inbox", (), lambda: pr_notify.note(self.board, "demo", "x", "x", to=none), [f"noted: {MERGED}"]),
                ("an inbox that is down", (INBOX,), lambda: self.note("q2", QUESTION, to=LANE),
                 [f"noted: {QUESTION}", "notify: 1 held lines unsent, no inbox file at C:/inbox/coord.json"]))):
            with self.subTest(name):
                self.down.clear()
                self.note(f"m{n}", MERGED)
                self.down.update(down)
                self.now += timedelta(minutes=31)
                self.assertEqual(call().split("; "), want)
                self.down.clear()
                pr_notify.release(self.board, "demo")
        self.assertEqual(self.held(), [])

    def test_a_send_that_fails_keeps_every_held_line_and_the_next_send_has_them(self):
        self.note("m", MERGED)
        self.down.add(INBOX)
        self.assertIn("is unsent", self.note("q", QUESTION))
        self.now += timedelta(minutes=40)
        self.assertTrue(pr_notify.release(self.board, "demo")[0].startswith("notify: 1 held lines unsent"))
        self.assertEqual((self.held(), self.writes), ([MERGED], []))
        self.down.clear()
        self.assertEqual(self.note("q", QUESTION)[:6], "noted:")
        self.assertEqual(self.writes, [(INBOX, [MERGED, QUESTION])])

    def test_a_due_group_whose_pipe_is_closed_goes_once_to_the_project_inbox_and_one_neither_takes_stays_held(self):
        cases = (("the lane's pipe closed, the project inbox answers", {LANE}, set(), [(INBOX, [MERGED])], []),
                 ("both pipes closed", {LANE, INBOX}, set(), [], [MERGED]),
                 ("the lane's pipe live but not taking the write", {LANE}, {LANE}, [], [MERGED]))
        for n, (name, closed, alive, writes, held) in enumerate(cases):
            with self.subTest(name):
                notice_hold.write(pr_notify.held_path(self.board, "demo"), [])
                self.writes.clear()
                self.closed, self.alive = set(closed), set(alive)
                self.note(f"m{n}", MERGED, to=LANE)
                self.now += timedelta(minutes=31)
                said = pr_notify.release(self.board, "demo")
                self.assertEqual((self.writes, self.held()), (writes, held))
                self.assertEqual(said[0].startswith("noted:"), bool(writes), said)
                pr_notify.release(self.board, "demo")
                self.assertEqual(self.writes, writes)

    def test_without_batch_min_every_line_is_sent_at_once_as_before(self):
        for entry in ({}, {"batch_min": 0}, {"batch_min": "30"}, {"level": "low"}):
            self.config(**entry)
            self.writes.clear()
            self.assertTrue(self.note(f"m{entry}", MERGED).startswith("noted:"))
            self.assertEqual(self.writes, [(INBOX, [MERGED])])
        self.assertFalse(pr_notify.held_path(self.board, "demo").exists())
        self.assertEqual(pr_notify.release(self.board, "demo"), [])

    def test_beside_level_low_a_dropped_line_stays_dropped_and_a_merged_line_is_held_once(self):
        self.config(level="low", batch_min=30)
        self.assertTrue(self.note("w", WAIT_LINE).startswith("kept:"))
        self.assertTrue(self.note("m", "a #571 merged: x").startswith("held:"))
        self.assertTrue(self.note("m2", MERGED).startswith("kept:"))
        self.assertEqual(self.held(), ["a #571 merged: x"])
        self.assertEqual(self.note("q", QUESTION)[:6], "noted:")
        self.assertEqual(self.writes, [(INBOX, ["a #571 merged: x", QUESTION])])

    def test_a_merged_line_in_batch_now_goes_out_at_once_with_the_lines_held_for_its_inbox(self):
        self.config(batch_min=30, batch_now=["merged"])
        self.assertTrue(self.note("d", DRAFT).startswith("held:"))
        self.assertTrue(self.note("m", MERGED).startswith("noted:"))
        self.assertEqual((self.writes, self.held()), ([(INBOX, [DRAFT, MERGED])], []))
        self.assertTrue(self.note("d2", "item-b #6 draft").startswith("held:"))
        self.assertEqual(self.held(), ["item-b #6 draft"])

    def test_a_bad_batch_now_holds_a_merged_line_as_without_it(self):
        for now in ("merged", ["bogus"], {"merged": 1}, [5], None):
            with self.subTest(now=now):
                self.config(batch_min=30, batch_now=now)
                self.writes.clear()
                self.assertTrue(self.note(f"m{now}", MERGED).startswith("held:"))
                self.assertEqual(self.writes, [])

    def test_batch_now_beside_low_still_drops_a_merged_repeat_and_sends_the_first(self):
        self.config(level="low", batch_min=30, batch_now=["merged"])
        self.assertTrue(self.note("m", "a #571 merged: x").startswith("noted:"))
        self.assertTrue(self.note("m2", MERGED).startswith("kept:"))
        self.assertEqual(self.writes, [(INBOX, ["a #571 merged: x"])])

    def test_batch_now_at_level_all_sends_the_first_merged_line_and_holds_a_repeat_under_another_key(self):
        self.config(batch_min=30, batch_now=["merged"])
        self.assertTrue(self.note("webhook:571", MERGED).startswith("noted:"))
        self.assertTrue(self.note("pr-watch:571", MERGED).startswith("held:"))
        self.assertEqual((self.writes, self.held()), ([(INBOX, [MERGED])], [MERGED]))

    def test_the_action_list_sends_a_kind_in_batch_now_at_once(self):
        self.config(batch_min=30, batch_now=["clean-comment"])
        clean = self.item(552, "answer the COMMENT: fix what it names and push", "posted: COMMENT at 00000228aaaa; dispatch #552: nothing to do",
                          clean=True)
        lines, why = pr_notify.notify(self.board, "demo", {"items": [clean]})
        self.assertEqual(([x.split(" ")[0] for x in lines], why, len(self.writes), self.held()), (["notified:"], None, 1, []))

    def test_the_dispatcher_notifier_holds_and_does_not_fall_back_to_the_project_inbox(self):
        cfg = SimpleNamespace(project="demo", report_to=None)
        send = dispatch_notify.notifier(cfg, self.board, home=self.tmp)
        self.assertTrue(send("dispatch:a:5:draft", DRAFT).startswith("held:"))
        self.assertEqual(self.writes, [])
        self.assertEqual(send("dispatch:a:5:question", QUESTION)[:6], "noted:")
        self.assertEqual(self.writes, [(INBOX, [DRAFT, QUESTION])])

    def item(self, pr, need, state, **more):
        return {"what": "pull", "pr": pr, "head": f"{pr:08x}aaaaaaaa", "move": pr_actions.AUTHOR, "need": need, "state": state, **more}

    def test_the_action_list_holds_what_can_wait_and_sends_it_with_the_item_that_needs_a_decision(self):
        clean = self.item(552, "answer the COMMENT: fix what it names and push", "posted: COMMENT at 00000228aaaa; dispatch #552: nothing to do",
                          clean=True)
        failed = self.item(551, "fix the failed checks and push", "checks failed: ci-fast=failure")
        lines, why = pr_notify.notify(self.board, "demo", {"items": [clean]})
        self.assertEqual((why, self.writes, [x.split(" ")[0] for x in lines]), (None, [], ["held:"]))
        again, _ = pr_notify.notify(self.board, "demo", {"items": [clean]})
        self.assertEqual((again, len(self.held())), ([], 1))
        lines, why = pr_notify.notify(self.board, "demo", {"items": [clean, failed]})
        self.assertIsNone(why)
        self.assertEqual([x.split(" ")[0] for x in lines], ["notified:"])
        self.assertEqual(len(self.writes), 1)
        self.assertEqual([t.split(" | ")[0] for t in self.writes[0][1]], ["#552 00000228", "#551 00000227"])
        self.assertEqual(self.held(), [])
        self.assertEqual(pr_notify.notify(self.board, "demo", {"items": [clean, failed]}), ([], None))
        self.assertEqual(len(self.writes), 1)

    def test_the_action_list_sends_held_lines_alone_once_the_limit_passes(self):
        clean = self.item(552, "answer the COMMENT: fix what it names and push", "posted: COMMENT at 00000228aaaa; dispatch #552: nothing to do",
                          clean=True)
        pr_notify.notify(self.board, "demo", {"items": [clean]})
        self.now += timedelta(minutes=31)
        lines, _ = pr_notify.notify(self.board, "demo", {"items": [clean]})
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("noted: #552"))
        self.assertEqual(len(self.writes), 1)

    def test_two_senders_at_once_lose_no_held_line_and_send_none_twice(self):
        self.slow = 0.03
        lines = {}
        for n in range(4):
            lines.update({f"k{n}-merged": f"merged: #{600 + n} at f335dc55", f"k{n}-draft": f"item-{n} #{n + 1} draft",
                          f"k{n}-done": DONE.replace("item-a", f"item-{n}"), f"k{n}-question": f"item-q{n} #{n} question: why?"})
        keys = list(lines)
        gate = threading.Barrier(2)
        errors = []

        def sender(mine):
            try:
                gate.wait(timeout=10)
                for k in mine:
                    self.note(k, lines[k])
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=sender, args=(keys[i::2],)) for i in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        self.assertEqual(errors, [])
        self.now += timedelta(minutes=31)
        pr_notify.release(self.board, "demo")
        sent = self.texts()
        self.assertEqual(sorted(sent), sorted(lines.values()))
        self.assertEqual(self.held(), [])
        self.assertEqual(sorted(k for k in json.loads(pr_notify.noted_path(self.board, "demo").read_text(encoding="utf-8"))["sent"]
                                if k in lines), sorted(lines))

    def test_two_senders_releasing_the_same_due_lines_send_each_once(self):
        self.slow = 0.1
        for key, text in (("m", MERGED), ("d", DRAFT)):
            self.note(key, text)
        self.now += timedelta(minutes=31)
        gate, got = threading.Barrier(2), []

        def release():
            gate.wait(timeout=10)
            got.append(pr_notify.release(self.board, "demo"))

        threads = [threading.Thread(target=release) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        self.assertEqual(self.writes, [(INBOX, [MERGED, DRAFT])])
        self.assertEqual(sorted(len(x) for x in got), [0, 2])

    def test_a_lock_that_stays_held_leaves_the_line_unsent_and_the_held_lines_in_place(self):
        self.note("m", MERGED)
        with mock.patch.object(notice_hold, "LOCK_WAIT_S", 0.2), notice_hold.locked(pr_notify.lock_path(self.board, "demo")):
            said = []
            worker = threading.Thread(target=lambda: said.append(self.note("q", QUESTION)))
            worker.start()
            worker.join(timeout=30)
        self.assertTrue(said[0].startswith("notify: the line for q is unsent"), said)
        self.assertEqual((self.held(), self.writes), ([MERGED], []))


if __name__ == "__main__":
    unittest.main()
