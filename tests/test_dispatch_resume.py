"""Dispatcher budgets that leave out cache reads and estimate cost, and resume of an unfinished job in its own worktree."""

import clean_env  # noqa: F401  # isort: skip
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_budget, dispatch_config, dispatch_job, dispatch_retry, dispatch_run, dispatch_state  # noqa: E402
from tasks.dispatch_job import JobError  # noqa: E402
from tests import dispatch_fakes  # noqa: E402
from tests.dispatch_fakes import FakeClient, FakeHub, completed, make_config, raw_pull  # noqa: E402
from tests.dispatch_fakes import result as result_event  # noqa: E402

HEAD = "a" * 40
PRICES = (("sonnet", (("cache_read", 0.3), ("input", 3.0), ("output", 15.0))),)


def message(msg_id, **usage):
    return {"type": "assistant", "message": {"id": msg_id, "usage": usage, "content": []}}


class Budgets(unittest.TestCase):
    def test_cache_reads_do_not_count_toward_max_tokens_and_are_kept_apart(self):
        m = dispatch_budget.Monitor({"max_tokens": 100.0}, 0.0)
        m.feed(message("m1", input_tokens=10, output_tokens=30, cache_creation_input_tokens=5,
                       cache_read_input_tokens=9_000_000), 1.0)
        self.assertEqual((m.tokens, m.cache_read), (45, 9_000_000))
        self.assertIsNone(m.tripped(2.0))
        m.feed(message("m2", output_tokens=56), 3.0)
        self.assertEqual(m.tripped(4.0).kind, "tokens")

    def test_the_cost_estimate_includes_cache_reads_and_trips_max_cost_usd(self):
        prices = dispatch_budget.price_of(PRICES, "vendor-Sonnet-5")
        m = dispatch_budget.Monitor({"max_cost_usd": 0.25}, 0.0, prices)
        m.feed(message("m1", input_tokens=10, cache_read_input_tokens=500_000), 1.0)
        self.assertAlmostEqual(m.cost_est, 0.15003)
        self.assertIsNone(m.tripped(2.0))
        m.feed(message("m2", cache_read_input_tokens=500_000), 3.0)
        self.assertEqual(m.tripped(4.0).kind, "cost")
        self.assertIsNone(dispatch_budget.Monitor({}, 0.0).cost_est)

    def test_prices_are_config_data_and_a_bad_table_is_refused(self):
        table = dispatch_config._prices({"Sonnet": {"input": 3, "output": 15}}, "demo")
        self.assertEqual(table, (("sonnet", (("input", 3.0), ("output", 15.0))),))
        for bad in ({"sonnet": {"tokens": 1}}, {"sonnet": {}}, {"sonnet": {"input": -1}}, ["sonnet"]):
            with self.assertRaises(dispatch_config.DispatchError):
                dispatch_config._prices(bad, "demo")


class Runs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.calls = []

    def git(self, args, **kw):
        self.calls.append(args)
        if "--git-common-dir" in args:
            return completed("")
        if "rev-parse" in args:
            return completed(HEAD + "\n")
        if "add" in args:
            Path(args[args.index("add") + 3]).mkdir(parents=True, exist_ok=True)
        return completed()

    def go(self, cfg, events, rec=None):
        rec = rec or dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None)
        rec["lane"] = "dispatch1"
        cfg.repo.mkdir(parents=True, exist_ok=True)
        proc = FakeClient(events, code=1)
        with mock.patch("tasks.dispatch_job.footer", return_value="You are dispatch1.\n\nTask: x"), \
                mock.patch("tasks.dispatch_budget.kill_tree", lambda p: None), \
                mock.patch("tasks.dispatch_job.time.monotonic", lambda: 0.0):
            return dispatch_run.run_job(cfg, mock.Mock(), rec, FakeHub(raw_pull(draft=True, branch="dispatch/x")),
                                        lambda key, text: text, run=self.git, popen=lambda *a, **k: proc,
                                        fill=lambda: None)

    def test_a_stopped_job_records_the_estimate_and_a_finished_one_keeps_the_exact_cost(self):
        cfg = make_config(self.root, budgets=(("max_tokens", 50.0),), prices=PRICES)
        out = self.go(cfg, [message("m1", input_tokens=40, output_tokens=20, cache_read_input_tokens=1_000_000)])
        self.assertEqual((out["state"], out["stop"], out["tokens"], out["cache_read_tokens"]),
                         ("stopped", "tokens", 60, 1_000_000))
        self.assertEqual((out["cost"], out["cost_est"]), (0.3004, True))
        done = self.go(make_config(self.root / "b", prices=PRICES), [message("m1", output_tokens=10), result_event(cost=0.4)])
        self.assertEqual((done["cost"], done["cost_est"]), (0.4, False))

    def test_the_round_records_its_worktree_head_as_its_start_before_the_client_starts(self):
        """A fix round also records its body file's sha, none here (#679: dispatch_fix_left applies only a changed file)."""
        fix = dispatch_state.new_record("x", "fix", "do x", "sonnet", "high", False, None, 1)
        fix.update(pr=7, head=HEAD)
        for kind, rec, body in (("task", None, ()), ("fix", fix, (None,))):
            with self.subTest(kind):
                cfg = make_config(self.root / kind)
                real, seen = dispatch_job.run_client, []

                def client(*args, cfg=cfg, seen=seen, real=real, **kw):
                    got = dispatch_state.read_all(cfg.state_dir)[-1]
                    seen.append((got.get("start_head"), *((got["start_body"],) if "start_body" in got else ())))
                    return real(*args, **kw)
                with mock.patch("tasks.dispatch_job.run_client", client):
                    out = self.go(cfg, [message("m1", output_tokens=10), result_event()], rec)
                self.assertEqual((seen, out["start_head"]), ([(HEAD, *body)], HEAD))

    def test_a_cost_trip_stops_the_job_on_the_estimate(self):
        cfg = make_config(self.root, budgets=(("max_cost_usd", 0.1),), prices=PRICES)
        out = self.go(cfg, [message("m1", cache_read_input_tokens=1_000_000)])
        self.assertEqual((out["state"], out["stop"], out["cost_est"]), ("stopped", "cost", True))

    def test_a_resume_round_reuses_the_locked_tree_and_unlocks_it_at_a_pull_request(self):
        cfg = make_config(self.root)
        tree = self.root / "trees" / "dispatch-x-0"
        tree.mkdir(parents=True)
        rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None, 1)
        rec.update(retry="reuse", prev_worktree=str(tree))
        out = self.go(cfg, [message("m1", output_tokens=10), result_event()], rec)
        self.assertEqual((out["state"], out["worktree"]), ("draft", str(tree)))
        self.assertFalse(any("add" in c or "remove" in c for c in self.calls))
        self.assertTrue(any("unlock" in c for c in self.calls))

    def test_a_resume_round_with_no_pull_request_unlocks_a_clean_tree_and_keeps_a_dirty_one_locked(self):
        for dirty, unlocked in ((False, True), (True, False)):
            with self.subTest(dirty=dirty):
                self.calls = []
                cfg = make_config(self.root / str(dirty))
                tree = self.root / "trees" / f"dispatch-x-{dirty}"
                tree.mkdir(parents=True, exist_ok=True)
                rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None, 1)
                rec.update(retry="reuse", prev_worktree=str(tree))
                with mock.patch("tasks.dispatch_end.end_check", return_value={"state": "blocked", "note": "no pull request"}), \
                        mock.patch("tasks.dispatch_job.dirty", return_value=dirty):
                    out = self.go(cfg, [message("m1", output_tokens=10), result_event()], rec)
                self.assertEqual(out["state"], "unfinished" if dirty else "blocked")
                self.assertEqual(any("unlock" in c for c in self.calls), unlocked)

    def test_the_brief_of_a_resume_round_says_the_tree_holds_uncommitted_work(self):
        cfg = make_config(self.root)
        rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None, 1)
        rec["retry"] = "reuse"
        with mock.patch("tasks.dispatch_job.brief.build", lambda proj, lane, task_file=None, pr=None: Path(task_file).read_text(encoding="utf-8")):
            text = dispatch_job.footer(mock.Mock(), cfg, rec, "dispatch1", self.root)
        self.assertIn(dispatch_job.RESUMED, text)
        self.assertIn("do x", text)


class Resume(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root)
        self.popen = mock.Mock(return_value=mock.Mock(pid=4242))

    def record(self, state, tree=None):
        rec = dispatch_state.new_record("x", "task", "do x", "opus", "medium", False, "core", 1)
        rec.update(state=state, worktree=str(tree) if tree else None, lane="dispatch1")
        return rec

    def test_an_unfinished_job_restarts_as_a_new_round_in_its_own_tree(self):
        tree = self.root / "trees" / "dispatch-x-1"
        tree.mkdir(parents=True)
        rec = self.record("unfinished", tree)
        dispatch_state.write(self.cfg.state_dir, rec)
        said = dispatch_retry.resume(self.cfg, "x", [rec], self.popen)
        new = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")
        self.assertEqual((new["round"], new["kind"], new["retry"], new["prev_worktree"], new["state"]),
                         (2, "task", "reuse", str(tree), "running"))
        self.assertEqual((new["model"], new["effort"], new["text"]), ("opus", "medium", "do x"))
        self.assertEqual(new["runner_pid"], 4242)
        self.assertIn("resumed", said)

    def test_a_stopped_job_with_unpushed_commits_resumes_in_its_own_tree_and_status_names_the_command(self):
        tree = self.root / "trees" / "dispatch-x-1"
        tree.mkdir(parents=True)
        rec = self.record("stopped", tree)
        dispatch_state.write(self.cfg.state_dir, rec)
        with mock.patch.object(dispatch_retry, "unpushed", return_value=True):
            said = dispatch_retry.resume(self.cfg, "x", [rec], self.popen)
            self.assertEqual(dispatch_retry.restart_command(self.cfg, rec), "python -m tasks dispatch resume x --project demo")
        new = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")
        self.assertEqual((new["retry"], new["prev_worktree"]), ("reuse", str(tree)))
        self.assertIn("resumed", said)
        with mock.patch.object(dispatch_retry, "unpushed", return_value=False), self.assertRaises(JobError):
            dispatch_retry.resume(self.cfg, "x", [rec], self.popen)

    def test_a_round_paused_on_cost_with_all_its_work_pushed_resumes_with_the_line_it_left_and_no_other_cost_stop_does(self):
        tree = self.root / "trees" / "dispatch-x-1"
        tree.mkdir(parents=True)
        left = "write the test for b"
        paused = dict(self.record("stopped", tree), stop="cost", paused=True, resume_note=left, pr=7)
        cases = (("paused on cost", paused, True), ("a pull request-less one", {**paused, "pr": None}, True),
                 ("a hard cost stop", {**paused, "paused": False, "resume_note": None}, False),
                 ("paused on the wall", {**paused, "stop": "wall"}, False))
        for name, rec, resumes in cases:
            with self.subTest(name), mock.patch.object(dispatch_retry, "unpushed", return_value=False):
                self.popen.reset_mock()
                self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-"))
                self.assertEqual("dispatch resume x" in dispatch_retry.restart_command(self.cfg, rec), resumes)
                if not resumes:
                    with self.assertRaises(JobError):
                        dispatch_retry.resume(self.cfg, "x", [rec], self.popen)
                    self.popen.assert_not_called()
                    continue
                dispatch_state.write(self.cfg.state_dir, rec)
                dispatch_retry.resume(self.cfg, "x", [rec], self.popen)
                new = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")
                self.assertEqual((new["retry"], new["prev_worktree"], new["state"]), ("reuse", str(tree), "running"))
                self.assertIn(left, new["block_note"])

    def test_status_names_the_restart_command_of_a_blocked_or_stopped_job(self):
        pr = dict(self.record("blocked"), pr=7)
        lines = []
        dispatch_state.write(self.cfg.state_dir, pr)
        dispatch.status(self.cfg, lines.append)
        self.assertIn("restart: python -m tasks dispatch fix 7 --project demo", lines[0])
        self.assertEqual(dispatch_retry.restart_command(self.cfg, self.record("blocked")),
                         "python -m tasks dispatch drop x --why <reason> --project demo")

    def test_status_names_why_a_job_stopped_from_its_note_or_the_runner_log(self):
        dispatch_state.write(self.cfg.state_dir, dict(self.record("blocked"), note="the job could not run: no state dir"))
        lines = []
        dispatch.status(self.cfg, lines.append)
        self.assertIn("; why: the job could not run: no state dir; restart:", lines[0])
        quiet = dict(self.record("stopped"), item="y")
        dispatch_state.write(self.cfg.state_dir, quiet)
        log = self.cfg.state_dir / "logs" / "y-1.runner.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("first\nHAVNE_STATE_DIR is unset\n\n", encoding="utf-8")
        lines.clear()
        dispatch.status(self.cfg, lines.append)
        self.assertTrue(any("; log: HAVNE_STATE_DIR is unset; restart:" in line for line in lines))

    def test_a_blocked_record_of_a_merged_pull_request_settles_and_status_offers_no_fix(self):
        dispatch_state.write(self.cfg.state_dir, dict(self.record("blocked"), pr=7))
        lines = []
        dispatch.status(self.cfg, lines.append, hub=FakeHub(raw_pull(7, state="MERGED")), run=lambda *a, **k: completed())
        self.assertEqual(dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")["state"], "merged")
        self.assertFalse(any("fix 7" in line for line in lines))
        self.assertEqual(dispatch_retry.restart_command(self.cfg, self.record("merged")), "")

    def test_any_state_but_unfinished_or_stopped_is_refused_and_nothing_starts(self):
        tree = self.root / "trees" / "dispatch-x-1"
        tree.mkdir(parents=True)
        for state in ("draft", "stopped", "blocked", "running", "failed"):
            with self.subTest(state), self.assertRaises(JobError):
                dispatch_retry.resume(self.cfg, "x", [self.record(state, tree)], self.popen)
        with self.assertRaises(JobError):
            dispatch_retry.resume(self.cfg, "other", [self.record("unfinished", tree)], self.popen)
        with self.assertRaises(JobError):
            dispatch_retry.resume(self.cfg, "x", [self.record("unfinished", self.root / "gone")], self.popen)
        self.popen.assert_not_called()
        self.assertEqual(dispatch_state.read_all(self.cfg.state_dir), [])

    def test_make_worktree_refuses_a_resume_whose_tree_is_gone(self):
        rec = self.record("running")
        rec.update(retry="reuse", prev_worktree=str(self.root / "gone"))
        with self.assertRaises(JobError):
            dispatch_job.make_worktree(self.cfg, rec, mock.Mock())


def setUpModule():
    dispatch_fakes.unguarded()


if __name__ == "__main__":
    unittest.main()
