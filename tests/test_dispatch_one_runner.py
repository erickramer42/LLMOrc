"""`dispatch job <id>` refuses while another live runner runs the round; the normal starts still pass."""

import clean_env  # noqa: F401  # isort: skip
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_run, dispatch_state  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

OTHER = 4_000_001


class Halt(Exception):
    """Raised by the first step after the claim, so a run that got past it stops there."""


class OneRunner(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = make_config(Path(tmp.name))
        self.honor = self.patch("tasks.dispatch.dispatch_stop.honor")
        for name in ("tasks.dispatch.load_project", "tasks.dispatch.Hub", "tasks.dispatch.notifier"):
            self.patch(name)
        self.patch("tasks.dispatch_run.dispatch_job.free_gb", side_effect=Halt)

    def patch(self, name, **kw):
        patcher = mock.patch(name, **kw)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def record(self, rnd=0, **kw):
        rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None, rnd)
        rec.update(kw)
        return rec

    def job(self):
        """`dispatch job x` as typed: its exit code and what it printed, or Halt when it got past the claim."""
        args = SimpleNamespace(action="job", target="x", project="demo")
        with mock.patch.object(dispatch.dispatch_config, "load", return_value=self.cfg), mock.patch("sys.stderr") as err:
            code = dispatch.command(args, lambda text: None)
        return code, "".join(c.args[0] for c in err.write.call_args_list)

    def started(self):
        """The run got past the claim: the record on disk names this process as its runner."""
        with self.assertRaises(Halt):
            self.job()
        rec = dispatch_state.on_disk(self.cfg.state_dir, self.record())
        self.assertEqual((rec["state"], rec["runner_pid"]), ("running", os.getpid()))
        self.assertTrue((self.cfg.state_dir / "claim.lock").exists())

    def test_a_second_runner_is_refused_with_the_record_and_the_log_unchanged(self):
        log = self.cfg.state_dir / "logs" / "x-0.stream.log"
        log.parent.mkdir(parents=True)
        log.write_bytes(b'{"type": "system"}\n')
        dispatch_state.write(self.cfg.state_dir, self.record(runner_pid=OTHER, runner_start=7, log=str(log)))
        path = dispatch_state.record_path(self.cfg.state_dir, self.record())
        before = path.read_bytes()
        with mock.patch("tasks.dispatch_state.runner_alive", return_value=True):
            code, err = self.job()
        self.assertEqual(code, 1)
        self.assertIn(f"runner pid {OTHER}", err)
        self.assertIn("dispatch status", err)
        self.assertEqual((path.read_bytes(), log.read_bytes()), (before, b'{"type": "system"}\n'))
        self.honor.assert_not_called()

    def test_the_detached_start_passes_whether_the_runner_reads_before_or_after_launch_writes_its_pid(self):
        for pid in (None, os.getpid(), os.getppid()):
            with self.subTest(pid=pid):
                rec = self.record()
                if pid is None:
                    dispatch_state.write(self.cfg.state_dir, rec)
                else:
                    self.assertTrue(dispatch_run.launch(self.cfg, rec, mock.Mock(return_value=SimpleNamespace(pid=pid))))
                    self.assertEqual(dispatch_state.on_disk(self.cfg.state_dir, rec)["runner_pid"], pid)
                with mock.patch("tasks.dispatch_state.runner_alive", return_value=True):
                    self.started()

    def test_a_hand_claim_between_launchs_writes_keeps_its_pid_and_the_spawned_runner_is_refused(self):
        rec = self.record()

        def spawn(*args, **kw):
            """A hand-typed `dispatch job` claims the pid-less record while launch spawns; the real runner is this process."""
            with mock.patch.object(dispatch_run.os, "getpid", return_value=OTHER):
                dispatch_run.claim(self.cfg, self.record())
            return SimpleNamespace(pid=os.getpid())

        with mock.patch("tasks.dispatch_state.runner_alive", return_value=True):
            self.assertTrue(dispatch_run.launch(self.cfg, rec, mock.Mock(side_effect=spawn)))
            self.assertEqual((dispatch_state.on_disk(self.cfg.state_dir, rec)["runner_pid"], rec["runner_pid"]), (OTHER, OTHER))
            with self.assertRaises(dispatch_run.RunnerTaken):
                dispatch_run.claim(self.cfg, self.record())
        self.assertEqual(dispatch_state.on_disk(self.cfg.state_dir, rec)["runner_pid"], OTHER)

    def test_a_resume_and_a_dead_runners_record_still_start(self):
        dispatch_state.write(self.cfg.state_dir, self.record(state="lost", runner_pid=OTHER, fault="lost"))
        resume = self.record(1, resumes=1)
        self.assertTrue(dispatch_run.launch(self.cfg, resume, mock.Mock(return_value=SimpleNamespace(pid=os.getpid()))))
        with self.assertRaises(Halt):
            self.job()
        self.assertEqual(dispatch_state.on_disk(self.cfg.state_dir, resume)["runner_pid"], os.getpid())
        for path in dispatch_state.jobs_dir(self.cfg.state_dir).glob("*.json"):
            path.unlink()
        dispatch_state.write(self.cfg.state_dir, self.record(runner_pid=OTHER, runner_start=7))
        with mock.patch("tasks.dispatch_state.runner_alive", return_value=False):
            self.started()

    def test_the_claim_waits_on_no_start_lock_that_launch_holds(self):
        dispatch_state.write(self.cfg.state_dir, self.record())
        with dispatch_state.start_lock(self.cfg.state_dir):
            dispatch_run.claim(self.cfg, self.record())
        self.assertEqual(dispatch_state.on_disk(self.cfg.state_dir, self.record())["runner_pid"], os.getpid())


if __name__ == "__main__":
    unittest.main()
