"""A dispatcher push under a pre-push precheck: a runner's longer limit and lone retries, a short try under the start lock or at the wall."""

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

from agent_tools import precheck_hook  # noqa: E402
from tasks import (  # noqa: E402
    dispatch_batch_rebuild,
    dispatch_batch_run,
    dispatch_job,
    dispatch_leave,
    dispatch_push,
    dispatch_retry,
    dispatch_run,
    dispatch_state,
)
from tests.dispatch_fakes import FakeHub, completed  # noqa: E402
from tests.test_dispatch_batch import BRANCH, HEAD, Base, member  # noqa: E402

HOOK_S = 600
OTHER = "b" * 40
NOTE = f"the batch branch {BRANCH} did not fast-forward to aaaaaaa: git push did not finish (TimeoutExpired)"
LEFT = "not tried while the start lock is held"


class Pushes(Base):
    def setUp(self):
        super().setUp()
        self.hooks = self.root / "hooks"
        self.hooks.mkdir()
        (self.hooks / "pre-push").write_text(precheck_hook.hook_text("llmorch", self.root.as_posix()), encoding="utf-8")
        self.tree = self.root / "tree"
        self.tree.mkdir()
        self.pushes, self.timeouts, self.held = [], [], ""
        self.answers, self.reads, self.lock_free = [], [], []
        self.passed, self.checked_out, self.checks, self.check_s = False, "", [], HOOK_S
        pushed = mock.patch.object(dispatch_run, "_pushed", return_value=HEAD)
        pushed.start()
        self.addCleanup(pushed.stop)
        launch = mock.patch.object(dispatch_run, "launch", return_value=True)
        self.launch = launch.start()
        self.addCleanup(launch.stop)

    def git(self, cmd, **kw):
        """git as the tests need it: the hook's precheck takes HOOK_S unless it holds a pass of the head (`passed`, what
        its `--reuse-only` step answers), so a push under a shorter limit times out; each entry of `answers` says how one
        push ends ("timeout" or "ok"), and pushes past them work. The runner's own run of the checks takes `check_s`
        seconds, timing out past its limit, and a run that ends holds a pass. The tree has `checked_out` at HEAD."""
        if "--reuse-only" in cmd:
            self.reads.append((cmd, kw))
            return completed(code=0 if self.passed else 1)
        if "precheck" in cmd:
            self.checks.append((cmd, kw))
            if self.check_s > kw["timeout"]:
                raise subprocess.TimeoutExpired(cmd, kw["timeout"])
            self.passed = True
            return completed("")
        if cmd[-2:] == ["rev-parse", "HEAD"]:
            return completed(self.checked_out)
        if "push" in cmd:
            self.pushes.append(cmd)
            self.timeouts.append(kw.get("timeout"))
            self.lock_free.append(self.free())
            how = self.answers.pop(0) if self.answers else "ok"
            if how == "timeout" or ((kw.get("timeout") or 0) < HOOK_S and not self.passed):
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

    def free(self):
        """Whether start.lock is free while a push runs: taken and let go at once, else a caller holds it."""
        try:
            with dispatch_state.start_lock(self.cfg.state_dir, wait_s=0):
                return True
        except TimeoutError:
            return False

    def finish(self, item="b"):
        rec = member(item, "running", worktree=str(self.tree), base=BRANCH)
        return dispatch_batch_run.finish(self.cfg, rec, HEAD, self.git, dispatch_run._pushed)

    def blocked(self, item, **kw):
        rec = member(item, "blocked", worktree=str(self.tree), base=BRANCH, note=NOTE, body=f"fix(x): {item}", **kw)
        dispatch_state.write(self.cfg.state_dir, rec)
        return rec

    def leave(self):
        """The leave rebase as the job's runner makes it before its client starts: the batch merged, the branch merges the
        trunk and its push runs."""
        rec = member("leave", "running", batch=None, worktree=str(self.tree), left_batch="x-1", left_from=OTHER)
        self.held, self.checked_out = OTHER, HEAD

        def git(cmd, **kw):
            return completed(code=1) if cmd[3:6] == ["merge-base", "--is-ancestor", "origin/main"] else self.git(cmd, **kw)

        with self.assertRaises(dispatch_job.Transient):
            dispatch_leave.rebase(self.cfg, rec, self.tree, [member("a", "merged"), rec], git)

    def push_retry(self):
        first = self.blocked("retried", transient=True)
        second = member("retried", "failed", round=1, worktree=str(self.tree), base=BRANCH, retry="resume", minute=5,
                        note="retry after blocked")
        dispatch_state.write(self.cfg.state_dir, second)
        self.retry_all([first, second])

    def retry_all(self, records, machine=lambda cfg: None):
        dispatch_retry.retry_all(self.cfg, FakeHub(), records, self.notify, self.said.append, run=self.git,
                                 free=lambda: None, machine=machine)

    def test_a_push_only_retry_runs_with_no_gate_while_free_memory_cannot_be_read_and_the_machine_holds(self):
        self.cfg = self.cfg._replace(min_free_gb=8)
        rec = self.blocked("b", transient="push")
        self.held, self.answers, self.passed = "", [], True
        with mock.patch.object(dispatch_run, "start_gate", side_effect=AssertionError("no gate for a push")):
            self.retry_all([rec], machine=lambda cfg: "the GPU holds x 1 GB")
        got = self.disk()["b"]
        self.assertEqual((got["state"], got["round"], len(self.pushes)), ("batched", 0, 1))
        self.launch.assert_not_called()

    def test_the_runner_s_push_starts_its_limit_when_its_checks_end_and_stops_after_one_timeout(self):
        """The 12-31 batch push that timed out three times at 3720 s inside its pre-push checks: the checks now run first
        under their own limit, the push's short limit starts when they end, and one timeout of either ends it, said in the
        note, with no retry."""
        late = dispatch_push.CHECKS_LATE.format(limit=dispatch_push.CHECK_S)
        rows = [("a check slower than the push's limit, then a quick push", HOOK_S, [], "batched", 1, None),
                ("checks past their own limit", dispatch_push.CHECK_S + 1, [], "blocked", 0, late),
                ("a push past its limit after its checks", HOOK_S, ["timeout"] * 20, "blocked", 1,
                 f"1 try of {dispatch_push.PUSH_S:g} s")]
        for name, check_s, answers, state, pushed, said in rows:
            with self.subTest(name):
                self.pushes, self.timeouts, self.checks, self.passed, self.held = [], [], [], False, ""
                self.check_s, self.answers = check_s, answers
                out = self.finish()
                self.assertEqual((out["state"], len(self.pushes), len(self.checks)), (state, pushed, 1))
                self.assertEqual(self.timeouts, [dispatch_push.PUSH_S] * pushed)
                self.assertEqual(self.checks[0][1]["timeout"], dispatch_push.CHECK_S)
                self.assertEqual(self.checks[0][1]["input"], f"{HEAD} {HEAD} refs/heads/{BRANCH} {precheck_hook.ZERO}\n")
                self.assertNotIn("--reuse-only", self.checks[0][0])
                if said:
                    self.assertEqual(out["note"].count(dispatch_push.NOT_DONE), 1)
                    self.assertIn(said, out["note"])
                    self.assertEqual(out["transient"], dispatch_push.BLOCK)

    def test_checks_that_refuse_the_head_push_nothing(self):
        def git(cmd, **kw):
            if "precheck" in cmd and "--reuse-only" not in cmd:
                self.checks.append((cmd, kw))
                return completed("docs-size: fail", code=1)
            return self.git(cmd, **kw)

        rec = member("b", "running", worktree=str(self.tree), base=BRANCH)
        out = dispatch_batch_run.finish(self.cfg, rec, HEAD, git, dispatch_run._pushed)
        self.assertEqual((out["state"], self.pushes, len(self.checks)), ("blocked", [], 1))
        self.assertIn("the pre-push checks refused aaaaaaa, so nothing was pushed: docs-size: fail", out["note"])
        self.assertTrue(out["transient"])

    def test_a_push_that_times_out_once_is_not_tried_again_and_a_fill_s_quick_push_finishes_it(self):
        self.answers = ["timeout"]
        out = self.finish()
        self.assertEqual((out["state"], out["head"], len(self.pushes)), ("blocked", HEAD, 1))
        blocked = member("c", "blocked", worktree=str(self.tree), base=BRANCH, note=NOTE, transient=True, body="fix(x): c")
        dispatch_state.write(self.cfg.state_dir, blocked)
        self.pushes.clear()
        self.timeouts.clear()
        self.held, self.answers, self.passed = "", [], True
        self.retry_all([blocked])
        got = self.disk()["c"]
        self.assertEqual((got["state"], got["round"], got.get("transient"), len(self.pushes)), ("batched", 0, None, 1))
        self.assertEqual(self.timeouts, [dispatch_push.PUSH_S])
        self.launch.assert_not_called()

    def test_a_push_that_never_works_ends_blocked_with_the_reason_and_no_task_retry(self):
        """The member's own checks passed before its push timed out; by the fills that pass is no longer held, so they push
        nothing and start no round."""
        self.answers = ["timeout"] * 20
        out = self.finish()
        self.assertEqual(out["state"], "blocked")
        self.assertIn("git push did not finish", out["note"])
        self.assertEqual(len(self.pushes), 1)
        rec = member("b", "running", worktree=str(self.tree), base=BRANCH)
        rec.update(out)
        dispatch_state.write(self.cfg.state_dir, rec)
        ran, self.passed = len(self.pushes), False
        self.retry_all([rec])
        got = self.disk()["b"]
        self.assertEqual((got["state"], got["round"], got.get("transient"), len(self.pushes)), ("blocked", 0, None, ran))
        self.assertIn("git push did not finish", got["note"])
        self.assertIn(LEFT, got["note"])
        self.assertIn("no round started", got["note"])
        self.launch.assert_not_called()
        self.retry_all([got])
        self.assertEqual(len(self.pushes), ran)
        self.launch.assert_not_called()

    def test_the_fill_side_push_of_a_push_only_block_is_one_try_under_the_short_limit(self):
        rec = member("b", "blocked", worktree=str(self.tree), base=BRANCH, note=NOTE, transient="push", body="fix(x): b")
        dispatch_state.write(self.cfg.state_dir, rec)
        self.answers, self.passed = ["timeout"] * 20, True
        self.retry_all([rec])
        self.assertEqual((self.disk()["b"]["state"], self.timeouts), ("blocked", [dispatch_push.PUSH_S]))

    def test_a_fill_or_an_event_pass_pushes_nothing_while_precheck_holds_no_pass_of_the_head(self):
        rec = member("b", "blocked", worktree=str(self.tree), base=BRANCH, note=NOTE, transient="push", body="fix(x): b")
        dispatch_state.write(self.cfg.state_dir, rec)
        self.retry_all([rec])
        got = self.disk()["b"]
        self.assertEqual((got["state"], self.pushes), ("blocked", []))
        self.assertIn(LEFT, got["note"])
        self.assertEqual(len(self.reads), 1)
        cmd, kw = self.reads[0]
        self.assertEqual(cmd[-4:], ["--project", "llmorch", "--repo", str(self.tree)])
        self.assertEqual(kw["input"], f"{HEAD} {HEAD} refs/heads/{BRANCH} {precheck_hook.ZERO}\n")
        self.launch.assert_not_called()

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
        self.assertIn("dispatch recheck b", got["note"])
        self.answers = []
        line = dispatch_batch_run.recheck(self.cfg, dict(got), self.git, dispatch_run._pushed, [got])
        self.assertIn(f"still blocked: the batch branch {BRANCH} did not fast-forward", line)
        self.assertIn(LEFT, line)
        self.assertEqual(self.pushes, [])
        line = dispatch_batch_run.by_hand(self.cfg, "b", self.git, dispatch_run._pushed)
        self.assertIn("batched at", line)
        self.assertEqual((self.disk()["b"]["state"], self.timeouts, self.lock_free), ("batched", [dispatch_push.PUSH_S], [True]))
        self.assertEqual(self.checks[0][1]["timeout"], dispatch_push.CHECK_S)

    def test_each_caller_pushes_with_its_own_tries_and_limit(self):
        """Every dispatcher push (dispatch_push's caller list), each try timing out: its tries and each try's limit, with and
        without a pass of the head that precheck holds, and for a push made outside a fill whether start.lock was free."""
        hook, short, tries = dispatch_push.HOOK_PUSH_S, dispatch_push.PUSH_S, dispatch_push.TRIES
        rows = [
            ("the member's end, in its own runner", lambda: self.finish("end"), False, [short], True),
            ("the member's end, a pass held", lambda: self.finish("end2"), True, [short], True),
            ("the leave rebase, in the job's own runner", self.leave, False, [hook] * tries, True),
            ("a person's dispatch recheck", lambda: dispatch_batch_run.by_hand(
                self.cfg, self.blocked("hand", transient=None)["item"], self.git, dispatch_run._pushed), False, [short], True),
            ("a push-only block's automatic retry, in a fill", lambda: self.retry_all([self.blocked("rp", transient="push")]),
             True, [short], None),
            ("a push-only block's automatic retry, no pass held", lambda: self.retry_all([self.blocked("rp2", transient="push")]),
             False, [], None),
            ("a retry round of one, in a fill", self.push_retry, True, [short], None),
            ("a retry round of one, no pass held", self.push_retry, False, [], None),
            ("the batch rebuild and the fold push, in a fill",
             lambda: dispatch_batch_rebuild._push(self.cfg, self.tree, BRANCH, OTHER, HEAD, self.git), True, [short], None),
            ("the batch rebuild, no pass held",
             lambda: dispatch_batch_rebuild._push(self.cfg, self.tree, BRANCH, OTHER, HEAD, self.git), False, [], None),
            ("the job branch's wall push", lambda: dispatch_job.push_branch(self.tree, "dispatch/b", self.git), False, [short], True),
        ]
        for name, call, passed, limits, free in rows:
            with self.subTest(name):
                self.pushes, self.timeouts, self.lock_free = [], [], []
                self.held, self.checked_out, self.answers, self.passed = "", HEAD, ["timeout"] * 20, passed
                call()
                self.assertEqual(self.timeouts, limits)
                if free is not None:
                    self.assertEqual(self.lock_free, [free] * len(limits))
                self.launch.assert_not_called()

    def test_a_person_s_recheck_writes_nothing_when_the_record_moved_while_its_push_ran(self):
        self.blocked("b", transient=None)

        def git(cmd, **kw):
            if "push" in cmd and "--reuse-only" not in cmd:
                dispatch_state.write(self.cfg.state_dir, {**self.disk()["b"], "note": NOTE + "; told"})
            return self.git(cmd, **kw)

        line = dispatch_batch_run.by_hand(self.cfg, "b", git, dispatch_run._pushed)
        self.assertIn("its record changed while the push ran", line)
        self.assertEqual((self.disk()["b"]["state"], self.timeouts), ("blocked", [dispatch_push.PUSH_S]))
        self.assertIsNone(dispatch_batch_run.by_hand(self.cfg, "none", git, dispatch_run._pushed))

    def test_the_batch_rebuild_push_is_one_try_under_the_short_limit(self):
        self.checked_out, self.answers = OTHER, ["timeout"]
        failed = dispatch_batch_rebuild._push(self.cfg, self.tree, BRANCH, OTHER, HEAD, self.git)
        self.assertIn("git push did not finish", failed)
        self.assertEqual((self.timeouts, self.reads), ([dispatch_push.PUSH_S], []))
        self.checked_out = HEAD
        failed = dispatch_batch_rebuild._push(self.cfg, self.tree, BRANCH, OTHER, HEAD, self.git)
        self.assertIn(LEFT, failed)
        self.assertEqual(len(self.pushes), 1)

    def test_quick_reads_precheck_s_own_hook_only(self):
        cases = [("no pre-push hook", None, False, True), ("another hook", "#!/bin/sh\nexit 0\n", True, False),
                 ("precheck's hook, a pass held", precheck_hook.hook_text("llmorch", "/r"), True, True),
                 ("precheck's hook, no pass", precheck_hook.hook_text("llmorch", "/r"), False, False),
                 ("an older precheck hook with no reuse step", f"#!/bin/sh\n{precheck_hook.MARKER}\n", True, False)]
        for name, text, passed, want in cases:
            with self.subTest(name):
                hook = self.hooks / "pre-push"
                hook.unlink(missing_ok=True)
                if text is not None:
                    hook.write_text(text, encoding="utf-8")
                self.passed = passed
                self.assertEqual(dispatch_push.quick(self.tree, self.hooks, HEAD, HEAD, BRANCH, self.git), want)
        self.assertFalse(dispatch_push.quick(self.tree, None, HEAD, HEAD, BRANCH, self.git))

    def test_the_wall_push_is_one_try_under_the_short_limit_whatever_hook_runs(self):
        self.answers = ["timeout"]
        self.assertFalse(dispatch_job.push_branch(self.tree, "dispatch/b", self.git))
        self.assertEqual(self.timeouts, [dispatch_push.PUSH_S])

    def test_a_retry_round_whose_push_still_fails_is_pushed_and_told_once_over_two_fills(self):
        retry_tree = self.root / "retry"
        retry_tree.mkdir()
        first = member("b", "blocked", worktree=str(self.tree), base=BRANCH, note=NOTE, transient=True, body="fix(x): kept")
        second = member("b", "failed", round=1, worktree=str(retry_tree), base=BRANCH, retry="resume", minute=5,
                        note="retry after blocked")
        for rec in (first, second):
            dispatch_state.write(self.cfg.state_dir, rec)
        self.answers, self.passed = ["timeout"] * 20, True
        self.retry_all([first, second])
        self.assertEqual((second["state"], self.timeouts), ("blocked", [dispatch_push.PUSH_S]))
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
        self.passed = True
        self.retry_all([first, second])
        self.assertEqual((self.disk()["b"]["state"], self.disk()["b"]["round"], self.timeouts), ("batched", 0, [dispatch_push.PUSH_S]))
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
