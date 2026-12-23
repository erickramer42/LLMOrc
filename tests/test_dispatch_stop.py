"""`dispatch stop`: only the recorded runner pid at its recorded start time is ended, and the record ends stopped with the reason."""

import clean_env  # noqa: F401  # isort: skip
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_drop, dispatch_retry, dispatch_state, dispatch_stop  # noqa: E402
from tasks.dispatch_config import DispatchError  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

PID, BEGAN = 4242, 77


class StopCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = make_config(Path(tmp.name))
        self.out, self.ended, self.living, self.locked = [], [], {PID}, []

    def put(self, state="running", **kw):
        rec = dispatch_state.new_record("x", kw.pop("kind", "task"), "do x", "sonnet", "high", False, None, kw.pop("rnd", 0))
        rec.update(state=state, runner_pid=PID, runner_start=BEGAN, **kw)
        dispatch_state.write(self.cfg.state_dir, rec)
        return rec

    def newest(self):
        return dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")

    def end(self, pid):
        self.ended.append(pid)
        self.living.discard(pid)
        self.locked.append((self.cfg.state_dir / "start.lock").exists())

    def stop(self, why="havne3 folds it by hand", start=BEGAN, end=None, **kw):
        dispatch_stop.stop(self.cfg, "x", why, self.out.append, end=end or self.end, alive=lambda pid: pid in self.living,
                           start_of=lambda pid: start, client=lambda rec: None, sleep=lambda s: None, **kw)

    def test_the_recorded_runner_is_ended_and_the_record_stops_with_the_reason(self):
        self.put(kind="fix", rnd=1, pr=453, client_pid=9)
        self.stop()
        rec = self.newest()
        self.assertEqual((self.ended, self.locked), ([PID], [True]))
        self.assertEqual((rec["state"], rec["stop"], rec["stopped_why"], rec["pr"]), ("stopped", "person", "havne3 folds it by hand", 453))
        self.assertIn("havne3 folds it by hand", rec["note"])
        self.assertTrue(rec["ended"])
        self.assertIn("x fix1 stopped (runner pid 4242 ended)", self.out[0])
        records = dispatch_state.read_all(self.cfg.state_dir)
        self.assertEqual((dispatch_retry.faulted(records), dispatch_retry.paused(records)), ([], []))

    def test_a_pid_the_record_does_not_hold_is_never_ended(self):
        cases = (("another process took the pid", {PID}, BEGAN + 1), ("the runner is gone", set(), BEGAN))
        for name, living, start in cases:
            with self.subTest(name):
                self.put()
                self.living, self.ended, self.out = set(living), [], []
                self.stop(start=start)
                self.assertEqual(self.ended, [])
                self.assertEqual(self.newest()["state"], "stopped")
                self.assertIn("no process touched", self.out[0])

    def test_a_job_that_is_not_running_or_has_no_reason_is_refused_and_untouched(self):
        for state, why, word in (("draft", "why", "not running"), ("lost", "why", "not running"), ("running", " ", "--why")):
            with self.subTest(state=state, why=why):
                self.put(state)
                with self.assertRaises(DispatchError) as ctx:
                    self.stop(why=why)
                self.assertIn(word, str(ctx.exception))
                self.assertEqual((self.ended, self.newest()["state"]), ([], state))
        with self.assertRaises(DispatchError):
            dispatch_stop.stop(self.cfg, "none", "why", self.out.append, end=self.end)

    def test_a_runner_that_does_not_end_leaves_the_record_running(self):
        self.put()
        with self.assertRaises(DispatchError) as ctx:
            self.stop(end=self.ended.append)
        self.assertIn("did not end", str(ctx.exception))
        self.assertEqual((self.ended, self.newest()["state"]), ([PID], "running"))

    def test_a_record_the_runner_or_a_reader_wrote_meanwhile(self):
        for wrote, kept in (("draft", "draft"), ("lost", "stopped")):
            with self.subTest(wrote):
                rec = self.put()
                self.living, self.out = {PID}, []

                def end(pid, rec=rec, wrote=wrote):
                    self.living.discard(pid)
                    rec.update(state=wrote, fault="lost" if wrote == "lost" else None)
                    dispatch_state.write(self.cfg.state_dir, rec)

                self.stop(end=end)
                now = self.newest()
                self.assertEqual((now["state"], now["fault"]), (kept, None))
                self.assertEqual("ended by itself as draft" in self.out[0], wrote == "draft")

    def test_uncommitted_work_is_locked_in_place_and_named(self):
        tree = Path(self.cfg.state_dir).parent / "tree"
        tree.mkdir(parents=True)
        self.put(worktree=str(tree))
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, " M a.py\n" if "status" in argv else "", "")

        self.stop(run=run)
        self.assertIn(f"uncommitted work in {tree}", self.newest()["note"])
        self.assertTrue(any(a[3:5] == ["worktree", "lock"] for a in calls))

    def test_the_command_line_takes_stop_and_drop_names_it(self):
        self.assertIn("stop", dispatch.ACTIONS)
        self.put()
        with self.assertRaises(DispatchError) as ctx:
            dispatch_drop.drop(self.cfg, "x", "why", self.out.append)
        self.assertIn("dispatch stop x", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
