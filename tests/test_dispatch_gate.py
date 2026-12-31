"""The dispatcher's machine gate: a start waits for the GPU and not for the build slot, and time a job's call spends in the build line counts toward no budget."""

import clean_env  # noqa: F401  # isort: skip
import itertools
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import build_lock  # noqa: E402
from tasks import (  # noqa: E402
    dispatch,
    dispatch_budget,
    dispatch_config,
    dispatch_deny,
    dispatch_env,
    dispatch_gate,
    dispatch_job,
    dispatch_queue,
    dispatch_run,
    dispatch_state,
)
from tests import dispatch_fakes  # noqa: E402
from tests.dispatch_fakes import FakeClient, assistant, make_config, tool_done  # noqa: E402
from tests.test_dispatch_rest import ClientEnds  # noqa: E402

MIN = 60.0


def monitor(**budgets) -> dispatch_budget.Monitor:
    return dispatch_budget.Monitor({k: float(v) for k, v in budgets.items()}, 0.0)


class WaitsAreNotWork(unittest.TestCase):
    def call(self, **budgets):
        m = monitor(**budgets)
        m.feed(assistant("m1", 1, "Bash", {"command": "agent_tools build"}, call_id="c1"), 0.0)
        return m

    def test_a_call_pending_in_the_build_line_never_trips_the_tool_budget_and_its_work_after_does(self):
        for kind in ("slot", "memory", "test"):
            with self.subTest(kind):
                m = self.call(max_tool_min=30)
                m.observe(10 * MIN, kind)
                self.assertIsNone(m.tripped(120 * MIN))
                m.observe(30 * MIN, None)
                self.assertIsNone(m.tripped(45 * MIN))
                self.assertEqual(m.tripped(51 * MIN).kind, "tool")

    def test_a_call_that_waits_for_nothing_trips_as_before(self):
        m = self.call(max_tool_min=30)
        m.observe(10 * MIN, None)
        self.assertEqual(m.tripped(31 * MIN).kind, "tool")

    def test_the_wait_is_credited_to_the_call_it_happened_in_only(self):
        m = self.call(max_tool_min=30)
        m.observe(5 * MIN, "slot")
        m.observe(25 * MIN, None)
        m.feed(tool_done("c1"), 26 * MIN)
        m.feed(assistant("m2", 1, "Bash", {"command": "ctest"}, call_id="c2"), 40 * MIN)
        self.assertIsNone(m.tripped(70 * MIN))
        self.assertEqual(m.tripped(71 * MIN).kind, "tool")

    def test_one_calls_wait_is_taken_off_only_up_to_the_wait_bound(self):
        for budgets, booked, at, trips in [
            ({}, 100, 129, False),
            ({}, 100, 131, True),
            ({}, 293, 270, False),
            ({}, 293, 271, True),
            ({"max_tool_wait_min": 300}, 293, 271, False),
            ({"max_tool_wait_min": 10}, 100, 40, False),
            ({"max_tool_wait_min": 10}, 100, 41, True),
        ]:
            with self.subTest(budgets=budgets, booked=booked, at=at):
                m = self.call(max_tool_min=30, **budgets)
                m.observe(0.0, "slot")
                m.observe(booked * MIN, None)
                trip = m.tripped(at * MIN)
                self.assertEqual(trip is not None, trips)
                if trip:
                    self.assertEqual(trip.kind, "tool")

    def test_the_tool_stop_names_the_wait_and_its_bound_only_when_the_bound_cut_it(self):
        for booked, want in [(293, "its 293 min wait on the slot counted only up to max_tool_wait_min 240"), (50, "")]:
            with self.subTest(booked=booked):
                m = self.call(max_tool_min=30)
                m.observe(0.0, "slot")
                m.observe(booked * MIN, None)
                text = m.tripped((booked + 31) * MIN).text
                self.assertEqual(bool(want) and want in text, bool(want))
                self.assertEqual("max_tool_wait_min" in text, bool(want))

    def test_the_tool_stop_names_the_kinds_and_minutes_of_the_capped_calls_own_wait(self):
        m = self.call(max_tool_min=30)
        m.observe(0.0, "memory")
        m.observe(20 * MIN, None)
        m.feed(tool_done("c1"), 21 * MIN)
        m.feed(assistant("m2", 1, "Bash", {"command": "ctest"}, call_id="c2"), 30 * MIN)
        m.observe(30 * MIN, "slot")
        m.observe(323 * MIN, None)
        text = m.tripped(354 * MIN).text
        self.assertIn("its 293 min wait on the slot counted only up to max_tool_wait_min 240", text)
        self.assertNotIn("memory", text)

    def test_the_wall_budget_counts_the_work_not_the_wait(self):
        m = self.call(max_wall_min=60)
        m.observe(5 * MIN, "slot")
        m.observe(55 * MIN, None)
        self.assertIsNone(m.tripped(110 * MIN))
        self.assertEqual(m.tripped(111 * MIN).kind, "wall")

    def test_the_branch_is_pushed_before_the_work_reaches_the_wall_budget(self):
        m = self.call(max_wall_min=60)
        m.observe(5 * MIN, "memory")
        m.observe(55 * MIN, None)
        self.assertFalse(m.push_due(100 * MIN))
        self.assertTrue(m.push_due(108 * MIN))

    def test_the_minutes_waited_are_kept_by_kind_and_a_finished_call_ends_its_wait(self):
        m = self.call()
        m.observe(10 * MIN, "slot")
        m.observe(25 * MIN, "memory")
        m.feed(tool_done("c1"), 31 * MIN)
        self.assertEqual(m.waited_min(90 * MIN), {"slot": 15.0, "memory": 6.0})


class WatchedWaits(ClientEnds):
    def watch(self, waiting, tool_min=3.0):
        ticks = itertools.count(0, 60)
        cfg = make_config(self.root, budgets=(("max_tool_min", tool_min),))
        events = [assistant("m1", 1, "Bash", {"command": "agent_tools build"}, call_id="c1")]
        files = dispatch_env.Files(self.root / "s.json", None, self.root / "d.json")
        return dispatch_job.run_client(cfg, {"model": "m", "effort": "low"}, "dispatch1", self.root, "go",
                                       self.root / "log" / "x.log", files, popen=lambda *a, **k: FakeClient(events + [{}] * 8),
                                       clock=lambda: float(next(ticks)), kill=lambda p: None, poll_s=0.01, waiting=waiting)

    def test_the_runner_asks_while_a_call_is_pending_and_the_wait_it_finds_is_not_a_trip(self):
        asked = []
        out = self.watch(lambda: asked.append(1) or "slot")
        self.assertTrue(asked)
        self.assertIsNone(out.stop)
        self.assertGreater(out.waited["slot"], 0)

    def test_the_same_pending_call_with_no_wait_found_trips(self):
        out = self.watch(lambda: None)
        self.assertEqual(out.stop.kind, "tool")
        self.assertEqual(out.waited, {})


class RecordedWaits(unittest.TestCase):
    def test_the_job_record_keeps_the_wait_by_kind_and_in_total(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        cfg = make_config(root, state_env=(("DEMO_STATE_DIR", "/s/state"),))
        cfg.repo.mkdir(parents=True)
        rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None)
        rec.update(lane="dispatch1", avoid_call="Bash find / -name a")
        client = dispatch_job.Client(1, None, 5, waited={"slot": 12.5, "memory": 2.0})
        with mock.patch("tasks.dispatch_run.dispatch_env.build", return_value=mock.Mock()), \
                mock.patch("tasks.dispatch_run.dispatch_job.make_worktree", return_value=root / "tree"), \
                mock.patch("tasks.dispatch_run.dispatch_job.footer", return_value="You are dispatch1."), \
                mock.patch("tasks.dispatch_run.dispatch_job.run_client", return_value=client) as ran, \
                mock.patch("tasks.dispatch_run.dispatch_job.dirty", return_value=False), \
                mock.patch("tasks.dispatch_unpushed.changed", return_value=False), \
                mock.patch("tasks.dispatch_run.dispatch_job.free_gb", return_value=None):
            out = dispatch_run.run_job(cfg, mock.Mock(), rec, mock.Mock(), lambda key, text: text, run=mock.Mock(),
                                       fill=lambda: None)
        self.assertEqual((out["waits"], out["wait_min"]), ({"slot": 12.5, "memory": 2.0}, 14.5))
        self.assertTrue(callable(ran.call_args.kwargs["waiting"]))
        for part in ("/s/state", "$DEMO_STATE_DIR", "find / -name a"):
            self.assertIn(part, ran.call_args.args[4])
        self.assertEqual(json.loads(dispatch_state.record_path(cfg.state_dir, rec).read_text(encoding="utf-8"))["wait_min"], 14.5)


class StoppedWithNoVerifyFolder(unittest.TestCase):
    def test_no_verify_folder_means_no_holder_and_the_lock_is_not_read(self):
        with mock.patch("tasks.dispatch_run.lane_status.verify_dir", return_value=None), \
                mock.patch("tasks.dispatch_run.build_lock.live_holder") as live:
            self.assertIsNone(dispatch_run.build_holder(object()))
        live.assert_not_called()

    def test_a_tool_stop_of_a_project_with_no_verify_folder_ends_stopped_with_its_tokens_and_no_holder(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        cfg = make_config(root)
        cfg.repo.mkdir(parents=True)
        rec = dispatch_state.new_record("tool", "task", "do x", "sonnet", "high", False, None)
        rec.update(lane="dispatch1")
        client = dispatch_job.Client(1, dispatch_budget.Trip("tool", "tool: over"), 7)
        with mock.patch("tasks.dispatch_run.dispatch_env.build", return_value=mock.Mock()), \
                mock.patch("tasks.dispatch_run.dispatch_job.make_worktree", return_value=root / "tree"), \
                mock.patch("tasks.dispatch_run.dispatch_job.footer", return_value="You are dispatch1."), \
                mock.patch("tasks.dispatch_run.dispatch_job.run_client", return_value=client), \
                mock.patch("tasks.dispatch_run.dispatch_job.dirty", return_value=False), \
                mock.patch("tasks.dispatch_unpushed.changed", return_value=False), \
                mock.patch("tasks.dispatch_run.dispatch_job.free_gb", return_value=None), \
                mock.patch("tasks.dispatch_run.lane_status.verify_dir", return_value=None):
            dispatch_run.run_job(cfg, mock.Mock(), rec, dispatch_fakes.FakeHub(), lambda key, text: text,
                                 run=mock.Mock(), fill=lambda: None)
        got = json.loads(dispatch_state.record_path(cfg.state_dir, rec).read_text(encoding="utf-8"))
        self.assertEqual((got["state"], got["stop"], got["tokens"], got.get("holder")), ("stopped", "tool", 7, None))


class StartGate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.proj = object()

    def hold(self, name="other-tree"):
        lock = self.root / "build.lock"
        lock.mkdir(exist_ok=True)
        (lock / "tree").write_text(f"/e/src/{name}\n", encoding="utf-8")

    def wait(self, cfg=None, gpu=lambda: ""):
        with mock.patch("tasks.dispatch_gate.lane_status.verify_dir", return_value=self.root), \
                mock.patch("tasks.dispatch_gate._project", return_value=self.proj):
            return dispatch_gate.machine_wait(cfg or make_config(self.root), gpu=gpu)

    def test_a_held_build_slot_holds_no_start_but_a_tool_stop_still_names_the_holder(self):
        ended = subprocess.Popen([sys.executable, "-c", "pass"])
        ended.wait()
        for winpid, held in ((os.getpid(), True), (ended.pid, False)):
            with self.subTest(winpid=winpid):
                self.hold()
                (self.root / "build.lock" / "winpid").write_text(f"{winpid}\n", encoding="utf-8")
                with mock.patch("tasks.dispatch_run.lane_status.verify_dir", return_value=self.root):
                    named = dispatch_run.build_holder(self.proj)
                self.assertEqual((self.wait(), bool(named)), (None, held))

    def test_a_start_waits_while_a_model_is_on_the_gpu_unless_the_project_opts_out(self):
        loaded = lambda: "ollama qwen3:14b 11 GB"  # noqa: E731
        self.assertEqual(self.wait(make_config(self.root, wait_gpu=True), loaded), "the GPU holds ollama qwen3:14b 11 GB")
        self.assertIsNone(self.wait(make_config(self.root, wait_gpu=False), loaded))
        self.assertIsNone(self.wait(make_config(self.root, wait_gpu=True)))

    def test_every_start_path_stops_at_the_machine_gate(self):
        cfg = make_config(self.root)
        with mock.patch("tasks.dispatch_run.stop_writes.reason", return_value=None):
            self.assertEqual(dispatch_run.start_gate(cfg, [], machine=lambda c: "the GPU holds x 1 GB"),
                             "the GPU holds x 1 GB")
            self.assertIsNone(dispatch_run.start_gate(cfg, [], machine=lambda c: None))

    def test_the_plan_blocks_each_item_while_the_machine_is_held(self):
        item = dispatch_queue.Item("a", "do a", "sonnet", "low", False, None, None, None)
        for held, want in (("the GPU holds ollama x 1 GB", "the GPU holds ollama x 1 GB"), (None, None)):
            with self.subTest(held):
                entries, _ = dispatch_queue.plan([item], [], 2, 4, machine=held)
                self.assertEqual(entries[0].blocker, want)

    def test_the_config_takes_a_task_note_with_text_and_an_until_time_and_refuses_the_rest(self):
        proj = mock.Mock(github="o/r", coordination=None, owner=None)
        proj.name = "demo"
        base = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}
        self.assertIsNone(dispatch_config.parse(base, proj, self.root, self.root).task_note)
        text, until = dispatch_config.parse({**base, "task_note": {"text": " gate ", "until": "2026-12-25T02:00"}}, proj, self.root, self.root).task_note
        self.assertEqual((text, until.tzinfo is not None, until.replace(tzinfo=None)), ("gate", True, datetime(2026, 12, 25, 2, 0)))
        for bad in ({"text": "x"}, {"text": "", "until": "2026-12-25T02:00"}, {"text": "x", "until": "soon"}, "gate"):
            with self.subTest(bad=bad), self.assertRaisesRegex(dispatch_config.DispatchError, "task_note takes"):
                dispatch_config.parse({**base, "task_note": bad}, proj, self.root, self.root)

    def test_the_report_jobs_deny_rules_add_no_push_and_no_pull_request_create(self):
        ids = lambda **kw: {r["id"] for r in dispatch_deny.merged(make_config(self.root), **kw)["rules"]}  # noqa: E731
        self.assertFalse({"job-report-no-push", "job-report-no-pr-create"} & ids())
        self.assertTrue({"job-report-no-push", "job-report-no-pr-create"} <= ids(report=True))

    def test_the_config_takes_wait_gpu_as_a_flag_defaulting_to_off(self):
        proj = mock.Mock(github="o/r", coordination=None, owner=None)
        proj.name = "demo"
        base = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}
        for extra, want in (({}, False), ({"wait_gpu": True}, True)):
            got = dispatch_config.parse({**base, **extra}, proj, self.root, self.root)
            self.assertEqual(got.wait_gpu, want)
        with self.assertRaisesRegex(dispatch_config.DispatchError, "wait_gpu takes true"):
            dispatch_config.parse({**base, "wait_gpu": "yes"}, proj, self.root, self.root)


class StatusNamesTheWait(unittest.TestCase):
    def test_a_running_job_line_names_what_it_waits_on_and_an_ended_one_the_minutes_it_waited(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = make_config(Path(tmp.name))
        running = dispatch_state.new_record("x", "task", "t", "sonnet", "low", False, None)
        running.update(runner_pid=1, worktree="/w/x")
        ended = dispatch_state.new_record("y", "task", "t", "sonnet", "low", False, None)
        ended.update(state="draft", pr=3, waits={"slot": 12.5, "memory": 2.0}, wait_min=14.5, worktree="/w/y")
        for rec in (running, ended):
            dispatch_state.write(cfg.state_dir, rec)
        said = []
        kind = ["slot"]
        wait = lambda rec: build_lock.Wait(kind[0], "other-tree 4m") if rec["item"] == "x" else None  # noqa: E731
        ended["waits"]["test"] = 3.0
        dispatch_state.write(cfg.state_dir, ended)
        for kind[0], phrase in (("slot", "the build slot, held by"), ("test", "the test line, held by")):
            with self.subTest(kind[0]):
                said.clear()
                dispatch.status(cfg, said.append, alive=lambda pid: True, every=True, waiting=wait)
                lines = {line.split()[0]: line for line in said if line[0] in "xy"}
                self.assertIn(f"; waiting on {phrase} other-tree 4m", lines["x"])
                self.assertIn("; waited 12.5m on the build slot, 2m for memory, 3m in the test line", lines["y"])
                self.assertNotIn("waiting", lines["y"])


def setUpModule():
    dispatch_fakes.unguarded()


if __name__ == "__main__":
    unittest.main()
