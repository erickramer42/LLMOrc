"""Deeper fix rounds and the budget pause: a job told once near its wall or token budget ends on a RESUME line its continued round starts from, a job with a pull request stopped at such a budget is continued once, a later fix round steps up the project's model list, and a lost job's note says where its stream ended."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import hashlib
import json
import sys
import time
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import brief_pr  # noqa: E402
from plugin.hooks import deny_rules  # noqa: E402
from tasks import (  # noqa: E402
    dispatch,
    dispatch_budget,
    dispatch_cap,
    dispatch_cause,
    dispatch_config,
    dispatch_drop,
    dispatch_end,
    dispatch_job,
    dispatch_late,
    dispatch_mark,
    dispatch_pause,
    dispatch_preread,
    dispatch_retry,
    dispatch_run,
    dispatch_state,
)
from tasks.board import Board  # noqa: E402
from tests import dispatch_fakes  # noqa: E402
from tests.dispatch_fakes import FakeClient, FakeHub, assistant, completed, make_config, raw_pull, result  # noqa: E402
from tests.test_dispatch_owns import Base, job  # noqa: E402

HEAD = "a" * 40
MIN = 60.0
LEFT = "write the test for b"
COST_PRICES = (("sonnet", (("output", 10000.0),)),)
REFUSED = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "c1", "is_error": True,
                                                    "content": "denied: " + dispatch_pause.TOLD.format(kind="tokens")}]}}
PLAIN = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "c0", "content": "ok"}]}}


def ended(text: str) -> dict:
    return {**result(), "result": text}


class NearBudget(Base):
    def test_the_monitor_names_a_budget_once_in_its_last_tenth(self):
        cases = [
            ("a long wall", {"max_wall_min": 90.0}, 0, 80.9, 81.0, "wall"),
            ("a short wall keeps five minutes", {"max_wall_min": 20.0}, 0, 14.9, 15.0, "wall"),
            ("a wall under ten minutes keeps half", {"max_wall_min": 6.0}, 0, 2.9, 3.0, "wall"),
            ("tokens", {"max_tokens": 1000.0}, 900, 0.0, 0.0, "tokens"),
            ("tokens before the wall", {"max_tokens": 1000.0, "max_wall_min": 90.0}, 900, 0.0, 85.0, "tokens"),
        ]
        for name, budgets, tokens, early, late, kind in cases:
            with self.subTest(name):
                m = dispatch_budget.Monitor(budgets, 0.0)
                if tokens:
                    self.assertIsNone(m.pause_due(0.0))
                    m.feed(assistant("m", tokens), 0.0)
                else:
                    self.assertIsNone(m.pause_due(early * MIN))
                self.assertEqual((m.pause_due(late * MIN), m.pause_due(late * MIN)), (kind, None))
        self.assertIsNone(dispatch_budget.Monitor({"max_cost_usd": 1.0, "stall_min": 1.0}, 0.0).pause_due(999 * MIN))

    def test_the_monitor_names_cost_at_80_percent_of_the_cap_by_the_estimate_once_and_only_when_asked(self):
        for name, tokens, on, prices, want in (("at 80 percent", 80, True, {"output": 10000.0}, ("cost", None)),
                                               ("under it", 79, True, {"output": 10000.0}, (None, None)),
                                               ("without the key", 80, False, {"output": 10000.0}, (None, None)),
                                               ("without prices, so no estimate", 80, True, {}, (None, None))):
            with self.subTest(name):
                m = dispatch_budget.Monitor({"max_cost_usd": 1.0}, 0.0, prices, on)
                m.feed(assistant("m", tokens), 0.0)
                self.assertEqual((m.pause_due(0.0), m.pause_due(0.0)), want)

    def rules(self, deny):
        return [r.id for r in deny_rules.load_rules(deny)]

    def test_the_pause_refuses_one_call_through_the_deny_file_and_then_lets_the_job_go_on(self):
        deny = self.root / "job" / "deny.json"
        pause = dispatch_pause.Pause(self.cfg, job(), deny)
        pause.feed(assistant("m0", 1, tool="Bash", args={"command": "make"}, call_id="c1"))
        pause.feed(REFUSED)
        self.assertEqual((pause.told, deny.exists()), (None, False))
        pause.feed(assistant("m1", 1, tool="Read", args={"file_path": "tasks/dispatch_budget.py"}, call_id="r1"))
        pause.arm("tokens")
        pause.arm("wall")
        rules = deny_rules.load_rules(deny)
        for tool, args in (("Bash", {"command": "git status"}), ("Edit", {"file_path": "src/a.py"})):
            hit = deny_rules.hits(rules, {"tool_name": tool, "tool_input": args})
            self.assertEqual([(r.id, "near its tokens budget" in r.message, "RESUME:" in r.message) for r in hit],
                             [(dispatch_pause.RULE, True, True)])
        read = {"type": "user", "message": {"content": [{**REFUSED["message"]["content"][0], "tool_use_id": "r1"}]}}
        shown = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "c1", "content": "PAUSE_MARK = " + dispatch_pause.TOLD}]}}
        by_other_rule = {"type": "user", "message": {"content": [{**REFUSED["message"]["content"][0], "content": "denied: no sed -i; change files with the Edit tool"}]}}
        for other in (PLAIN, {**REFUSED, "parent_tool_use_id": "agent1"}, read, shown, by_other_rule):
            pause.feed(other)
            self.assertEqual((pause.told, dispatch_pause.RULE in self.rules(deny)), (None, True))
        pause.feed(REFUSED)
        self.assertEqual((pause.told, pause.armed, dispatch_pause.RULE in self.rules(deny)), ("tokens", False, False))
        self.assertIn("job-no-tag", self.rules(deny))

    def test_a_report_job_is_never_told(self):
        deny = self.root / "deny.json"
        pause = dispatch_pause.Pause(self.cfg, job(report=True), deny)
        pause.arm("wall")
        self.assertEqual((pause.armed, deny.exists()), (False, False))

    def run_job(self, events, budgets=(("max_tokens", 100.0),), hub=None, **cfg_kw):
        self.cfg = make_config(self.root, state_dir=self.root / f"state{len(self.said)}", budgets=budgets, **cfg_kw)
        self.said.append("run")
        self.cfg.repo.mkdir(parents=True, exist_ok=True)

        def git(args, **kw):
            if "add" in args:
                Path(args[args.index("add") + 3]).mkdir(parents=True, exist_ok=True)
            return completed(HEAD + "\n" if "rev-parse" in args else "")
        with mock.patch("tasks.dispatch_job.footer", return_value="You are dispatch1.\n\nTask: x"):
            return dispatch_run.run_job(self.cfg, None, job(state="running"), hub or FakeHub(), self.notify, run=git,
                                        popen=lambda *a, **k: FakeClient(events), fill=lambda: None)

    def test_a_told_job_that_ends_on_a_resume_line_stops_on_that_budget_with_the_line_kept(self):
        near = assistant("m1", 92, tool="Bash", args={"command": "make"}, call_id="c1")
        out = self.run_job([near, REFUSED, assistant("m2", 3), ended(f"committed a\nRESUME: {LEFT}")])
        self.assertEqual((out["state"], out["stop"], out["resume_note"], out["head"], out["pr"], out["denials"]),
                         ("stopped", "tokens", LEFT, HEAD, None, 0))
        self.assertIn(LEFT, out["note"])
        self.assertEqual(dispatch_retry.paused([out]), [out])
        rules = json.loads((self.cfg.state_dir / "job-files" / "x-0" / "deny.json").read_text(encoding="utf-8"))["rules"]
        self.assertNotIn(dispatch_pause.RULE, [r["id"] for r in rules])

    def test_the_cost_telling_comes_once_at_80_percent_of_max_cost_usd_by_the_estimate_and_only_behind_the_key(self):
        for name, tokens, on, told in (("at 80 percent", 80, True, [("cost",)]), ("under 80 percent", 79, True, []),
                                       ("the key absent", 80, False, []), ("far past 80 percent", 95, True, [("cost",)])):
            with self.subTest(name):
                near = assistant("m1", tokens, tool="Bash", args={"command": "make"}, call_id="c1")
                armed = []
                arm = dispatch_pause.Pause.arm
                with mock.patch.object(dispatch_pause.Pause, "arm", autospec=True,
                                       side_effect=lambda me, kind, armed=armed, arm=arm: (armed.append((kind,)), arm(me, kind))):
                    self.run_job([near, REFUSED, assistant("m2", 0), assistant("m3", 0)], (("max_cost_usd", 1.0),), None,
                                 prices=COST_PRICES, cost_pause=on)
                self.assertEqual(armed, told)

    def test_the_cost_text_has_a_job_without_an_open_pull_request_open_its_draft_and_one_with_one_only_push(self):
        gone = FakeHub()
        gone.down = True
        cases = [
            ("no pull request", job(), FakeHub(), True),
            ("the record's own pull request", job(kind="fix", round=1, pr=7), FakeHub(), False),
            ("one open on its branch", job(), FakeHub(raw_pull()), False),
            ("one closed on its branch", job(), FakeHub(raw_pull(state="CLOSED")), True),
            ("GitHub unread", job(), gone, True),
        ]
        for name, rec, hub, opens in cases:
            with self.subTest(name):
                deny = self.root / name.replace(" ", "-").replace("'", "") / "deny.json"
                dispatch_pause.Pause(self.cfg, rec, deny, hub).arm("cost")
                (rule,) = [r for r in deny_rules.load_rules(deny) if r.id == dispatch_pause.RULE]
                self.assertEqual(("since your branch has no open pull request" in rule.message, "open no pull request (one is open)" in rule.message),
                                 (opens, not opens))
                self.assertTrue(all(m in rule.message for m in ("RESUME:", "80 percent", dispatch_pause.PAUSE_MARK)))
        wall = self.root / "wall" / "deny.json"
        dispatch_pause.Pause(self.cfg, job(), wall, FakeHub()).arm("wall")
        self.assertIn("open no pull request, and end", [r for r in deny_rules.load_rules(wall) if r.id == dispatch_pause.RULE][0].message)

    def test_a_round_told_on_cost_that_ends_on_its_resume_line_stops_on_cost_as_a_wall_pause_does_and_waits_for_a_person(self):
        near = assistant("m1", 80, tool="Bash", args={"command": "make"}, call_id="c1")
        out = self.run_job([near, REFUSED, assistant("m2", 3), ended(f"committed a\nRESUME: {LEFT}")], (("max_cost_usd", 1.0),),
                           None, prices=COST_PRICES, cost_pause=True)
        self.assertEqual((out["state"], out["stop"], out["paused"], out["resume_note"], out["head"], out["denials"]),
                         ("stopped", "cost", True, LEFT, HEAD, 0))
        self.assertIn(LEFT, out["note"])
        self.assertEqual(dispatch_retry.paused([out]), [])
        rules = json.loads((self.cfg.state_dir / "job-files" / "x-0" / "deny.json").read_text(encoding="utf-8"))["rules"]
        self.assertNotIn(dispatch_pause.RULE, [r["id"] for r in rules])

    def test_the_config_takes_cost_pause_as_true_or_false_and_an_absent_key_is_off(self):
        proj = mock.Mock(github="o/r", coordination=None, owner=None)
        proj.name = "demo"
        base = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}
        for extra, want in (({}, False), ({"cost_pause": False}, False), ({"cost_pause": True}, True)):
            with self.subTest(extra=extra):
                self.assertIs(dispatch_config.parse({**base, **extra}, proj, self.root, self.root).cost_pause, want)
        for bad in ("yes", 1, None):
            with self.subTest(bad=bad), self.assertRaisesRegex(dispatch_config.DispatchError, "dispatch.cost_pause takes true"):
                dispatch_config.parse({**base, "cost_pause": bad}, proj, self.root, self.root)

    def test_what_ends_as_before(self):
        near = assistant("m1", 92, tool="Bash", args={"command": "make"}, call_id="c1")
        draft = FakeHub(raw_pull(draft=True))
        cases = [
            ("told, and it finished the task", [near, REFUSED, ended("opened the draft")], (("max_tokens", 100.0),), "draft"),
            ("a resume line nobody asked for", [assistant("m1", 92), ended(f"RESUME: {LEFT}")], (), "draft"),
        ]
        for name, events, budgets, state in cases:
            with self.subTest(name):
                out = self.run_job(events, budgets, draft)
                self.assertEqual((out["state"], out.get("resume_note")), (state, None))


class BudgetFix(Base):
    def test_a_job_with_a_pull_request_stopped_at_its_budget_is_continued_once_as_a_fix_round(self):
        cases = [
            ("a fix round at its wall", job(kind="fix", round=1, state="stopped", stop="wall", pr=7, head=HEAD), None),
            ("a task that opened its draft", job(state="stopped", stop="tokens", pr=7, head=HEAD), None),
            ("a paused fix round", job(kind="fix", round=1, state="stopped", stop="wall", pr=7, head=HEAD, resume_note=LEFT), LEFT),
        ]
        for name, rec, note in cases:
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-"))
                self.popen.reset_mock()
                hub = FakeHub(raw_pull(armed=True))
                new = self.retry([{**rec, "worktree": str(self.tree)}], hub)[-1]
                self.assertEqual((new["kind"], new["retry"], new["continued"], new["pr"], new["resume_note"], new["state"]),
                                 ("fix", "reuse", rec["stop"], 7, note, "running"))
                self.assertEqual(("disarm 7" in hub.calls, self.popen.call_count), (True, 1))

    def test_which_budget_stops_with_a_pull_request_wait_for_a_person(self):
        base = dict(kind="fix", round=1, state="stopped", stop="wall", pr=7, head=HEAD)
        cases = [
            ("a safety job", [job(**{**base, "safety": True})]),
            ("a head someone pushed on top of", [job(**{**base, "adopted": ["b" * 40]})]),
            ("a cost stop", [job(**{**base, "stop": "cost"})]),
            ("a stall", [job(**{**base, "stop": "stall"})]),
            ("an unfinished round with a pull request", [job(**{**base, "state": "unfinished", "stop": None, "fault": "lost"})]),
            ("an item that had its continued round", [job(state="stopped", stop="wall", continued="wall"), job(**{**base, "round": 2})]),
        ]
        for name, records in cases:
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-"))
                self.popen.reset_mock()
                recs = self.retry([{**r, "worktree": str(self.tree)} for r in records], FakeHub(raw_pull()))
                self.assertEqual((len(recs), self.popen.call_count), (len(records), 0))

    def test_the_continued_round_is_told_what_the_paused_one_left(self):
        fix = job(kind="fix", pr=7, continued="wall", resume_note=LEFT, note="continued by the dispatcher after its wall budget")
        self.assertEqual(dispatch_job.fix_lead(self.cfg, fix)[1],
                         dispatch_job.CONTINUED.format(stop="wall") + " " + dispatch_job.LEFT.format(left=LEFT))
        task = job(retry="reuse", continued="tokens", resume_note=LEFT, round=1)
        with mock.patch("agent_tools.brief.build", side_effect=lambda proj, lane, task_file: Path(task_file).read_text(encoding="utf-8")), \
                mock.patch.object(dispatch_job, "unwritten", return_value=[]):
            text = dispatch_job.footer(None, self.cfg, task, "dispatch1", self.tree)
        self.assertIn(f"said what is left: {LEFT}", text)

    def test_a_continued_round_of_either_kind_moves_its_kept_tree_to_the_remote_head_when_it_can(self):
        for kind, merge_fails, moved in (("fix", False, True), ("fix", True, True), ("task", False, True), ("task", True, True)):
            with self.subTest(kind=kind, merge_fails=merge_fails):
                calls = []

                def git(cmd, calls=calls, fails=merge_fails, **kw):
                    calls.append(cmd)
                    return completed("", 1 if fails and "merge" in cmd else 0, "not a fast-forward")
                rec = job(kind=kind, retry="reuse", prev_worktree=str(self.tree), pr=7 if kind == "fix" else None)
                self.assertEqual(dispatch_job.make_worktree(self.cfg, rec, git), self.tree)
                merged = [c for c in calls if c[:3] == ["git", "-C", str(self.tree)] and c[3:] == ["merge", "--ff-only", "origin/dispatch/x"]]
                fetched = [c for c in calls if "fetch" in c and c[-1] == "dispatch/x"]
                self.assertEqual((bool(merged), bool(fetched)), (moved, moved))

    def test_a_kept_tree_that_has_diverged_from_the_remote_head_is_named_on_stderr(self):
        import io
        from contextlib import redirect_stderr

        def git(cmd, **kw):
            return completed("", 1 if "merge" in cmd else 0, "fatal: Not possible to fast-forward, aborting.")
        rec = job(kind="task", retry="reuse", prev_worktree=str(self.tree), pr=None)
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(dispatch_job.make_worktree(self.cfg, rec, git), self.tree)
        self.assertIn("could not be moved to origin/dispatch/x", err.getvalue())


class FixModel(Base):
    def test_the_model_list_steps_one_up_and_is_checked(self):
        cfg = make_config(self.root, fix_models=("haiku", "sonnet", "opus"))
        for model, nxt in (("sonnet", "opus"), ("vendor-Sonnet-5", "opus"), ("haiku", "sonnet"), ("opus", "opus"), ("fable", "fable")):
            self.assertEqual(cfg.stepped(model), nxt, model)
        self.assertEqual(self.cfg.stepped("sonnet"), "sonnet")
        self.assertEqual(dispatch_config._models(["sonnet", "opus"], "demo"), ("sonnet", "opus"))
        self.assertEqual(dispatch_config._models(None, "demo"), ())
        for bad in ("opus", ["opus"], ["sonnet", "sonnet"], ["sonnet", 5], ["Sonnet", "opus"], []):
            with self.assertRaisesRegex(dispatch_config.DispatchError, "fix_models takes a list"):
                dispatch_config._models(bad, "demo")

    def fix(self, cfg, *earlier, safety=False, effort="high"):
        self.cfg = cfg
        self.popen.reset_mock()
        task = job(state="held", pr=7, head=HEAD, safety=safety, effort=effort)
        records = self.keep(task, *earlier)
        said = dispatch_run.start_fix(cfg, FakeHub(raw_pull()), records[-1], records, "red", self.notify, self.popen)
        return said, self.disk()[-1]

    def test_each_fix_round_after_the_first_raises_effort_one_level_from_the_first_round(self):
        rows = (("medium lifts to high", "medium", False, "high"), ("high stays at the cap", "high", False, "high"),
                ("above high keeps its level", "xhigh", False, "xhigh"), ("max keeps its level", "max", False, "max"),
                ("safety lifts past high", "high", True, "xhigh"), ("safety stops at max", "max", True, "max"))
        for name, effort, safety, want in rows:
            with self.subTest(name):
                first = job(kind="fix", round=1, state="held", pr=7, head=HEAD, effort=effort, safety=safety)
                second = job(kind="fix", round=2, state="held", pr=7, head=HEAD, effort=want, safety=safety)
                for label, earlier in (("second", (first,)), ("third", (first, second))):
                    cfg = make_config(self.root, state_dir=self.root / f"{name}-{label}", fix_rounds=3)
                    said, new = self.fix(cfg, *earlier, safety=safety, effort=effort)
                    self.assertEqual((new["round"], new["effort"]), (len(earlier) + 1, want))

    def test_a_fix_round_the_start_gate_refused_is_kept_and_the_next_fill_starts_it(self):
        task = self.keep(job(state="held", pr=7, head=HEAD))[0]
        hub = FakeHub(raw_pull())
        with mock.patch.object(dispatch_run, "start_gate", return_value="all 2 job slots are in use"):
            said = dispatch_run.start_fix(self.cfg, hub, task, [task], "red", self.notify, self.popen)
            self.assertIn("kept, fill starts it when the gate opens", said)
            dispatch_retry.retry_all(self.cfg, hub, self.disk(), self.notify, self.said.append, self.popen)
        self.popen.assert_not_called()
        self.assertEqual([r.get("fix_due") for r in self.disk()], ["red"])
        with mock.patch("tasks.dispatch.lines_of", return_value=[]):
            self.assertTrue(dispatch.slot_free(self.cfg))
        with mock.patch.object(dispatch_run, "start_gate", return_value=None):
            dispatch_retry.retry_all(self.cfg, hub, self.disk(), self.notify, self.said.append, self.popen)
            dispatch_retry.retry_all(self.cfg, hub, self.disk(), self.notify, self.said.append, self.popen)
        self.popen.assert_called_once()
        self.assertEqual([(r["kind"], r["state"], r.get("fix_due")) for r in self.disk()], [("task", "held", None), ("fix", "running", None)])

    def test_a_fix_round_after_the_first_runs_one_model_up(self):
        first = job(kind="fix", round=1, state="held", pr=7, head=HEAD)
        ladder = make_config(self.root, state_dir=self.root / "ladder", fix_models=("sonnet", "opus"))
        said, new = self.fix(ladder)
        self.assertEqual((new["kind"], new["model"], new["effort"], said), ("fix", "sonnet", "high", "fix job 1 for #7 started: red"))
        said, new = self.fix(make_config(self.root, state_dir=self.root / "second", fix_models=("sonnet", "opus")), first)
        self.assertEqual((new["round"], new["model"], new["effort"], said), (2, "opus", "high", "fix job 2 for #7 started on opus: red"))
        said, new = self.fix(make_config(self.root, state_dir=self.root / "none"), first)
        self.assertEqual((new["model"], said), ("sonnet", "fix job 2 for #7 started: red"))

    def test_fix_step_from_1_steps_the_first_fix_round_up_too(self):
        said, new = self.fix(make_config(self.root, state_dir=self.root / "early", fix_models=("sonnet", "opus"), fix_step_from=1))
        self.assertEqual((new["round"], new["model"], said), (1, "opus", "fix job 1 for #7 started on opus: red"))


class FixCause(Base):
    """Each fix round's record names why it started (dispatch_cause), and a red one the failing jobs and steps of the read."""

    JOBS = [{"job": "unit", "step": "Run tests"}, {"job": "lint", "step": None}]

    def start(self, problem, extra=None, asked=False, failed=None):
        task = self.keep(job(state="held", pr=7, head=HEAD))[0]
        dispatch_run.start_fix(self.cfg, FakeHub(raw_pull()), task, [task], problem, self.notify, self.popen, extra, asked, failed)
        return self.disk()[-1]

    def test_a_round_records_one_cause_from_what_started_it(self):
        cases = [("red", None, False, "red CI"), ("conflict", None, False, "conflict"), ("held: 2 review items hold", None, False, "held"),
                 ("red", None, True, "person"), (NOTE_DUE, {"only": [], "note": "n"}, True, "person"),
                 (NOTE_DUE, {"only": [], "note": ""}, False, "note"),
                 (NOTE_DUE, {"only": [], "note": "n", "by": "pre-read"}, True, "pre-read"),
                 (NOTE_DUE, {"only": [], "note": "n", "by": "ready-check"}, True, "note")]
        for n, (problem, extra, asked, want) in enumerate(cases):
            with self.subTest(problem=problem, extra=extra, asked=asked), \
                    mock.patch("tasks.dispatch_end.held_items", return_value=["src/a.py:3: x is set and never read"]):
                self.cfg = make_config(self.root, state_dir=self.root / f"case{n}")
                self.assertEqual(self.start(problem, extra, asked)["start_cause"], want)

    def test_a_red_round_names_its_jobs_and_steps_and_no_other_round_does(self):
        self.assertEqual(self.start("red", failed=self.JOBS)["start_failed"], self.JOBS)
        self.cfg = make_config(self.root, state_dir=self.root / "held")
        with mock.patch("tasks.dispatch_end.held_items", return_value=["src/a.py:3: x is set and never read"]):
            self.assertNotIn("start_failed", self.start("held: 1 review item holds", failed=self.JOBS))

    def test_a_posted_hand_check_on_a_red_pull_request_is_red_ci_and_names_its_jobs(self):
        cases = (("red", "red CI", self.JOBS), ("held: 1 review item holds", "held", None))
        for problem, cause, failed in cases:
            with self.subTest(problem):
                got = dispatch_cause.fields(problem, {}, {"started_by": "hand-check"}, None, False, False, self.JOBS)
                self.assertEqual((got["start_cause"], got.get("start_failed")), (cause, failed))

    def test_a_kept_round_the_gate_opens_for_keeps_its_own_cause_and_only_a_round_that_ran_is_a_resend(self):
        task = self.keep(job(state="held", pr=7, head=HEAD))[0]
        with mock.patch.object(dispatch_run, "start_gate", return_value=GATE):
            dispatch_run.start_fix(self.cfg, FakeHub(raw_pull()), task, [task], "red", self.notify, self.popen, None, False, self.JOBS)
        kept = dispatch_state.latest(self.disk(), "x")
        self.assertEqual((kept["fix_due"], kept[dispatch_late.FIRST]), ("red", self.JOBS))
        with mock.patch.object(dispatch_run, "start_gate", return_value=None):
            dispatch_run.start_due(self.cfg, FakeHub(raw_pull()), kept, self.disk(), self.notify, self.popen)
        self.assertEqual({k: v for k, v in self.disk()[-1].items() if k.startswith("start_")},
                         {"start_cause": "red CI", "start_failed": self.JOBS})
        self.assertNotIn(dispatch_late.FIRST, dispatch_state.latest(self.disk(), "x"))
        self.cfg = make_config(self.root, state_dir=self.root / "ran")
        ran = self.keep(job(state="held", pr=7, head=HEAD, fix_due="red"))[0]
        with mock.patch.object(dispatch_run, "start_gate", return_value=None):
            dispatch_run.start_due(self.cfg, FakeHub(raw_pull()), ran, self.disk(), self.notify, self.popen)
        self.assertEqual({k: v for k, v in self.disk()[-1].items() if k.startswith("start_")}, {"start_cause": "resend"})


FINDING = {"file": "src/a.py", "line": 3, "problem": "x is set and never read.", "fix": "Read x in f or drop it."}
GATE = "all 4 job slots are in use"
NOTE_DUE = "held: an extra round on the note, no item holds"


class GatedNote(Base):
    """A fix note whose round the start gate refuses waits on the record beside fix_due, and fill starts that round once when
    the gate opens; a note no round will start is dropped and said so; a pre-read note the round refuses is not posted."""

    def setUp(self):
        super().setUp()
        self.hub = FakeHub(raw_pull())

    def task(self, **kw):
        return self.keep(job(state="held", pr=7, head=HEAD, **kw))[0]

    def gated(self, *notes, only=()):
        self.task()
        out = []
        with mock.patch.object(dispatch_run, "start_gate", return_value=GATE):
            for text in notes:
                rec = dispatch_state.latest(self.disk(), "x")
                out.append(dispatch_run.start_fix(self.cfg, self.hub, rec, [rec], NOTE_DUE, self.notify, self.popen,
                                                  {"only": list(only), "note": text}, True))
        return out

    def opened(self, times=2):
        with mock.patch.object(dispatch_run, "start_gate", return_value=None):
            for _ in range(times):
                dispatch_retry.retry_all(self.cfg, self.hub, self.disk(), self.notify, self.said.append, self.popen,
                                         self.git(dirty=False), lambda: 64.0, lambda cfg: None)
        return self.disk()

    def post(self, rec):
        return dispatch_preread.post(self.cfg, rec, lambda note: dispatch.pre_fix(self.cfg, 7, note, self.hub, self.notify, self.popen),
                                     self.notify)

    def read(self):
        return {"state": "findings", "findings": [FINDING], "model": "fable", "head": HEAD, "cost": 0.3}

    def arm_held(self, rec):
        """settle on `rec` with the pull request armed as pr-watch arms it, and the pr-watch read of the records (#675)."""
        self.hub.pulls[7]["autoMergeRequest"] = {"enabledBy": {"login": "x"}, "enabledAt": dispatch_fakes.PERSON_AT}
        self.hub.calls.clear()
        got = dispatch_end.settle(self.cfg, self.hub, rec, self.hub.view(7), [])
        watch = dispatch_preread.state_held(self.cfg.state_dir, Board(self.root / "records" / "tasks"), self.cfg.github, 7, HEAD)
        return got, "disarm 7" in self.hub.calls, self.hub.view(7)["armed"], watch

    def test_a_gated_pre_read_note_is_posted_as_kept_and_starts_one_round_when_a_slot_frees(self):
        rec = self.task(pre_read=self.read())
        with mock.patch.object(dispatch_run, "start_gate", return_value="all 8 job slots are in use"):
            said = self.post(rec)
        self.assertIn(dispatch_late.GATED, said)
        kept = self.disk()[0]
        self.assertEqual((kept["fix_due_note"].get("by"), "posted" in kept["pre_read"]), (dispatch_preread.BY, True))
        self.popen.assert_not_called()
        got, disarmed, armed, watch = self.arm_held(kept)
        self.assertEqual((got["state"], disarmed, armed), ("held", True, False))
        self.assertIn("src/a.py:3", got["note"])
        self.assertIn("src/a.py:3", watch)
        recs = self.opened()
        self.popen.assert_called_once()
        self.assertEqual([(r["kind"], r["state"], r.get("started_by")) for r in recs],
                         [("task", "held", None), ("fix", "running", dispatch_preread.BY)])
        self.assertIn("src/a.py:3", recs[1]["owner_note"])
        self.assertEqual((recs[0].get("fix_due"), recs[0].get("fix_due_note")), (None, None))
        self.assertIn("src/a.py:3", self.arm_held(recs[0])[3])
        for state in ("waiting", "held", "question", "stopped", "blocked", "failed"):
            with self.subTest(state):
                got, disarmed, armed, watch = self.arm_held(self.keep({**recs[1], "state": state})[0])
                self.assertIn("src/a.py:3", watch)
                if state in ("blocked", "failed"):
                    self.assertEqual((got["state"], disarmed, armed), ("held", True, False))
                    self.assertIn("src/a.py:3", got["note"])
        unstarted = "the runner could not start: [WinError 2] not found"
        stalled = self.keep({**recs[1], "state": "blocked", "note": unstarted, "client_started": False})[0]
        self.hub.pulls[7].update(isDraft=True, autoMergeRequest=None)
        dispatch_run.recheck(self.cfg, self.hub, stalled, self.disk(), [], self.notify, self.popen)
        drafted = dispatch_state.latest(self.disk(), "x")
        self.assertEqual((drafted["state"], drafted["note"], drafted["client_started"]), ("draft", unstarted, False))
        self.hub.pulls[7]["isDraft"] = False
        got, disarmed, armed, watch = self.arm_held(drafted)
        self.assertEqual((got["state"], disarmed, armed), ("held", True, False))
        self.assertIn("src/a.py:3", watch)
        ended = self.keep({**recs[1], "state": "ready"})[0]
        got, disarmed, armed, watch = self.arm_held(ended)
        self.assertEqual((got["state"], disarmed, armed, watch), ("merge-ready", False, True, None))

    def test_a_fix_round_ended_at_its_start_head_applies_its_body_and_tells_each_finding_it_left_before_it_arms(self):
        """#679: the fix round ended at the head it started from and refuted the pre-read blocker in its body file alone; the
        pull request kept 'No product fault found', the hold let go as a round had run, and it merged with nobody told."""
        shape = {"file": "src/logger_log_shape.h", "line": 97, "problem": "the shape is not checked.", "fix": "Check it."}
        refuted = "logger_log_shape.h:97 is refuted: the reader checks the shape; the gap is in the writer, which drops it."
        a_kept = "- src/a.py:3 stays: g reads x."
        intent, old, newer = "Design intent: keep the log shape.", "No product fault found.", "A person's newer edit."
        no_a, no_shape = "src/a.py:3 (blocker): no reason given", "src/logger_log_shape.h:97 (blocker): no reason given"
        told_shape = f"src/logger_log_shape.h:97 (blocker): {refuted}"
        cases = (
            ("each explained", f"{intent}\n\n{old}\n", f"{refuted}\n{a_kept}\n", False, False, f"{intent}\n\n{refuted}\n{a_kept}",
             "armed", [told_shape, "src/a.py:3 (blocker): src/a.py:3 stays: g reads x."]),
            ("one with no reason", f"{old}\n", f"{refuted}\n", False, False, refuted, "held", [told_shape, no_a]),
            ("a Design intent line alone naming it", f"Design intent: keep src/a.py:3 as it is.\n\n{old}\n", f"{refuted}\n", False, False,
             f"Design intent: keep src/a.py:3 as it is.\n\n{refuted}", "held", [told_shape, no_a]),
            ("a file unchanged since the round began", f"{newer}\n", f"{refuted}\n", True, False, newer, "held", [no_shape, no_a]),
            ("a body the text check refuses", f"{old}\n", f"{refuted}\nA robust fix {chr(0x2014)} see it.\n", False, True, old,
             "held", [told_shape, no_a, "not applied, refused: the body of #7 held for a person"]),
            ("a body with a secret", f"{old}\n", f"{refuted}\nsk-{'b' * 32}\n", False, False, old, "held",
             [told_shape, no_a, "not applied, refused: the body:2: "]),
        )
        for n, (name, github, text, unchanged, check, want, state, told) in enumerate(cases):
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / f"left{n}")
                self.hub, sent = FakeHub(raw_pull(body=github)), []
                self.hub.text_check = check
                self.task(pre_read={**self.read(), "findings": [shape, FINDING]})
                tree = self.root / f"tree{n}"
                tree.mkdir()
                (tree / dispatch_job.BODY_FILE).write_text(text, encoding="utf-8")
                start = hashlib.sha256(text.encode("utf-8")).hexdigest() if unchanged else None
                fix = self.keep(job(kind="fix", round=1, state="running", pr=7, head=HEAD, worktree=str(tree), start_body=start))[0]

                def notify(key, line, sent=sent):
                    self.hub.calls.append(f"told {key}")
                    sent.append(line)
                    return line
                out = dispatch_run._finish(self.cfg, self.hub, fix, HEAD, self.git(dirty=False), None, notify)
                self.assertEqual(self.hub.view(7)["body"].replace("\r\n", "\n").strip(), want)
                self.assertEqual((out["state"], len(sent), "arm 7" in self.hub.calls), (state, 1, state == "armed"))
                for line in told:
                    self.assertIn(line, sent[0])
                self.assertLess(self.hub.calls.index("told dispatch:x:1:left"),
                                min((i for i, c in enumerate(self.hub.calls) if c.startswith(("arm", "ready"))), default=99))
                self.keep({**fix, **out})
                watch = dispatch_preread.state_held(self.cfg.state_dir, Board(self.root / "records" / "tasks"), self.cfg.github, 7, HEAD)
                if state == "held":
                    self.assertIn("src/a.py:3", out["note"])
                    self.assertIn("src/a.py:3", watch)
                    self.assertEqual("src/logger_log_shape.h:97" in out["note"], name.startswith("a file unchanged"))
                else:
                    self.assertIsNone(watch)

    def test_a_gated_hand_note_with_only_keeps_its_items_and_status_shows_it(self):
        said = self.gated("look at a", only=["src/a.py:3"])[0]
        self.assertIn(f"the round with its note is {dispatch_late.GATED}", said)
        kept = self.disk()[0]["fix_due_note"]
        self.assertEqual((kept["only"], kept["note"], kept["asked"], "by" in kept), (["src/a.py:3"], "look at a", True, False))
        shown = []
        dispatch.status(self.cfg, shown.append)
        self.assertIn(f"its fix round waits for the start gate: {NOTE_DUE}, with 1 kept note on src/a.py:3", shown[0])
        with mock.patch("tasks.dispatch_end.held_items", return_value=["src/a.py:3: x is set and never read"]):
            recs = self.opened()
        self.popen.assert_called_once()
        self.assertEqual((recs[-1]["kind"], recs[-1]["only"], recs[-1]["owner_note"], recs[-1].get("fix_asked")),
                         ("fix", ["src/a.py:3"], "look at a", None))

    def test_two_notes_kept_while_the_gate_is_shut_are_both_in_the_brief(self):
        said = self.gated("first note", "second note")
        self.assertIn(f"the round with its 2 notes is {dispatch_late.GATED}", said[1])
        recs = self.opened()
        self.popen.assert_called_once()
        self.assertEqual(brief_pr.note_lines(recs[-1]["owner_note"]), ["note: first note", "  second note"])

    def test_a_kept_note_no_round_will_start_is_dropped_and_said_so(self):
        cases = [
            ("merged on GitHub", lambda: setattr(self, "hub", FakeHub(raw_pull(state="MERGED"))), "#7 is merged"),
            ("closed on the record", lambda: self.keep({**self.disk()[0], "state": "closed"}), "#7 is closed"),
            ("a newer round started without it", lambda: self.keep(job(kind="fix", round=1, state="draft", pr=7, head=HEAD)),
             "round 1 of x started meanwhile without it"),
        ]
        for name, then, why in cases:
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-"))
                self.hub, self.said, self.sent = FakeHub(raw_pull()), [], []
                self.popen.reset_mock()
                self.gated("look at a")
                then()
                recs = self.opened(1)
                self.popen.assert_not_called()
                line = next(s for s in self.said if "dropped" in s)
                self.assertIn(why, line)
                self.assertEqual([s for s in self.sent if "dropped" in s], [f"x {line}"])
                self.assertEqual([(r.get("fix_due"), r.get("fix_due_note")) for r in recs if r["round"] == 0], [(None, None)])

    def test_a_kept_pre_read_note_the_round_cap_refuses_when_the_gate_opens_is_dropped_and_said_so(self):
        rec = self.task(pre_read=self.read())
        with mock.patch.object(dispatch_run, "start_gate", return_value=GATE):
            self.post(rec)
        with mock.patch.object(dispatch_cap, "reached", return_value=True), \
                mock.patch.object(dispatch_cap, "block", return_value="x blocked: round cap reached"):
            recs = self.opened(1)
        self.popen.assert_not_called()
        line = next(s for s in self.said if "dropped" in s)
        self.assertIn("1 note kept for a fix round the start gate refused is dropped, no round starts: no fix job for #7: "
                      "x blocked: round cap reached", line)
        self.assertEqual([s for s in self.sent if "dropped" in s], [f"x {line}"])
        self.assertEqual((recs[0].get("fix_due"), recs[0].get("fix_due_note")), (None, None))
        got, disarmed, armed, watch = self.arm_held(recs[0])
        self.assertEqual((got["state"], disarmed, armed), ("held", True, False))
        self.assertIn("src/a.py:3", watch)

    def refused(self, kept_only, new_only):
        """A note kept while the gate is shut, then a direct `dispatch fix --note` with the gate open and no item holding."""
        self.gated("look at a", only=kept_only)
        rec = dispatch_state.latest(self.disk(), "x")
        with mock.patch.object(dispatch_run, "start_gate", return_value=None), \
                mock.patch("tasks.dispatch_end.held_items", return_value=[]):
            with self.assertRaises(dispatch_config.DispatchError) as raised:
                dispatch_run.start_fix(self.cfg, self.hub, rec, [rec], NOTE_DUE, self.notify, self.popen,
                                       {"only": new_only, "note": "look at b"}, True)
        return str(raised.exception)

    def test_a_kept_note_a_later_refused_note_meets(self):
        said = self.refused([], ["src/b.py:9"])
        self.assertIn("src/b.py:9 is not a review item holding at the head", said)
        self.assertNotIn("dropped", said)
        self.assertEqual([s for s in self.sent if "dropped" in s], [])
        kept = self.disk()[0]
        self.assertEqual((kept.get("fix_due"), kept["fix_due_note"]["note"], kept["fix_due_note"]["notes"]), (NOTE_DUE, "look at a", 1))
        self.popen.assert_not_called()
        recs = self.opened(1)
        self.popen.assert_called_once()
        self.assertEqual((recs[-1]["kind"], recs[-1]["round"], recs[-1]["owner_note"]), ("fix", 1, "look at a"))
        self.assertEqual((recs[0].get("fix_due"), recs[0].get("fix_due_note")), (None, None))

    def test_a_kept_note_that_is_itself_refused_when_a_later_note_comes_is_dropped_and_said_so(self):
        said = self.refused(["src/a.py:3"], ["src/b.py:9"])
        self.assertIn("is dropped, no round starts: src/a.py:3 is not a review item holding at the head", said)
        self.assertEqual(len([s for s in self.sent if "dropped" in s]), 1)
        self.assertEqual((self.disk()[0].get("fix_due"), self.disk()[0].get("fix_due_note")), (None, None))
        self.popen.assert_not_called()

    def test_a_kept_note_whose_disarm_fails_when_the_gate_opens_stays_kept_for_the_next_fill(self):
        self.gated("look at a")
        with mock.patch("tasks.dispatch_end.disarm_confirmed", side_effect=dispatch_end.NotUnarmed("#7 is still armed")):
            recs = self.opened(1)
        self.popen.assert_not_called()
        self.assertEqual((recs[0].get("fix_due"), recs[0]["fix_due_note"]["note"]), (NOTE_DUE, "look at a"))
        self.assertIn(f"no fix job for #7: #7 is still armed; the round with its note is {dispatch_late.GATED}", self.said)
        recs = self.opened(1)
        self.popen.assert_called_once()
        self.assertEqual(recs[-1]["owner_note"], "look at a")

    def test_a_cap_refusal_of_a_pre_read_note_is_not_marked_posted(self):
        rec = self.task(pre_read=self.read())
        with mock.patch.object(dispatch_run, "start_gate", return_value=None), \
                mock.patch.object(dispatch_cap, "reached", return_value=True), \
                mock.patch.object(dispatch_cap, "block", return_value="x blocked: round cap reached"):
            said = self.post(rec)
        self.assertRegex(said, r"^not posted: (#7: )?no fix job for #7: x blocked: round cap reached")
        self.assertNotIn("posted", self.disk()[0]["pre_read"])
        self.popen.assert_not_called()


class LostCause(Base):
    def test_a_lost_record_says_where_its_stream_ended(self):
        log = self.root / "x-0.stream.log"
        build = assistant("m1", tool="Bash", args={"command": "cmake  --build\n build"}, call_id="c1")
        done = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "c1"}]}}
        progress = {"type": "tool_progress"}
        cases = [
            ("mid call", [build, progress], r"its runner died; its stream ends on tool_progress, pending: Bash cmake --build build, last touched \d{4}-\d\d-\d\dT"),
            ("between calls", [build, done, {"type": "system", "subtype": "init"}], r"its runner died; its stream ends on system/init, last touched \d{4}-"),
            ("an empty stream", [], r"its runner died$"),
        ]
        for name, events, note in cases:
            with self.subTest(name):
                log.write_text("".join(json.dumps(e) + "\n" for e in events) + "cut li", encoding="utf-8")
                rec = job(state="running", runner_pid=99, log=str(log))
                lost = dispatch_state.reap_lost(self.cfg, [rec], lambda pid: False)
                self.assertRegex(lost[0]["note"], note)


class RecordRaces(Base):
    """A fix round, drop, mark, tell_asked and the status sweep never write back a record that moved on disk since it was read."""

    @contextlib.contextmanager
    def meanwhile(self, *records):
        """The start lock, with these records written by another start just before this one takes it."""
        real = dispatch_state.start_lock

        @contextlib.contextmanager
        def lock(state_dir, *args, **kw):
            self.keep(*records)
            with real(state_dir, *args, **kw):
                yield

        with mock.patch.object(dispatch_state, "start_lock", lock):
            yield

    def test_a_second_fix_round_read_at_the_round_a_first_one_has_ended_past_is_refused(self):
        task = self.keep(job(state="held", pr=7, head=HEAD))[0]
        stale, hub = dict(task), FakeHub(raw_pull())
        self.assertIn("fix job 1 for #7 started", dispatch_run.start_fix(self.cfg, hub, task, [task], "red", self.notify, self.popen))
        ended = dispatch_state.latest(self.disk(), "x")
        self.keep(dict(ended, state="draft", ended=dispatch_state.stamp()))
        path = dispatch_state.record_path(self.cfg.state_dir, ended)
        before = path.read_text(encoding="utf-8")
        said = dispatch_run.start_fix(self.cfg, hub, stale, [stale], "red", self.notify, self.popen)
        self.assertEqual(said, "no fix job for #7: x moved to round 1 draft since round 0 was read")
        self.assertEqual(path.read_text(encoding="utf-8"), before)
        self.popen.assert_called_once()

    def test_a_mark_set_while_the_job_runs_survives_its_runners_close(self):
        rec = self.keep(job(state="running", pr=7, head=HEAD))[0]
        dispatch_mark.mark(self.cfg, "7", "folded", "into #8", False, self.said.append)
        dispatch_run._close(self.cfg, rec, {"state": "draft"}, time.monotonic(), self.notify, lambda: None)
        got = dispatch_state.latest(self.disk(), "x")
        self.assertEqual((got["state"], got.get("cap_skip"), got.get("cap_skip_why")), ("draft", "folded", "into #8"))
        dispatch_mark.mark(self.cfg, "7", None, "", True, self.said.append)
        self.assertNotIn("cap_skip", dispatch_state.latest(self.disk(), "x"))

    def test_tell_asked_does_not_rewrite_a_question_dropped_after_it_was_read(self):
        rec = self.keep(job(state="question", note="X or Y? lean X", question="X or Y? lean X"))[0]
        records = self.disk()
        self.keep(dict(rec, state="dropped", dropped_why="not needed"))
        dispatch_run.tell_asked(self.cfg, records, self.notify)
        self.assertEqual(self.sent, [])
        self.assertEqual(dispatch_state.latest(self.disk(), "x")["state"], "dropped")

    def test_a_drop_refuses_a_record_that_moved_before_it_took_the_start_lock(self):
        rec = self.keep(job(state="question"))[0]
        with self.meanwhile(dict(rec, state="running")), self.assertRaisesRegex(dispatch_config.DispatchError, "drop refused: the job moved to round 0 running"):
            dispatch_drop.drop(self.cfg, "x", "not needed", self.said.append)
        self.assertEqual(dispatch_state.latest(self.disk(), "x")["state"], "running")

    def test_the_status_sweep_keeps_a_tree_a_fix_round_started_after_its_snapshot_runs_in(self):
        tree = str(self.tree)
        self.keep(job(state="draft", pr=7, head=HEAD, worktree=tree))
        fix = job(kind="fix", round=1, state="running", pr=7, head=HEAD, worktree=tree, runner_pid=4242)
        hub = mock.Mock()
        hub.view.return_value = {"state": "MERGED"}
        with self.meanwhile(fix), mock.patch.object(dispatch_state, "reap_lost", return_value=[]), \
                mock.patch("tasks.dispatch_source.settle", return_value=None), \
                mock.patch("tasks.dispatch_job.remove_worktree") as remove:
            dispatch.status(self.cfg, self.said.append, hub=hub)
        remove.assert_not_called()
        self.assertIn(f"x: worktree kept: a running round uses {tree}", self.said)

    def test_the_status_sweep_reads_github_before_the_start_lock_and_disposes_only_from_the_records_read_under_it(self):
        tree = str(self.tree)
        self.keep(job(state="draft", pr=7, head=HEAD, worktree=tree))
        held, reads = [], []
        real = dispatch_state.start_lock

        @contextlib.contextmanager
        def lock(state_dir, *args, **kw):
            with real(state_dir, *args, **kw):
                held.append(True)
                try:
                    yield
                finally:
                    held.pop()

        hub = mock.Mock()
        hub.view.side_effect = lambda n: reads.append(bool(held)) or {"state": "MERGED"}
        with mock.patch.object(dispatch_state, "start_lock", lock), mock.patch.object(dispatch_state, "reap_lost", return_value=[]), \
                mock.patch("tasks.dispatch_source.settle", return_value=None), mock.patch("tasks.dispatch_job.remove_worktree") as remove:
            dispatch.status(self.cfg, self.said.append, hub=hub)
        self.assertEqual(reads, [False])
        remove.assert_called_once()

    def test_the_status_sweep_does_not_dispose_a_record_that_ended_between_its_read_and_the_lock(self):
        tree = str(self.tree)
        self.keep(job(state="draft", pr=7, head=HEAD, worktree=tree))
        hub = mock.Mock()
        hub.view.return_value = {"state": "MERGED"}
        with self.meanwhile(job(state="dropped", pr=7, head=HEAD, worktree=tree, ended="2026-01-01T00:00:00+00:00")), \
                mock.patch.object(dispatch_state, "reap_lost", return_value=[]), \
                mock.patch("tasks.dispatch_source.settle", return_value=None), mock.patch("tasks.dispatch_job.remove_worktree") as remove:
            dispatch.status(self.cfg, self.said.append, hub=hub)
        remove.assert_not_called()
        self.assertEqual(dispatch_state.latest(self.disk(), "x")["state"], "dropped")


def setUpModule():
    dispatch_fakes.unguarded()
