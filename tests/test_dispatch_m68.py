"""`dispatch m68`: the sample, the hand steps by source and the unattended share, from fake records, a fake hub and a log file."""

import clean_env  # noqa: F401  # isort: skip
import argparse
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_hub, dispatch_m68, dispatch_state  # noqa: E402
from tasks.dispatch_config import DispatchError  # noqa: E402
from tests.dispatch_fakes import FakeHub, completed, make_config, raw_pull  # noqa: E402

SINCE = "2026-12-20T18:19:00-06:00"
T0 = datetime.fromisoformat(SINCE)
NOW = T0 + timedelta(days=5)
DEAD = lambda pid: False  # noqa: E731


def at(hours: float) -> str:
    return (T0 + timedelta(hours=hours)).isoformat(timespec="seconds")


def rec(item: str, rnd: int = 0, hour: float = 1.0, state: str = "merged", kind: str = "task", text: str = "", **kw) -> dict:
    r = dispatch_state.new_record(item, kind, text or f"text of {item}", "sonnet", "high", False, None, rnd)
    r.update(started=at(hour), ended=at(hour + 0.5), state=state)
    r.update(kw)
    return r


def commit(char: str, hour: float):
    return char * 40, at(hour)


class Basics(unittest.TestCase):
    def test_the_cutoff_is_a_commit_time_or_an_iso_time_and_nothing_else(self):
        asked = []

        def git(argv, **kw):
            asked.append(argv)
            return completed(SINCE + "\n") if argv[-1] == "cc5d704" else completed("", 128, "bad")

        self.assertEqual(dispatch_m68.cutoff("cc5d704", REPO_ROOT, git), T0)
        self.assertEqual(asked[0][:3], ["git", "-C", str(REPO_ROOT)])
        self.assertEqual(dispatch_m68.cutoff("2026-12-20T18:19:00-06:00", REPO_ROOT, git), T0)
        self.assertEqual(dispatch_m68.cutoff("20261220", REPO_ROOT, git).date().isoformat(), "2026-12-20")
        with self.assertRaises(DispatchError):
            dispatch_m68.cutoff("deadbeef", REPO_ROOT, git)

    def test_a_log_kind_is_named_by_its_word(self):
        table = {"slug re-tag": "slug re-tag", "Slug retag": "slug re-tag", "manual fix": "fix", "dispatch resume": "resume",
                 "dropped": "drop", "answered": "answer", "pushed to dispatch/x": "push", "manual arm": "arm",
                 "hand-armed": "arm", "restart": "restart", "": "unknown"}
        for said, kind in table.items():
            with self.subTest(said=said):
                self.assertEqual(dispatch_m68.canon(said), kind)

    def test_the_ship_line_is_a_whole_count_of_the_target(self):
        for target, line in ((20, 14), (10, 7), (7, 5), (3, 3)):
            self.assertEqual(dispatch_m68.need(target), line)
        table = [(14, 0, 20, "met"), (13, 0, 20, "missed"), (10, 4, 20, "undecided"), (10, 3, 20, "missed"), (4, 0, 7, "missed"), (5, 0, 7, "met")]
        for done, still, target, said in table:
            with self.subTest(done=done, still=still, target=target):
                self.assertEqual(dispatch_m68.verdict(done, still, target), said)

    def test_one_step_seen_by_two_sources_is_one_step_and_two_by_one_source_are_two(self):
        steps = []
        for source, kind in (("records", "fix"), ("log", "fix"), ("log", "fix"), ("records", "resume"), ("records", "resume")):
            dispatch_m68.add(steps, dispatch_m68.Step("x", kind, [source], source))
        self.assertEqual([(s.kind, s.sources) for s in steps],
                         [("fix", ["records", "log"]), ("fix", ["log"]), ("resume", ["records"]), ("resume", ["records"])])

    def test_the_hub_reads_a_pull_requests_commits_and_a_bad_answer_is_a_hub_error(self):
        answer = json.dumps({"commits": [{"oid": "a" * 40, "committedDate": "2026-12-21T19:05:24Z", "authors": []}]})
        run = mock.Mock(return_value=completed(answer))
        self.assertEqual(dispatch_hub.Hub("o/demo", run=run).commits(9), [("a" * 40, "2026-12-21T19:05:24Z")])
        self.assertEqual(run.call_args.args[0], ["gh", "pr", "view", "9", "--repo", "o/demo", "--json", "commits"])
        for bad in ("[]", "not json", '{"commits": [{}]}'):
            with self.subTest(bad=bad), self.assertRaises(dispatch_hub.HubError):
                dispatch_hub.Hub("o/demo", run=mock.Mock(return_value=completed(bad))).commits(9)


class Sampling(unittest.TestCase):
    def pick(self, hours, now=NOW):
        records = [rec(f"i{n}", hour=h) for n, h in enumerate(hours)]
        sample = dispatch_m68.pick(dispatch_m68.groups_of(records), T0, now)
        return [int(i[1:]) for i in sample.items], sample.target

    def test_the_first_twenty_after_the_cutoff_or_every_job_in_fourteen_days(self):
        cases = [
            ("more than twenty: the first twenty, an earlier job left out", [-3, *range(1, 26)], NOW, list(range(1, 21)), 20),
            ("fewer than twenty with the window open: the target stays twenty", [1, 2, 3], NOW, [0, 1, 2], 20),
            ("the window closed: only jobs started inside it, the target is their count", [1, 2, 24 * 15], T0 + timedelta(days=20), [0, 1], 2),
            ("a job after the window still counts when twenty start", [*range(1, 20), 24 * 15], T0 + timedelta(days=20), list(range(20)), 20),
        ]
        for name, hours, now, want, target in cases:
            with self.subTest(name):
                self.assertEqual(self.pick(hours, now), (want, target))

    def test_a_running_record_whose_runner_is_gone_reads_as_lost_and_nothing_is_written(self):
        run = rec("a", state="running", runner_pid=4242)
        self.assertEqual(dispatch_m68.state_of(run, DEAD), "lost")
        self.assertEqual(dispatch_m68.state_of(run, lambda pid: True), "running")
        self.assertEqual(dispatch_m68.state_of(rec("a", state="blocked", runner_pid=4242), DEAD), "blocked")


class Steps(unittest.TestCase):
    def test_each_record_field_names_its_step_and_the_dispatchers_own_retries_name_none(self):
        table = [
            ("a clean merged task", {}, []),
            ("a fix round the dispatcher started", {"kind": "fix"}, []),
            ("a fix round a person started past fix_rounds", {"kind": "fix", "owner_note": "", "only": [], "extra_round": True}, ["fix"]),
            ("the dispatcher's fresh retry", {"retry": "fresh"}, []),
            ("the dispatcher's resumed retry", {"retry": "resume"}, []),
            ("a person's resume", {"retry": "reuse"}, ["resume"]),
            ("a person's answer", {"retry": "reuse", "answer": "yes", "question": "which?"}, ["answer"]),
            ("the round on a lean no one answered", {"retry": "reuse", "answer": "a", "question": "a or b?", "by_lean": True}, []),
            ("a fix round a person's dispatch fix started", {"kind": "fix", "fix_asked": True}, ["fix"]),
            ("a drop", {"state": "dropped", "dropped_why": "obsolete"}, ["drop"]),
            ("an arm by the owner is not an intervention", {"owner_armed": True}, []),
            ("the hold-arm hand check", {"hand_armed": True}, []),
            ("a branch head that is not the job's last push", {"state": "blocked", "note": "moved: the branch head 862e895 is not the job's last push 0746b09"}, ["push"]),
        ]
        for name, fields, want in table:
            with self.subTest(name):
                got = dispatch_m68.record_steps("x", [{**rec("x"), **fields}])
                self.assertEqual([s.kind for s in got], want)
                self.assertTrue(all(s.sources == ["records"] for s in got))

    def test_a_second_item_with_the_same_text_is_a_slug_re_tag(self):
        records = [rec("first", hour=1, text="one text"), rec("second", hour=2, text="one text"), rec("other", hour=3, text="another")]
        got = dispatch_m68.retag_steps(dispatch_m68.groups_of(records))
        self.assertEqual({k: [s.kind for s in v] for k, v in got.items()}, {"second": ["slug re-tag"]})
        self.assertIn("first", got["second"][0].why)

    def test_a_commit_outside_every_round_and_no_recorded_head_is_a_push_and_a_run_of_them_is_one(self):
        rounds = [rec("x", 0, hour=1, head="1" * 40), rec("x", 1, hour=3, head="3" * 40, kind="fix")]
        cases = [
            ("every commit inside a round", [commit("a", 1.2), commit("b", 3.2)], 0),
            ("one between the rounds", [commit("a", 1.2), commit("b", 2.5), commit("c", 3.2)], 1),
            ("a run of two is one push", [commit("a", 1.2), commit("b", 2.5), commit("c", 2.6), commit("d", 3.2)], 1),
            ("separate runs", [commit("a", 0.2), commit("b", 1.2), commit("c", 2.6), commit("d", 3.2), commit("e", 6)], 3),
            ("a recorded head is the job's whatever its date", [commit("1", 2.5), commit("3", 9)], 0),
            ("a minute past a round's end is slack", [commit("a", 1.5 + 30 / 3600)], 0),
            ("an unreadable date is not a push", [("a" * 40, "not a date")], 0),
        ]
        for name, commits, want in cases:
            with self.subTest(name):
                got = dispatch_m68.push_steps("x", rounds, commits, NOW)
                self.assertEqual(len(got), want)
                self.assertTrue(all(s.kind == "push" and s.sources == ["github"] for s in got))

    def test_a_sha_the_dispatcher_recorded_is_its_own_and_one_no_record_names_is_a_push(self):
        for key in ("merged_main", "rescued", "wip", "replayed_from"):
            with self.subTest(key):
                rounds = [rec("x", 0, hour=1, head="1" * 40, **{key: "9" * 40})]
                self.assertEqual(dispatch_m68.push_steps("x", rounds, [commit("9", 6)], NOW), [])
                self.assertEqual(len(dispatch_m68.push_steps("x", rounds, [commit("8", 6)], NOW)), 1)

    def test_a_siblings_round_under_another_pull_request_adds_neither_its_head_nor_its_span(self):
        groups = {"x": [rec("x", 0, hour=1, pr=5, head="1" * 40)],
                  "y": [rec("y", 0, hour=3, pr=5, head="2" * 40), rec("y", 1, hour=6, pr=7, head="3" * 40)]}
        rounds = dispatch_m68.on_pr(groups, "x", 5)
        self.assertEqual([r["head"] for r in rounds], ["1" * 40, "2" * 40])
        self.assertEqual(dispatch_m68.push_steps("x", rounds, [commit("2", 9)], NOW), [])
        self.assertEqual(len(dispatch_m68.push_steps("x", rounds, [commit("3", 9)], NOW)), 1)
        self.assertEqual(len(dispatch_m68.push_steps("x", rounds, [commit("8", 6.2)], NOW)), 1)

    def test_a_siblings_earlier_round_on_another_pull_request_leaves_a_commit_in_its_span_a_push(self):
        groups = {"x": [rec("x", 0, hour=4, pr=5, head="1" * 40)],
                  "y": [rec("y", 0, hour=1, pr=7, head="3" * 40), rec("y", 1, hour=3, head="4" * 40),
                        rec("y", 2, hour=6, pr=5, head="2" * 40)],
                  "z": [rec("z", 0, hour=8, head="5" * 40)]}
        rounds = dispatch_m68.on_pr(groups, "x", 5)
        self.assertEqual([r["head"] for r in rounds], ["1" * 40, "4" * 40, "2" * 40])
        self.assertEqual(len(dispatch_m68.push_steps("x", rounds, [commit("8", 1.2)], NOW)), 1)
        self.assertEqual(dispatch_m68.push_steps("x", rounds, [commit("8", 3.2), commit("9", 6.2)], NOW), [])
        self.assertEqual(len(dispatch_m68.push_steps("x", rounds, [commit("8", 8.2)], NOW)), 1)

    def test_a_round_with_no_end_is_open_to_now(self):
        rounds = [rec("x", 0, hour=1, ended=None, state="running")]
        self.assertEqual(dispatch_m68.push_steps("x", rounds, [commit("a", 40)], NOW), [])


class Streams(unittest.TestCase):
    def test_a_character_a_cp1252_stream_cannot_hold_is_escaped_and_the_command_finishes(self):
        from tasks import __main__ as cli
        raw = io.BytesIO()
        out = io.TextIOWrapper(raw, encoding="cp1252")
        with mock.patch.object(sys, "stdout", out), mock.patch.object(cli.scratch_run, "command", lambda s, a: print("a \u2192 b") or 0):
            self.assertEqual(cli.main(["scratch-run", "x.py"]), 0)
            out.flush()
        self.assertIn(b"a \\u2192 b", raw.getvalue())


class Report(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = make_config(self.root)
        self.log = self.root / "m68.jsonl"
        self.out = []

    def put(self, *records):
        for r in records:
            dispatch_state.write(self.cfg.state_dir, r)

    def go(self, hub, **kw):
        dispatch_m68.report(self.cfg, self.out.append, SINCE, str(self.log), hub, NOW, DEAD, **kw)
        return self.out

    def hub(self):
        hub = FakeHub(*(raw_pull(number=n) for n in (1, 2, 3, 4)))
        hub.commit_lists = {1: [commit("a", 1.2)], 2: [commit("b", 1.2), commit("c", 2.5)], 3: [commit("d", 1.2)], 4: []}
        return hub

    def records(self):
        return [
            rec("old", hour=-9, pr=9),
            rec("clean", hour=1, pr=1),
            rec("pushed", hour=1, pr=2),
            rec("asked", 0, hour=1, state="question", question="which?", pr=3),
            rec("asked", 1, hour=2, retry="reuse", answer="the first", question="which?", pr=3),
            rec("gone", hour=1, pr=4, state="dropped", dropped_why="not needed"),
            rec("open", hour=4, state="draft"),
        ]

    def test_the_report_names_each_step_with_its_sources_and_totals_against_the_ship_line(self):
        self.put(*self.records())
        self.log.write_text("\n".join([
            json.dumps({"utc": "2026-12-22T21:05Z", "item": "pushed", "pr": 2, "kind": "manual push", "by": "havne1", "why": "typo"}),
            json.dumps({"utc": "2026-12-22T21:06Z", "item": None, "pr": 4, "kind": "drop", "by": "havne1", "why": "gone"}),
            json.dumps({"utc": "2026-12-22T21:07Z", "item": "ghost", "pr": None, "kind": "slug re-tag", "by": "havne1", "why": "stale"}),
            "not json", json.dumps({"item": "x"}), ""]), encoding="utf-8")
        said = "\n".join(self.go(self.hub()))
        self.assertIn("5 sampled", said)
        for want in (
            "clean #1 merged unattended",
            "pushed #2 merged with a person: push (github+log: 1 commit no job pushed, from ccccccc; havne1: typo)",
            "asked #3 merged with a person: answer (records: round 1)",
            "gone #4 dropped not merge-ready: drop (records+log: not needed; havne1: gone)",
            "open - draft open",
            "unattended 1 of 20 (5%), ship line 70% (14 of 20): undecided; 15 not started yet",
            "interventions 3 over 3 items: drop 1, answer 1, push 1",
            "found by: records 2, github 1, log 2",
            "blocked 0, lost 0, unverified 0; other not merge-ready: dropped 1; open 1",
            "hand-step log " + str(self.log) + ": 3 lines, 2 step lines on sampled items, 1 outside the sample, 2 unreadable",
            "log, outside the sample: ghost slug re-tag (havne1: stale)",
        ):
            self.assertIn(want, said)
        self.assertNotRegex(said.split("unattended 1 of 20")[0], r"\bold\b")

    def test_batch_members_on_one_pull_request_read_each_others_commits_as_the_jobs_and_a_strangers_as_a_push(self):
        self.put(rec("first", hour=1, pr=5, head="a" * 40), rec("second", hour=3, pr=5, head="b" * 40), rec("alone", hour=5, pr=6))
        hub = FakeHub(raw_pull(number=5), raw_pull(number=6))
        hub.commit_lists = {5: [commit("a", 1.2), commit("b", 3.2)], 6: [commit("e", 3.2)]}
        said = "\n".join(self.go(hub))
        self.assertIn("first #5 merged unattended", said)
        self.assertIn("second #5 merged unattended", said)
        self.assertIn("alone #6 merged with a person: push (github: 1 commit no job pushed, from eeeeeee)", said)
        self.out.clear()
        hub.commit_lists[5].append(commit("c", 8))
        said = "\n".join(self.go(hub))
        self.assertIn("first #5 merged with a person: push (github: 1 commit no job pushed, from ccccccc)", said)
        self.assertIn("second #5 merged with a person: push (github: 1 commit no job pushed, from ccccccc)", said)

    def test_a_missing_log_is_a_line_and_an_unread_pull_request_is_a_note_not_an_error(self):
        self.put(rec("clean", hour=1, pr=1), rec("lost", hour=2, state="running", runner_pid=77, ended=None))
        hub = self.hub()
        hub.down = True
        said = "\n".join(self.go(hub))
        self.assertIn("is missing: steps come from the records and GitHub only", said)
        self.assertIn(f"read 2 records from {dispatch_state.jobs_dir(self.cfg.state_dir)}; jobs started since", said)
        self.assertIn("github unread for clean #1, its pushes unchecked: network down", said)
        self.assertIn("lost - lost not merge-ready", said)
        self.assertIn("clean #1 merged unattended", said)

    def test_a_log_named_by_the_environment_is_read_and_none_given_is_a_line(self):
        self.put(rec("clean", hour=1, pr=1))
        self.log.write_text(json.dumps({"item": "clean", "kind": "fix", "by": "havne1"}), encoding="utf-8")
        with mock.patch.dict(os.environ, {dispatch_m68.LOG_ENV: str(self.log)}):
            said = "\n".join(self.go(self.hub()))
        self.assertIn("clean #1 merged with a person: fix (log: havne1)", said)
        self.out.clear()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(dispatch_m68.LOG_ENV, None)
            dispatch_m68.report(self.cfg, self.out.append, SINCE, None, self.hub(), NOW, DEAD)
        self.assertIn("no hand-step log given (--log or LLMORCH_M68_LOG)", "\n".join(self.out))

    def test_an_arm_is_reported_on_its_own_line_and_never_makes_an_item_attended(self):
        self.put(rec("owned", hour=1, pr=1, state="merge-ready", owner_armed=True), rec("hand", hour=1, pr=3, state="merge-ready"))
        self.log.write_text(json.dumps({"item": "hand", "kind": "manual arm", "by": "havne1", "why": "checked"}), encoding="utf-8")
        said = "\n".join(self.go(self.hub()))
        for want in ("owned #1 merge-ready unattended", "hand #3 merge-ready unattended", "unattended 2 of 20 (10%)",
                     "interventions 0 over 0 items: none",
                     "arms, not counted under M-68: 2: owned (records: armed by the owner); hand (log: havne1: checked)"):
            self.assertIn(want, said)

    def test_a_report_job_has_no_pull_request_and_is_outside_the_sample(self):
        self.put(rec("a", pr=1), rec("rep", state="reported", report=True))
        said = "\n".join(self.go(self.hub()))
        self.assertIn("a #1 merged", said)
        self.assertNotIn("rep", said)

    def test_no_records_says_where_it_looked(self):
        said = "\n".join(self.go(self.hub()))
        self.assertIn(f"read 0 records from {dispatch_state.jobs_dir(self.cfg.state_dir)}", said)
        self.assertIn("no job records there: run from the checkout whose records folder holds them", said)

    def test_a_fault_the_dispatcher_recovered_from_is_counted_and_the_records_stay_untouched(self):
        self.put(rec("a", 0, state="failed", fault="failed", pr=1), rec("a", 1, hour=2, retry="fresh", state="merge-ready", pr=1))
        before = {p: p.read_bytes() for p in (self.cfg.state_dir / "jobs").glob("*.json")}
        said = "\n".join(self.go(self.hub()))
        self.assertIn("a #1 merge-ready unattended", said)
        self.assertIn("recovered by the dispatcher (a fault, then merge-ready, no person): 1", said)
        self.assertEqual(before, {p: p.read_bytes() for p in (self.cfg.state_dir / "jobs").glob("*.json")})

    def test_the_command_runs_the_report_with_the_sample_defaults(self):
        parser = argparse.ArgumentParser()
        dispatch.add_parser(parser.add_subparsers())
        args = parser.parse_args(["dispatch", "m68", "--project", "demo"])
        self.assertEqual((args.since, args.log), (dispatch_m68.SINCE, None))
        with mock.patch("tasks.dispatch_config.load", return_value=self.cfg), mock.patch.dict(os.environ), \
                mock.patch("tasks.dispatch_m68.report") as report:
            self.assertEqual(dispatch.command(args, say=self.out.append), 0)
        self.assertEqual(report.call_args.args[:4], (self.cfg, self.out.append, dispatch_m68.SINCE, None))


if __name__ == "__main__":
    unittest.main()
