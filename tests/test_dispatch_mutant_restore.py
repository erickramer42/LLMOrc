"""A mutant a killed run left planted in a job worktree is put back before the dispatcher judges or reuses the tree."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import mutants  # noqa: E402
from tasks import dispatch_job, dispatch_retry, dispatch_run, dispatch_state  # noqa: E402
from tests.dispatch_fakes import completed, make_config  # noqa: E402

SOURCE = b"def limit(x):\n    return x < 10\n"


class Planted(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = make_config(self.root)
        self.cfg.repo.mkdir(parents=True)
        self.tree = self.root / "tree"
        self.tree.mkdir()
        self.source = self.tree / "calc.py"
        self.source.write_bytes(SOURCE)
        git = ["git", "-C", str(self.tree), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        for args in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "base"]):
            subprocess.run(git + args, check=True, capture_output=True)
        self.plant()

    def plant(self):
        mutant = mutants.Mutant(1, "calc.py", 2, "x < 10", "x <= 10", "k")
        plan = mutants.Plan(self.tree, None, None, [mutant], state=mutants.state_dir(self.tree))
        mutated = mutants._mutated(mutant, SOURCE)
        mutants._backup(plan, mutant, SOURCE, mutated)
        self.source.write_bytes(mutated)

    def run_git(self, cmd, **kw):
        if "status" in cmd:
            return subprocess.run(cmd, **kw)
        return completed("0\n")

    def assert_restored(self):
        self.assertEqual(self.source.read_bytes(), SOURCE)
        self.assertFalse(dispatch_job.dirty(self.tree))


class RestoreMutants(Planted):
    def test_a_journaled_mutant_is_put_back_and_said_once_on_stderr(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            line = dispatch_job.restore_mutants(self.tree)
            again = dispatch_job.restore_mutants(self.tree)
        self.assertEqual(line, "restored calc.py (mutant M1) and touched it")
        self.assertEqual((again, err.getvalue()), ("", f"dispatch: {line}\n"))
        self.assert_restored()

    def test_a_file_edited_since_the_kill_is_left_alone_and_the_failure_said(self):
        self.source.write_bytes(b"def limit(x):\n    return x < 11\n")
        with contextlib.redirect_stderr(io.StringIO()):
            line = dispatch_job.restore_mutants(self.tree)
        self.assertIn("not restored: calc.py was edited after a killed run", line)
        self.assertEqual(self.source.read_bytes(), b"def limit(x):\n    return x < 11\n")

    def test_a_tree_with_no_journal_or_no_git_says_nothing(self):
        plain = self.root / "plain"
        plain.mkdir()
        self.assertEqual([dispatch_job.restore_mutants(t) for t in (plain, self.root / "gone", None, "")], [""] * 4)


class AtEachReuse(Planted):
    def rec(self, **kw):
        rec = dispatch_state.new_record("x", kw.pop("kind", "task"), "do x", "sonnet", "high", False, None, 1)
        rec.update(lane="dispatch1", branch="dispatch/x", pr=None, prev_worktree=str(self.tree), **kw)
        return rec

    def test_a_reuse_round_starts_on_a_tree_with_the_mutant_put_back(self):
        with contextlib.redirect_stderr(io.StringIO()):
            tree = dispatch_job.make_worktree(self.cfg, self.rec(retry="reuse"))
        self.assertEqual(tree, self.tree)
        self.assert_restored()

    def test_a_fix_round_does_not_take_the_planted_file_for_uncommitted_work(self):
        with contextlib.redirect_stderr(io.StringIO()), mock.patch.object(dispatch_job, "_warm", return_value=True), \
                mock.patch.object(dispatch_job, "locked", return_value=False):
            tree = dispatch_job.make_worktree(self.cfg, self.rec(kind="fix", head="a" * 40), subprocess.run)
        self.assertEqual(tree, self.tree)
        self.assert_restored()

    def test_a_faulted_job_whose_tree_holds_only_the_planted_file_is_retried_not_kept(self):
        rec = self.rec(state="failed", worktree=str(self.tree), text="do x", model="sonnet", effort="high", safety=False,
                       area=None)
        with contextlib.redirect_stderr(io.StringIO()), mock.patch.object(dispatch_run, "launch", return_value=True), \
                mock.patch.object(dispatch_job, "locked", return_value=False):
            said = dispatch_retry.start(self.cfg, mock.Mock(), rec, [rec], mock.Mock(), mock.Mock(), self.run_git)
        self.assertTrue(said.startswith("x retried as"), said)
        self.assert_restored()

    def test_a_job_whose_client_was_killed_mid_mutant_ends_failed_not_with_uncommitted_work(self):
        rec = self.rec(retry="reuse")
        client = dispatch_job.Client(1, None, 5)
        with contextlib.redirect_stderr(io.StringIO()), \
                mock.patch("tasks.dispatch_run.dispatch_env.build", return_value=mock.Mock()), \
                mock.patch("tasks.dispatch_run.dispatch_job.make_worktree", return_value=self.tree), \
                mock.patch("tasks.dispatch_run.dispatch_job.footer", return_value="You are dispatch1."), \
                mock.patch("tasks.dispatch_run.dispatch_job.run_client", return_value=client), \
                mock.patch("tasks.dispatch_run.dispatch_job.free_gb", return_value=None):
            out = dispatch_run.run_job(self.cfg, mock.Mock(), rec, mock.Mock(), lambda key, text: text, run=subprocess.run,
                                       fill=lambda: None)
        self.assertEqual(out["state"], "failed")
        self.assert_restored()


if __name__ == "__main__":
    unittest.main()
