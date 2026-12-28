"""A dispatcher push under a pre-push precheck: a limit that outlasts it, a timed-out push tried again alone, its tree ended."""

import clean_env  # noqa: F401  # isort: skip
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

from tasks import dispatch_batch_run, dispatch_retry, dispatch_run, dispatch_state  # noqa: E402
from tests.dispatch_fakes import FakeHub, completed  # noqa: E402
from tests.test_dispatch_batch import BRANCH, HEAD, Base, member  # noqa: E402

HOOK_S = 600
NOTE = f"the batch branch {BRANCH} did not fast-forward to aaaaaaa: git push did not finish (TimeoutExpired)"


class Pushes(Base):
    def setUp(self):
        super().setUp()
        self.hooks = self.root / "hooks"
        self.hooks.mkdir()
        (self.hooks / "pre-push").write_text("#!/bin/sh\n", encoding="utf-8")
        self.tree = self.root / "tree"
        self.tree.mkdir()
        self.pushes, self.timeouts, self.held = [], [], ""
        self.answers = []
        pushed = mock.patch.object(dispatch_run, "_pushed", return_value=HEAD)
        pushed.start()
        self.addCleanup(pushed.stop)
        launch = mock.patch.object(dispatch_run, "launch", return_value=True)
        self.launch = launch.start()
        self.addCleanup(launch.stop)

    def git(self, cmd, **kw):
        """git as the tests need it: the hook's precheck takes HOOK_S, so a push under a shorter limit times out; each
        entry of `answers` says how one push ends ("timeout" or "ok"), and pushes past them work."""
        if "push" in cmd:
            self.pushes.append(cmd)
            self.timeouts.append(kw.get("timeout"))
            how = self.answers.pop(0) if self.answers else "ok"
            if how == "timeout" or (kw.get("timeout") or 0) < HOOK_S:
                raise subprocess.TimeoutExpired(cmd, kw.get("timeout") or 0)
            self.held = HEAD
            return completed("")
        if "ls-remote" in cmd:
            return completed(f"{self.held}\trefs/heads/{BRANCH}\n" if self.held else "")
        if "--git-path" in cmd:
            return completed(str(self.hooks))
        if "rev-list" in cmd:
            return completed("0" if cmd[-1].endswith("..HEAD") else "2")
        return completed("")

    def finish(self):
        rec = member("b", "running", worktree=str(self.tree), base=BRANCH)
        return dispatch_batch_run.finish(self.cfg, rec, HEAD, self.git, dispatch_run._pushed)

    def retry_all(self, records):
        dispatch_retry.retry_all(self.cfg, FakeHub(), records, self.notify, self.said.append, run=self.git,
                                 free=lambda: None, machine=lambda cfg: None)

    def test_a_hook_slower_than_the_old_limit_still_pushes(self):
        out = self.finish()
        self.assertEqual((out["state"], len(self.pushes)), ("batched", 1))
        self.assertGreater(self.timeouts[0], HOOK_S)

    def test_a_push_that_times_out_once_and_works_the_second_time_ends_batched_with_no_new_round(self):
        self.answers = ["timeout"]
        out = self.finish()
        self.assertEqual((out["state"], out["head"], len(self.pushes)), ("batched", HEAD, 2))
        blocked = member("c", "blocked", worktree=str(self.tree), base=BRANCH, note=NOTE, transient=True, body="fix(x): c")
        dispatch_state.write(self.cfg.state_dir, blocked)
        self.pushes.clear()
        self.held, self.answers = "", []
        self.retry_all([blocked])
        got = self.disk()["c"]
        self.assertEqual((got["state"], got["round"], got.get("transient"), len(self.pushes)), ("batched", 0, None, 1))
        self.launch.assert_not_called()

    def test_a_push_that_never_works_ends_blocked_with_the_reason_and_no_task_retry(self):
        self.answers = ["timeout"] * 20
        out = self.finish()
        self.assertEqual(out["state"], "blocked")
        self.assertIn("git push did not finish", out["note"])
        self.assertGreater(len(self.pushes), 1)
        rec = member("b", "running", worktree=str(self.tree), base=BRANCH)
        rec.update(out)
        dispatch_state.write(self.cfg.state_dir, rec)
        self.retry_all([rec])
        got = self.disk()["b"]
        self.assertEqual((got["state"], got["round"], got.get("transient")), ("blocked", 0, None))
        self.assertIn("git push did not finish", got["note"])
        self.assertIn("no round started", got["note"])
        self.launch.assert_not_called()
        before = len(self.pushes)
        self.retry_all([got])
        self.assertEqual(len(self.pushes), before)
        self.launch.assert_not_called()

    def test_the_fill_side_push_of_a_push_only_block_is_one_try(self):
        rec = member("b", "blocked", worktree=str(self.tree), base=BRANCH, note=NOTE, transient="push", body="fix(x): b")
        dispatch_state.write(self.cfg.state_dir, rec)
        self.answers = ["timeout"] * 20
        self.retry_all([rec])
        self.assertEqual((self.disk()["b"]["state"], len(self.pushes)), ("blocked", 1))

    def test_a_member_whose_repush_failed_stays_in_its_batch_through_a_fill_and_recheck_finishes_it(self):
        from tasks import dispatch
        rec = member("b", "blocked", worktree=str(self.tree), base=BRANCH, note=NOTE, transient="push", body="fix(x): b")
        dispatch_state.write(self.cfg.state_dir, rec)
        self.answers = ["timeout"] * 20
        self.retry_all([rec])
        records = list(self.disk().values())
        dispatch_batch_run.settle(self.cfg, records, [], FakeHub(), self.notify, self.said.append,
                                  dispatch._waits_retry(records), run=self.git)
        got = self.disk()["b"]
        self.assertEqual((got["state"], got["batch"], got.get("left_batch")), ("blocked", "x-1", None))
        self.answers = []
        line = dispatch_batch_run.recheck(self.cfg, got, self.git, dispatch_run._pushed, [got])
        self.assertIn("batched at", line)
        self.assertEqual(self.disk()["b"]["state"], "batched")

    def test_a_retry_round_whose_push_still_fails_is_pushed_and_told_once_over_two_fills(self):
        retry_tree = self.root / "retry"
        retry_tree.mkdir()
        first = member("b", "blocked", worktree=str(self.tree), base=BRANCH, note=NOTE, transient=True, body="fix(x): kept")
        second = member("b", "failed", round=1, worktree=str(retry_tree), base=BRANCH, retry="resume", minute=5,
                        note="retry after blocked")
        for rec in (first, second):
            dispatch_state.write(self.cfg.state_dir, rec)
        self.answers = ["timeout"] * 20
        self.retry_all([first, second])
        self.assertEqual((second["state"], len(self.pushes)), ("blocked", 1))
        self.assertTrue(second.get("repushed"))
        told = len(self.sent)
        self.assertGreater(told, 0)
        self.retry_all([first, second])
        self.assertEqual((len(self.pushes), len(self.sent)), (1, told))
        self.launch.assert_not_called()

    def test_a_retry_round_already_started_with_no_new_commit_is_finished_by_the_next_fill_as_the_push_alone(self):
        retry_tree = self.root / "retry"
        retry_tree.mkdir()
        first = member("b", "blocked", worktree=str(self.tree), base=BRANCH, note=NOTE, transient=True, body="fix(x): kept")
        second = member("b", "failed", round=1, worktree=str(retry_tree), base=BRANCH, retry="resume", minute=5, batch=None,
                        note="retry after blocked")
        for rec in (first, second):
            dispatch_state.write(self.cfg.state_dir, rec)
        self.retry_all([first, second])
        self.assertEqual((self.disk()["b"]["state"], self.disk()["b"]["round"], len(self.pushes)), ("batched", 0, 1))
        self.assertEqual(second["state"], "dropped")
        self.launch.assert_not_called()


class Tree(unittest.TestCase):
    def test_a_timed_out_push_has_its_whole_process_tree_ended(self):
        from tasks import dispatch_push
        with tempfile.TemporaryDirectory() as tmp:
            mark = Path(tmp) / "late"
            child = f"import time, pathlib; time.sleep(3); pathlib.Path({str(mark)!r}).write_text('x')"
            parent = (f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', {child!r}]); time.sleep(30)")
            with self.assertRaises(subprocess.TimeoutExpired):
                dispatch_push.tree_run([sys.executable, "-c", parent], timeout=1)
            time.sleep(4)
            self.assertFalse(mark.exists())


if __name__ == "__main__":
    unittest.main()
