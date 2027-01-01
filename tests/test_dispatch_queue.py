"""The dispatcher's config, tag grammar, queue order and holds, prompt, command line and state files."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from plugin.hooks import deny_rules  # noqa: E402
from tasks import (  # noqa: E402
    dispatch_config,
    dispatch_job,
    dispatch_queue,
    dispatch_resume,
    dispatch_retry,
    dispatch_run,
    dispatch_state,
    pool_live,
)
from tasks.dispatch_env import Files  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

GOOD = [
    ("- Cache the index [ready: sonnet high]", "cache-the-index", "sonnet", "high", False, None),
    ("- [ready: opus xhigh safety area=core slug=big] Rework the core. Design intent: keep it small", "big", "opus", "xhigh", True, "core"),
    ("- Fix a flaky test in the long suite today [ready: sonnet-5-5 medium]", "fix-a-flaky-test-in-the", "sonnet-5-5", "medium", False, None),
]
BAD = [
    ("- no tag at all", None),
    ("- one [ready: sonnet]", "model alias and an effort"),
    ("- one [ready: gpt high]", "unknown model 'gpt'"),
    ("- one [ready: sonnet huge]", "unknown effort 'huge'"),
    ("- one [ready: sonnet high safety safety]", "cannot read 'safety'"),
    ("- one [ready: sonnet high report report]", "cannot read 'report'"),
    ("- one [ready: sonnet high report safety] Design intent: x", "cannot be a safety line"),
    ("- one [ready: sonnet high area=A!]", "cannot read 'area=A!'"),
    ("- one [ready: sonnet high] [ready: opus low]", "exactly one"),
    ("- one [ready sonnet high]", "exactly one"),
]


def rec(item, state="running", pr=None, area=None, pid=1):
    return {"item": item, "state": state, "pr": pr, "area": area, "runner_pid": pid, "round": 0}


class TagGrammar(unittest.TestCase):
    def test_good_tags_read_into_items(self):
        for line, ident, model, effort, safety, area in GOOD:
            with self.subTest(line=line):
                item, problem = dispatch_queue.parse_line(1, line)
                self.assertIsNone(problem)
                self.assertEqual((item.id, item.model, item.effort, item.safety, item.area),
                                 (ident, model, effort, safety, area))
                self.assertNotIn("[ready", item.text)

    def test_the_stored_intent_leaves_out_the_model_and_effort_words_that_trail_it(self):
        rows = (("bare words", "keep the gate closed. opus high", "keep the gate closed."),
                ("labelled", "keep the gate closed, it guards data model: sonnet, effort=low", "keep the gate closed, it guards data"),
                ("comma", "keep the gate closed, sonnet max", "keep the gate closed"),
                ("effort first", "keep the gate closed, high effort, opus model", "keep the gate closed"),
                ("effort word alone", "keep the bar high", "keep the bar high"),
                ("model word alone", "keep the gate closed for opus", "keep the gate closed for opus"),
                ("words inside", "an opus high run stays valid, keep it so", "an opus high run stays valid, keep it so"))
        for name, intent, want in rows:
            with self.subTest(name):
                item, problem = dispatch_queue.parse_line(1, f"- Rework x. Design intent: {intent} [ready: opus high safety]")
                self.assertIsNone(problem)
                self.assertEqual(item.intent, want)
                item, problem = dispatch_queue.tagged(1, "x", f"Rework x. Design intent: {intent}", "opus high safety")
                self.assertEqual(item.intent, want)
                self.assertEqual(dispatch_state.new_record("x", "task", "t", "opus", "high", True, None, intent=intent)["intent"], want)

    def test_a_report_tag_makes_a_report_item_and_no_other_item_is_one(self):
        item, problem = dispatch_queue.parse_line(1, "- Print the release commands [ready: sonnet high report area=rel]")
        self.assertIsNone(problem)
        self.assertEqual((item.report, item.area), (True, "rel"))
        self.assertFalse(dispatch_queue.parse_line(1, "- Do it [ready: sonnet high]")[0].report)

    def test_bad_tags_name_the_line_and_the_fix(self):
        for line, why in BAD:
            with self.subTest(line=line):
                item, problem = dispatch_queue.parse_line(4, line)
                self.assertIsNone(item)
                if why is None:
                    self.assertIsNone(problem)
                else:
                    self.assertEqual(problem.line, 4)
                    self.assertIn(why, problem.fix)

    def test_order_is_the_files_and_a_repeated_id_is_refused(self):
        lines = ["- b [ready: sonnet low]", "- a [ready: sonnet low]", "- b [ready: sonnet low]",
                 "- c [ready: sonnet low slug=b]"]
        items, problems = dispatch_queue.parse(lines)
        self.assertEqual([i.id for i in items], ["b", "a"])
        self.assertEqual([p.line for p in problems], [3, 4])
        self.assertIn("slug=<word>", problems[0].fix)


class Holds(unittest.TestCase):
    def setUp(self):
        self.items, _ = dispatch_queue.parse([
            "- one [ready: sonnet low area=x]", "- two [ready: sonnet low area=x]", "- three [ready: sonnet low]",
            "- four [ready: sonnet low]"])

    def blockers(self, records, **kw):
        args = dict(max_jobs=3, max_open=4, free_gb=None, min_free_gb=0.0)
        args.update(kw)
        entries, have = dispatch_queue.plan(self.items, records, **args)
        return {e.item.id: e.blocker for e in entries}, have

    def test_an_item_with_a_record_is_never_queued_twice(self):
        got, have = self.blockers([rec("one", state="merged")])
        self.assertNotIn("one", got)
        self.assertEqual(have, ["one"])

    def test_the_same_area_is_held_while_running_or_open_and_within_the_fill(self):
        got, _ = self.blockers([])
        self.assertIsNone(got["one"])
        self.assertIn("area x", got["two"])
        got, _ = self.blockers([rec("old", state="armed", pr=3, area="x", pid=None)])
        self.assertIn("area x", got["one"])
        got, _ = self.blockers([rec("old", state="merged", pr=3, area="x")])
        self.assertIsNone(got["one"])

    def test_per_area_lets_that_many_jobs_of_an_area_run_or_stay_open(self):
        items, _ = dispatch_queue.parse([f"- {n} [ready: sonnet low area=x]" for n in "abc"])
        old = "area x has a job running or an open pull request"
        many = "area x has {} jobs running or open pull requests (per_area {})".format
        open1, open2 = rec("p", state="armed", pr=3, area="x", pid=None), rec("q", state="draft", pr=4, area="x", pid=None)
        cases = [(1, [], dict(a=None, b=old, c=old)),
                 (2, [], dict(a=None, b=None, c=many(2, 2))),
                 (2, [open1], dict(a=None, b=many(2, 2), c=many(2, 2))),
                 (2, [open1, open2], dict(a=many(2, 2), b=many(2, 2), c=many(2, 2))),
                 (3, [open1], dict(a=None, b=None, c=many(3, 3)))]
        for per_area, records, want in cases:
            with self.subTest(per_area=per_area, open=len(records)):
                entries, _ = dispatch_queue.plan(items, records, 9, 9, per_area=per_area)
                self.assertEqual({e.item.id: e.blocker for e in entries}, want)

    def test_per_area_as_a_mapping_gives_one_area_its_own_number(self):
        items, _ = dispatch_queue.parse([f"- {n} [ready: sonnet low area={a}]" for n, a in (("a", "x"), ("b", "x"), ("c", "x"), ("d", "y"), ("e", "y"))])
        old = "area {} has a job running or an open pull request".format
        many = "area x has {} jobs running or open pull requests (per_area {})".format
        open1 = rec("p", state="armed", pr=3, area="x", pid=None)
        cases = [({"default": 1, "x": 2}, [], dict(a=None, b=None, c=many(2, 2), d=None, e=old("y"))),
                 ({"default": 1, "x": 2}, [open1], dict(a=None, b=many(2, 2), c=many(2, 2), d=None, e=old("y"))),
                 ({"default": 2}, [], dict(a=None, b=None, c=many(2, 2), d=None, e=None)),
                 ({"x": 2}, [], dict(a=None, b=None, c=many(2, 2), d=None, e=old("y"))),
                 ({"default": 2, "x": 1}, [], dict(a=None, b=old("x"), c=old("x"), d=None, e=None))]
        for per_area, records, want in cases:
            with self.subTest(per_area=per_area, open=len(records)):
                entries, _ = dispatch_queue.plan(items, records, 9, 9, per_area=per_area)
                self.assertEqual({e.item.id: e.blocker for e in entries}, want)

    def test_a_second_job_of_an_area_starts_beside_its_batch_when_per_area_has_room(self):
        items, _ = dispatch_queue.parse([f"- {n} [ready: sonnet low area=core]" for n in "abc"])
        wait = "area core: batch core-1 has a job running or gets its pull request at the next fill"
        batched = dict(rec("p", area="core"), batch="core-1")
        cases = [(1, {"default": 1, "core": 2}, dict(a=(None, None), b=(wait, None), c=(wait, None))),
                 (3, {"default": 1, "core": 2}, dict(a=(None, "core-2"), b=(wait, None), c=(wait, None))),
                 (3, {"default": 1, "core": 3}, dict(a=(None, "core-2"), b=(None, "core-3"), c=(wait, None))),
                 (3, {"default": 1}, dict(a=(wait, None), b=(wait, None), c=(wait, None))),
                 (3, 1, dict(a=(wait, None), b=(wait, None), c=(wait, None)))]
        for batch_max, per_area, want in cases:
            with self.subTest(batch_max=batch_max, per_area=per_area):
                entries, _ = dispatch_queue.plan(items, [batched], 9, 12, batch_max=batch_max, per_area=per_area)
                self.assertEqual({e.item.id: (e.blocker, e.batch) for e in entries}, want)

    def test_a_job_waiting_on_an_answer_holds_its_area_and_its_open_pull_request_slot(self):
        got, _ = self.blockers([rec("old", state="question", area="x", pid=None)])
        self.assertIn("area x", got["one"])
        got, _ = self.blockers([rec("r1", state="question", pr=1, pid=None), rec("r2", state="draft", pr=2)], max_open=2)
        self.assertIn("max_open 2", got["three"])

    def test_an_answered_round_no_longer_holds_its_area(self):
        old = dict(rec("old", state="question", area="x", pid=None), round=0)
        new = dict(rec("old", state="merged", pr=4, area="x"), round=1)
        got, _ = self.blockers([old, new])
        self.assertIsNone(got["one"])
        got, _ = self.blockers([old, dict(new, state="running")])
        self.assertIn("area x", got["one"])

    def test_slots_open_prs_and_memory(self):
        got, _ = self.blockers([rec("r1"), rec("r2")], live=lambda r: True)
        self.assertIsNone(got["one"])
        self.assertIn("job slots", got["three"])
        got, _ = self.blockers([rec("r1", state="draft", pr=1), rec("r2", state="armed", pr=2)], max_open=2)
        self.assertIn("max_open 2", got["one"])
        got, _ = self.blockers([], free_gb=3.0, min_free_gb=8.0)
        self.assertIn("min_free_gb", got["one"])

    def test_a_report_line_starts_with_every_job_slot_and_open_slot_taken_but_not_under_memory_or_quiet_hours(self):
        items, _ = dispatch_queue.parse(["- print it [ready: sonnet high report]", "- two [ready: sonnet low]",
                                         "- three [ready: sonnet low report]"])
        full = [rec("r1"), rec("r2", state="draft", pr=2)]
        running_report = dict(rec("rep"), report=True)
        cases = [("every slot taken", full, {}, None),
                 ("a running report job takes no slot", [running_report], {}, None),
                 ("memory", full, dict(free_gb=3.0, min_free_gb=8.0), "min_free_gb"),
                 ("quiet hours", full, dict(machine="inside quiet hours 23:00-04:00: no job starts"), "quiet hours")]
        for what, records, kw, why in cases:
            with self.subTest(what):
                entries, _ = dispatch_queue.plan(items, records, **{"max_jobs": 1, "max_open": 1, "live": lambda r: True, **kw})
                got = {e.item.id: e.blocker for e in entries}
                for report in ("print-it", "three"):
                    if why is None:
                        self.assertIsNone(got[report])
                    else:
                        self.assertIn(why, got[report])
                if what == "a running report job takes no slot":
                    self.assertIsNone(got["two"])
                elif why is None:
                    self.assertIn("job slots", got["two"])
        live = lambda r: True  # noqa: E731
        self.assertEqual(dispatch_state.slots_taken([rec("r1"), running_report, rec("u", state="unreadable")], live), 2)

    def test_a_report_jobs_later_round_passes_the_job_slot_check_with_every_slot_taken(self):
        """A resume, a kept answer and an answer or resume by hand of a report job go through the start gate, which counted
        max_jobs against them though the first start through plan did not."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        real = dispatch_run.start_gate

        def gate(cfg, records, free=None, machine=None, job=None):
            return real(cfg, records, lambda: None, lambda c: None, **({"job": job} if job is not None else {}))

        def resume(cfg, job, said):
            return dispatch_resume.resume_all(cfg, None, [rec("r1"), job], None, said.append, free=lambda: None,
                                              machine=lambda c: None)

        def queued(cfg, job, said):
            dispatch_retry.start_queued(cfg, [rec("r1"), job], said.append, None, None, lambda: None, lambda c: None)

        def by_hand(cfg, job, said):
            for r in (rec("r1"), job):
                dispatch_state.write(cfg.state_dir, r)
            said.append(dispatch_retry._new_round(cfg, job, None, "note", "answer", answer="yes"))

        kept = str(root / "kept")
        Path(kept).mkdir()
        rows = [("a resume of a lost job", dict(state="lost", fault="lost"), resume),
                ("a kept answer", dict(state="question", question="which?", worktree=kept,
                                       queued={"verb": "answer", "text": "yes"}), queued),
                ("an answer by hand", dict(state="question", question="which?", worktree=kept), by_hand)]
        for what, fields, call in rows:
            for report in (True, False):
                with self.subTest(what, report=report), \
                        mock.patch.object(dispatch_run, "start_gate", gate), \
                        mock.patch("tasks.dispatch_run.stop_writes.reason", return_value=None), \
                        mock.patch.object(dispatch_state, "live", lambda r: r["state"] == "running"), \
                        mock.patch.object(dispatch_resume, "refusal", return_value=""), \
                        mock.patch.object(dispatch_resume, "resume_one", return_value="started"), \
                        mock.patch.object(dispatch_retry, "_round", return_value="started"):
                    cfg = make_config(root / f"{what}-{report}", max_jobs=1)
                    said = []
                    call(cfg, dict(rec("rep"), report=report, **fields), said)
                    self.assertEqual(any("job slots are in use" in line for line in said), not report, said)
                    self.assertEqual("started" in said, report, said)

    def test_a_running_record_with_a_dead_runner_holds_no_slot(self):
        entries, _ = dispatch_queue.plan(self.items, [rec("r1"), rec("r2")], 2, 4, live=lambda r: False)
        self.assertIsNone(entries[0].blocker)


class Prompt(unittest.TestCase):
    def test_the_silent_rule_is_first_with_or_without_the_briefs_own(self):
        own = "Silent terminal: say nothing.\n\nTask: x"
        self.assertEqual(dispatch_job.prompt(own), f"{own}\n\n{dispatch_job.FOREGROUND}\n\n{dispatch_job.TOOL_RULES}")
        other = "You are dispatch1.\n\nTask: x"
        out = dispatch_job.prompt(other)
        self.assertTrue(out.startswith(dispatch_job.SILENT))
        self.assertIn(other, out)
        self.assertTrue(out.endswith(dispatch_job.TOOL_RULES))

    def test_the_foreground_rule_says_the_verify_queue_wait_is_not_budgeted_is_not_polled_and_a_cut_verdict_is_read(self):
        for part in ("queue wait does not count toward your wall or tool-call budget", "never poll it with sleep",
                     "`agent_tools precheck --last`, which runs no check"):
            self.assertIn(part, dispatch_job.FOREGROUND)

    def test_the_tool_rules_the_state_folder_and_an_avoided_call_follow_the_brief(self):
        text = dispatch_job.prompt("Task: x", (("HAVNE_STATE_DIR", "/s/state"),), "Bash find / -name a")
        for part in ("heredoc", "sed -i", "cmake", "commit the fix first", "second worktree", "never git checkout", "/s/state", "$HAVNE_STATE_DIR", "find / -name a"):
            with self.subTest(part=part):
                self.assertIn(part, text)
        plain = dispatch_job.prompt("Task: x")
        self.assertNotIn("state folder", plain)
        self.assertNotIn("hung past", plain)

    def test_each_denied_class_has_a_line_naming_the_allowed_way(self):
        text = dispatch_job.prompt("Task: x")
        lines = {dispatch_job.RULE_EDIT: ("Edit tool", "python heredoc"),
                 dispatch_job.RULE_REPORT: ("SendMessage", "WebFetch", "final message is the report"),
                 dispatch_job.RULE_GIT_C: ("git -C <your worktree>", "cd chain"),
                 dispatch_job.RULE_BRANCH: ("git push -u origin HEAD", "branch this job started on"),
                 dispatch_job.RULE_NO_VERIFY: ("--no-verify", "fix what the hook refused")}
        for line, parts in lines.items():
            with self.subTest(line=line):
                self.assertIn(line, text)
                for part in parts:
                    self.assertIn(part, line)

    def test_the_havne_brief_verifies_through_the_command_its_deny_rules_let_through(self):
        profiles = Path(__file__).resolve().parent.parent / "profiles" / "havne"
        template = "\n".join(json.loads((profiles / "lanes.json").read_text(encoding="utf-8"))["template"])
        rules = deny_rules.load_rules(profiles / "coordination-deny.json")
        named = re.search(r"Verify with (bash scripts/\S+ --changed)", template)
        self.assertIsNotNone(named, "the Havne brief names no verify command")
        ids = lambda c: [r.id for r in deny_rules.hits(rules, {"tool_name": "Bash", "tool_input": {"command": c}})]  # noqa: E731
        self.assertEqual(ids(named.group(1)), [])
        self.assertIn("verify-and-ctest", ids("scripts/verify.sh --changed"))

    def test_the_task_ends_with_the_draft_stop_line(self):
        self.assertTrue(dispatch_job.task_with_land("do it").endswith(dispatch_job.LAND))

    def test_a_report_task_ends_with_the_report_line_and_has_no_question_or_draft_line(self):
        out = dispatch_job.task_with_land("print it", report=True, note="gate note")
        self.assertEqual(out, f"print it\n\ngate note\n\n{dispatch_job.REPORT_LAND}")
        self.assertNotIn(dispatch_job.ASK, out)

    def test_the_task_note_is_in_the_brief_only_until_its_time(self):
        until = datetime(2026, 12, 25, 2, 0).astimezone()
        cfg = make_config(Path("."), task_note=("changed-only gate", until))
        self.assertEqual(dispatch_job.gate_note(cfg, until - timedelta(minutes=1)), "changed-only gate")
        self.assertEqual(dispatch_job.gate_note(cfg, until), "")
        self.assertEqual(dispatch_job.gate_note(make_config(Path(".")), until), "")
        with tempfile.TemporaryDirectory() as tmp:
            cfg = cfg._replace(state_dir=Path(tmp))
            rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None)
            for now, shown in ((until - timedelta(hours=1), True), (until + timedelta(hours=1), False)):
                with mock.patch("tasks.dispatch_job.brief.build", return_value="brief") as build:
                    dispatch_job.footer(None, cfg, rec, "dispatch1", Path(tmp), now=now)
                    text = Path(build.call_args.kwargs["task_file"]).read_text(encoding="utf-8")
                self.assertEqual("changed-only gate" in text, shown)
            with mock.patch("tasks.dispatch_job.brief.build", return_value="brief") as build:
                dispatch_job.footer(None, cfg, {**rec, "owner_note": "mine"}, "dispatch1", Path(tmp), pr=7, now=until - timedelta(hours=1))
            self.assertEqual(build.call_args.kwargs["note"], "mine\n\nchanged-only gate")


class CommandLine(unittest.TestCase):
    def test_argv_and_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_config(Path(tmp), allowed_tools=("Read", "Bash(git:*)"), budgets=(("max_cost_usd", 3.0),))
            files = Files(Path(tmp) / "s.json", Path(tmp) / ".mcp.json", Path(tmp) / "d.json")
            cfg = cfg._replace(mcp_flag="--mcp-config")
            argv = dispatch_job.argv(cfg, {"model": "sonnet", "effort": "high"}, files)
            self.assertEqual(argv[:2], ["agent", "-p"])
            for pair in (("--model", "sonnet"), ("--effort", "high"), ("--output-format", "stream-json"),
                         ("--permission-mode", "dontAsk"), ("--max-budget-usd", "3"), ("--settings", str(files.settings)),
                         ("--mcp-config", str(files.mcp))):
                self.assertEqual(argv[argv.index(pair[0]) + 1], pair[1])
            self.assertIn("Bash(gh pr merge:*)", argv[argv.index("--disallowed-tools"):])
            self.assertIn("Bash(gh pr ready:*)", argv)
            self.assertNotIn("Bash(git push:*)", argv)
            reported = dispatch_job.argv(cfg, {"model": "sonnet", "effort": "high", "report": True}, files)
            for tool in ("Bash(git push:*)", "Bash(git tag:*)", "Bash(gh pr create:*)"):
                self.assertIn(tool, reported)
            env = dispatch_job.env(cfg, "dispatch3", files, {"A": "1"})
            self.assertEqual((env["DEMO_ROLE"], env[dispatch_job.DENY_ENV]), ("dispatch3", str(files.deny)))

    def test_usage_reads_the_result_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "s.log"
            log.write_text("not json\n" + json.dumps({"type": "result", "total_cost_usd": 1.5, "usage": {
                "input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 100}}) + "\n", encoding="utf-8")
            cfg = make_config(Path(tmp))
            self.assertEqual(dispatch_job.usage(cfg, log), (15, 100, 1.5, True))
            log.write_text("{}\n", encoding="utf-8")
            self.assertEqual(dispatch_job.usage(cfg, log), (0, 0, 0.0, False))


class State(unittest.TestCase):
    def test_records_round_trip_and_a_dead_runner_becomes_lost(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            first = dispatch_state.new_record("a", "task", "t", "sonnet", "low", False, None)
            first["runner_pid"] = 11
            second = dispatch_state.new_record("b", "task", "t", "sonnet", "low", False, None)
            second["runner_pid"] = 22
            for r in (first, second):
                dispatch_state.write(state, r)
            records = dispatch_state.read_all(state)
            lost = dispatch_state.reap_lost(make_config(state, state_dir=state), records, alive=lambda pid: pid == 22)
            self.assertEqual([r["item"] for r in lost], ["a"])
            self.assertEqual({r["item"]: r["state"] for r in dispatch_state.read_all(state)},
                             {"a": "lost", "b": "running"})
            self.assertEqual(list((state / "jobs").glob("*.tmp")), [])

    def test_a_running_record_with_no_runner_pid_is_lost_only_past_the_grace(self):
        hour_ago = (datetime.now().astimezone() - timedelta(hours=1)).isoformat(timespec="seconds")
        for name, started, state in (("an hour ago", hour_ago, "lost"), ("now", dispatch_state.stamp(), "running"),
                                     ("unreadable", "not a time", "lost")):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                rec = dict(dispatch_state.new_record("a", "task", "t", "sonnet", "low", False, None), started=started)
                dispatch_state.write(Path(tmp), rec)
                lost = dispatch_state.reap_lost(make_config(Path(tmp), state_dir=Path(tmp)), dispatch_state.read_all(Path(tmp)), alive=lambda pid: True)
                self.assertEqual([r["state"] for r in dispatch_state.read_all(Path(tmp))], [state])
                self.assertEqual(len(lost), state == "lost")

    def test_a_start_lock_no_handle_holds_is_taken_and_a_held_one_times_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "start.lock").write_text("99", encoding="utf-8")
            with dispatch_state.start_lock(state):
                if os.name != "nt":
                    self.assertEqual((state / "start.lock").read_bytes(), str(os.getpid()).encode())
                outcome = self.second_start(state)
            self.assertEqual(((state / "start.lock").read_bytes(), outcome), (b"", "timeout"))

    def test_an_empty_start_lock_another_handle_holds_is_not_taken_within_the_wait(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with open(state / "start.lock", "a+b") as held:
                pool_live.flock(held, True)
                outcome = self.second_start(state)
                pool_live.flock(held, False)
            self.assertEqual(outcome, "timeout")

    @staticmethod
    def second_start(state: Path) -> str | None:
        """What a start from another handle meets: `timeout`, `taken`, or None while it has not finished in 5 s."""
        found = []

        def start():
            try:
                with dispatch_state.start_lock(state, wait_s=0.2):
                    found.append("taken")
            except TimeoutError:
                found.append("timeout")

        runner = threading.Thread(target=start, daemon=True)
        runner.start()
        runner.join(5)
        return found[0] if found else None


class ConfigBlock(unittest.TestCase):
    def test_refusals_name_the_fix(self):
        proj = mock.Mock(github="o/p", coordination=None)
        proj.name = "p"
        base = Path(".")
        ok = {"client": "c", "settings_flag": "--s", "worktree_root": "w"}
        for entry, why in (({}, "dispatch takes client, settings_flag"),
                           ({**ok, "settings_flag": "settings"}, "dispatch.settings_flag"),
                           ({**ok, "mcp_flag": "mcp"}, "dispatch.mcp_flag"),
                           ({**ok, "client": "two words"}, "dispatch.client"),
                           ({**ok, "max_jobs": 0}, "dispatch.max_jobs"),
                           ({**ok, "round_cap": 0}, "dispatch.round_cap takes a whole number, 1 or more (default 3)"),
                           ({**ok, "red_past_cap": "yes"}, "dispatch.red_past_cap takes true"),
                           ({**ok, "extra": 1}, "dispatch takes"),
                           ({**ok, "budgets": {"bogus": 1}}, "dispatch.budgets"),
                           ({**ok, "lane_name": "Bad Name"}, "dispatch.lane_name"),
                           ({**ok, "tools": []}, "dispatch.tools takes"),
                           ({**ok, "tools": ["Bash(git:*)"]}, "dispatch.tools takes"),
                           ({**ok, "allowed_tools": ["Read", "Bash(git:*)"], "tools": ["Read"]},
                            "dispatch.tools leaves out Bash, which allowed_tools names")):
            with self.subTest(entry=entry), self.assertRaises(dispatch_config.DispatchError) as ctx:
                dispatch_config.parse(entry, proj, base, Path("rec"))
            self.assertIn(why, str(ctx.exception))
        cfg = dispatch_config.parse(ok, proj, base, Path("rec"))
        self.assertEqual((cfg.max_jobs, cfg.fix_rounds, cfg.round_cap, cfg.max_open, cfg.lane_name, cfg.mcp_flag, cfg.coordinated),
                         (2, 2, 3, 4, "dispatch", None, False))
        self.assertEqual(dispatch_config.parse({**ok, "round_cap": 5}, proj, base, Path("rec")).round_cap, 5)
        self.assertEqual((cfg.red_past_cap, dispatch_config.parse({**ok, "red_past_cap": True}, proj, base, Path("rec")).red_past_cap),
                         (False, True))

    def test_a_job_loads_the_named_tools_else_the_core_and_allowed_ones_and_always_the_helpers(self):
        proj = mock.Mock(github="o/p", coordination=None)
        proj.name = "p"
        ok = {"client": "c", "settings_flag": "--s", "worktree_root": "w"}
        for extra, tools in (({}, ("Read", "Edit", "Write", "Glob", "Grep", "Bash", "TaskStop", "ToolSearch")),
                             ({"allowed_tools": ["Read", "Bash(git:*)", "Bash", "mcp__llmorch__x", "WebSearch"]},
                              ("Read", "Edit", "Write", "Glob", "Grep", "Bash", "WebSearch", "TaskStop", "ToolSearch")),
                             ({"allowed_tools": ["Bash(git:*)", "Edit", "Write"]},
                              ("Read", "Edit", "Write", "Glob", "Grep", "Bash", "TaskStop", "ToolSearch")),
                             ({"allowed_tools": ["Bash(git:*)"], "tools": ["Bash", "Skill", "Bash"]},
                              ("Bash", "Skill", "TaskStop", "ToolSearch")),
                             ({"tools": ["Bash", "ToolSearch"]}, ("Bash", "ToolSearch", "TaskStop"))):
            with self.subTest(extra=extra):
                self.assertEqual(dispatch_config.parse({**ok, **extra}, proj, Path("."), Path("rec")).job_tools(), tools)


if __name__ == "__main__":
    unittest.main()
