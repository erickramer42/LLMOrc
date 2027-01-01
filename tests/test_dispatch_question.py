"""A dispatcher job that ends on a question pauses in its own worktree, reports it, and an answer starts the next round."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_config, dispatch_end, dispatch_job, dispatch_retry, dispatch_run, dispatch_state  # noqa: E402
from tasks.dispatch_job import JobError  # noqa: E402
from tests import dispatch_fakes  # noqa: E402
from tests.dispatch_fakes import FakeClient, FakeHub, completed, make_config, raw_pull  # noqa: E402
from tests.dispatch_fakes import result as result_event  # noqa: E402

HEAD = "a" * 40
ASKED = "Which first, the lock or the queue? lean the lock"


def finished(text):
    return {**result_event(), "result": text}


class Pause(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.calls = []
        self.sent = []

    def git(self, args, **kw):
        self.calls.append(args)
        if "rev-parse" in args:
            return completed(HEAD + "\n")
        if "add" in args:
            Path(args[args.index("add") + 3]).mkdir(parents=True, exist_ok=True)
        return completed()

    def go(self, events, kind="task", dirty=False, pushed=True, opened=True, draft=True, down=False, area=None):
        cfg = make_config(self.root, **({"docs": dispatch_config.Docs(only=("check",))} if area == "docs" else {}))
        hub = FakeHub(raw_pull(draft=draft, branch="dispatch/x" if opened else "dispatch/other"))

        def popen(*a, **k):
            hub.down = down
            return FakeClient(events)
        cfg.repo.mkdir(parents=True, exist_ok=True)
        rec = dispatch_state.new_record("x", kind, "do x", "sonnet", "high", False, area)
        rec["lane"] = "dispatch1"
        if kind == "fix":
            rec["pr"] = 7
        with mock.patch("tasks.dispatch_job.footer", return_value="You are dispatch1.\n\nTask: x"), \
                mock.patch("tasks.dispatch_budget.kill_tree", lambda p: None), \
                mock.patch("tasks.dispatch_job.dirty", return_value=dirty), \
                mock.patch("tasks.dispatch_run._pushed", return_value=HEAD if pushed else None):
            return dispatch_run.run_job(cfg, mock.Mock(profile=None), rec, hub,
                                        lambda key, text: self.sent.append(text) or text, run=self.git,
                                        popen=popen, fill=lambda: None)

    def test_a_job_that_ends_on_a_question_pauses_with_its_work_pushed_and_the_question_reported(self):
        out = self.go([finished(f"Pushed the lock.\nQUESTION: {ASKED}")], opened=False)
        self.assertEqual((out["state"], out["question"], out["note"], out["head"], out["pr"]), ("question", ASKED, ASKED, HEAD, None))
        self.assertTrue(any("lock" in c for c in self.calls))
        self.assertEqual(len(self.sent), 1)
        self.assertIn(f"question: {ASKED}", self.sent[0])
        self.assertIn('dispatch answer x --text "<answer>" --project demo', self.sent[0])

    def test_a_question_with_nothing_pushed_says_where_the_work_is_and_a_dirty_tree_stays_unfinished(self):
        out = self.go([finished(f"QUESTION: {ASKED}")], pushed=False, opened=False)
        self.assertEqual(out["state"], "question")
        self.assertIn("nothing was pushed", out["note"])
        out = self.go([finished(f"QUESTION: {ASKED}")], dirty=True, opened=False)
        self.assertEqual(out["state"], "unfinished")
        self.assertIn(ASKED, out["note"])

    def test_only_a_clean_result_of_a_task_job_counts_as_a_question(self):
        self.assertEqual(self.go([finished("done, no question here")])["state"], "draft")
        self.assertEqual(self.go([finished(f"QUESTION: {ASKED}")], kind="fix")["state"], "draft")
        errored = {**finished(f"QUESTION: {ASKED}"), "is_error": True}
        self.assertNotEqual(self.go([errored], opened=False)["state"], "question")

    def test_a_question_line_after_an_opened_pull_request_does_not_end_the_job_as_a_question(self):
        out = self.go([finished(f"Opened the draft.\nQUESTION: {ASKED}")])
        self.assertEqual((out["state"], out["pr"]), ("draft", 7))
        self.assertEqual(self.sent, ["x #7 draft"])

    def test_a_question_line_is_no_question_when_github_is_down_or_the_pull_request_is_not_a_draft(self):
        for name, kw, state in (("down", {"down": True}, "unverified"), ("not a draft", {"draft": False}, "blocked")):
            with self.subTest(name):
                out = self.go([finished(f"Opened it.\nQUESTION: {ASKED}")], **kw)
                self.assertEqual(out["state"], state)

    def test_only_the_last_line_of_the_final_message_can_be_the_question(self):
        log = self.root / "stream.log"
        events = [{"type": "assistant", "message": {"content": [{"type": "text", "text": "QUESTION: early? lean no"}]}},
                  finished("QUESTION: first? lean a\nmore text\nQUESTION:  second? lean b  \n\n")]
        log.write_text("\n".join(json.dumps(e) for e in events), encoding="utf-8")
        cfg = make_config(self.root)
        self.assertEqual(dispatch_job.asked(cfg, log), "second? lean b")
        log.write_text(json.dumps(finished("QUESTION: first? lean a\nand then more work notes")), encoding="utf-8")
        self.assertIsNone(dispatch_job.asked(cfg, log))
        self.assertIsNone(dispatch_job.asked(cfg, self.root / "missing.log"))

    def test_the_briefs_template_text_is_no_question(self):
        template = "X or Y? lean X"
        for text in (f"QUESTION: {template}", "Pushed.\n\nQUESTION:  x or y?  LEAN x \n"):
            with self.subTest(text=text):
                out = self.go([finished(text)], opened=False)
                self.assertNotEqual(out["state"], "question")
                self.assertIsNone(out.get("question"))
        log = self.root / "stream.log"
        log.write_text(json.dumps(finished(f"QUESTION: {template}")), encoding="utf-8")
        cfg = make_config(self.root)
        self.assertIsNone(dispatch_job.asked(cfg, log))
        block = {"type": "tool_use", "id": "m", "name": "SendMessage", "input": {"to": "lane1", "message": f"QUESTION: {template}"}}
        log.write_text(json.dumps({"type": "assistant", "message": {"content": [block]}}) + "\n" + json.dumps(finished("done")), encoding="utf-8")
        self.assertIsNone(dispatch_job.asked(cfg, log, "lane1"))

    def test_a_question_followed_by_one_closing_line_is_the_question_when_that_line_is_a_blank_gapped_line_or_a_report_of_the_push(self):
        report = "Reported to havne1: dispatch/x@9859defc."
        cases = [("a report line after the question", f"Notes.\n\nQUESTION: {ASKED}\n\n{report}", "question"),
                 ("a docs job", f"QUESTION: {ASKED}\n\n{report}", "question"),
                 ("two lines after the question", f"QUESTION: {ASKED}\n\n{report}\nand more", "blocked"),
                 ("prose in the question's paragraph", f"QUESTION: {ASKED}\nI will wait for the answer.", "blocked"),
                 ("a report on the next line", f"QUESTION: {ASKED}\nReported to llmorc: dispatch/m80-m82-retries-order@9859defc.", "question"),
                 ("a report that names the sha", f"Notes.\nQUESTION: {ASKED}\nPushed at 9859defc1234.", "question"),
                 ("a report that names the branch with its sha", f"QUESTION: {ASKED}\ndispatch/x@9859defc pushed", "question"),
                 ("two lines after the question with no blank", f"QUESTION: {ASKED}\n{report}\nthanks", "blocked"),
                 ("a report, then a blank line and prose", f"QUESTION: {ASKED}\n{report}\n\nthanks", "blocked"),
                 ("a word of hex letters is no sha", f"QUESTION: {ASKED}\nfaceted decade", "blocked"),
                 ("a report that names only the branch", f"QUESTION: {ASKED}\nPushed dispatch/x.", "question"),
                 ("another branch is no report", f"QUESTION: {ASKED}\nPushed dispatch/other.", "blocked"),
                 ("a date in prose is no sha", f"QUESTION: {ASKED}\nI will wait until 20261229.", "blocked"),
                 ("a run number in prose is no sha", f"QUESTION: {ASKED}\nSee run 12345678 for the rest.", "blocked")]
        for name, text, want in cases:
            with self.subTest(name):
                out = self.go([finished(text)], opened=False, area="docs" if name == "a docs job" else None)
                self.assertEqual((out["state"], out.get("question")), (want, ASKED if want == "question" else None))

    def test_a_question_sent_to_report_to_ends_a_job_with_no_pull_request_as_a_question(self):
        def sent(to, text):
            block = {"type": "tool_use", "id": "m", "name": "SendMessage", "input": {"to": to, "message": text}}
            return {"type": "assistant", "message": {"content": [block]}}
        cases = [("lane1", f"Pushed.\nQUESTION: {ASKED}\nthanks", True, "question"),
                 ("lane9", f"QUESTION: {ASKED}", True, "blocked"),
                 ("lane1", "all pushed, no question", True, "blocked"),
                 ("lane1", f"QUESTION: {ASKED}", False, "draft")]
        for to, text, opened, want in cases:
            with self.subTest(to=to, text=text, opened=not opened):
                self.assertEqual(self.go([sent(to, text), finished("done")], opened=not opened)["state"], want)
        out = self.go([sent("lane1", f"QUESTION: {ASKED}"), finished("done")], opened=False)
        self.assertEqual(out["question"], ASKED)

    def test_a_task_brief_tells_the_job_when_to_ask_and_a_resumed_one_carries_the_answer(self):
        self.assertIn("QUESTION: X or Y? lean X", dispatch_job.task_with_land("do x"))
        self.assertIn("only way to ask", dispatch_job.task_with_land("do x"))
        cfg = make_config(self.root)
        rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None, 1)
        rec.update(retry="reuse", question=ASKED, answer="the lock first")
        with mock.patch("tasks.dispatch_job.brief.build", lambda proj, lane, task_file=None, pr=None: Path(task_file).read_text(encoding="utf-8")):
            text = dispatch_job.footer(mock.Mock(), cfg, rec, "dispatch1", self.root)
        self.assertIn(f"A person answered your question ({ASKED}): the lock first", text)
        self.assertNotIn(dispatch_job.RESUMED, text)

    def test_a_fix_brief_carries_no_instruction_to_ask(self):
        cfg = make_config(self.root)
        rec = dispatch_state.new_record("x", "fix", "do x", "sonnet", "high", False, None, 1)
        rec.update(pr=7, owner_note="look at the lock")
        with mock.patch("tasks.dispatch_job.brief.build", return_value="the pr brief") as build:
            text = dispatch_job.footer(mock.Mock(), cfg, rec, "dispatch1", self.root, 7)
        self.assertEqual(text, "the pr brief")
        self.assertEqual(build.call_args.kwargs, {"pr": 7, "only": None, "note": "look at the lock", "deep": mock.ANY})
        self.assertFalse((cfg.state_dir / "tasks").exists())
        self.assertNotIn("QUESTION", dispatch_job.prompt(text))


class Answer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root)
        self.popen = mock.Mock(return_value=mock.Mock(pid=4242))
        self.tree = self.root / "trees" / "dispatch-x-1"
        self.tree.mkdir(parents=True)

    def record(self, state="question", tree=True):
        rec = dispatch_state.new_record("x", "task", "do x", "opus", "medium", False, "core", 1)
        rec.update(state=state, worktree=str(self.tree) if tree else None, lane="dispatch1", question=ASKED, note=ASKED)
        return rec

    def test_an_answer_starts_a_new_round_in_the_same_tree_with_the_answer_in_the_record(self):
        rec = self.record()
        dispatch_state.write(self.cfg.state_dir, rec)
        said = dispatch_retry.answer(self.cfg, "x", "  the lock first  ", [rec], self.popen)
        new = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")
        self.assertEqual((new["round"], new["kind"], new["retry"], new["prev_worktree"], new["state"]),
                         (2, "task", "reuse", str(self.tree), "running"))
        self.assertEqual((new["question"], new["answer"], new["model"], new["effort"]), (ASKED, "the lock first", "opus", "medium"))
        self.assertIn("answered", said)

    def test_a_second_answer_or_resume_on_a_stale_record_list_starts_no_second_runner(self):
        for state, call in (("question", lambda r: dispatch_retry.answer(self.cfg, "x", "yes", r, self.popen)),
                            ("unfinished", lambda r: dispatch_retry.resume(self.cfg, "x", r, self.popen))):
            with self.subTest(state):
                self.popen.reset_mock()
                self.cfg = make_config(self.root / state)
                rec = self.record(state)
                dispatch_state.write(self.cfg.state_dir, rec)
                stale = [dict(rec)]
                call(stale)
                with self.assertRaisesRegex(JobError, "moved to round 2 running meanwhile"):
                    call(stale)
                self.assertEqual(self.popen.call_count, 1)
                self.assertEqual(len(dispatch_state.read_all(self.cfg.state_dir)), 2)
        with self.assertRaisesRegex(JobError, "no record"):
            dispatch_retry.answer(make_config(self.root / "empty"), "x", "yes", [self.record()], self.popen)

    def test_an_answer_needs_a_question_some_text_and_the_tree(self):
        for state in ("draft", "unfinished", "blocked", "merged"):
            with self.subTest(state), self.assertRaises(JobError):
                dispatch_retry.answer(self.cfg, "x", "yes", [self.record(state)], self.popen)
        for text, rec in (("", self.record()), ("   ", self.record()), ("yes", self.record(tree=False))):
            with self.subTest(text=text), self.assertRaises(JobError):
                dispatch_retry.answer(self.cfg, "x", text, [rec], self.popen)
        with self.assertRaises(JobError):
            dispatch_retry.answer(self.cfg, "other", "yes", [self.record()], self.popen)
        self.popen.assert_not_called()
        self.assertEqual(dispatch_state.read_all(self.cfg.state_dir), [])

    def test_an_answer_or_resume_at_a_closed_start_gate_is_kept_on_the_record_for_fill(self):
        for state, call, want in (("question", lambda r: dispatch_retry.answer(self.cfg, "x", " yes ", [r], self.popen), "answer"),
                                  ("unfinished", lambda r: dispatch_retry.resume(self.cfg, "x", [r], self.popen), "resume")):
            with self.subTest(state), mock.patch.object(dispatch_run, "start_gate", return_value="all 2 job slots are in use"):
                rec = self.record(state)
                dispatch_state.write(self.cfg.state_dir, rec)
                said = call(rec)
                self.assertIn(f"{want} kept, it waits: all 2 job slots are in use", said)
                kept = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")
                self.assertEqual((kept["state"], kept["round"], kept["queued"]), (state, 1, {"verb": want, "text": "yes" if want == "answer" else None}))
        self.popen.assert_not_called()

    def fill(self, lines, gate=None, **kw):
        said = []
        with mock.patch("tasks.dispatch.lines_of", return_value=lines), mock.patch("tasks.stop_writes.reason", return_value=None), \
                mock.patch.object(dispatch_run, "start_gate", return_value=gate), \
                mock.patch("tasks.dispatch_state.runner_alive", return_value=True):
            started = dispatch.fill(self.cfg, said.append, popen=self.popen, run=lambda cmd, **k: completed(), free=lambda: 64.0,
                                    notify=kw.pop("notify", lambda key, text: text), **kw)
        return started, said

    def test_fill_gives_the_slot_to_a_kept_answer_before_a_new_item_and_holds_new_items_while_it_waits(self):
        queued = dict(self.record(), queued={"verb": "answer", "text": "the lock first"})
        line = ["- Cache the index [ready: sonnet low slug=cache]"]
        self.cfg = make_config(self.root, max_jobs=1)
        dispatch_state.write(self.cfg.state_dir, queued)
        started, said = self.fill(line, gate="the GPU holds a model")
        self.assertEqual(started, 0)
        self.assertIn("x: its answer waits: the GPU holds a model", "\n".join(said))
        self.popen.assert_not_called()
        started, said = self.fill(line)
        by_item = {r["item"]: r for r in dispatch_state.read_all(self.cfg.state_dir) if r["state"] == "running"}
        self.assertEqual((started, sorted(by_item)), (0, ["x"]))
        self.assertIn("x answered as dispatch1", "\n".join(said))
        self.assertEqual((by_item["x"]["round"], by_item["x"]["answer"], by_item["x"]["question"]), (2, "the lock first", ASKED))
        self.assertEqual(self.popen.call_count, 1)

    def test_a_question_whose_line_did_not_go_out_is_told_on_the_next_fill_once(self):
        sent = []

        def notify(key, text, ok):
            sent.append((key, text))
            return f"noted: {text}" if ok else f"notify: the line for {key} is unsent, pipe closed"
        rec = self.record()
        dispatch_run.notice(self.cfg, rec, lambda key, text: notify(key, text, False))
        self.assertNotIn("told", rec)
        dispatch_state.write(self.cfg.state_dir, rec)
        for _ in range(2):
            self.fill([], notify=lambda key, text: notify(key, text, True))
        self.assertEqual([k for k, _ in sent], ["dispatch:x:1:question"] * 2)
        self.assertIn(f"question: {ASKED}", sent[-1][1])
        self.assertIn('dispatch answer x --text "<answer>" --project demo', sent[-1][1])
        self.assertTrue(dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")["told"])

    def test_a_scheduled_fill_with_a_kept_answer_does_not_return_early(self):
        self.cfg = make_config(self.root, max_jobs=1)
        dispatch_state.write(self.cfg.state_dir, dict(self.record(), queued={"verb": "answer", "text": "go"}))
        with mock.patch("tasks.dispatch.lines_of", return_value=[]):
            self.assertTrue(dispatch.slot_free(self.cfg))
        dispatch_state.write(self.cfg.state_dir, dict(self.record(), queued=None))
        with mock.patch("tasks.dispatch.lines_of", return_value=[]):
            self.assertFalse(dispatch.slot_free(self.cfg))

    def test_status_offers_the_answer_command_and_a_person_s_answer_is_counted(self):
        dispatch_state.write(self.cfg.state_dir, self.record())
        lines = []
        dispatch.status(self.cfg, lines.append)
        self.assertIn(f"; why: {ASKED}; restart: python -m tasks dispatch answer x --text \"<answer>\" --project demo", lines[0])
        answered = dict(self.record("draft"), answer="the lock first", round=2)
        self.assertIn("answered by a person 1", dispatch_state.counts([self.record(), answered]))
        self.assertIn("answered by a person 0", dispatch_state.counts([self.record()]))

    def test_a_question_is_left_to_a_person_by_a_pull_request_event_and_can_be_dropped(self):
        rec = dict(self.record(), pr=7)
        dispatch_state.write(self.cfg.state_dir, rec)
        said = []
        self.assertEqual(dispatch.handle_pull(self.cfg, 7, said.append, hub=FakeHub(raw_pull(7, draft=True)), notify=lambda k, t: t), 0)
        self.assertIn("a person or the retry decides", said[0])
        self.assertEqual(dispatch_end.report(dict(rec, tokens=1, cost=0.1, wall_min=1.0, head=HEAD), self.cfg).splitlines()[3], f"question: {ASKED}")
        dispatch_state.write(self.cfg.state_dir, self.record())
        out = []
        dispatch.dispatch_drop.drop(self.cfg, "x", "not needed", out.append, None)
        self.assertEqual(dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")["state"], "dropped")
        self.assertIn("stays locked", out[-1])

    def test_a_dropped_job_s_pull_request_names_the_retry_state_and_each_next_command(self):
        for extra, state in (({}, "none"), ({"retry": "fresh"}, "used"), ({"queued": {"verb": "answer", "text": "go"}}, "queued")):
            dispatch_state.write(self.cfg.state_dir, dict(self.record("dropped"), pr=7, **extra))
            said = []
            dispatch.handle_pull(self.cfg, 7, said.append, hub=FakeHub(raw_pull(7, draft=True)), notify=lambda k, t: t)
            self.assertIn(f"retry {state}; next: `dispatch requeue x --why <text> --project demo`", said[0])
            self.assertIn("gh pr close 7", said[0])
            self.assertIn("fix by hand on dispatch/x", said[0])


def setUpModule():
    dispatch_fakes.unguarded()


if __name__ == "__main__":
    unittest.main()
