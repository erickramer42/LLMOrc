"""The dispatcher's pilot parts: budget stops, the one retry, CI lines and pr-watch for job pull requests, report_to routing and the arm switch."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import itertools
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import (  # noqa: E402
    ci_line,
    dispatch,
    dispatch_budget,
    dispatch_cold,
    dispatch_config,
    dispatch_event,
    dispatch_job,
    dispatch_notify,
    dispatch_retry,
    dispatch_run,
    dispatch_state,
    gh_webhook,
    pr_watch,
)
from tasks.dispatch_env import Files  # noqa: E402
from tasks.dispatch_job import JobError  # noqa: E402
from tests import dispatch_fakes  # noqa: E402
from tests.dispatch_fakes import (  # noqa: E402
    FakeClient,
    FakeHub,
    assistant,
    completed,
    good_evidence,
    make_config,
    raw_pull,
    tool_done,
)
from tests.dispatch_fakes import result as result_event  # noqa: E402

HEAD = "a" * 40
OTHER = "dispatch/other"
MIN = 60.0


def job(**kw):
    rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", kw.pop("safety", False), None)
    rec.update({"pr": 7, "head": HEAD, "lane": "dispatch1", "state": "draft", **kw})
    return rec


class Monitor(unittest.TestCase):
    def mon(self, **budgets):
        return dispatch_budget.Monitor({k: float(v) for k, v in budgets.items()}, 0.0)

    def test_tokens_sum_each_message_once(self):
        m = self.mon(max_tokens=100)
        event = assistant("m1", 30)
        event["message"]["usage"].update(input_tokens=10, cache_read_input_tokens=20)
        m.feed(event, 1.0)
        m.feed(event, 2.0)
        self.assertEqual(m.tokens, 40)
        self.assertIsNone(m.tripped(3.0))
        m.feed(assistant("m2", 61), 4.0)
        self.assertEqual(m.tripped(5.0).kind, "tokens")

    def test_wall_trips_after_the_minutes_from_the_start(self):
        m = self.mon(max_wall_min=10)
        self.assertIsNone(m.tripped(10 * MIN))
        self.assertEqual(m.tripped(10 * MIN + 1).kind, "wall")

    def test_the_same_call_eight_times_in_a_row_trips_and_a_different_one_resets(self):
        m = self.mon()
        for n in range(7):
            m.feed(assistant(f"m{n}", 1, "Bash", {"command": "make"}), float(n))
        self.assertIsNone(m.tripped(8.0))
        m.feed(assistant("odd", 1, "Bash", {"command": "ls"}), 8.0)
        m.feed(assistant("again", 1, "Bash", {"command": "make"}), 9.0)
        self.assertIsNone(m.tripped(10.0))
        for n in range(7):
            m.feed(assistant(f"r{n}", 1, "Bash", {"command": "make"}), 10.0 + n)
        self.assertEqual(m.tripped(20.0).kind, "repeat")

    def test_the_stall_timer_resets_on_an_event_and_pauses_under_a_pending_tool_call(self):
        m = self.mon(stall_min=5, max_tool_min=30)
        m.feed(assistant("m1", 1), 0.0)
        self.assertIsNone(m.tripped(5 * MIN))
        self.assertEqual(m.tripped(5 * MIN + 1).kind, "stall")
        m.feed(assistant("m2", 1, "Bash", {"command": "build"}, call_id="c1"), 6 * MIN)
        self.assertIsNone(m.tripped(25 * MIN))
        self.assertEqual(m.tripped(36 * MIN + 1).kind, "tool")
        m.feed(tool_done("c1"), 37 * MIN)
        self.assertIsNone(m.tripped(40 * MIN))
        self.assertEqual(m.tripped(42 * MIN + 1).kind, "stall")

    def test_the_stall_timer_pauses_while_a_background_task_runs_and_resumes_when_none_do(self):
        m = self.mon(stall_min=5)
        m.feed({"type": "system", "subtype": "background_tasks_changed", "tasks": [{"task_id": "b1"}]}, 0.0)
        self.assertIsNone(m.tripped(60 * MIN))
        m.feed({"type": "system", "subtype": "background_tasks_changed", "tasks": []}, 61 * MIN)
        self.assertIsNone(m.tripped(66 * MIN))
        self.assertEqual(m.tripped(66 * MIN + 1).kind, "stall")


class ClientRun(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def run_client(self, cfg, proc, **kw):
        files = Files(self.root / "s.json", None, self.root / "d.json")
        return dispatch_job.run_client(cfg, {"model": "m", "effort": "low", "branch": "dispatch/x"}, "dispatch1", self.root, "go",
                                       self.root / "log" / "x.log", files, popen=lambda *a, **k: proc,
                                       poll_s=0.01, **kw)

    def test_a_trip_ends_the_client_and_keeps_the_stream_so_far(self):
        proc = FakeClient([assistant("m1", 60), assistant("m2", 60), assistant("m3", 60)], code=1)
        cfg = make_config(self.root, budgets=(("max_tokens", 100.0),))
        out = self.run_client(cfg, proc, kill=lambda p: setattr(p, "killed", True))
        self.assertEqual((out.stop.kind, out.tokens, proc.killed), ("tokens", 120, True))
        self.assertEqual((self.root / "log" / "x.log").read_bytes().count(b"\n"), 2)

    def test_wall_time_trips_on_the_clock_and_a_clean_run_has_no_stop(self):
        ticks = itertools.count(0, 10 * 60)
        cfg = make_config(self.root, budgets=(("max_wall_min", 15.0),))
        out = self.run_client(cfg, FakeClient([assistant("m1"), assistant("m2"), assistant("m3")]), clock=lambda: float(next(ticks)),
                              kill=lambda p: None)
        self.assertEqual(out.stop.kind, "wall")
        clean = self.run_client(make_config(self.root), FakeClient([assistant("m1"), result_event()]))
        self.assertEqual((clean.stop, clean.code, clean.tokens), (None, 0, 10))

    def test_the_branch_is_pushed_once_before_the_wall_budget_ends_the_client(self):
        ticks = itertools.count(0, 4 * 60)
        pushes = []
        cfg = make_config(self.root, budgets=(("max_wall_min", 10.0),))
        out = self.run_client(cfg, FakeClient([assistant("m1"), assistant("m2")]), clock=lambda: float(next(ticks)),
                              kill=lambda p: None, run=lambda cmd, **k: pushes.append(cmd) or completed())
        self.assertEqual(out.stop.kind, "wall")
        pushes = [cmd for cmd in pushes if "push" in cmd]
        self.assertEqual(len(pushes), 1)
        self.assertEqual(pushes[0][-3:], ["push", "origin", "HEAD:refs/heads/dispatch/x"][-3:])
        self.assertFalse(dispatch_job.push_branch(self.root, "b", lambda *a, **k: completed(code=1)))

    def test_a_wall_push_under_a_pre_push_hook_is_one_short_try_and_the_job_still_ends_at_the_wall(self):
        hooks = self.root / "hooks"
        hooks.mkdir()
        (hooks / "pre-push").write_text("#!/bin/sh\n", encoding="utf-8")
        ticks = itertools.count(0, 4 * 60)
        limits = []

        def run(cmd, **kw):
            if "--git-path" in cmd:
                return completed(str(hooks))
            if "push" in cmd:
                limits.append(kw.get("timeout"))
                raise subprocess.TimeoutExpired(cmd, kw.get("timeout") or 0)
            return completed()

        cfg = make_config(self.root, budgets=(("max_wall_min", 10.0),))
        out = self.run_client(cfg, FakeClient([assistant("m1"), assistant("m2")]), clock=lambda: float(next(ticks)),
                              kill=lambda p: None, run=run)
        self.assertEqual((out.stop.kind, limits), ("wall", [dispatch_job.PUSH_S]))

    def test_a_branch_push_that_timed_out_counts_when_origin_holds_head(self):
        def run(cmd, **kw):
            if "push" in cmd:
                raise subprocess.TimeoutExpired(cmd, 1)
            return completed("c" * 40 + "\trefs/heads/b\n" if "ls-remote" in cmd else "c" * 40 + "\n")
        self.assertTrue(dispatch_job.push_branch(self.root, "b", run))

        def behind(cmd, **kw):
            return completed("d" * 40 + "\trefs/heads/b\n") if "ls-remote" in cmd else run(cmd)
        self.assertFalse(dispatch_job.push_branch(self.root, "b", behind))


class Stops(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root, budgets=(("max_tokens", 50.0),))
        self.cfg.repo.mkdir(parents=True)
        self.sent = []

    def git(self, args, **kw):
        if "--git-common-dir" in args:
            return completed("")
        if "rev-parse" in args:
            return completed(HEAD + "\n")
        if "add" in args:
            Path(args[args.index("add") + 3]).mkdir(parents=True, exist_ok=True)
        return completed()

    def go(self, hub, events, run=None, safety=False, kind="task"):
        rec = dispatch_state.new_record("x", kind, "do x", "sonnet", "high", safety, None, intent="keep the gate closed." if safety else None)
        rec.update(lane="dispatch1", **({"pr": 7, "head": HEAD} if kind == "fix" else {}))
        proc = FakeClient(events, code=1)
        with mock.patch("tasks.dispatch_job.footer", return_value="You are dispatch1.\n\nTask: x"), \
                mock.patch("tasks.dispatch_budget.kill_tree", lambda p: None), \
                mock.patch("tasks.dispatch_job.time.monotonic", lambda: 0.0):
            return dispatch_run.run_job(self.cfg, mock.Mock(), rec, hub, lambda key, text: self.sent.append(text) or text,
                                        run=run or self.git, popen=lambda *a, **k: proc, fill=lambda: None)

    def test_a_budget_trip_is_stopped_by_kind_keeps_its_pull_request_and_is_reported(self):
        out = self.go(FakeHub(raw_pull(draft=True, branch="dispatch/x")), [assistant("m1", 80)])
        self.assertEqual((out["state"], out["stop"], out["pr"], out["tokens"]), ("stopped", "tokens", 7, 80))
        self.assertIn("stopped: tokens", self.sent[0])
        self.assertEqual(dispatch_state.read_all(self.cfg.state_dir)[0]["stop"], "tokens")

    def test_a_job_that_exits_with_uncommitted_work_is_unfinished_locked_and_reported(self):
        calls = []

        def git(args, **kw):
            calls.append(args)
            if "status" in args:
                return completed(" M a.py")
            if "lock" in args:
                return completed()
            return self.git(args, **kw)

        out = self.go(FakeHub(), [assistant("m1", 10), result_event()], run=git)
        self.assertEqual(out["state"], "unfinished")
        self.assertIn("uncommitted", out["note"])
        self.assertTrue(any("lock" in c for c in calls))
        self.assertIn("unfinished", self.sent[0])

    def test_a_budget_stop_with_a_dirty_tree_is_unfinished_locked_and_keeps_the_reason(self):
        calls = []

        def git(args, **kw):
            calls.append(args)
            if "status" in args:
                return completed(" M a.py")
            return self.git(args, **kw)
        out = self.go(FakeHub(), [assistant("m1", 80)], run=git)
        self.assertEqual((out["state"], out["stop"]), ("unfinished", "tokens"))
        self.assertIn("stopped (tokens: 80 is over max_tokens 50) with uncommitted work", out["note"])
        self.assertTrue(any("lock" in c for c in calls))

    def test_a_safety_draft_github_refuses_keeps_its_reason_and_the_body_file_alone_leaves_it_blocked(self):
        body = dispatch_job.BODY_FILE
        refused = "the safety pull request could not be opened: gh pr create failed: refused"
        cases = (("the body file only", f"?? {body}\n", "blocked", refused),
                 ("the body file and a stray file", f"?? {body}\n?? stray.txt\n", "unfinished", f"blocked ({refused}) with uncommitted work in "))
        for name, status, state, note in cases:
            with self.subTest(name):
                def git(args, status=status, **kw):
                    if "status" in args:
                        return completed(status)
                    out = self.git(args, **kw)
                    if "worktree" in args and "add" in args:
                        (Path(args[args.index("add") + 3]) / body).write_text("# Gate\n\nHow it keeps the intent.", encoding="utf-8")
                    return out
                hub = FakeHub()
                hub.create_fails = True
                out = self.go(hub, [assistant("m1", 10), result_event()], run=git, safety=True)
                self.assertEqual((out["state"], out["pr"]), (state, None))
                self.assertIn(note, out["note"])

    def test_a_round_that_ends_at_its_pull_request_with_uncommitted_work_is_stopped_on_it_and_locked(self):
        for name, kind, end, safety in (("a task at its draft", "task", {}, False),
                                        ("a fix round its end armed", "fix", {"state": "armed", "note": "auto-merge armed"}, False),
                                        ("a safety task at its draft", "task", {}, True),
                                        ("a safety fix round its end armed", "fix", {"state": "armed", "note": "auto-merge armed"}, True)):
            with self.subTest(name):
                calls, hub = [], FakeHub(raw_pull(draft=kind == "task", armed=bool(end), branch="dispatch/x"))

                def git(args, calls=calls, **kw):
                    calls.append(args)
                    return completed(" ?? stray.txt") if "status" in args else self.git(args, **kw)
                with mock.patch("tasks.dispatch_end.handle", return_value=end):
                    out = self.go(hub, [assistant("m1", 10), result_event()], run=git, kind=kind, safety=safety)
                self.assertEqual((out["state"], out["stop"], out["pr"]), ("stopped", dispatch_job.KEPT_STOP, 7))
                self.assertIn("with uncommitted work in", out["note"])
                self.assertTrue(any("lock" in c for c in calls))
                disarmed = bool(end) and not safety
                self.assertEqual(("disarm 7" in hub.calls, hub.pulls[7]["autoMergeRequest"] is None), (disarmed, disarmed or not end))
                self.assertEqual(dispatch_retry.pause(out), dispatch_job.KEPT_STOP)
                self.assertEqual(dispatch_retry._budget_fix(out), not safety)

    def test_a_fix_round_that_ends_on_a_green_pull_request_with_uncommitted_work_is_never_armed(self):
        hub = FakeHub(raw_pull(branch="dispatch/x"))

        def git(args, **kw):
            return completed(" ?? stray.txt") if "status" in args else self.git(args, **kw)
        out = self.go(hub, [assistant("m1", 10), result_event()], run=git, kind="fix")
        self.assertEqual((out["state"], out["stop"], "arm 7" in hub.calls, hub.pulls[7]["autoMergeRequest"]),
                         ("stopped", dispatch_job.KEPT_STOP, False, None))

    def test_a_clean_exit_with_no_pull_request_stays_blocked(self):
        out = self.go(FakeHub(), [assistant("m1", 10), result_event()])
        self.assertEqual(out["state"], "blocked")

    def test_a_client_that_dies_with_no_result_is_a_counted_failed_fault(self):
        out = self.go(FakeHub(), [])
        self.assertEqual((out["state"], out["fault"]), ("failed", "failed"))

    def test_the_fix_rounds_cap_is_recorded_as_a_stop_of_its_kind(self):
        rec = job(round=2)
        done = [dispatch_state.new_record("x", "fix", "do x", "sonnet", "high", False, None, n) for n in (1, 2)]
        out = dispatch_run.start_fix(self.cfg, FakeHub(raw_pull()), rec, [rec, *done], "red", lambda k, t: t, mock.Mock())
        self.assertEqual((rec["state"], rec["stop"]), ("blocked", "fix_rounds"))
        self.assertIn("after 2 fix rounds", out)

    def test_a_retry_through_brief_pr_does_not_use_up_a_fix_round(self):
        rec = job(round=2)
        retry = dispatch_state.new_record("x", "fix", "do x", "sonnet", "high", False, None, 1)
        retry["retry"] = "resume"
        fix = dispatch_state.new_record("x", "fix", "do x", "sonnet", "high", False, None, 2)
        popen = mock.Mock(return_value=mock.Mock(pid=9))
        out = dispatch_run.start_fix(self.cfg, FakeHub(raw_pull()), rec, [rec, retry, fix], "red", lambda k, t: t, popen)
        self.assertIn("fix job 2 for #7 started", out)

    def test_a_fix_that_failed_on_a_config_error_does_not_use_up_a_fix_round_or_its_retry(self):
        rec = job(round=2)
        first, second = (dispatch_state.new_record("x", "fix", "do x", "sonnet", "high", False, None, n) for n in (1, 2))
        second.update(state="blocked", config=True)
        popen = mock.Mock(return_value=mock.Mock(pid=9))
        out = dispatch_run.start_fix(self.cfg, FakeHub(raw_pull()), rec, [rec, first, second], "red", lambda k, t: t, popen)
        self.assertIn("fix job 2 for #7 started", out)
        self.assertEqual(dispatch_retry.faulted([second]), [])

    def test_status_counts_stops_by_kind_and_the_lost_and_unverified_jobs(self):
        recs = [job(stop="tokens"), job(stop="tokens", round=1), job(fault="lost", round=2), job(fault="unverified", round=3),
                job(hand_armed=True, round=4, rechecks=2)]
        self.assertEqual(dispatch_state.counts(recs),
                         "lost 1, unverified 1, failed 0; stops: tokens 2; armed after a hand check 1; armed by the owner 0; answered by a person 0; rechecks 2")


class Retry(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root)
        self.sent, self.said, self.calls = [], [], []
        self.popen = mock.Mock(return_value=mock.Mock(pid=4242))

    def notify(self, key, text):
        self.sent.append(text)
        return text

    def run_git(self, ahead):
        def run(cmd, **kw):
            self.calls.append(cmd)
            return completed(f"{ahead}\n" if "rev-list" in cmd else "")
        return run

    def retry(self, records, ahead=0, hub=None):
        for r in records:
            dispatch_state.write(self.cfg.state_dir, r)
        dispatch_retry.retry_all(self.cfg, hub or FakeHub(raw_pull(branch=OTHER)), records, self.notify, self.said.append,
                                 self.popen, self.run_git(ahead))
        return dispatch_state.read_all(self.cfg.state_dir)

    def test_a_faulted_job_whose_pull_request_is_merged_or_closed_is_settled_not_retried(self):
        for state in ("MERGED", "CLOSED"):
            with self.subTest(state=state):
                self.popen.reset_mock()
                recs = self.retry([job(state="lost", fault="lost")], ahead=3, hub=FakeHub(raw_pull(state=state)))
                self.assertEqual([r["state"] for r in recs], [state.lower()])
                self.popen.assert_not_called()
                self.assertIn(f"is {state.lower()}: no retry", self.said[-1])

    def test_a_retry_waits_while_the_build_slot_or_the_gpu_is_held(self):
        for held in ("the build slot is held by other-tree 3m", "the GPU holds ollama x 9 GB", None):
            with self.subTest(held=held):
                self.popen.reset_mock()
                self.said.clear()
                lost = job(state="lost", fault="lost", pr=None, head=None)
                dispatch_state.write(self.cfg.state_dir, lost)
                dispatch_retry.retry_all(self.cfg, FakeHub(raw_pull(branch=OTHER)), [lost], self.notify, self.said.append,
                                         self.popen, self.run_git(0), machine=lambda cfg, why=held: why)
                self.assertEqual(self.popen.called, held is None)
                if held:
                    self.assertEqual(self.said, [f"x: its retry waits: {held}"])

    def test_a_retry_that_starts_a_round_is_held_by_the_start_gate_for_each_cause_with_its_own_line(self):
        self.cfg = self.cfg._replace(min_free_gb=8, max_jobs=1)
        busy = job(state="running", runner_pid=1, round=5, item="y")
        rows = [("free memory cannot be read", lambda: None, [], "x: its retry waits: free memory cannot be read, so min_free_gb 8"),
                ("free memory under min_free_gb", lambda: 3.0, [], "x: its retry waits for 8 GB of free memory"),
                ("no free job slot", lambda: 20.0, [busy], "x: its retry waits for a free job slot"),
                ("the machine gate", lambda: 20.0, [], "x: its retry waits: the GPU holds ollama x 9 GB")]
        for name, free, others, line in rows:
            with self.subTest(name), mock.patch("agent_tools.lane_status.alive", return_value=True):
                shutil.rmtree(self.cfg.state_dir, ignore_errors=True)
                self.popen.reset_mock()
                self.said.clear()
                lost = job(state="lost", fault="lost", pr=None, head=None)
                for rec in [lost, *others]:
                    dispatch_state.write(self.cfg.state_dir, rec)
                dispatch_retry.retry_all(self.cfg, FakeHub(raw_pull(branch=OTHER)), [lost, *others], self.notify, self.said.append,
                                         self.popen, self.run_git(0), free=free,
                                         machine=lambda cfg: "the GPU holds ollama x 9 GB")
                self.popen.assert_not_called()
                self.assertTrue(self.said[0].startswith(line), self.said)
        shutil.rmtree(self.cfg.state_dir, ignore_errors=True)
        lost = job(state="lost", fault="lost", pr=None, head=None)
        dispatch_state.write(self.cfg.state_dir, lost)
        dispatch_retry.retry_all(self.cfg, FakeHub(raw_pull(branch=OTHER)), [lost], self.notify, self.said.append, self.popen,
                                 self.run_git(0), free=lambda: 20.0, machine=lambda cfg: None)
        self.popen.assert_called_once()

    def test_a_block_is_reported_with_no_gate_while_free_memory_cannot_be_read(self):
        self.cfg = self.cfg._replace(min_free_gb=8, max_jobs=1)
        first = job(state="failed", fault="failed", pr=None, retry="fresh", round=1)
        for rec in (job(state="failed", fault="failed", pr=None), first):
            dispatch_state.write(self.cfg.state_dir, rec)
        with mock.patch.object(dispatch_run, "start_gate", side_effect=AssertionError("no gate for a block")):
            dispatch_retry.retry_all(self.cfg, FakeHub(raw_pull(branch=OTHER)), [job(state="failed", fault="failed", pr=None), first],
                                     self.notify, self.said.append, self.popen, self.run_git(0), free=lambda: None,
                                     machine=lambda cfg: "the GPU holds x 9 GB")
        self.assertEqual(dispatch_state.read_all(self.cfg.state_dir)[-1]["state"], "blocked")
        self.popen.assert_not_called()

    def test_a_lost_job_with_no_commits_restarts_fresh_and_keeps_its_fault(self):
        lost = job(state="lost", fault="lost", pr=None, head=None, worktree="/old")
        recs = self.retry([lost])
        new = recs[-1]
        self.assertEqual((new["kind"], new["retry"], new["round"], new["prev_worktree"]), ("task", "fresh", 1, "/old"))
        self.assertEqual((recs[0]["state"], recs[0]["fault"]), ("lost", "lost"))
        self.assertEqual(new["runner_pid"], 4242)

    def test_commits_and_a_pull_request_retry_through_brief_pr_as_a_fix_job_after_a_disarm(self):
        hub = FakeHub(raw_pull(armed=True))
        recs = self.retry([job(state="lost", fault="lost")], ahead=3, hub=hub)
        self.assertEqual((recs[-1]["kind"], recs[-1]["retry"], recs[-1]["pr"]), ("fix", "resume", 7))
        self.assertIn("disarm 7", hub.calls)

    def test_commits_with_no_pull_request_resume_the_task_on_its_branch(self):
        recs = self.retry([job(state="failed", fault="failed", pr=None)], ahead=2)
        self.assertEqual((recs[-1]["kind"], recs[-1]["retry"]), ("task", "resume"))

    def test_a_second_fault_is_blocked_and_reported_once_not_retried(self):
        first = job(state="failed", fault="failed", pr=None, retry="fresh", round=1)
        recs = self.retry([job(state="failed", fault="failed", pr=None), first])
        self.assertEqual(self.popen.call_count, 0)
        self.assertEqual((recs[-1]["state"], recs[-1]["fault"]), ("blocked", "failed"))
        self.assertEqual(len(self.sent), 1)
        self.assertIn("failed again after one retry", self.sent[0])

    def test_only_a_tool_stop_is_retried_and_twice_is_a_build_lock_block(self):
        for stop in ("tokens", "wall", "stall", "repeat"):
            self.assertEqual(dispatch_retry.faulted([job(state="stopped", stop=stop)]), [])
        recs = self.retry([job(state="stopped", stop="tool", pr=None, stop_call="Bash find /")])
        self.assertEqual(recs[-1]["retry"], "fresh")
        self.assertEqual(recs[-1]["avoid_call"], "Bash find /")
        for holder, note in (("tree-a 5m", "build lock held by tree-a 5m"),
                             (None, "a tool call pending too long, the build lock free")):
            again = self.retry([recs[0], job(state="stopped", stop="tool", pr=None, retry="fresh", round=1, holder=holder)])
            self.assertEqual(again[-1]["note"], note)

    def test_a_retry_waits_for_a_free_slot(self):
        self.cfg = self.cfg._replace(max_jobs=1)
        busy = job(state="running", runner_pid=1, round=5, item="y")
        with mock.patch("agent_tools.lane_status.alive", return_value=True):
            recs = self.retry([job(state="lost", fault="lost", pr=None), busy])
        self.assertEqual(len(recs), 2)
        self.assertIn("waits for a free job slot", self.said[0])

    def test_the_kept_worktree_goes_before_the_retry_and_a_fix_is_made_on_the_remote_branch(self):
        old = self.root / "old"
        old.mkdir()
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return completed()
        fresh = job(kind="task", retry="fresh", prev_worktree=str(old), round=1, pr=None)
        dispatch_job.make_worktree(self.cfg, fresh, run)
        self.assertEqual(next(c for c in calls if "remove" in c)[-3:], ["remove", "--force", str(old)])
        self.assertEqual(calls[-1][-5:-2], ["add", "-B", "dispatch/x"])
        self.assertTrue(calls[-1][-1].endswith("origin/main"))
        calls.clear()
        dispatch_job.make_worktree(self.cfg, job(kind="fix", prev_worktree=str(old), round=1), run)
        self.assertEqual(next(c for c in calls if "remove" in c)[-3:], ["remove", "--force", str(old)])
        self.assertEqual(calls[-1][-1], "origin/dispatch/x")
        calls.clear()
        dispatch_job.make_worktree(self.cfg, job(kind="task", retry="resume", round=1), run)
        add = next(c for c in calls if "add" in c)
        self.assertEqual(add[-1], "dispatch/x")
        self.assertEqual(calls[calls.index(add) + 1:][0][-2:], ["origin", "dispatch/x"])
        self.assertEqual(calls[-1][-3:], ["merge", "--ff-only", "origin/dispatch/x"])

    def test_an_earlier_worktree_with_work_or_a_lock_is_never_removed(self):
        old = self.root / "old"
        old.mkdir()
        calls = []
        cases = [("dirty", lambda c: completed(" M a.py") if "status" in c else completed()),
                 ("locked", lambda c: completed(f"worktree {old}\nlocked reason\n") if "list" in c else completed())]
        for label, answer in cases:
            with self.subTest(label):
                calls.clear()

                def run(cmd, answer=answer, **kw):
                    calls.append(cmd)
                    return answer(cmd)
                with self.assertRaises(JobError) as ctx:
                    dispatch_job.make_worktree(self.cfg, job(kind="task", retry="fresh", prev_worktree=str(old), round=1), run)
                self.assertIn("nothing was removed", str(ctx.exception))
                self.assertFalse(any("remove" in c or "add" in c for c in calls))

    def test_remove_worktree_leaves_a_locked_tree(self):
        tree = self.root / "t"
        tree.mkdir()

        def run(cmd, **kw):
            return completed("", 128, "cannot remove a locked working tree") if "remove" in cmd else completed()
        with self.assertRaises(JobError):
            dispatch_job.remove_worktree(self.cfg, {"worktree": str(tree)}, run)
        self.assertTrue(tree.exists())
        calls = []
        dispatch_job.remove_worktree(self.cfg, {"worktree": str(tree)}, lambda c, **k: calls.append(c) or completed())
        self.assertEqual(calls[-1][-3:], ["remove", "--force", str(tree)])

    def test_a_retry_of_a_faulted_job_whose_tree_has_work_and_had_its_continued_round_is_unfinished_and_locked(self):
        tree = self.root / "kept"
        tree.mkdir()
        rec = job(state="failed", pr=None, worktree=str(tree), round=1)
        calls, told = [], []

        def run(cmd, **kw):
            calls.append(cmd)
            return completed(" M a.py") if "status" in cmd else completed()
        before = job(state="stopped", stop="wall", pr=None, continued="wall", round=0)
        out = dispatch_retry.start(self.cfg, FakeHub(), rec, [before, rec], lambda k, t: told.append(t) or t, mock.Mock(), run)
        self.assertEqual(rec["state"], "unfinished")
        self.assertIn("no retry", out)
        self.assertTrue(any("lock" in c for c in calls))
        self.assertTrue(told)

    def test_a_fix_retry_keeps_a_tree_with_unpushed_commits_and_any_other_retry_goes_on(self):
        for pr, unpushed, kept in ((7, 2, True), (7, 0, False), (None, 2, False)):
            with self.subTest(pr=pr, unpushed=unpushed):
                tree = self.root / f"kept-{pr}-{unpushed}"
                tree.mkdir(exist_ok=True)
                rec = job(state="failed", pr=pr, worktree=str(tree), round=0)

                def run(cmd, tree=tree, unpushed=unpushed, **kw):
                    if "rev-list" in cmd:
                        return completed(f"{unpushed if str(tree) in cmd else 3}\n")
                    return completed("")
                out = dispatch_retry.start(self.cfg, FakeHub(raw_pull()), rec, [rec], self.notify, self.popen, run)
                self.assertEqual("has unpushed commits" in out, kept)
                self.assertEqual(rec["state"], "unfinished" if kept else "failed")

    def test_a_fix_retry_whose_tree_git_cannot_count_is_kept_and_says_git_could_not_say(self):
        tree = self.root / "kept-unreadable"
        tree.mkdir()
        rec = job(state="failed", pr=7, worktree=str(tree), round=0)

        def run(cmd, **kw):
            if "rev-list" in cmd:
                return completed("", 128) if str(tree) in cmd else completed("3\n")
            return completed("")
        out = dispatch_retry.start(self.cfg, FakeHub(raw_pull()), rec, [rec], self.notify, self.popen, run)
        self.assertIn("git could not say it has none", out)
        self.assertEqual(rec["state"], "unfinished")

    def test_fill_reports_a_lost_job_and_retries_it_unless_its_own_gate_holds(self):
        for held, want in ((None, [("lost", "lost", None), ("running", None, "fresh")]),
                           ("the build slot is held by other-tree 3m", [("lost", "lost", None)])):
            with self.subTest(held=held):
                shutil.rmtree(self.cfg.state_dir, ignore_errors=True)
                self.popen.reset_mock()
                self.said.clear()
                dispatch_state.write(self.cfg.state_dir, job(state="running", runner_pid=99999, pr=None))
                with mock.patch("agent_tools.lane_status.alive", return_value=False), \
                        mock.patch("tasks.dispatch.lines_of", return_value=[]), \
                        mock.patch("tasks.stop_writes.reason", return_value=None):
                    dispatch.fill(self.cfg, self.said.append, popen=self.popen, run=self.run_git(0), hub=FakeHub(),
                                  notify=self.notify, machine=lambda cfg, why=held: why)
                self.assertIn("x lost: its runner died", self.sent[-1])
                recs = dispatch_state.read_all(self.cfg.state_dir)
                self.assertEqual([(r["state"], r["fault"], r.get("retry")) for r in recs], want)
                self.assertEqual(any("its retry waits" in line for line in self.said), held is not None)


class Routing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root)

    def sends(self, home):
        with mock.patch("tasks.pr_notify.note", return_value="noted") as note:
            dispatch_notify.notifier(self.cfg, mock.Mock(), home)("key", "x #7 draft")
        return note.call_args

    def test_reports_go_to_the_named_sessions_own_inbox_when_it_has_one(self):
        inbox = self.root / ".claude" / "demo-inbox" / "lane1.json"
        inbox.parent.mkdir(parents=True)
        inbox.write_text("{}", encoding="utf-8")
        call = self.sends(self.root)
        self.assertEqual(call.args[3], "x #7 draft")
        self.assertEqual(call.kwargs["to"](None, "demo"), inbox)

    def test_a_session_inbox_whose_pipe_does_not_answer_hands_the_line_to_the_project_inbox(self):
        inbox = self.root / ".claude" / "demo-inbox" / "lane1.json"
        inbox.parent.mkdir(parents=True)
        inbox.write_text("{}", encoding="utf-8")
        answers = ["notify: the line for key is unsent, pipe closed (FileNotFoundError)", "noted: for lane1"]
        with mock.patch("tasks.pr_notify.note", side_effect=answers) as note:
            said = dispatch_notify.notifier(self.cfg, mock.Mock(), self.root)("key", "x asked")
        self.assertEqual(said, "noted: for lane1")
        self.assertEqual(note.call_args_list[1].args[3], "for lane1 (its inbox does not answer): x asked")
        self.assertNotIn("to", note.call_args_list[1].kwargs)

    def test_a_failed_session_tell_with_no_project_inbox_is_returned_unsent_so_it_is_resent(self):
        inbox = self.root / ".claude" / "demo-inbox" / "lane1.json"
        inbox.parent.mkdir(parents=True)
        inbox.write_text("{}", encoding="utf-8")
        unsent = "notify: the line for key is unsent, pipe closed (FileNotFoundError)"
        with mock.patch("tasks.pr_notify.note", side_effect=[unsent, ""]):
            said = dispatch_notify.notifier(self.cfg, mock.Mock(), self.root)("key", "x asked")
        self.assertEqual(said, unsent)
        self.assertTrue(said.startswith(dispatch_notify.UNSENT))

    def test_with_no_inbox_for_the_name_the_project_inbox_gets_the_line_naming_the_session(self):
        call = self.sends(self.root)
        self.assertEqual(call.args[3], "for lane1 (its inbox is gone): x #7 draft")
        self.assertNotIn("to", call.kwargs)

    def test_a_ci_line_of_a_job_branch_goes_to_report_to_and_any_other_to_the_project_inbox(self):
        dispatch_state.write(self.cfg.state_dir, job())
        run = (5, "dispatch/x", HEAD, "success", 1, "CI")
        with mock.patch.object(dispatch_event, "load", return_value=self.cfg), \
                mock.patch("tasks.dispatch_notify.notifier") as notifier, \
                mock.patch.object(ci_line.pr_notify, "told", return_value=False), \
                mock.patch.object(ci_line.ci_green, "low", return_value=False), \
                mock.patch.object(ci_line, "rerun", return_value=False), \
                mock.patch.object(ci_line, "test_workflow", return_value="CI"), \
                mock.patch.object(ci_line, "settled_green", return_value=True), \
                mock.patch.object(ci_line, "attempt_after_rerun", return_value=False), \
                mock.patch.object(ci_line.pr_notify, "note", return_value="project") as project:
            notifier.return_value = lambda key, text: f"report_to: {text}"
            self.assertEqual(ci_line.announce(mock.Mock(), "demo", mock.Mock(), run), [f"report_to: CI 5 dispatch/x@{HEAD[:12]}: green"])
            project.assert_not_called()
            self.assertEqual(ci_line.announce(mock.Mock(), "demo", mock.Mock(), (6, "feat/y", HEAD, "success", 1, "CI")), ["project"])


class Events(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_config(Path(self.tmp.name))
        dispatch_state.write(self.cfg.state_dir, job())

    def fire(self, branch="dispatch/x", held=False):
        with mock.patch.object(dispatch_event, "load", return_value=self.cfg), \
                mock.patch("tasks.dispatch.handle_pull", side_effect=lambda cfg, n, say, **k: say(f"#{n}: armed")) as handle:
            return dispatch_event.fire(mock.Mock(), "demo", branch, held), handle

    def test_a_finished_run_on_a_job_branch_runs_the_handler_on_its_pull_request(self):
        out, handle = self.fire()
        self.assertEqual(out, ["dispatch #7: armed"])
        self.assertEqual(handle.call_args.args[1], 7)

    def test_another_branch_or_a_red_run_whose_rerun_waits_runs_nothing(self):
        for branch, held in (("feat/y", False), ("dispatch/x", True)):
            out, handle = self.fire(branch, held)
            self.assertEqual(out, [])
            handle.assert_not_called()

    def test_a_merge_or_close_starts_one_detached_fill_only_where_it_can_run(self):
        cases = [
            ("a dispatch project", True, None, "dispatch fill started (pid 4242)", 1),
            ("a project with no dispatch block", False, None, None, 0),
            ("writes stopped", True, "stop-writes is set", None, 0),
        ]
        for what, has_block, stopped, want, spawned in cases:
            with self.subTest(what):
                popen = mock.Mock(return_value=mock.Mock(pid=4242))
                with mock.patch.object(dispatch_event, "load", return_value=self.cfg if has_block else None), \
                        mock.patch.object(dispatch_event.stop_writes, "reason", return_value=stopped):
                    out = dispatch_event.start_fill(mock.Mock(), "demo", popen)
                self.assertEqual(out, [want] if want else [])
                self.assertEqual(popen.call_count, spawned)
                if spawned:
                    self.assertEqual(popen.call_args.args[0][-4:], ["dispatch", "fill", "--project", self.cfg.project])

    def test_the_webhook_fill_hook_runs_the_dispatch_event(self):
        with mock.patch.object(dispatch_event, "start_fill", return_value=["f"]) as start:
            self.assertEqual(gh_webhook._hook(mock.Mock(), "demo", mock.Mock(), gh_webhook.FILL, None), ["f"])
        start.assert_called_once()

    def test_the_webhook_hook_for_a_ci_line_runs_the_dispatch_event_with_the_runs_branch_and_hold(self):
        run = (5, "dispatch/x", HEAD, "failure", 1, "CI")
        with mock.patch.object(ci_line, "announce", return_value=["a"]), \
                mock.patch.object(gh_webhook.land_event, "fire", return_value=["l"]), \
                mock.patch.object(ci_line, "held", return_value=True), \
                mock.patch.object(dispatch_event, "fire", return_value=["d"]) as fire:
            out = gh_webhook._hook(mock.Mock(), "demo", mock.Mock(), gh_webhook.CI_LINE, run)
        self.assertEqual(out, ["a", "l", "d"])
        fire.assert_called_once_with(mock.ANY, "demo", "dispatch/x", True)

    def test_the_pass_over_a_pull_request_ends_with_the_dispatch_step(self):
        proj = mock.Mock()
        proj.name = "demo"
        quiet = {name: mock.Mock(return_value="") for name in ("_ready", "_signed", "_armed", "_arm_approved")}
        with mock.patch.multiple(pr_watch, _withdraw_superseded=mock.Mock(return_value=[]), _next=mock.Mock(return_value="next"),
                                 **quiet),                 mock.patch.object(pr_watch.pr_ready, "skips", return_value=False),                 mock.patch.object(pr_watch.pr_ready, "after_ready"),                 mock.patch.object(pr_watch.pr_ready, "step", return_value=""),                 mock.patch.object(pr_watch.pr_check_pass, "taken", return_value=None),                 mock.patch.object(pr_watch.pr_check_pass, "shown", return_value=""),                 mock.patch.object(pr_watch.pr_lane, "step", return_value=""),                 mock.patch.object(dispatch_event, "step", return_value="; dispatch #7: armed") as step:
            line = pr_watch._step_after(mock.Mock(), proj, mock.Mock(), {"number": 7, "head": HEAD}, {}, False)
        self.assertEqual(line, "next; dispatch #7: armed")
        self.assertEqual(step.call_args.args[1:], ("demo", 7))

    def test_the_pr_watch_pass_runs_the_handler_for_a_job_pull_request_only(self):
        with mock.patch.object(dispatch_event, "load", return_value=self.cfg), \
                mock.patch("tasks.dispatch.handle_pull", side_effect=lambda cfg, n, say, **k: say("#7: armed")):
            self.assertEqual(dispatch_event.step(mock.Mock(), "demo", 7), "; dispatch #7: armed")
            self.assertEqual(dispatch_event.step(mock.Mock(), "demo", 9), "")
        with mock.patch.object(dispatch_event, "load", return_value=None):
            self.assertEqual(dispatch_event.step(mock.Mock(), "demo", 7), "")


class ArmHold(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_config(Path(self.tmp.name), arm="hold")
        self.sent, self.said = [], []

    def handle(self, hub, rec):
        dispatch_state.write(self.cfg.state_dir, rec)
        dispatch.handle_pull(self.cfg, 7, self.said.append, hub, lambda k, t: self.sent.append(t) or t, mock.Mock())
        return next(r for r in dispatch_state.read_all(self.cfg.state_dir) if r["item"] == "x")

    def test_a_ready_non_safety_pull_request_stays_unarmed_and_report_to_is_told_once(self):
        hub = FakeHub(raw_pull())
        rec = self.handle(hub, job())
        self.assertEqual(rec["state"], "ready")
        self.assertNotIn("arm 7", hub.calls)
        self.assertEqual(self.sent, ["x #7 ready, check it"])
        self.handle(hub, rec)
        self.assertEqual(self.sent, ["x #7 ready, check it"])

    def test_the_arm_after_the_check_is_counted_as_a_hand_arm_and_moves_it_to_merge_ready(self):
        hub = FakeHub(raw_pull(armed=True))
        rec = self.handle(hub, job(state="ready"))
        self.assertEqual((rec["state"], rec["hand_armed"]), ("merge-ready", True))
        self.assertNotIn("arm 7", hub.calls)
        other = FakeHub(raw_pull(armed=True))
        self.assertFalse(self.handle(other, job(state="armed"))["hand_armed"])

    def test_an_overlap_hold_and_a_safety_pull_request_keep_their_own_states(self):
        both = FakeHub(raw_pull(), raw_pull(number=6, files=("src/a.py",)))
        dispatch_state.write(self.cfg.state_dir, job(item="y", pr=6))
        self.assertEqual(self.handle(both, job())["state"], "held")
        safety = FakeHub(raw_pull(files=("src/safe/x.py",), body="Design intent: x"))
        safety.pulls[8] = raw_pull(number=8, files=("src/safe/x.py",))
        with mock.patch.object(dispatch_cold, "evidence", return_value=good_evidence()):
            self.assertEqual(self.handle(safety, job(safety=True, intent="x"))["state"], "merge-ready")

    def test_the_default_still_arms_and_the_switch_takes_auto_or_hold_only(self):
        auto = make_config(Path(self.tmp.name))
        self.assertEqual(auto.arm, "auto")
        entry = {"client": "agent", "settings_flag": "--settings", "worktree_root": "t", "arm": "maybe"}
        proj = mock.Mock(github="o/demo", coordination=None)
        proj.name = "demo"
        with self.assertRaises(dispatch_config.DispatchError) as ctx:
            dispatch_config.parse(entry, proj, Path(self.tmp.name), Path(self.tmp.name))
        self.assertIn("auto", str(ctx.exception))
        entry["arm"] = "hold"
        self.assertEqual(dispatch_config.parse(entry, proj, Path(self.tmp.name), Path(self.tmp.name)).arm, "hold")


class MergeMethodConfig(unittest.TestCase):
    def test_merge_method_takes_merge_squash_or_rebase_and_defaults_to_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = mock.Mock(github="o/demo", coordination=None)
            proj.name = "demo"
            base = {"client": "agent", "settings_flag": "--settings", "worktree_root": "t"}
            parse = lambda extra: dispatch_config.parse({**base, **extra}, proj, Path(tmp), Path(tmp))
            self.assertEqual(parse({}).merge_method, "merge")
            for method in ("merge", "squash", "rebase"):
                self.assertEqual(parse({"merge_method": method}).merge_method, method)
            for bad in ("Squash", "ff", "", None):
                with self.assertRaises(dispatch_config.DispatchError) as ctx:
                    parse({"merge_method": bad})
                self.assertIn("merge, squash or rebase", str(ctx.exception))


class LeftoverFolder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.main = self.root / "repo"
        self.main.mkdir()
        self.cfg = make_config(self.root, repo=self.main, worktree_root=self.main / "trees")
        git = ["git", "-C", str(self.main), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        (self.main / "a.py").write_text("a = 1\n", encoding="utf-8")
        for args in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "base"]):
            subprocess.run(git + args, check=True, capture_output=True)
        (self.main / "a.py").write_text("a = 2\n", encoding="utf-8")
        self.left = self.main / "trees" / "dispatch-x-0"
        self.left.mkdir(parents=True)
        (self.left / "build.log").write_text("held open\n", encoding="utf-8")

    def test_a_folder_git_no_longer_lists_is_moved_aside_not_read_as_the_main_checkouts_uncommitted_work(self):
        self.assertTrue(dispatch_job.leftover(self.left))
        rec = {"worktree": str(self.left), "round": 0}
        with contextlib.redirect_stderr(io.StringIO()) as err:
            dispatch_job.remove_worktree(self.cfg, rec)
        moved = self.left.with_name("dispatch-x-0-orphan-0")
        self.assertEqual((self.left.exists(), (moved / "build.log").read_text(encoding="utf-8")), (False, "held open\n"))
        self.assertEqual(rec["orphan"], str(moved))
        self.assertIn("moved aside", err.getvalue())
        self.assertEqual((self.main / "a.py").read_text(encoding="utf-8"), "a = 2\n")

    def test_a_folder_that_cannot_be_moved_aside_keeps_its_files_and_raises(self):
        with mock.patch.object(Path, "rename", side_effect=PermissionError("in use")):
            with self.assertRaises(JobError) as ctx:
                dispatch_job.remove_worktree(self.cfg, {"worktree": str(self.left), "round": 0})
        self.assertIn("a folder git no longer lists", str(ctx.exception))
        self.assertTrue((self.left / "build.log").exists())

    def test_status_names_an_orphan_folder_until_it_is_gone(self):
        rec = job(state="merged", worktree=str(self.left), round=0)
        with contextlib.redirect_stderr(io.StringIO()):
            dispatch_job.remove_worktree(self.cfg, rec)
        lines = []
        with mock.patch("tasks.dispatch_state.read_all", return_value=[rec]), mock.patch("tasks.dispatch_state.reap_lost"):
            dispatch.status(self.cfg, lines.append, waiting=lambda r: None)
            shutil.rmtree(rec["orphan"])
            dispatch.status(self.cfg, lines.append, waiting=lambda r: None)
        self.assertIn("orphan folder", lines[0])
        self.assertNotIn("orphan folder", lines[1])

    def test_the_next_round_moves_the_earlier_leftover_aside_instead_of_refusing_on_the_main_checkouts_status(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return subprocess.run(cmd, **kw) if "rev-parse" in cmd or "status" in cmd else completed()
        rec = job(kind="task", retry="fresh", prev_worktree=str(self.left), round=1)
        with contextlib.redirect_stderr(io.StringIO()):
            dispatch_job.make_worktree(self.cfg, rec, run)
        self.assertFalse(self.left.exists())
        self.assertTrue(Path(rec["orphan"]).is_dir())
        self.assertTrue(any("add" in c for c in calls))

    def test_a_real_worktree_is_not_a_leftover(self):
        tree = self.main / "trees" / "real"
        subprocess.run(["git", "-C", str(self.main), "worktree", "add", "-q", "-b", "wt", str(tree)], check=True, capture_output=True)
        self.assertFalse(dispatch_job.leftover(tree))


def setUpModule():
    dispatch_fakes.unguarded()


if __name__ == "__main__":
    unittest.main()
