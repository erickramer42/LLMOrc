"""`dispatch nightly`: the jobs a person touched in the last day with their causes, from fake records, a fake hub and a log file."""

import clean_env  # noqa: F401  # isort: skip
import argparse
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tasks import dispatch, dispatch_nightly, dispatch_state  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402

NOW = datetime.fromisoformat("2026-12-23T06:00:00-06:00")


def at(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).isoformat(timespec="seconds")


def rec(item: str, rnd: int = 0, ago: float = 3.0, state: str = "merged", **kw) -> dict:
    r = dispatch_state.new_record(item, "task", f"text of {item}", "sonnet", "high", False, None, rnd)
    r.update(started=at(ago + 0.5), ended=at(ago), state=state)
    r.update(kw)
    return r


class Cause(unittest.TestCase):
    def test_a_cause_reads_state_stop_fault_and_the_first_of_why_note_and_question(self):
        table = [
            ({"state": "stopped", "stop": "person", "stopped_why": "wrong files", "note": "n"}, "stopped, stop person, why wrong files"),
            ({"state": "blocked", "stop": "fix_rounds", "note": "red after 2 fix rounds"}, "blocked, stop fix_rounds, note red after 2 fix rounds"),
            ({"state": "question", "question": "X or Y?\n lean X"}, "question, asked X or Y? lean X"),
            ({"state": "dropped", "dropped_why": "not needed"}, "dropped, why not needed"),
            ({"state": "failed", "fault": "failed", "note": "x" * 400}, "failed, fault failed, note " + "x" * dispatch_nightly.SHORT),
            ({"state": "merged"}, "merged"),
        ]
        for fields, said in table:
            with self.subTest(said=said):
                self.assertEqual(dispatch_nightly.cause({**rec("a"), **fields}), said)


class Report(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = make_config(self.root)
        self.log = self.root / "hand.jsonl"
        self.out = []
        self.sent = []

    def put(self, *records):
        for r in records:
            dispatch_state.write(self.cfg.state_dir, r)

    def commit(self, char: str, ago: float):
        return char * 40, at(ago)

    def go(self, hub=None, log=None, notify=True, **kw):
        send = (lambda key, text: self.sent.append((key, text)) or "noted") if notify else None
        dispatch_nightly.report(self.cfg, self.out.append, send, hub=hub, log=log, now=NOW, **kw)
        return "\n".join(self.out)

    def test_each_touched_job_is_one_line_with_its_steps_and_cause_and_untouched_or_unattended_jobs_are_left_out(self):
        self.put(
            rec("old", ago=60, pr=9, state="dropped", dropped_why="long ago"),
            rec("clean", ago=3, pr=1),
            rec("gone", ago=4, pr=4, state="dropped", dropped_why="not needed"),
            rec("asked", 0, ago=10, state="question", question="which?", pr=3),
            rec("asked", 1, ago=5, retry="reuse", answer="the first", pr=3),
        )
        said = self.go(FakeHub(raw_pull(number=1), raw_pull(number=3), raw_pull(number=4)))
        self.assertIn("dispatch nightly demo, 2026-12-23, last 24 h: 2 jobs a person touched", said)
        self.assertIn("gone #4 drop (records: not needed) | cause: dropped, why not needed", said)
        self.assertIn("asked #3 answer (records: round 1) | cause: merged", said)
        for left in ("old", "clean"):
            self.assertNotIn(left, said)

    def test_a_push_counts_only_commits_made_inside_the_window(self):
        self.put(rec("pushed", ago=30, pr=2, head="h" * 40), rec("pushed", 1, ago=3, pr=2, head="i" * 40))
        hub = FakeHub(raw_pull(number=2))
        hub.commit_lists = {2: [self.commit("a", 70), self.commit("b", 12)]}
        said = self.go(hub)
        self.assertIn("pushed #2 push (github: 1 commit no job pushed, from bbbbbbb) | cause: merged", said)
        self.assertNotIn("aaaaaaa", said)

    def test_batch_members_on_one_pull_request_read_each_others_commits_as_the_jobs_and_a_strangers_as_a_push(self):
        self.put(rec("first", ago=8, pr=5, head="a" * 40), rec("second", ago=3, pr=5, head="b" * 40))
        hub = FakeHub(raw_pull(number=5))
        hub.commit_lists = {5: [self.commit("a", 8.2), self.commit("b", 3.2)]}
        said = self.go(hub)
        self.assertNotIn("first #5", said)
        self.assertNotIn("second #5", said)
        self.out.clear()
        hub.commit_lists[5].append(self.commit("c", 1))
        said = self.go(hub)
        self.assertIn("first #5 push (github: 1 commit no job pushed, from ccccccc)", said)
        self.assertIn("second #5 push (github: 1 commit no job pushed, from ccccccc)", said)

    def test_the_log_adds_steps_by_its_stamp_and_names_a_step_on_an_item_with_no_job_in_the_window(self):
        self.put(rec("hand", ago=3, pr=1), rec("quiet", ago=60, pr=2))
        self.log.write_text("\n".join([
            json.dumps({"utc": "2026-12-23T08:00Z", "item": "hand", "kind": "fix", "by": "havne1", "why": "typo"}),
            json.dumps({"utc": "2026-12-20T08:00Z", "item": "hand", "kind": "drop", "by": "havne1"}),
            json.dumps({"utc": "2026-12-23T09:00Z", "item": "quiet", "kind": "slug re-tag", "by": "havne1"}),
        ]), encoding="utf-8")
        said = self.go(FakeHub(raw_pull(number=1)), log=str(self.log))
        self.assertIn("hand #1 fix (log: havne1: typo) | cause: merged", said)
        self.assertNotIn("drop", said)
        self.assertIn("quiet #2 slug re-tag (log: havne1) | cause: merged", said)

    def test_a_step_with_no_readable_stamp_is_never_repeated_in_a_window(self):
        self.put(rec("hand", ago=3, pr=1))
        self.log.write_text("\n".join([
            json.dumps({"item": "hand", "kind": "fix", "by": "no stamp"}),
            json.dumps({"utc": "yesterday", "item": "hand", "kind": "drop", "by": "bad stamp"}),
        ]), encoding="utf-8")
        hub = FakeHub(raw_pull(number=1))
        hub.commit_lists = {1: [("u" * 40, "not a date"), self.commit("k", 1)]}
        said = self.go(hub, log=str(self.log))
        self.assertIn("hand #1 push (github: 1 commit no job pushed, from kkkkkkk) | cause: merged", said)
        for left in ("no stamp", "bad stamp", "uuuuuuu"):
            self.assertNotIn(left, said)

    def test_a_push_or_log_step_on_a_job_whose_rounds_all_ended_before_the_window_is_listed(self):
        self.put(rec("late", ago=40, pr=1, state="merge-ready"), rec("shut", ago=40, pr=2))
        hub = FakeHub(raw_pull(number=1), raw_pull(number=2))
        hub.commit_lists = {1: [self.commit("p", 2)], 2: [self.commit("q", 2)]}
        self.log.write_text(json.dumps({"utc": "2026-12-23T08:00Z", "item": "shut", "kind": "fix", "by": "havne1"}), encoding="utf-8")
        said = self.go(hub, log=str(self.log))
        self.assertIn("late #1 push (github: 1 commit no job pushed, from ppppppp) | cause: merge-ready", said)
        self.assertIn("shut #2 fix (log: havne1) | cause: merged", said)
        self.assertNotIn("qqqqqqq", said)
        self.assertNotIn("commits 2", hub.calls)

    def test_a_quiet_day_says_so_and_an_unread_pull_request_is_a_note(self):
        self.assertIn("no job a person touched", self.go())
        self.assertEqual(self.sent[0][0], "nightly-demo-2026-12-23")
        self.out.clear()
        self.put(rec("clean", ago=3, pr=1))
        hub = FakeHub(raw_pull(number=1))
        hub.down = True
        self.assertIn("github unread for clean #1, its pushes unchecked: network down", self.go(hub))

    def test_it_is_sent_only_when_asked_and_a_failed_send_is_said(self):
        self.put(rec("gone", ago=4, pr=4, state="dropped", dropped_why="x"))
        said = self.go(notify=False)
        self.assertEqual(self.sent, [])
        self.assertIn("gone #4 drop", said)
        self.out.clear()
        dispatch_nightly.report(self.cfg, self.out.append, lambda key, text: "notify: the line is unsent", now=NOW)
        self.assertIn("notify: the line is unsent", self.out)

    def test_a_stale_line_is_sent_once_until_it_is_gone_and_found_again_and_a_failed_send_is_not_counted_as_sent(self):
        old, new = "roadmap item a: cites merged #5: Title a", "roadmap item b: cites merged #6: Title b"
        calls = [("first", [old], [old]), ("repeat", [old], []), ("one new", [old, new], [new]), ("gone", [], []),
                 ("found again", [old], [old])]
        for name, found, want in calls:
            with self.subTest(name):
                self.sent.clear()
                self.go(stale=found)
                sent = self.sent[0][1]
                self.assertEqual([row for row in sent.splitlines() if row.startswith("roadmap item")], want)
                self.assertEqual("roadmap stale:" in sent, bool(want))
        self.sent.clear()
        dispatch_nightly.report(self.cfg, self.out.append, lambda key, text: "notify: the line is unsent", now=NOW, stale=[new])
        self.go(stale=[new])
        self.assertIn(new, self.sent[0][1])
        self.sent.clear()
        self.go(notify=False, stale=[new, old])
        self.go(stale=None)
        self.assertEqual(dispatch_nightly.sent_before(self.cfg), [new])

    def test_records_stay_untouched(self):
        self.put(rec("gone", ago=4, pr=4, state="dropped", dropped_why="x"))
        before = {p: p.read_bytes() for p in (self.cfg.state_dir / "jobs").glob("*.json")}
        self.go()
        self.assertEqual(before, {p: p.read_bytes() for p in (self.cfg.state_dir / "jobs").glob("*.json")})

    def test_the_command_sends_only_with_send_and_takes_hours(self):
        parser = argparse.ArgumentParser()
        dispatch.add_parser(parser.add_subparsers())
        for argv, hours, sends in ((["dispatch", "nightly", "--project", "demo"], 24, False),
                                   (["dispatch", "nightly", "--project", "demo", "--send", "--hours", "48"], 48, True)):
            args = parser.parse_args(argv)
            with mock.patch("tasks.dispatch_config.load", return_value=self.cfg), mock.patch("tasks.dispatch_nightly.report") as report, \
                    mock.patch("tasks.dispatch.notifier", return_value="notify"):
                self.assertEqual(dispatch.command(args, self.out.append), 0)
            self.assertEqual((report.call_args.args[2], report.call_args.args[3]), ("notify" if sends else None, hours))


if __name__ == "__main__":
    unittest.main()
