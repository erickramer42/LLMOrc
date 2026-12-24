"""dispatch.area_trees: a new task job of an area starts in the area's kept worktree, its ignored build files kept, and a dirty, held or unlisted one falls back to a fresh worktree."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_config, dispatch_job, dispatch_state  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


def task(item: str, area="core", **kw) -> dict:
    rec = dispatch_state.new_record(item, "task", f"do {item}", "sonnet", "high", False, area)
    rec.update(kw)
    return rec


class AreaTree(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        origin, self.repo = root / "origin.git", root / "repo"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(origin), str(self.repo)], check=True, capture_output=True)
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "t")
        (self.repo / ".gitignore").write_text("build/\n", encoding="utf-8")
        (self.repo / "a.py").write_text("a = 1\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "one")
        git(self.repo, "push", "-q", "origin", "HEAD:main")
        self.cfg = make_config(root, area_trees=True)
        self.kept = dispatch_job.area_path(self.cfg, "core")

    def start(self, rec: dict) -> Path:
        with contextlib.redirect_stderr(io.StringIO()):
            tree = dispatch_job.make_worktree(self.cfg, rec)
        rec.update(worktree=str(tree))
        return tree

    def first(self) -> dict:
        rec = task("one")
        self.assertEqual(self.start(rec), self.kept)
        (self.kept / "build").mkdir()
        (self.kept / "build" / "CMakeCache.txt").write_text("cache\n", encoding="utf-8")
        return rec

    def advance(self):
        (self.repo / "a.py").write_text("a = 2\n", encoding="utf-8")
        git(self.repo, "commit", "-q", "-am", "two")
        git(self.repo, "push", "-q", "origin", "HEAD:main")

    def test_the_next_job_of_the_area_starts_in_the_kept_tree_at_the_trunk_with_its_build_files(self):
        rec = self.first()
        self.assertEqual(rec["area_tree"], "made")
        rec["state"] = "merged"
        dispatch_job.remove_worktree(self.cfg, rec)
        self.assertEqual(git(self.kept, "rev-parse", "--abbrev-ref", "HEAD"), "HEAD")
        dispatch_state.write(self.cfg.state_dir, rec)
        self.advance()
        nxt = task("two")
        self.assertEqual(self.start(nxt), self.kept)
        self.assertEqual(nxt["area_tree"], "reused")
        self.assertEqual(git(self.kept, "rev-parse", "--abbrev-ref", "HEAD"), "dispatch/two")
        self.assertEqual(git(self.kept, "rev-parse", "HEAD"), git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual((self.kept / "build" / "CMakeCache.txt").read_text(encoding="utf-8"), "cache\n")

    def test_a_dirty_kept_tree_is_left_as_it_is_and_the_job_gets_a_fresh_one(self):
        rec = self.first()
        rec["state"] = "merged"
        dispatch_state.write(self.cfg.state_dir, rec)
        (self.kept / "a.py").write_text("half done\n", encoding="utf-8")
        nxt = task("two")
        tree = self.start(nxt)
        self.assertNotEqual(tree, self.kept)
        self.assertTrue(nxt["area_tree"].startswith("fresh: ") and "uncommitted" in nxt["area_tree"], nxt["area_tree"])
        self.assertEqual(git(tree, "rev-parse", "--abbrev-ref", "HEAD"), "dispatch/two")
        self.assertEqual((self.kept / "a.py").read_text(encoding="utf-8"), "half done\n")

    def test_a_kept_tree_an_unsettled_job_still_names_is_not_taken(self):
        rec = self.first()
        rec["state"] = "blocked"
        dispatch_state.write(self.cfg.state_dir, rec)
        nxt = task("two")
        self.assertNotEqual(self.start(nxt), self.kept)
        self.assertIn("still the worktree of one", nxt["area_tree"])
        self.assertEqual(git(self.kept, "rev-parse", "--abbrev-ref", "HEAD"), "dispatch/one")

    def test_a_done_job_with_no_pull_request_leaves_the_kept_tree_free(self):
        rec = self.first()
        rec["state"] = "done"
        dispatch_job.remove_worktree(self.cfg, rec)
        dispatch_state.write(self.cfg.state_dir, rec)
        nxt = task("two")
        self.assertEqual(self.start(nxt), self.kept)
        self.assertEqual(nxt["area_tree"], "reused")

    def test_a_kept_folder_git_does_not_list_falls_back_to_a_fresh_tree(self):
        self.kept.mkdir(parents=True)
        nxt = task("two")
        self.assertNotEqual(self.start(nxt), self.kept)
        self.assertIn("not a worktree git lists", nxt["area_tree"])

    def test_the_end_of_an_earlier_job_leaves_a_kept_tree_a_later_job_took(self):
        rec = self.first()
        rec["state"] = "merged"
        dispatch_job.remove_worktree(self.cfg, rec)
        dispatch_state.write(self.cfg.state_dir, rec)
        nxt = task("two")
        self.start(nxt)
        dispatch_job.remove_worktree(self.cfg, rec)
        self.assertEqual(git(self.kept, "rev-parse", "--abbrev-ref", "HEAD"), "dispatch/two")

    def test_without_area_trees_and_for_a_job_with_no_area_each_job_gets_its_own_tree(self):
        self.cfg = self.cfg._replace(area_trees=False)
        rec = task("one")
        self.assertEqual(self.start(rec), self.cfg.worktree_root / "dispatch-one-0")
        self.assertNotIn("area_tree", rec)
        self.cfg = self.cfg._replace(area_trees=True)
        rec = task("two", area=None)
        self.assertEqual(self.start(rec), self.cfg.worktree_root / "dispatch-two-0")
        self.assertFalse(self.kept.exists())

    def test_the_config_takes_only_a_bool(self):
        self.assertTrue(dispatch_config._areas({"area_trees": True}, "demo"))
        self.assertFalse(dispatch_config._areas({}, "demo"))
        with self.assertRaisesRegex(dispatch_config.DispatchError, "area_trees takes true"):
            dispatch_config._areas({"area_trees": "yes"}, "demo")


if __name__ == "__main__":
    unittest.main()
