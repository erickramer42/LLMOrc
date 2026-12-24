"""`dispatch stop`: only the recorded runner pid at its recorded start time is ended, and the record ends stopped with the reason."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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

    def stop(self, why="havne3 folds it by hand", start=BEGAN, end=None, sleep=lambda s: None, client=lambda rec: None, **kw):
        dispatch_stop.stop(self.cfg, "x", why, self.out.append, end=end or self.end, alive=lambda pid: pid in self.living,
                           start_of=lambda pid: start, client=client, sleep=sleep, **kw)

    def test_the_recorded_runner_and_its_client_are_ended_and_the_record_stops_with_the_reason(self):
        self.put(kind="fix", rnd=1, pr=453, client_pid=9)
        self.stop(client=lambda rec: rec["client_pid"])
        rec = self.newest()
        self.assertEqual((self.ended, self.locked), ([PID, 9], [True, True]))
        self.assertEqual((rec["state"], rec["stop"], rec["stopped_why"], rec["pr"]), ("stopped", "person", "havne3 folds it by hand", 453))
        self.assertIn("havne3 folds it by hand", rec["note"])
        self.assertTrue(rec["ended"])
        self.assertIn("x fix1 stopped (runner pid 4242 ended by the OS after no answer to its stop request", self.out[0])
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

    def test_the_runner_is_asked_first_and_the_os_ends_it_only_when_it_does_not_answer(self):
        def refused(pid):
            self.ended.append(pid)
            return "ERROR: Access is denied."

        def ignored(pid):
            self.ended.append(pid)

        cases = (("the runner honors its request", True, None, [], "(runner pid 4242 ended at its stop request)", "stopped"),
                 ("the OS ends a runner that does not answer", False, None, [PID], "ended by the OS after no answer", "stopped"),
                 ("neither ends it", False, refused, [PID], "the OS refused: ERROR: Access is denied.", "running"),
                 ("the OS takes it but it runs on", False, ignored, [PID], "still ran 15 s after the OS", "running"))
        for name, honors, end, ended, word, state in cases:
            with self.subTest(name):
                self.put()
                self.living, self.ended, self.out, polls = {PID}, [], [], []

                def runner(_, honors=honors, polls=polls):
                    polls.append(dispatch_stop.asked(self.cfg.state_dir, "x", 0, PID, BEGAN))
                    if honors and polls[-1] is not None:
                        self.living.discard(PID)

                try:
                    self.stop(end=end, sleep=runner)
                    said = self.out[0]
                except DispatchError as exc:
                    said = str(exc)
                self.assertIn(word, said)
                self.assertEqual((self.ended, polls[0]), (ended, "havne3 folds it by hand"))
                self.assertEqual(self.newest()["state"], state)
                self.assertFalse(dispatch_stop.request_path(self.cfg.state_dir, "x", 0).exists())

    def test_the_runner_ends_itself_only_at_a_request_naming_its_round_pid_and_start(self):
        cases = (("its own request", 0, {"pid": PID, "start": BEGAN, "why": "w"}, True),
                 ("another pid", 0, {"pid": PID + 1, "start": BEGAN, "why": "w"}, False),
                 ("another start", 0, {"pid": PID, "start": BEGAN + 1, "why": "w"}, False),
                 ("another round", 1, {"pid": PID, "start": BEGAN, "why": "w"}, False),
                 ("a file that does not parse", 0, None, False))
        for name, rnd, data, leaves in cases:
            with self.subTest(name):
                path = dispatch_stop.request_path(self.cfg.state_dir, "x", rnd)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{" if data is None else json.dumps(data), encoding="utf-8")
                left, polls = [], []

                def sleep(_, polls=polls):
                    polls.append(1)
                    if len(polls) > 2:
                        raise StopIteration

                with contextlib.suppress(StopIteration), contextlib.redirect_stderr(io.StringIO()):
                    dispatch_stop.watch(self.cfg.state_dir, "x", 0, PID, BEGAN, leave=left.append, sleep=sleep)
                self.assertEqual(left, [dispatch_stop.HONORED_EXIT] if leaves else [])
                path.unlink()

    def test_the_runner_watches_for_its_stop_request_before_the_job_runs(self):
        rec = self.put()
        order = []
        with mock.patch.object(dispatch_stop, "honor", side_effect=lambda cfg, r: order.append(("honor", r["item"]))), \
                mock.patch("tasks.dispatch.load_project"), mock.patch("tasks.dispatch.Hub"), \
                mock.patch("tasks.dispatch.notifier"), \
                mock.patch("tasks.dispatch.dispatch_run.run_job", side_effect=lambda *a, **k: order.append(("run", rec["item"]))):
            dispatch._runner(self.cfg, "x")
        self.assertEqual(order, [("honor", "x"), ("run", "x")])

    def test_a_record_the_runner_or_a_reader_wrote_meanwhile(self):
        cases = (("its round ended draft", "draft", 0, "draft", "ended by itself as draft"),
                 ("its round marked lost", "lost", 0, "stopped", "x task0 stopped"),
                 ("a newer round running", "running", 1, "running", "ended by itself as running"))
        for name, wrote, rnd, kept, said in cases:
            with self.subTest(name):
                rec = self.put()
                self.living, self.out = {PID}, []

                def end(pid, rec=rec, wrote=wrote, rnd=rnd):
                    self.living.discard(pid)
                    dispatch_state.write(self.cfg.state_dir, {**rec, "state": wrote, "round": rnd, "fault": "lost" if wrote == "lost" else None})

                self.stop(end=end)
                now = self.newest()
                self.assertEqual((now["round"], now["state"], now["fault"]), (rnd, kept, None))
                self.assertIn(said, self.out[0])

    def test_uncommitted_work_is_locked_in_place_and_named_and_a_clean_tree_is_left_alone(self):
        for status, named in ((" M a.py\n", True), ("", False)):
            with self.subTest(status=status):
                tree = Path(self.cfg.state_dir).parent / f"tree{int(named)}"
                tree.mkdir(parents=True)
                self.put(worktree=str(tree))
                calls = []

                def run(argv, status=status, calls=calls, **kw):
                    calls.append(argv)
                    return subprocess.CompletedProcess(argv, 0, status if "status" in argv else "", "")

                self.stop(run=run)
                self.assertEqual(f"uncommitted work in {tree}" in self.newest()["note"], named)
                self.assertEqual(any(a[3:5] == ["worktree", "lock"] for a in calls), named)

    def test_the_command_line_takes_stop_and_drop_names_it(self):
        self.assertIn("stop", dispatch.ACTIONS)
        self.put()
        with self.assertRaises(DispatchError) as ctx:
            dispatch_drop.drop(self.cfg, "x", "why", self.out.append)
        self.assertIn("dispatch stop x", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
