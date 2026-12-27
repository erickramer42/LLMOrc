"""A batch member that landed on the trunk by another road: dropped out of the batch, the batch branch rebuilt without it at the next fill, and the batch's conflicts with the trunk shown in status (ADR-0169)."""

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

from tasks import dispatch, dispatch_batch, dispatch_batch_rebuild, dispatch_batch_run, dispatch_drop, dispatch_state  # noqa: E402
from tasks.dispatch_config import DispatchError  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402

BATCH = "dispatch/batch-x-1"


def git(cwd, *args):
    out = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                          "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return out.stdout.strip()


def commit(cwd, name, text="x\n"):
    (Path(cwd) / name).write_text(text, encoding="utf-8")
    git(cwd, "add", name)
    git(cwd, "commit", "-m", f"add {name}")
    return git(cwd, "rev-parse", "HEAD")


class Base(unittest.TestCase):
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
        self.heads = {"a": commit(self.tree, "a.txt", "job a\n"), "b": commit(self.tree, "b.txt", "job b\n")}
        self.heads["c"] = commit(self.tree, "c.txt", "job c\n")
        git(self.tree, "push", "-q", "origin", BATCH)
        git(self.tree, "checkout", "-q", "main")
        commit(self.tree, "a.txt", "the landed version of a\n")
        git(self.tree, "push", "-q", "origin", "main")
        self.cfg = make_config(self.root, repo=self.tree)
        self.say = []
        for minute, (item, state) in enumerate((("a", "batched"), ("b", "batched"), ("c", "draft"))):
            rec = dispatch_state.new_record(item, "task", f"do {item}", "sonnet", "high", False, "x", 0)
            rec.update(state=state, batch="x-1", head=self.heads[item], worktree=str(self.tree), lane="dispatch1", pr=5,
                       started=f"2026-12-27T10:{minute:02d}:00+00:00", branch=BATCH if item == "c" else f"dispatch/{item}")
            dispatch_state.write(self.cfg.state_dir, rec)
        patcher = mock.patch("tasks.dispatch_batch_rebuild.stop_writes.reason", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def records(self):
        return dispatch_state.read_all(self.cfg.state_dir)

    def one(self, item):
        return dispatch_state.latest(self.records(), item)

    def drop(self, item, **kw):
        dispatch_drop.drop(self.cfg, item, "landed on main as #558", self.say.append, FakeHub(raw_pull(5)), **kw)

    def remote(self):
        git(self.tree, "fetch", "-q", "origin")
        return git(self.tree, "rev-parse", f"origin/{BATCH}")

    def files(self):
        return git(self.tree, "ls-tree", "--name-only", f"origin/{BATCH}").split()

class Landed(Base):
    def test_drop_works_on_a_batched_job_and_marks_it_for_the_next_fill(self):
        self.drop("a", dry_run=True)
        self.assertIn("leaving batch x-1 as landed", self.say[-1])
        self.assertEqual(self.one("a")["state"], "batched")
        self.drop("a")
        rec = self.one("a")
        self.assertEqual((rec["state"], rec["batch"], rec[dispatch_batch.LANDED]), ("dropped", "x-1", "x-1"))
        self.assertTrue(dispatch_batch_rebuild.due(self.records()))
        self.assertEqual(self.remote(), self.heads["c"])
        self.assertFalse(dispatch_batch.forming(self.records()))

    def test_drop_close_on_a_batched_member_is_refused_so_the_batch_pull_request_stays(self):
        with self.assertRaisesRegex(DispatchError, "would close the batch's pull request #5"):
            self.drop("a", close=True)
        self.assertEqual(self.one("a")["state"], "batched")

    def test_the_next_fill_rebuilds_the_batch_without_the_landed_member_and_keeps_the_rest(self):
        self.drop("a")
        dispatch_batch_run.settle(self.cfg, self.records(), [], None, None, self.say.append)
        self.assertEqual(self.files(), ["b.txt", "base.txt", "c.txt"])
        records = self.records()
        self.assertEqual(self.remote(), self.one("c")["head"])
        self.assertEqual(git(self.tree, "log", "--format=%s", f"origin/main..origin/{BATCH}").splitlines()[:2], ["add c.txt", "add b.txt"])
        self.assertEqual(self.one("b")["head"], git(self.tree, "rev-parse", f"origin/{BATCH}~1"))
        self.assertNotEqual(self.one("c")["head"], self.heads["c"])
        gone = self.one("a")
        self.assertEqual((gone["state"], gone["batch"], gone["left_batch"], gone[dispatch_batch.LANDED]), ("dropped", None, "x-1", None))
        self.assertFalse(dispatch_batch_rebuild.due(records))
        self.assertTrue(any("batch x-1 rebuilt without a" in line for line in self.say))

    def test_a_member_in_the_middle_leaves_the_earlier_ones_as_they_were(self):
        self.drop("b")
        dispatch_batch_rebuild.rebuild(self.cfg, self.records(), self.say.append)
        self.assertEqual(self.files(), ["a.txt", "base.txt", "c.txt"])
        self.assertEqual(self.one("a")["head"], self.heads["a"])
        self.assertEqual(self.remote(), self.one("c")["head"])
        self.assertEqual(git(self.tree, "rev-parse", f"origin/{BATCH}~1"), self.heads["a"])

    def test_two_landed_members_leave_one_after_the_other_in_one_fill(self):
        self.drop("a")
        self.drop("b")
        dispatch_batch_rebuild.rebuild(self.cfg, self.records(), self.say.append)
        self.assertEqual(self.files(), ["base.txt", "c.txt"])
        self.assertFalse(dispatch_batch_rebuild.due(self.records()))

    def test_a_running_member_or_a_later_commit_that_needs_the_member_leaves_the_branch_as_it_is(self):
        self.drop("a")
        running = self.one("c")
        running.update(state="running")
        dispatch_state.write(self.cfg.state_dir, running)
        dispatch_batch_rebuild.rebuild(self.cfg, self.records(), self.say.append)
        self.assertEqual(self.remote(), self.heads["c"])
        running.update(state="draft")
        dispatch_state.write(self.cfg.state_dir, running)
        git(self.tree, "checkout", "-q", BATCH)
        commit(self.tree, "a.txt", "job a\nand c\n")
        git(self.tree, "push", "-q", "origin", BATCH)
        self.say.clear()
        dispatch_batch_rebuild.rebuild(self.cfg, self.records(), self.say.append)
        self.assertRegex(self.say[0], "batch x-1 is not rebuilt without a: its commit .* does not apply")
        self.assertEqual(self.remote(), git(self.tree, "rev-parse", "HEAD"))
        self.assertTrue(dispatch_batch_rebuild.due(self.records()))

    def test_the_last_member_of_a_batch_dropped_leaves_nothing_to_rebuild(self):
        for item in ("b", "c"):
            rec = self.one(item)
            rec.update(batch=None, state="blocked")
            dispatch_state.write(self.cfg.state_dir, rec)
        self.drop("a")
        dispatch_batch_rebuild.rebuild(self.cfg, self.records(), self.say.append)
        self.assertIn("no member is left", self.say[-1])
        self.assertEqual(self.remote(), self.heads["c"])
        self.assertFalse(dispatch_batch_rebuild.due(self.records()))

    def test_status_says_which_files_the_batch_conflicts_with_the_trunk_in_and_whose_they_are(self):
        dispatch_batch_run.settle(self.cfg, self.records(), [], None, None, self.say.append)
        self.assertEqual(self.one("c")["conflict"]["files"], {"a.txt": ["a"]})
        out = []
        dispatch.status(self.cfg, out.append, alive=lambda pid: False, waiting=lambda rec: None)
        self.assertIn("batch x-1 #5 conflicts with main in 1 file: a.txt (a)", out)
        self.drop("a")
        out.clear()
        dispatch.status(self.cfg, out.append, alive=lambda pid: False, waiting=lambda rec: None)
        self.assertTrue(any("batch x-1: a landed on the trunk" in line for line in out))
        dispatch_batch_run.settle(self.cfg, self.records(), [], None, None, self.say.append)
        self.assertIsNone(self.one("c")["conflict"])
        out.clear()
        dispatch.status(self.cfg, out.append, alive=lambda pid: False, waiting=lambda rec: None)
        self.assertFalse([line for line in out if "conflicts with" in line or "landed on the trunk" in line])


class Detected(Base):
    """Fill drops a batched member whose commits all patch-match the trunk, and only then."""

    def land(self, *shas):
        git(self.tree, "checkout", "-q", "main")
        for sha in shas:
            git(self.tree, "cherry-pick", sha)
        git(self.tree, "push", "-q", "origin", "main")

    def test_a_member_whose_every_commit_is_on_the_trunk_is_dropped_and_the_batch_rebuilt_at_fill(self):
        self.land(self.heads["b"])
        dispatch_batch_run.settle(self.cfg, self.records(), [], None, None, self.say.append)
        gone = self.one("b")
        self.assertEqual((gone["state"], gone["batch"], gone["left_batch"], gone[dispatch_batch.LANDED]), ("dropped", None, "x-1", None))
        self.assertIn("patch-matches main", gone["dropped_why"])
        self.assertEqual(self.one("a")["state"], "batched")
        self.assertEqual(self.files(), ["a.txt", "base.txt", "c.txt"])
        self.assertEqual(git(self.tree, "log", "--format=%s", f"origin/main..origin/{BATCH}").splitlines(), ["add c.txt", "add a.txt"])
        self.assertTrue(any("b dropped from batch x-1: all 1 commits patch-match main" in line for line in self.say))

    def test_a_member_with_only_some_commits_on_the_trunk_is_reported_and_stays(self):
        git(self.tree, "checkout", "-q", "-B", BATCH, self.heads["a"])
        first = commit(self.tree, "b.txt", "job b\n")
        second = commit(self.tree, "d.txt", "job b again\n")
        tip = commit(self.tree, "c.txt", "job c\n")
        git(self.tree, "push", "-q", "--force", "origin", BATCH)
        for item, head in (("b", second), ("c", tip)):
            rec = self.one(item)
            rec["head"] = head
            dispatch_state.write(self.cfg.state_dir, rec)
        self.land(first)
        self.say.clear()
        dispatch_batch_rebuild.rebuild(self.cfg, self.records(), self.say.append)
        self.assertEqual(self.one("b")["state"], "batched")
        self.assertEqual(self.one("b")["batch"], "x-1")
        self.assertTrue(any("b in batch x-1: 1 of 2 commits patch-match main, not dropped" in line for line in self.say))
        self.assertEqual(self.remote(), tip)

    def test_a_member_nothing_of_which_is_on_the_trunk_stays_unreported(self):
        self.say.clear()
        dispatch_batch_rebuild.rebuild(self.cfg, self.records(), self.say.append)
        self.assertEqual(self.say, [])
        self.assertEqual(self.one("b")["state"], "batched")

    def test_a_running_member_holds_the_detection(self):
        self.land(self.heads["b"])
        running = self.one("c")
        running.update(state="running")
        dispatch_state.write(self.cfg.state_dir, running)
        dispatch_batch_rebuild.rebuild(self.cfg, self.records(), self.say.append)
        self.assertEqual(self.one("b")["state"], "batched")


if __name__ == "__main__":
    unittest.main()
