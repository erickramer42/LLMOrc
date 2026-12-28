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
        found = dispatch_built_on.jobs(self.cfg, self.records, sha, live=running, orch=self.orch)
        self.assertEqual(found.unchecked, [], "a ref that is not there (this fixture has no origin) is a no")
        return found.held

    def command(self, sha, run=subprocess.run):
        said = []
        self.assertEqual(dispatch_built_on.command(self.cfg, sha, said.append, run=run, live=running, orch=self.orch), 0)
        return said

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

    def test_the_command_says_when_no_job_holds_it_and_that_a_failed_fetch_leaves_the_branches_stale(self):
        later = self.commit(self.repo, "later")
        said = self.command(later)
        self.assertEqual(len(said), 2, said)
        self.assertRegex(said[0], r"^the fetch of origin in .+ failed \(fatal: .+\): origin's branches are as of the last fetch$")
        self.assertEqual(said[1], f"no running or unmerged job of demo holds {later[:12]}")
        with self.assertRaisesRegex(DispatchError, "built-on needs the commit"):
            dispatch_built_on.command(self.cfg, "", said.append)
        self.assertIn("built-on", dispatch.ACTIONS)

    def test_the_command_fetches_origin_first_so_a_branch_pushed_since_is_read(self):
        later = self.commit(self.repo, "later")
        origin = self.root / "origin.git"
        self.git(self.root, "init", "-q", "--bare", str(origin))
        self.git(self.repo, "remote", "add", "origin", str(origin))
        self.git(self.repo, "push", "-q", "origin", f"{later}:refs/heads/dispatch/clean-4")
        self.git(self.repo, "update-ref", "-d", "refs/remotes/origin/dispatch/clean-4")
        bad = later[:12]
        self.assertEqual(self.command(later), [
            f"clean-4 (draft, #14): branch dispatch/clean-4 hold {bad}: python -m tasks dispatch fix 14 --project demo "
            f"--note \"rebase onto origin/main once {bad} is reverted there\""])

    def test_a_git_check_that_could_not_tell_lists_the_job_as_not_checked_and_never_says_no_job_holds_it(self):
        later = self.commit(self.repo, "later")
        failures = {"refs/heads/dispatch/clean-4": subprocess.TimeoutExpired("git", 60),
                    "refs/heads/dispatch/pr-2": subprocess.CompletedProcess("git", 128, "", "warning: x\nfatal: bad object\n")}

        def run(cmd, **kwargs):
            failure = failures.get(cmd[-1]) if "merge-base" in cmd else None
            if isinstance(failure, Exception):
                raise failure
            return failure or subprocess.run(cmd, **kwargs)

        said = self.command(later, run)
        self.assertCountEqual(said[1:3], ["clean-4 (draft, #14): could not be checked: Command 'git' timed out after 60 seconds",
                                          "pr-2 (draft, #12): could not be checked: fatal: bad object"])
        self.assertEqual(said[3:], [f"2 running or unmerged jobs of demo not checked: each may hold {later[:12]}"])
        del failures["refs/heads/dispatch/pr-2"]
        said = self.command(self.bad, run)
        names = [line.split(" ", 1)[0] for line in said[1:]]
        self.assertCountEqual(names[:3], ["held-1", "pr-2", "nopr-3"])
        self.assertEqual(names[3:], ["clean-4", "1"])
        self.assertEqual(said[-1], f"1 running or unmerged job of demo not checked: it may hold {self.bad[:12]}")


if __name__ == "__main__":
    unittest.main()
