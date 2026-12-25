"""A job that stops on a budget commits its work to its job branch, mirrored to the backup remote and never pushed to origin; a hook that refuses the commit leaves the tree as it was, and a resumed round is told of the commit."""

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

from tasks import dispatch_job, dispatch_retry, dispatch_run, dispatch_wip  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config  # noqa: E402
from tests.test_dispatch_owns import Base, job  # noqa: E402

BRANCH = "dispatch/x"
REFUSE = "#!/bin/sh\necho refused by the hook >&2\nexit 1\n"


def git(where: Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(where), *args], capture_output=True, text=True, check=True)
    return out.stdout.strip()


class Stopped(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.origin, self.backup, self.tree = self.root / "origin.git", self.root / "backup.git", self.root / "tree"
        for bare in (self.origin, self.backup):
            subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
        subprocess.run(["git", "init", "-q", "-b", BRANCH, str(self.tree)], check=True)
        for key, value in (("user.name", "t"), ("user.email", "t@example.org"), ("commit.gpgsign", "false")):
            git(self.tree, "config", key, value)
        git(self.tree, "remote", "add", "origin", str(self.origin))
        git(self.tree, "remote", "add", "backup", str(self.backup))
        (self.tree / "a.txt").write_text("one\n", encoding="utf-8")
        git(self.tree, "add", "a.txt")
        git(self.tree, "commit", "-q", "-m", "chore(x): start")
        (self.tree / "a.txt").write_text("two\n", encoding="utf-8")
        (self.tree / "new.txt").write_text("new\n", encoding="utf-8")
        (self.tree / dispatch_job.BODY_FILE).write_text("body\n", encoding="utf-8")
        self.cfg = make_config(self.root, repo=self.tree)

    def mirror(self):
        git(self.tree, "config", dispatch_wip.MIRROR_KEY, "backup")

    def kept(self, changes, **rec):
        return dispatch_run._kept(self.cfg, FakeHub(), job(branch=BRANCH, **rec), changes, self.tree, subprocess.run)

    def test_each_budget_kind_commits_the_work_and_mirrors_it_but_never_pushes_to_origin(self):
        for kind in dispatch_wip.KINDS:
            with self.subTest(kind):
                self.setUp()
                self.mirror()
                with mock.patch.object(dispatch_job, "keep_worktree") as lock:
                    out = self.kept({"state": "stopped", "stop": kind, "note": "n"})
                lock.assert_called_once()
                self.assertEqual(git(self.tree, "log", "-1", "--format=%s"), f"wip(x): stopped at {kind}")
                self.assertEqual((out["wip"], out["wip_kind"]), (git(self.tree, "rev-parse", "HEAD"), kind))
                self.assertEqual(git(self.tree, "status", "--porcelain"), f"?? {dispatch_job.BODY_FILE}")
                self.assertEqual(git(self.backup, "rev-parse", BRANCH), out["wip"])
                self.assertEqual(out["wip_mirror"], "backup")
                self.assertEqual(git(self.origin, "branch", "--list"), "")
                self.assertNotIn("unfinished", out.get("state", ""))

    def test_no_backup_remote_means_a_local_commit_only(self):
        out = self.kept({"state": "stopped", "stop": "wall"})
        self.assertEqual((bool(out["wip"]), "wip_mirror" in out), (True, False))
        self.assertEqual(git(self.origin, "branch", "--list"), "")

    def test_a_backup_push_that_fails_is_recorded_and_the_commit_stays(self):
        self.mirror()
        git(self.tree, "remote", "set-url", "backup", str(self.root / "missing.git"))
        out = self.kept({"state": "stopped", "stop": "wall"})
        self.assertTrue(out["wip"] and out["wip_mirror"].startswith("failed:"))
        self.assertEqual(git(self.origin, "branch", "--list"), "")

    def test_the_stop_writes_switch_holds_the_mirror_push_but_not_the_local_commit(self):
        self.mirror()
        with mock.patch("tasks.stop_writes.reason", return_value="a person set it"):
            out = self.kept({"state": "stopped", "stop": "wall"})
        self.assertTrue(out["wip"] and "a person set it" in out["wip_mirror"])
        self.assertEqual(git(self.backup, "branch", "--list"), "")

    def test_a_hook_that_refuses_the_commit_is_recorded_and_the_tree_stays_as_it_is(self):
        self.mirror()
        hook = self.tree / ".git" / "hooks" / "commit-msg"
        hook.write_text(REFUSE, encoding="utf-8")
        hook.chmod(0o755)
        before = git(self.tree, "rev-parse", "HEAD")
        out = self.kept({"state": "stopped", "stop": "tokens", "note": "tokens: over"}, pr=7)
        self.assertEqual(git(self.tree, "rev-parse", "HEAD"), before)
        left = git(self.tree, "status", "--porcelain", "--untracked-files=all")
        self.assertTrue("M a.txt" in left and "?? new.txt" in left)
        self.assertIn("refused by the hook", out["wip_refused"])
        self.assertIn("the work stays uncommitted", out["note"])
        self.assertNotIn("wip", out)
        self.assertEqual(git(self.backup, "branch", "--list"), "")

    def test_a_stop_that_is_no_budget_or_a_clean_tree_commits_nothing(self):
        before = git(self.tree, "rev-parse", "HEAD")
        for name, changes, rec in (("a person", {"state": "stopped", "stop": "person"}, {}),
                                   ("a report job", {"state": "stopped", "stop": "wall"}, {"report": True}),
                                   ("no stop", {"state": "draft"}, {})):
            with self.subTest(name):
                self.assertNotIn("wip", self.kept(changes, **rec))
                self.assertEqual(git(self.tree, "rev-parse", "HEAD"), before)
        git(self.tree, "add", "-A", "--", ".", f":(exclude){dispatch_job.BODY_FILE}")
        git(self.tree, "commit", "-q", "-m", "chore(x): all")
        self.assertEqual(dispatch_wip.save(self.cfg, job(branch=BRANCH), {"stop": "wall"}, self.tree), {})

    def test_a_safety_job_stopped_with_a_pull_request_is_still_never_continued(self):
        out = self.kept({"state": "stopped", "stop": "wall"}, safety=True, pr=7)
        self.assertTrue(out["wip"])
        rec = job(state="stopped", stop="wall", pr=7, safety=True, worktree=str(self.tree), wip=out["wip"])
        self.assertEqual(dispatch_retry.paused([rec]), [])


class Resumed(Base):
    def test_the_continued_round_carries_the_commit_and_its_brief_names_it(self):
        sha = "b" * 40
        rec = job(state="stopped", stop="wall", worktree=str(self.tree), wip=sha)
        new = self.retry([rec])[-1]
        self.assertEqual((new["continued"], new["wip"]), ("wall", sha))
        self.assertIn(dispatch_job.WIP_NOTE, dispatch_job.continued_note(new))
        self.assertNotIn(dispatch_job.WIP_NOTE, dispatch_job.continued_note({"continued": "wall"}))
        fix = job(kind="fix", pr=7, continued="wall", wip=sha)
        self.assertIn(dispatch_job.WIP_NOTE, dispatch_job.fix_lead(self.cfg, fix)[0])
        with mock.patch.object(dispatch_retry, "_ahead", return_value=True):
            self.assertEqual(len(dispatch_retry.paused([rec])), 1)


if __name__ == "__main__":
    unittest.main()
