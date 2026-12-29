"""A report line skips dispatch.prepare and its fill hold, and a worktree add that hits a busy .git/config is run again in place."""

import clean_env  # noqa: F401  # isort: skip
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_git, dispatch_job, dispatch_prepare, dispatch_state  # noqa: E402
from tests import test_dispatch_prepare  # noqa: E402
from tests.dispatch_fakes import completed, make_config  # noqa: E402

BUSY = "error: could not write config file X:/repo/.git/config: Permission denied"


def new(item="x", report=False):
    rec = dispatch_state.new_record(item, "task", "do x", "sonnet", "high", False, None, report=report)
    rec["branch"] = f"dispatch/{item}"
    return rec


class ReportLine(unittest.TestCase):
    """The fixture of the fill check: prepare fails its check (the trunk lacks the script), every build slot would be taken."""

    setUp = test_dispatch_prepare.FillCheck.setUp
    fill = test_dispatch_prepare.FillCheck.fill

    def test_a_report_line_runs_no_prepare_and_takes_no_build_slot(self):
        run, lock = mock.Mock(), mock.Mock()
        with mock.patch("tasks.dispatch_prepare.turn.project_build_lock", lock):
            self.assertIsNone(dispatch_prepare.prepare(self.cfg, mock.Mock(), new(report=True), self.root / "tree", run))
        run.assert_not_called()
        lock.assert_not_called()

    def test_a_job_that_is_no_report_line_still_prepares(self):
        ran = []

        def run(args, **kw):
            ran.append(args[0])
            return completed("")
        with mock.patch("tasks.dispatch_prepare.turn.project_build_lock", return_value=None), \
                mock.patch("tasks.dispatch_prepare.main_root", return_value=self.root):
            dispatch_prepare.prepare(self.cfg, None, new(), self.root / "tree", run)
        self.assertEqual(ran, ["bash"])

    def test_a_failing_prepare_holds_a_task_line_but_a_report_line_starts(self):
        with mock.patch("tasks.dispatch.lines_of", return_value=["- one [ready: sonnet high]"]):
            self.assertEqual((self.fill(), self.popen.call_count), (0, 0))
        self.assertTrue(any(s.startswith("fill starts nothing: dispatch.prepare fails its check") for s in self.said))
        self.said.clear()
        with mock.patch("tasks.dispatch.lines_of", return_value=["- one [ready: sonnet high]", "- two [ready: sonnet high report]"]):
            self.assertEqual((self.fill(), self.popen.call_count), (1, 1))
        self.assertTrue(any(s.startswith("fill starts only report lines") for s in self.said))
        self.assertTrue(any("started two" in s for s in self.said))
        self.assertFalse(any("started one" in s for s in self.said))


class WorktreeAdd(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = make_config(self.root)
        self.calls = []
        self.busy = []
        patcher = mock.patch("tasks.dispatch_git.time.sleep")
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)

    def run_git(self, args, **kw):
        self.calls.append(args)
        if "worktree" in args and "add" in args:
            if self.busy:
                return completed("", 255, self.busy.pop(0))
        return completed("")

    def adds(self):
        return [c for c in self.calls if "worktree" in c and "add" in c]

    def test_two_starts_whose_first_add_hits_the_busy_config_both_start_with_no_second_round(self):
        for item in ("a", "b"):
            self.busy = [BUSY]
            rec = new(item)
            rec["round"] = 1
            with mock.patch.object(dispatch_job, "fetch"):
                tree = dispatch_job.make_worktree(self.cfg, rec, self.run_git)
            self.assertEqual(tree.name, f"{self.cfg.lane_name}-{item}-1")
        self.assertEqual(len(self.adds()), 4)
        again = self.adds()[1]
        self.assertIn("-B", again)
        self.assertNotIn("-b", again)
        self.assertEqual(self.sleep.call_count, 2)

    def test_a_config_that_stays_busy_ends_the_start_after_a_few_tries(self):
        self.busy = [BUSY] * 10
        with mock.patch.object(dispatch_job, "fetch"), self.assertRaises(dispatch_job.Transient) as ctx:
            dispatch_job.make_worktree(self.cfg, new(), self.run_git)
        self.assertIn("Permission denied", str(ctx.exception))
        self.assertEqual(len(self.adds()), dispatch_git.CONFIG_TRIES)

    def test_any_other_git_error_ends_the_start_at_once(self):
        self.busy = ["fatal: 'dispatch/x' is already checked out"]
        with mock.patch.object(dispatch_job, "fetch"), self.assertRaises(dispatch_job.Transient):
            dispatch_job.make_worktree(self.cfg, new(), self.run_git)
        self.assertEqual(len(self.adds()), 1)
        self.sleep.assert_not_called()

    def test_a_remove_that_hits_the_busy_config_is_run_again(self):
        busy = [BUSY]

        def run(args, **kw):
            self.calls.append(args)
            return completed("", 255, busy.pop(0)) if busy else completed("")
        dispatch_job._git(self.root, "worktree", "remove", "--force", "t", run=run)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[0], self.calls[1])

    def test_a_busy_config_on_a_call_that_is_no_worktree_add_or_remove_is_not_retried(self):
        for args in (("fetch",), ("worktree", "prune")):
            with self.subTest(args=args):
                calls = []

                def run(cmd, calls=calls, **kw):
                    calls.append(cmd)
                    return completed("", 255, BUSY)
                with self.assertRaises(dispatch_job.Transient):
                    dispatch_job._git(self.root, *args, run=run)
                self.assertEqual(len(calls), 1)
        self.sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
