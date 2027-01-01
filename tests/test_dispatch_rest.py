"""Dispatcher hardening: a reused runner pid, a client that exits with its pipe open, a failed containment, a locked record file, delegated calls and the resume start gate."""

import clean_env  # noqa: F401  # isort: skip
import io
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import lane_status  # noqa: E402
from tasks import dispatch_budget, dispatch_job, dispatch_retry, dispatch_run, dispatch_state  # noqa: E402
from tasks.dispatch_env import Files  # noqa: E402
from tasks.dispatch_job import JobError  # noqa: E402
from tests.dispatch_fakes import FakeClient, assistant, make_config, tool_done  # noqa: E402

MIN = 60.0


def record(**kw) -> dict:
    rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "low", False, None)
    rec.update(kw)
    return rec


class RunnerIdentity(unittest.TestCase):
    def test_a_pid_whose_start_time_changed_is_a_dead_runner(self):
        rec = record(runner_pid=11, runner_start=100)
        for started, want in ((100, True), (101, False), (None, True)):
            with self.subTest(started=started):
                self.assertEqual(dispatch_state.runner_alive(rec, lambda pid: True, lambda pid, now=started: now), want)
        self.assertTrue(dispatch_state.runner_alive(record(runner_pid=11), lambda pid: True, lambda pid: 5))

    def test_a_reused_pid_leaves_the_slot_and_the_record_is_reaped_lost(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = record(runner_pid=11, runner_start=100)
            with mock.patch("agent_tools.lane_status.start_time", return_value=999):
                self.assertFalse(dispatch_state.live(rec, lambda pid: True))
                lost = dispatch_state.reap_lost(make_config(Path(tmp), state_dir=Path(tmp)), [rec], lambda pid: True)
            self.assertEqual([r["state"] for r in lost], ["lost"])

    def test_a_process_has_a_stable_start_time_and_a_missing_one_has_none(self):
        first = lane_status.start_time(os.getpid())
        self.assertIsInstance(first, int)
        self.assertEqual(first, lane_status.start_time(os.getpid()))
        self.assertIsNone(lane_status.start_time(0))

    def test_the_build_lock_holder_is_named_with_its_age(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(lane_status.build_holder(Path(tmp), time.time()), "")
            (Path(tmp) / "build.lock").mkdir()
            (Path(tmp) / "build.lock" / "tree").write_text("/e/src/app/.trees/other-tree", encoding="utf-8")
            self.assertEqual(lane_status.build_holder(Path(tmp), time.time()), "other-tree <1m")
            self.assertEqual(lane_status.build_holder(None, time.time()), "")


class RecordWrite(unittest.TestCase):
    def test_a_replace_a_reader_blocks_is_retried_and_a_stuck_one_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = record()
            slept = []
            with mock.patch("tasks.dispatch_state.os.replace", side_effect=[PermissionError(), PermissionError(), None]) as swap:
                dispatch_state.write(Path(tmp), rec, slept.append)
            self.assertEqual((swap.call_count, len(slept)), (3, 2))
            with mock.patch("tasks.dispatch_state.os.replace", side_effect=PermissionError()) as swap:
                with self.assertRaises(PermissionError):
                    dispatch_state.write(Path(tmp), rec, slept.append)
            self.assertEqual(swap.call_count, dispatch_state.REPLACE_TRIES)

    def test_a_relay_threads_write_and_the_runners_write_of_one_record_neither_trips_the_other(self):
        """The relay's thread is in its replace when the runner writes the record: the runner's write waits for it, and the
        record on disk is the runner's later one, with no temp file left."""
        with tempfile.TemporaryDirectory() as tmp:
            real, inside, go, errors = os.replace, threading.Event(), threading.Event(), []

            def replace(src, dst):
                if not inside.is_set():
                    inside.set()
                    go.wait(5)
                real(src, dst)

            def relay():
                try:
                    dispatch_state.write(Path(tmp), record(relay_pushed=["a" * 40]))
                except OSError as exc:
                    errors.append(exc)
            with mock.patch("tasks.dispatch_state.os.replace", replace):
                first = threading.Thread(target=relay)
                first.start()
                inside.wait(5)
                second = threading.Thread(target=dispatch_state.write, args=(Path(tmp), record(relay_pushed=["a" * 40], state="done")))
                second.start()
                second.join(0.3)
                go.set()
                first.join(5)
                second.join(5)
            on_disk = dispatch_state.on_disk(Path(tmp), record())
            self.assertEqual((errors, on_disk["state"], list(Path(tmp).glob("jobs/*.tmp"))), ([], "done", []))


class Calls(unittest.TestCase):
    def test_a_subagent_call_never_trips_the_tool_budget_and_a_build_call_does(self):
        for tool, want in (("Task", None), ("Agent", None), ("Bash", "tool")):
            with self.subTest(tool=tool):
                m = dispatch_budget.Monitor({"max_tool_min": 30.0}, 0.0)
                m.feed(assistant("m1", 1, tool, {"command": "x"}, call_id="c1"), 0.0)
                got = m.tripped(31 * MIN)
                self.assertEqual(got.kind if got else None, want)
        m = dispatch_budget.Monitor({"max_tool_min": 30.0}, 0.0)
        m.feed(assistant("m1", 1, "Task", {}, call_id="c1"), 0.0)
        m.feed(assistant("m2", 1, "Bash", {"command": "make"}, call_id="c2"), 20 * MIN)
        self.assertIsNone(m.tripped(40 * MIN))
        self.assertEqual(m.tripped(51 * MIN).kind, "tool")
        m.feed(tool_done("c2"), 52 * MIN)
        self.assertIsNone(m.tripped(80 * MIN))

    def test_a_tool_stop_names_the_call_that_hung_and_a_stop_record_keeps_it(self):
        m = dispatch_budget.Monitor({"max_tool_min": 30.0}, 0.0)
        m.feed(assistant("m1", 1, "Bash", {"command": "find / -name a"}, call_id="c1"), 0.0)
        trip = m.tripped(31 * MIN)
        self.assertEqual(trip.call, 'Bash {"command": "find / -name a"}')
        with mock.patch("tasks.dispatch_run.build_holder", return_value=None):
            self.assertEqual(dispatch_run._stopped(mock.Mock(), record(kind="fix"), trip)["stop_call"], trip.call)
        m.feed(tool_done("c1"), 32 * MIN)
        self.assertEqual(m.calls, {})

    def test_a_tool_stop_names_the_build_lock_holder(self):
        rec = record(kind="fix")
        trip = dispatch_budget.Trip("tool", "tool: one call pending")
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "build.lock").mkdir()
            (Path(tmp) / "build.lock" / "tree").write_text("/e/src/app/.trees/other-tree", encoding="utf-8")
            with mock.patch("tasks.dispatch_run.lane_status.verify_dir", return_value=Path(tmp)):
                got = dispatch_run._stopped(mock.Mock(), rec, trip, mock.Mock())
                free = dispatch_run._stopped(mock.Mock(), rec, dispatch_budget.Trip("wall", "w"), mock.Mock())
        self.assertEqual(got["holder"], "other-tree <1m")
        self.assertNotIn("holder", free)


class PipeStuckOpen:
    """A client that has exited while a process it started keeps its stdout pipe open."""

    def __init__(self):
        self.pid, self.returncode, self.stdin = 556, 0, io.BytesIO()
        self.stdout = self

    def readline(self) -> bytes:
        time.sleep(3)
        return b""

    def poll(self) -> int:
        return 0

    def wait(self, *a, **k) -> int:
        return 0


class Contained(FakeClient):
    def __init__(self):
        super().__init__([])
        self.waited = []

    def wait(self, *a, **k) -> int:
        self.waited.append(k.get("timeout"))
        return self.returncode


class ClientEnds(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def run_client(self, proc, **kw):
        files = Files(self.root / "s.json", None, self.root / "d.json")
        return dispatch_job.run_client(make_config(self.root), {"model": "m", "effort": "low"}, "dispatch1", self.root,
                                       "go", self.root / "log" / "x.log", files, popen=lambda *a, **k: proc,
                                       poll_s=0.01, **kw)

    def test_the_client_ends_when_its_process_exits_though_its_pipe_stays_open(self):
        began = time.monotonic()
        out = self.run_client(PipeStuckOpen())
        self.assertLess(time.monotonic() - began, 2.0)
        self.assertEqual((out.code, out.stop), (0, None))

    def test_the_wait_for_the_exit_is_bounded(self):
        proc = Contained()
        self.run_client(proc)
        self.assertEqual(proc.waited, [dispatch_job.WAIT_S])

    def test_a_containment_that_fails_ends_the_client_and_says_so(self):
        proc, killed = Contained(), []

        def contain(p):
            raise OSError("no job object")

        with self.assertRaises(JobError) as caught:
            self.run_client(proc, contain=contain, kill=killed.append)
        self.assertEqual(killed, [proc])
        self.assertIn("no job object", str(caught.exception))


class ResumeGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.tree = self.root / "trees" / "dispatch-x-1"
        self.tree.mkdir(parents=True)
        self.popen = mock.Mock(return_value=mock.Mock(pid=4242))

    def resume(self, cfg):
        rec = record(state="unfinished", worktree=str(self.tree), lane="dispatch1", round=1)
        dispatch_state.write(cfg.state_dir, rec)
        return dispatch_retry.resume(cfg, "x", [rec], self.popen)

    def test_a_resume_is_kept_while_the_stop_switch_a_slot_or_memory_holds(self):
        busy = record(item="y", state="running", runner_pid=1)
        cases = (("stop-writes is on", {}, None, None), ("job slots", {"max_jobs": 1}, busy, None),
                 ("min_free_gb", {"min_free_gb": 8.0}, None, 2.0))
        for text, kw, other, room in cases:
            with self.subTest(text), mock.patch("tasks.dispatch_run.stop_writes.reason",
                                                return_value="stop-writes is on" if text.startswith("stop") else None), \
                    mock.patch("agent_tools.lane_status.alive", return_value=True), \
                    mock.patch("tasks.dispatch_job.free_gb", return_value=room):
                cfg = make_config(self.root, **kw)
                if other:
                    dispatch_state.write(cfg.state_dir, other)
                said = self.resume(cfg)
                self.assertIn("resume kept, it waits", said)
                self.assertIn(text, said)
        self.popen.assert_not_called()

    def test_a_resume_that_passes_the_gate_starts_and_records_the_runner_start(self):
        with mock.patch("tasks.dispatch_run.stop_writes.reason", return_value=None), \
                mock.patch("tasks.dispatch_run.lane_status.start_time", return_value=77):
            self.resume(make_config(self.root))
        new = dispatch_state.latest(dispatch_state.read_all(make_config(self.root).state_dir), "x")
        self.assertEqual((new["runner_pid"], new["runner_start"]), (4242, 77))


if __name__ == "__main__":
    unittest.main()
