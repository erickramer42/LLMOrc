"""A blocked job resumed in its kept worktree, a build-lock block retried once the lock frees, a reported queue wait unbudgeted."""

import clean_env  # noqa: F401  # isort: skip
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import test_lock  # noqa: E402
from tasks import dispatch_batch_run, dispatch_budget, dispatch_env, dispatch_job, dispatch_retry, dispatch_state  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402

HEAD = "42f80c1ff194dbe96db47c27671d05c1d5c4924c"
PUSH_NOTE = "blocked again after one retry: the batch branch dispatch/batch-app-2 did not fast-forward to 42f80c1: git push did not finish (TimeoutExpired)"


def done(out: str = "", code: int = 0):
    return subprocess.CompletedProcess([], code, out, "")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = make_config(self.root)
        self.popen = mock.Mock(return_value=mock.Mock(pid=4242))
        self.tree = self.root / "trees" / "dispatch-x-3"
        self.tree.mkdir(parents=True)

    def blocked(self, **fields):
        rec = dispatch_state.new_record("x", "task", "do x", "opus", "high", False, "app", 3)
        rec.update(state="blocked", worktree=str(self.tree), lane="dispatch2", retry="resume", **fields)
        dispatch_state.write(self.cfg.state_dir, rec)
        return rec


class ResumeBlocked(Base):
    def test_resume_starts_the_next_round_of_a_blocked_job_in_its_kept_worktree_with_the_block_note(self):
        rec = self.blocked(stop="tool", holder="dispatch-y 3m", note="build lock held by dispatch-y 3m")
        said = dispatch_retry.resume(self.cfg, "x", [rec], self.popen, run=lambda cmd, **k: done())
        new = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")
        self.assertEqual((new["round"], new["retry"], new["prev_worktree"], new["state"]), (4, "reuse", str(self.tree), "running"))
        self.assertIn("was blocked: build lock held by dispatch-y 3m.", new["block_note"])
        self.assertNotIn("landed_head", new)
        self.assertIn("resumed", said)
        self.assertEqual(self.popen.call_count, 1)

    def test_an_unverified_job_resumes_once_its_pull_request_reads_and_not_before(self):
        for name, down, branch_pulls, want in (("it reads", False, None, "resumed"),
                                               ("it cannot be read", True, None, "still cannot be read"),
                                               ("by its branch, none open", False, [], "no pull request for dispatch/x is open")):
            with self.subTest(name):
                self.popen.reset_mock()
                self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-"))
                rec = self.blocked(pr=None if branch_pulls is not None else 7, note="GitHub could not be read")
                rec["state"] = "unverified"
                dispatch_state.write(self.cfg.state_dir, rec)
                hub = FakeHub(raw_pull(7))
                hub.down = down
                hub.for_branch = lambda branch, found=branch_pulls: found
                try:
                    said = dispatch_retry.resume(self.cfg, "x", [rec], self.popen, run=lambda cmd, **k: done(), hub=hub)
                except dispatch_job.JobError as exc:
                    said = str(exc)
                self.assertIn(want, said)
                self.assertEqual(self.popen.call_count, int(want == "resumed"))

    def test_a_batch_member_whose_batch_branch_holds_its_head_goes_on_from_there(self):
        rec = self.blocked(batch="app-2", base="dispatch/batch-app-2", head=HEAD, body="fix(app): A11", note=PUSH_NOTE,
                           transient=True)
        listed = done(f"{HEAD}\trefs/heads/dispatch/batch-app-2\n")
        dispatch_retry.resume(self.cfg, "x", [rec], self.popen, run=lambda cmd, **k: listed)
        new = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")
        self.assertEqual((new["landed_head"], new["body"], new["batch"]), (HEAD, "fix(app): A11", "app-2"))
        self.assertIn("did not fast-forward", new["block_note"])
        self.assertIn(f"already holds this round's starting head {HEAD[:12]}", new["block_note"])

    def test_a_batch_member_whose_push_did_not_land_resumes_with_no_head_taken_as_landed(self):
        rec = self.blocked(batch="app-2", base="dispatch/batch-app-2", head=HEAD, note=PUSH_NOTE)
        dispatch_retry.resume(self.cfg, "x", [rec], self.popen, run=lambda cmd, **k: done("0" * 40 + "\trefs/heads/x\n"))
        new = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")
        self.assertNotIn("landed_head", new)

    def test_the_brief_of_a_resumed_blocked_round_carries_the_block_note(self):
        rec = dispatch_state.new_record("x", "task", "do x", "opus", "high", False, "app", 4)
        rec.update(lane="dispatch2", retry="reuse", block_note=dispatch_retry.block_note({"note": "build lock held by dispatch-y 3m"}))
        with mock.patch("tasks.dispatch_job.brief.build", return_value="brief"),                 mock.patch("tasks.dispatch_job._strays", return_value=""):
            dispatch_job.footer(mock.Mock(), self.cfg, rec, "dispatch2", self.tree)
        text = (self.cfg.state_dir / "tasks" / "x-4.txt").read_text(encoding="utf-8")
        self.assertIn("was blocked: build lock held by dispatch-y 3m", text)

    def test_a_resume_with_a_note_puts_the_note_in_the_resumed_rounds_brief_also_when_the_gate_kept_it(self):
        for name, gate in (("started at once", ""), ("kept by the start gate", "all job slots in use")):
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-"))
                rec = self.blocked(note="build lock held by dispatch-y 3m")
                run = lambda cmd, **k: done()  # noqa: E731
                with mock.patch("tasks.dispatch_retry.dispatch_run.start_gate", return_value=gate):
                    dispatch_retry.resume(self.cfg, "x", [rec], self.popen, run=run, note="keep the old api")
                if gate:
                    records = dispatch_state.read_all(self.cfg.state_dir)
                    with mock.patch("tasks.dispatch_retry.dispatch_run.start_gate", return_value=""):
                        dispatch_retry.start_queued(self.cfg, records, lambda line: None, self.popen, run, None, None)
                new = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")
                with mock.patch("tasks.dispatch_job.brief.build", return_value="brief"), \
                        mock.patch("tasks.dispatch_job._strays", return_value=""):
                    dispatch_job.footer(mock.Mock(), self.cfg, new, "dispatch2", self.tree)
                text = (self.cfg.state_dir / "tasks" / "x-4.txt").read_text(encoding="utf-8")
                self.assertEqual(new["round"], 4)
                self.assertIn(f"{dispatch_job.RESUME_NOTE}\nkeep the old api", text)

    def test_a_second_resume_while_one_is_kept_joins_its_note_to_the_kept_one_or_refuses_and_says_so(self):
        gate = "all job slots in use"
        for name, second, want, said_want in (
                ("a second note", "and the tests", "keep the old api\n\nand the tests", "its note joins the note kept before"),
                ("the same note again", "keep the old api", "keep the old api", "fill starts it before any new item"),
                ("no note", "", "keep the old api", "fill starts it before any new item"),
                ("both over the limit", "y" * 3000, "keep the old api", "over the limit of 3000")):
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / name.replace(" ", "-"))
                rec = self.blocked(note="build lock held by dispatch-y 3m")
                run = lambda cmd, **k: done()  # noqa: E731
                with mock.patch("tasks.dispatch_retry.dispatch_run.start_gate", return_value=gate):
                    dispatch_retry.resume(self.cfg, "x", [rec], self.popen, run=run, note="keep the old api")
                    try:
                        said = dispatch_retry.resume(self.cfg, "x", dispatch_state.read_all(self.cfg.state_dir), self.popen,
                                                     run=run, note=second)
                    except dispatch_job.JobError as exc:
                        said = str(exc)
                kept = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")
                self.assertEqual(kept["queued"], {"verb": "resume", "text": None, "note": want})
                self.assertIn(said_want, said)
        self.popen.assert_not_called()

    def test_the_note_heading_names_a_person_s_resume_only_for_a_round_a_resume_started(self):
        for name, fields, want in (("a person's resume", {"retry": "reuse"}, dispatch_job.RESUME_NOTE),
                                   ("a lost runner's resume", {"retry": "reuse", "resumes": 1}, dispatch_job.ROUND_NOTE),
                                   ("a continued round", {"retry": "reuse", "continued": "tokens"}, dispatch_job.ROUND_NOTE),
                                   ("the dispatcher's retry", {"retry": "resume"}, dispatch_job.ROUND_NOTE)):
            with self.subTest(name):
                rec = dispatch_state.new_record("x", "task", "do x", "opus", "high", False, "app", 4)
                rec.update(lane="dispatch2", owner_note="keep the old api", **fields)
                with mock.patch("tasks.dispatch_job.brief.build", return_value="brief"), \
                        mock.patch("tasks.dispatch_job._strays", return_value=""):
                    dispatch_job.footer(mock.Mock(), self.cfg, rec, "dispatch2", self.tree)
                text = (self.cfg.state_dir / "tasks" / "x-4.txt").read_text(encoding="utf-8")
                self.assertIn(f"\n\n{want}\nkeep the old api", text)
                self.assertEqual(text.count("note for this round:"), 1)

    def test_the_restart_command_of_a_blocked_job_with_its_worktree_is_resume(self):
        rec = self.blocked(note="x")
        self.assertIn("dispatch resume x", dispatch_retry.restart_command(self.cfg, rec))


class WentOn(Base):
    def test_a_round_that_went_on_from_the_held_head_and_pushed_nothing_more_is_batched_with_no_push(self):
        rec = dispatch_state.new_record("x", "task", "do x", "opus", "high", False, "app", 4)
        rec.update(worktree=str(self.tree), batch="app-2", base="dispatch/batch-app-2", landed_head=HEAD, body="fix(app): A11")
        calls = []

        def run(cmd, **k):
            calls.append(cmd)
            if "ls-remote" in cmd:
                return done(f"{HEAD}\trefs/heads/dispatch/batch-app-2\n")
            if "rev-list" in cmd:
                return done("0\n")
            return done("")
        with mock.patch("tasks.dispatch_batch_run.dispatch_job.dirty", return_value=False),                 mock.patch("tasks.dispatch_batch_run.stop_writes.reason", return_value=""):
            out = dispatch_batch_run.finish(self.cfg, rec, HEAD, run, lambda tree, target, run: HEAD)
        self.assertEqual((out["state"], out["head"], out["body"]), ("batched", HEAD, "fix(app): A11"))
        self.assertFalse(any("push" in c for c in calls))


class LockBlock(Base):
    def stopped(self, holder):
        rec = dispatch_state.new_record("x", "task", "do x", "opus", "medium", False, "core", 5)
        rec.update(state="stopped", stop="tool", holder=holder, worktree=str(self.tree), lane="dispatch1", retry="resume",
                   stop_call="Bash precheck")
        dispatch_state.write(self.cfg.state_dir, rec)
        return rec

    def test_a_block_on_the_build_lock_is_transient_and_fill_retries_it_once_the_lock_is_free(self):
        rec = self.stopped("dispatch-y 3m")
        records = [rec]
        dispatch_retry.block(self.cfg, rec, lambda key, text: None, records)
        self.assertEqual((rec["state"], rec["transient"]), ("blocked", dispatch_retry.LOCK_BLOCK))
        self.assertIn(rec, dispatch_retry.faulted(records))
        with mock.patch("tasks.dispatch_retry.lock_holder", return_value="dispatch-y 9m"):
            said = dispatch_retry.start(self.cfg, mock.Mock(), rec, records, lambda key, text: None, self.popen,
                                        run=lambda cmd, **k: done(""))
        self.assertIn("waits: build lock held by dispatch-y 9m", said)
        self.popen.assert_not_called()
        with mock.patch("tasks.dispatch_retry.lock_holder", return_value=None),                 mock.patch("tasks.dispatch_retry.dispatch_done.trunk_changed", return_value=[]):
            said = dispatch_retry.start(self.cfg, mock.Mock(), rec, records, lambda key, text: None, self.popen,
                                        run=lambda cmd, **k: done(""))
        new = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")
        self.assertEqual((new["round"], new["retry"], new["lock_retry"], new["avoid_call"]), (6, "reuse", True, "Bash precheck"))
        self.assertIn("build lock held by dispatch-y 3m", new["block_note"])
        self.assertIn("continued", said)

    def test_a_second_build_lock_block_after_its_retry_is_not_transient(self):
        rec = self.stopped("dispatch-y 3m")
        earlier = dict(rec, round=4, lock_retry=True)
        dispatch_retry.block(self.cfg, rec, lambda key, text: None, [earlier, rec])
        self.assertFalse(rec.get("transient"))

    def test_a_tool_block_with_the_lock_free_is_not_transient(self):
        rec = self.stopped(None)
        dispatch_retry.block(self.cfg, rec, lambda key, text: None, [rec])
        self.assertFalse(rec.get("transient"))


class ReportedWaits(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "deny.waits"

    def test_a_poll_of_a_turn_wait_is_reported_in_the_folder_the_job_set(self):
        test_lock.pause(lambda s: None, "slot", {test_lock.WAIT_DIR: str(self.folder)})
        self.assertEqual(test_lock.reported_wait(self.folder, time.time()), "slot")
        self.assertIsNone(test_lock.reported_wait(self.folder, time.time() + test_lock.WAIT_FRESH_S + 1))

    def test_no_folder_set_reports_nothing(self):
        test_lock.pause(lambda s: None, "test", {})
        self.assertFalse(self.folder.exists())
        self.assertIsNone(test_lock.reported_wait(None, time.time()))

    def poll_queue(self, environ):
        """One poll of a queue another run holds, in a folder of its own, taken with the job's variable set in this process."""
        class Polled(Exception):
            pass

        def sleep(_):
            raise Polled

        root = self.folder.parent / "queue"
        (root / "verify.lock").mkdir(parents=True)
        (root / "verify.lock" / "winpid").write_text("4242\n", encoding="utf-8")
        q = test_lock.Queue(root, "verify", test_lock.Who(1, 1, "/w/a"), is_alive=lambda pid: True, sleep=sleep,
                            start_of=lambda pid: None, environ=environ)
        with mock.patch.dict(os.environ, {test_lock.WAIT_DIR: str(self.folder)}):
            with self.assertRaises(Polled):
                q.take_lock(False, "", lambda text: None)

    def test_only_a_queue_that_carries_the_jobs_environment_reports_its_wait_and_a_hung_run_on_a_fake_one_is_stopped(self):
        call = {"type": "assistant", "message": {"id": "m1", "usage": {}, "content": [
            {"type": "tool_use", "id": "c1", "name": "Bash", "input": {"command": "test"}}]}}
        for label, environ, reported, stopped in (
                ("a fake queue, with the job's variable in the process alone", None, None, "tool"),
                ("the real queue, its run's environment", {test_lock.WAIT_DIR: str(self.folder)}, "test", None)):
            with self.subTest(label):
                shutil.rmtree(self.folder.parent / "queue", ignore_errors=True)
                shutil.rmtree(self.folder, ignore_errors=True)
                self.poll_queue(environ)
                self.assertEqual(test_lock.reported_wait(self.folder, time.time()), reported)
                files = dispatch_env.Files(self.folder.parent / "s.json", None, self.folder.parent / "deny.json")
                monitor = dispatch_budget.Monitor({"max_tool_min": 30.0}, 0.0)
                monitor.feed(call, 0.0)
                monitor.observe(0.0, dispatch_env.reported(files.deny, lambda: None)())
                trip = monitor.tripped(31 * 60.0)
                self.assertEqual(trip.kind if trip else None, stopped)

    def test_the_job_env_names_the_wait_folder_and_its_reader_counts_a_reported_wait(self):
        files = dispatch_env.Files(self.folder.parent / "s.json", None, self.folder.parent / "deny.json")
        self.assertEqual(dispatch_env.wait_dir(files.deny), self.folder)
        with mock.patch("tasks.dispatch_job.dispatch_env.process_env", return_value={}):
            self.assertEqual(dispatch_job.env(make_config(self.folder.parent), "dispatch1", files)[test_lock.WAIT_DIR],
                             str(self.folder))
        read = dispatch_env.reported(files.deny, lambda: None)
        self.assertIsNone(read())
        test_lock.report_wait("test", {test_lock.WAIT_DIR: str(self.folder)})
        self.assertEqual(read(), "test")
        self.assertEqual(dispatch_env.reported(files.deny, lambda: "memory")(), "memory")


if __name__ == "__main__":
    unittest.main()
