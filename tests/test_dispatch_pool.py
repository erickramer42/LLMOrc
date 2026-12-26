"""dispatch.warm_pool: slots reused with build folders kept, stale keys wiped, fallbacks, per-slot locks and the return at a job's end."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_config, dispatch_job, dispatch_pool, dispatch_state, pool_live  # noqa: E402
from tasks.dispatch_config import Pool  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

DEAD = 2 ** 22 + 7


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


def task(item: str, **kw) -> dict:
    rec = dispatch_state.new_record(item, "task", f"do {item}", "sonnet", "high", False, None)
    rec.update(kw)
    return rec


class WarmPool(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        origin, self.repo = self.root / "origin.git", self.root / "repo"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(origin), str(self.repo)], check=True, capture_output=True)
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "t")
        (self.repo / ".gitignore").write_text("build*/\n*.log\n", encoding="utf-8")
        (self.repo / "a.py").write_text("a = 1\n", encoding="utf-8")
        (self.repo / "tool.cmake").write_text("set(X 1)\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "one")
        git(self.repo, "push", "-q", "origin", "HEAD:main")
        self.said = self.root / "compiler.txt"
        self.said.write_text("cl 19.40\n", encoding="utf-8")
        command = (sys.executable, "-c", f"print(open({str(self.said)!r}).read())")
        self.cfg = make_config(self.root, warm_pool=Pool(2, ("build", "build-cov"), ("tool.cmake",), command))
        self.slot = dispatch_pool.slot_path(self.cfg, 0)
        self.err = io.StringIO()

    def start(self, rec: dict) -> Path:
        with contextlib.redirect_stderr(self.err):
            tree = dispatch_job.make_worktree(self.cfg, rec)
        rec.update(worktree=str(tree), state="running")
        dispatch_state.write(self.cfg.state_dir, rec)
        return tree

    def end(self, rec: dict, state="merged") -> None:
        dispatch_job.remove_worktree(self.cfg, rec)
        rec["state"] = state
        dispatch_state.write(self.cfg.state_dir, rec)

    def built(self, tree: Path, home: Path = None) -> None:
        for name in ("build", "build-cov"):
            (tree / name).mkdir(exist_ok=True)
            home_dir = (home or tree).as_posix()
            (tree / name / "CMakeCache.txt").write_text(f"CMAKE_HOME_DIRECTORY:INTERNAL={home_dir}\n"
                                                       f"CMAKE_CACHEFILE_DIR:INTERNAL={(tree / name).as_posix()}\n", encoding="utf-8")
            (tree / name / "a.obj").write_text("obj\n", encoding="utf-8")

    def advance(self, name="a.py", text="a = 2\n"):
        (self.repo / name).write_text(text, encoding="utf-8")
        git(self.repo, "commit", "-q", "-am", "two")
        git(self.repo, "push", "-q", "origin", "HEAD:main")

    def first(self) -> dict:
        rec = task("one")
        self.assertEqual(self.start(rec), self.slot)
        self.assertEqual(rec["pool"], "slot 0")
        self.built(self.slot)
        return rec

    def test_a_returned_slot_is_taken_by_the_next_job_at_the_trunk_with_its_build_folders_kept(self):
        rec = self.first()
        (self.slot / "stray.log").write_text("x\n", encoding="utf-8")
        self.end(rec)
        self.assertEqual(git(self.slot, "rev-parse", "--abbrev-ref", "HEAD"), "HEAD")
        self.assertIsNone(dispatch_pool.holder(self.cfg, 0))
        self.advance()
        nxt = task("two")
        self.assertEqual(self.start(nxt), self.slot)
        self.assertEqual(nxt["pool"], "slot 0")
        self.assertEqual(git(self.slot, "rev-parse", "--abbrev-ref", "HEAD"), "dispatch/two")
        self.assertEqual(git(self.slot, "rev-parse", "HEAD"), git(self.repo, "rev-parse", "HEAD"))
        self.assertTrue((self.slot / "build" / "a.obj").is_file() and (self.slot / "build-cov" / "a.obj").is_file())
        self.assertFalse((self.slot / "stray.log").exists())
        self.assertNotIn("wiped", self.err.getvalue())

    def test_each_stale_build_folder_is_wiped_and_said(self):
        cases = {"a key file": lambda: self.advance("tool.cmake", "set(X 2)\n"),
                 "the key command": lambda: self.said.write_text("cl 19.44\n", encoding="utf-8"),
                 "a cache from another source": lambda: self.built(self.slot, home=self.root / "elsewhere"),
                 "no recorded key": lambda: dispatch_pool._keys_path(self.cfg, 0).unlink()}
        for name, change in cases.items():
            with self.subTest(name):
                self.setUp()
                rec = self.first()
                self.end(rec)
                change()
                nxt = task("two")
                self.assertEqual(self.start(nxt), self.slot)
                self.assertFalse((self.slot / "build").exists() or (self.slot / "build-cov").exists())
                self.assertIn(f"wiped {self.slot / 'build'}", self.err.getvalue())

    def test_a_full_pool_and_an_absent_key_fall_back_to_a_fresh_worktree(self):
        self.cfg = self.cfg._replace(warm_pool=self.cfg.warm_pool._replace(size=1))
        self.first()
        nxt = task("two")
        self.assertEqual(self.start(nxt), self.cfg.worktree_root / "dispatch-two-0")
        self.assertEqual(nxt["pool"], "fresh: every slot is taken")
        self.cfg = self.cfg._replace(warm_pool=self.cfg.warm_pool._replace(key_command=(sys.executable, "-c", "raise SystemExit(1)")))
        third = task("three")
        self.assertEqual(self.start(third), self.cfg.worktree_root / "dispatch-three-0")
        self.assertEqual(third["pool"], "fresh: the key command gave no key")

    def test_two_jobs_hold_two_slots_and_a_dirty_slot_is_passed_over(self):
        rec = self.first()
        self.assertEqual(self.start(task("two")), dispatch_pool.slot_path(self.cfg, 1))
        self.end(rec)
        (self.slot / "a.py").write_text("half done\n", encoding="utf-8")
        third = task("three")
        self.assertEqual(self.start(third), self.cfg.worktree_root / "dispatch-three-0")
        self.assertIn("has uncommitted work: the next slot is tried", self.err.getvalue())
        self.assertIsNone(dispatch_pool.holder(self.cfg, 0))
        self.assertEqual((self.slot / "a.py").read_text(encoding="utf-8"), "half done\n")

    def test_a_slot_lock_holds_only_while_its_job_can_still_use_the_slot(self):
        rec = task("one", round=0)
        self.assertTrue(dispatch_pool.claim(self.cfg, 0, rec))
        self.assertFalse(dispatch_pool.claim(self.cfg, 0, task("two")))
        held = {"item": "one", "round": 0, "pid": DEAD}
        cases = (("a crashed start that never named the slot", {"state": "running"}, True),
                 ("a lost job whose record names the slot", {"state": "lost", "worktree": str(self.slot)}, False),
                 ("a dropped job", {"state": "dropped", "worktree": str(self.slot)}, True))
        for name, fields, free in cases:
            with self.subTest(name):
                dispatch_state.write(self.cfg.state_dir, {**rec, **fields})
                dispatch_pool._lock(self.cfg, 0).write_text(json.dumps(held), encoding="utf-8")
                self.assertEqual(dispatch_pool.claim(self.cfg, 0, task("two"), alive=lambda pid: False), free)

    def test_a_slot_lock_being_written_or_unreadable_is_not_taken_over(self):
        path = dispatch_pool._lock(self.cfg, 0)
        path.parent.mkdir(parents=True, exist_ok=True)
        for body in ("", "{\"item\": \"on"):
            with self.subTest(body=body):
                path.write_text(body, encoding="utf-8")
                with open(path.parent / "claim.lock", "a+b") as held, \
                        mock.patch.object(dispatch_pool, "CLAIM_WAIT_S", 0.2):
                    pool_live.flock(held, True)
                    taken = dispatch_pool.claim(self.cfg, 0, task("two"), alive=lambda pid: False)
                    pool_live.flock(held, False)
                self.assertEqual((taken, dispatch_pool.claim(self.cfg, 0, task("two"), alive=lambda pid: False)),
                                 (False, False))
                old = path.stat().st_mtime - dispatch_pool.UNREAD_GRACE_S - 1
                os.utime(path, (old, old))
                self.assertTrue(dispatch_pool.claim(self.cfg, 0, task("two"), alive=lambda pid: False))
                self.assertEqual(dispatch_pool.holder(self.cfg, 0)["item"], "two")
                self.assertTrue(dispatch_pool.release(self.cfg, task("two"), 0))

    def test_a_job_whose_runner_died_mid_build_keeps_its_slot_until_it_settles_then_the_tree_is_reused(self):
        rec = self.first()
        rec["state"] = "lost"
        dispatch_state.write(self.cfg.state_dir, rec)
        self.assertEqual(self.start(task("two")), dispatch_pool.slot_path(self.cfg, 1))
        rec["state"] = "dropped"
        dispatch_state.write(self.cfg.state_dir, rec)
        third = task("three")
        self.assertEqual(self.start(third), self.slot)
        self.assertEqual(git(self.slot, "rev-parse", "--abbrev-ref", "HEAD"), "dispatch/three")
        self.assertTrue((self.slot / "build" / "a.obj").is_file())
        self.assertEqual(dispatch_pool.holder(self.cfg, 0)["item"], "three")

    def test_an_earlier_job_s_end_leaves_a_slot_a_later_job_took(self):
        rec = self.first()
        self.end(rec)
        nxt = task("two")
        self.start(nxt)
        dispatch_job.remove_worktree(self.cfg, rec)
        self.assertEqual(git(self.slot, "rev-parse", "--abbrev-ref", "HEAD"), "dispatch/two")
        self.assertEqual(dispatch_pool.holder(self.cfg, 0)["item"], "two")

    def test_only_a_pool_path_is_a_slot(self):
        root = self.cfg.worktree_root
        self.assertEqual(dispatch_pool.slot_of(self.cfg, root / "dispatch-pool.1"), 1)
        for other in (root / "dispatch-one-0", root / "dispatch-area.core", root / "dispatch-pool.x", self.root / "dispatch-pool.0",
                      root / "llmorc2"):
            self.assertIsNone(dispatch_pool.slot_of(self.cfg, other), other)
        self.assertIsNone(dispatch_pool.slot_of(self.cfg._replace(warm_pool=None), root / "dispatch-pool.1"))

    def test_without_a_pool_each_job_gets_its_own_tree(self):
        self.cfg = self.cfg._replace(warm_pool=None)
        rec = task("one")
        self.assertEqual(self.start(rec), self.cfg.worktree_root / "dispatch-one-0")
        self.assertNotIn("pool", rec)

    def test_the_config_takes_a_size_build_folders_and_optional_keys(self):
        self.assertEqual(dispatch_config._pool({"size": 2, "build_dirs": ["build"]}, "demo"), Pool(2, ("build",)))
        self.assertIsNone(dispatch_config._pool(None, "demo"))
        for bad in ({"size": 0, "build_dirs": ["build"]}, {"size": True, "build_dirs": ["build"]}, {"size": 2, "build_dirs": []},
                    {"size": 2, "build_dirs": ["../x"]}, {"size": 2, "build_dirs": ["build"], "key_files": ["/abs"]},
                    {"size": 2, "build_dirs": ["build"], "key_command": "cl"}, {"size": 2, "build_dirs": ["build"], "other": 1}):
            with self.subTest(bad), self.assertRaisesRegex(dispatch_config.DispatchError, "warm_pool takes"):
                dispatch_config._pool(bad, "demo")


if __name__ == "__main__":
    unittest.main()
