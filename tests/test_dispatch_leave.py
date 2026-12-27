"""A member that left a batch, once the batch merged under squash: its branch rebased off the batch's commits (ADR-0169)."""

import clean_env  # noqa: F401  # isort: skip
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_job, dispatch_leave, dispatch_run, dispatch_state  # noqa: E402
from tests import dispatch_fakes  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config  # noqa: E402

BATCH = "dispatch/batch-x-1"


def git(cwd, *args):
    out = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                          "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return out.stdout.strip()


def commit(cwd, name, text="x\n"):
    (Path(cwd) / name).write_text(text, encoding="utf-8")
    git(cwd, "add", name)
    git(cwd, "commit", "-m", f"add {name}")


def member(item, state, **kw):
    rec = dispatch_state.new_record(item, "task", f"do {item}", "sonnet", "high", False, "x", 0)
    rec.update(state=state, lane="dispatch1", **kw)
    return rec


class Rebase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        origin, self.tree = self.root / "origin.git", self.root / "work"
        git(self.root, "init", "-q", "--bare", "-b", "main", str(origin))
        git(self.root, "clone", "-q", str(origin), str(self.tree))
        git(self.tree, "config", "user.name", "t")
        git(self.tree, "config", "user.email", "t@example.com")
        git(self.tree, "checkout", "-q", "-b", "main")
        commit(self.tree, "base.txt")
        git(self.tree, "push", "-q", "origin", "main")
        git(self.tree, "checkout", "-q", "-b", BATCH)
        commit(self.tree, "first.txt")
        commit(self.tree, "third.txt")
        self.batch_head = git(self.tree, "rev-parse", "HEAD")
        git(self.tree, "push", "-q", "origin", BATCH)
        git(self.tree, "checkout", "-q", "-b", "dispatch/b")
        commit(self.tree, "second.txt", "mine\n")
        git(self.tree, "push", "-q", "origin", "dispatch/b")
        self.mine = git(self.tree, "rev-parse", "HEAD")
        git(self.tree, "checkout", "-q", "main")
        git(self.tree, "merge", "-q", "--squash", BATCH)
        git(self.tree, "commit", "-q", "-m", "squash of the batch")
        commit(self.tree, "first.txt", "as reviewed\n")
        git(self.tree, "push", "-q", "origin", "main")
        git(self.tree, "checkout", "-q", "dispatch/b")
        self.cfg = make_config(self.root, repo=self.tree)
        self.rec = member("b", "question", branch="dispatch/b", batch=None, base=BATCH, left_batch="x-1", left_from=self.batch_head)
        self.records = [member("a", "merged", batch="x-1", pr=3), self.rec]
        patcher = mock.patch("tasks.dispatch_leave.stop_writes.reason", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def rebase(self):
        return dispatch_leave.rebase(self.cfg, self.rec, self.tree, self.records)

    def own(self):
        return git(self.tree, "log", "--format=%s", "origin/main..HEAD").splitlines()

    def test_a_left_member_is_rebased_onto_the_trunk_and_its_remote_branch_replaced(self):
        self.assertEqual(self.own(), ["add second.txt", "add third.txt", "add first.txt"])
        said = self.rebase()
        self.assertIn("rebased onto origin/main", said)
        self.assertEqual(self.own(), ["add second.txt"])
        self.assertEqual(git(self.tree, "ls-remote", "origin", "refs/heads/dispatch/b").split()[0], git(self.tree, "rev-parse", "HEAD"))
        self.assertEqual((self.rec["left_from"], self.rec["base"]), (None, None))
        self.assertEqual(self.rebase(), "")

    def test_a_conflict_ends_blocked_with_the_reason_and_leaves_the_tree_and_the_remote_as_they_were(self):
        git(self.tree, "checkout", "-q", "main")
        commit(self.tree, "second.txt", "theirs\n")
        git(self.tree, "push", "-q", "origin", "main")
        git(self.tree, "checkout", "-q", "dispatch/b")
        with self.assertRaisesRegex(dispatch_job.JobError, r"does not rebase onto origin/main now that batch x-1 merged.*by hand"):
            self.rebase()
        self.assertEqual(git(self.tree, "rev-parse", "HEAD"), self.mine)
        self.assertEqual(git(self.tree, "status", "--porcelain"), "")
        self.assertEqual(git(self.tree, "ls-remote", "origin", "refs/heads/dispatch/b").split()[0], self.mine)
        self.assertEqual(self.rec["left_from"], self.batch_head)

    def test_nothing_is_rebased_while_none_is_due(self):
        cases = {"the batch has not merged": lambda: setattr(self, "records", [member("a", "draft", batch="x-1"), self.rec]),
                 "it left with no earlier member": lambda: self.rec.update(left_from=None),
                 "it never left a batch": lambda: self.rec.update(left_batch=None),
                 "its tree holds uncommitted work": lambda: (self.tree / "wip.txt").write_text("w", encoding="utf-8")}
        for name, change in cases.items():
            with self.subTest(name):
                change()
                self.assertEqual(self.rebase(), "")
                self.assertEqual(git(self.tree, "rev-parse", "HEAD"), self.mine)

    def test_a_remote_commit_the_job_did_not_push_or_an_unreadable_remote_stops_the_rebase(self):
        other = self.root / "other"
        git(self.root, "clone", "-q", "-b", "dispatch/b", str(self.root / "origin.git"), str(other))
        commit(other, "person.txt", "a person's fix\n")
        git(other, "push", "-q", "origin", "dispatch/b")
        theirs = git(other, "rev-parse", "HEAD")
        with self.assertRaisesRegex(dispatch_job.JobError, "commits the job did not push"):
            self.rebase()
        self.assertEqual(git(self.tree, "ls-remote", "origin", "refs/heads/dispatch/b").split()[0], theirs)
        self.assertEqual(git(self.tree, "rev-parse", "HEAD"), self.mine)
        git(self.tree, "remote", "set-url", "origin", str(self.root / "missing.git"))
        with mock.patch("tasks.dispatch_leave.dispatch_job.fetch"):
            with self.assertRaisesRegex(dispatch_job.JobError, "remote could not be read"):
                self.rebase()
        self.assertEqual(git(self.tree, "rev-parse", "HEAD"), self.mine)

    def test_stopped_writes_leave_it_unrebased(self):
        with mock.patch("tasks.dispatch_leave.stop_writes.reason", return_value="stop-writes is set"):
            with self.assertRaisesRegex(dispatch_job.JobError, "stop-writes is set"):
                self.rebase()
        self.assertEqual(git(self.tree, "rev-parse", "HEAD"), self.mine)

    def test_a_branch_never_pushed_is_rebased_with_no_push(self):
        git(self.tree, "push", "-q", "origin", "--delete", "dispatch/b")
        self.assertIn("rebased", self.rebase())
        self.assertEqual(git(self.tree, "ls-remote", "origin", "refs/heads/dispatch/b"), "")

    def test_the_move_follows_the_range_a_branch_holds_over_the_trunk(self):
        base = git(self.tree, "rev-parse", "origin/main~2")
        squash = git(self.tree, "rev-parse", "origin/main~1")

        def contains_trunk():
            git(self.tree, "checkout", "-q", "-b", "dispatch/c", "origin/main")
            commit(self.tree, "own.txt")

        def merge_range():
            git(self.tree, "checkout", "-q", "-b", "dispatch/c", base)
            commit(self.tree, "own.txt")
            git(self.tree, "merge", "-q", "--no-edit", squash)
            commit(self.tree, "more.txt")
            git(self.tree, "checkout", "-q", "main")
            commit(self.tree, "later.txt")
            git(self.tree, "push", "-q", "origin", "main")
            git(self.tree, "checkout", "-q", "dispatch/c")

        def linear_range():
            git(self.tree, "checkout", "-q", "-b", "dispatch/c", self.batch_head)
            commit(self.tree, "own.txt")

        cases = {"contains the trunk": (contains_trunk, base, "no rebase needed", False),
                 "a merge in the range": (merge_range, base, "merged with origin/main", True),
                 "a linear range": (linear_range, self.batch_head, "rebased onto origin/main", False)}
        for name, (build, left, said, merges) in cases.items():
            with self.subTest(name):
                build()
                git(self.tree, "push", "-q", "origin", "dispatch/c")
                before = git(self.tree, "rev-parse", "HEAD")
                self.rec.update(branch="dispatch/c", left_from=left, base=BATCH)
                self.assertIn(said, self.rebase())
                after = git(self.tree, "rev-parse", "HEAD")
                self.assertEqual((self.rec["left_from"], self.rec["base"]), (None, None))
                self.assertEqual(after == before, name == "contains the trunk")
                self.assertEqual(git(self.tree, "ls-remote", "origin", "refs/heads/dispatch/c").split()[0], after)
                self.assertEqual(git(self.tree, "rev-list", "--count", "--merges", "origin/main..HEAD") != "0", merges)
                if merges:
                    git(self.tree, "merge-base", "--is-ancestor", before, after)
                git(self.tree, "checkout", "-q", "dispatch/b")
                git(self.tree, "branch", "-q", "-D", "dispatch/c")
                git(self.tree, "push", "-q", "origin", "--delete", "dispatch/c")

    def test_a_trunk_merge_that_conflicts_is_aborted_and_blocks_the_job(self):
        base = git(self.tree, "rev-parse", "origin/main~2")
        git(self.tree, "checkout", "-q", "-b", "dispatch/c", base)
        commit(self.tree, "first.txt", "mine\n")
        git(self.tree, "merge", "-q", "--no-edit", "-s", "ours", "origin/main~1")
        git(self.tree, "push", "-q", "origin", "dispatch/c")
        before = git(self.tree, "rev-parse", "HEAD")
        self.rec.update(branch="dispatch/c", left_from=base)
        with self.assertRaisesRegex(dispatch_job.JobError, r"does not merge origin/main now that batch x-1 merged.*by hand"):
            self.rebase()
        self.assertEqual(git(self.tree, "rev-parse", "HEAD"), before)
        self.assertEqual(git(self.tree, "status", "--porcelain"), "")
        self.assertEqual(self.rec["left_from"], base)

    def test_the_batch_head_and_name_follow_the_member_through_its_later_rounds(self):
        new = dispatch_state.carry(member("b", "draft", round=1), self.rec)
        self.assertEqual((new["left_batch"], new["left_from"]), ("x-1", self.batch_head))
        plain = dispatch_state.carry(member("c", "draft"), member("c", "blocked", branch="dispatch/c"))
        self.assertNotIn("left_from", plain)

    def test_the_runner_rebases_before_the_client_starts_and_a_conflict_blocks_the_job_with_its_reason(self):
        cfg = make_config(self.root)
        rec = dict(self.rec, state="running", round=1)
        dispatch_state.write(cfg.state_dir, self.records[0])
        seen = []

        def conflict(*args, **kw):
            seen.append(args[1] is rec)
            raise dispatch_job.JobError("b does not rebase onto origin/main")

        with mock.patch("tasks.dispatch_run.dispatch_env.build", return_value=mock.Mock()), \
                mock.patch("tasks.dispatch_run.dispatch_job.make_worktree", return_value=self.tree), \
                mock.patch("tasks.dispatch_run.dispatch_job.free_gb", return_value=None), \
                mock.patch("tasks.dispatch_run.dispatch_job.run_client") as client, \
                mock.patch("tasks.dispatch_run.dispatch_leave.rebase", side_effect=conflict):
            out = dispatch_run.run_job(cfg, mock.Mock(), rec, FakeHub(), lambda key, text: text, run=mock.Mock(),
                                       fill=lambda: None)
        client.assert_not_called()
        self.assertEqual(seen, [True])
        self.assertEqual(out["state"], "blocked")
        self.assertIn("does not rebase onto origin/main", out["note"])


def setUpModule():
    dispatch_fakes.unguarded()


if __name__ == "__main__":
    unittest.main()
