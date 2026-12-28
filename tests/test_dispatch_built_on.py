"""`dispatch built-on <sha>`: the running and unmerged jobs whose branch or runtime snapshot holds a bad commit, on fixture repositories."""

import clean_env  # noqa: F401  # isort: skip
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_built_on, dispatch_env, dispatch_state  # noqa: E402
from tasks.dispatch_config import DispatchError  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402


def running(rec):
    return rec["state"] == "running"


class BuiltOn(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = make_config(self.root)
        self.repo, self.orch = self.cfg.repo, self.root / "orc"
        for where in (self.repo, self.orch):
            self.git(self.root, "init", "-q", "-b", "main", str(where))
        self.good = self.commit(self.repo, "a")
        self.bad = self.commit(self.repo, "bad")
        self.git(self.repo, "branch", "dispatch/held-1")
        self.git(self.repo, "branch", "dispatch/pr-2")
        self.git(self.repo, "branch", "dispatch/nopr-3")
        self.git(self.repo, "branch", "dispatch/merged-5")
        self.git(self.repo, "branch", "dispatch/clean-4", self.good)
        self.git(self.repo, "branch", "dispatch/snap-6", self.good)
        self.commit(self.orch, "o1")
        self.orch_bad = self.commit(self.orch, "o-bad")
        self.snapshot = self.root / "state" / "runtime" / self.orch_bad[:12]
        self.snapshot.mkdir(parents=True)
        (self.snapshot / dispatch_env.MARKER).write_text(self.orch_bad + "\n", encoding="utf-8")
        rows = (("held-1", "running", None, None), ("pr-2", "draft", 12, None), ("nopr-3", "blocked", None, None),
                ("clean-4", "draft", 14, None), ("merged-5", "merged", 15, None), ("snap-6", "running", None, self.snapshot))
        for item, state, pr, runtime in rows:
            rec = dispatch_state.new_record(item, "task", "t", "sonnet", "low", False, None)
            rec.update(state=state, pr=pr, **({"runtime": str(runtime)} if runtime else {}))
            dispatch_state.write(self.cfg.state_dir, rec)
        self.records = dispatch_state.read_all(self.cfg.state_dir)

    def git(self, where, *args):
        return subprocess.run(["git", "-C", str(where), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
                              capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, where, text):
        (where / "f.txt").write_text(text, encoding="utf-8")
        self.git(where, "add", "-A")
        self.git(where, "commit", "-q", "-m", text)
        return self.git(where, "rev-parse", "HEAD")

    def jobs(self, sha):
        return dispatch_built_on.jobs(self.cfg, self.records, sha, live=running, orch=self.orch)

    def test_a_bad_merge_names_each_running_or_unmerged_job_on_it_with_its_command(self):
        bad = self.bad[:12]
        self.assertCountEqual(self.jobs(self.bad[:8]), [
            f"held-1 (running): branch dispatch/held-1 hold {bad}: python -m tasks dispatch stop held-1 --project demo "
            f"--why \"built on {bad}\"",
            f"pr-2 (draft, #12): branch dispatch/pr-2 hold {bad}: python -m tasks dispatch fix 12 --project demo "
            f"--note \"rebase onto origin/main once {bad} is reverted there\"",
            f"nopr-3 (blocked): branch dispatch/nopr-3 hold {bad}: python -m tasks dispatch requeue nopr-3 --project demo "
            f"--why \"built on {bad}\""])

    def test_a_bad_orchestrator_commit_names_the_running_jobs_on_a_snapshot_holding_it(self):
        bad = self.orch_bad[:12]
        self.assertEqual(self.jobs(self.orch_bad), [
            f"snap-6 (running): runtime snapshot {bad} hold {bad}: python -m tasks dispatch stop snap-6 --project demo "
            f"--why \"built on {bad}\""])

    def test_a_worktree_holding_the_commit_counts_and_an_unknown_commit_is_refused(self):
        tree = self.root / "trees" / "clean-4"
        self.git(self.repo, "worktree", "add", "-q", "--detach", str(tree), self.good)
        self.git(tree, "merge", "-q", "--ff-only", self.bad)
        rec = next(r for r in self.records if r["item"] == "clean-4")
        rec["branch"], rec["worktree"] = "dispatch/elsewhere", str(tree)
        self.assertTrue(any(line.startswith("clean-4 (draft, #14): branch dispatch/elsewhere") for line in self.jobs(self.bad)))
        with self.assertRaisesRegex(DispatchError, "no commit 0000"):
            self.jobs("0" * 40)

    def test_the_command_says_when_no_job_holds_it(self):
        said = []
        later = self.commit(self.repo, "later")
        self.assertEqual(dispatch_built_on.command(self.cfg, later, said.append, live=running, orch=self.orch), 0)
        self.assertEqual(said, [f"no running or unmerged job of demo holds {later[:12]}"])
        with self.assertRaisesRegex(DispatchError, "built-on needs the commit"):
            dispatch_built_on.command(self.cfg, "", said.append)
        self.assertIn("built-on", dispatch.ACTIONS)


if __name__ == "__main__":
    unittest.main()
