import clean_env  # noqa: F401  # isort: skip
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "main_ref_guard.sh"
SH = shutil.which("sh")
ENV = {
    **{k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "LLMORC_MAIN_PULL"},
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
}


def git(cwd, *args, env=None):
    return subprocess.run(["git", *args], cwd=cwd, env={**ENV, **(env or {})},
                          capture_output=True, text=True)


def install(cwd, *args):
    return subprocess.run([SH, str(SCRIPT), "install", *args], cwd=cwd, env=ENV,
                          capture_output=True, text=True)


def commit(cwd, name):
    Path(cwd, name).write_text(name, encoding="utf-8")
    git(cwd, "add", name)
    return git(cwd, "commit", "-q", "-m", name)


@unittest.skipUnless(SH, "needs a POSIX sh")
class MainRefGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.main = Path(self.tmp.name, "main")
        self.main.mkdir()
        git(self.main, "init", "-q", "-b", "dev")
        commit(self.main, "a")
        commit(self.main, "b")
        git(self.main, "branch", "main")
        self.hook = self.main / ".git" / "hooks" / "reference-transaction"

    def guarded(self):
        self.assertEqual(install(self.main, "--apply").returncode, 0)

    def test_install_dry_run_apply_and_foreign_hook(self):
        dry = install(self.main)
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("dry run", dry.stdout)
        self.assertFalse(self.hook.exists())
        self.guarded()
        self.assertEqual(self.hook.read_bytes(), SCRIPT.read_bytes())
        again = install(self.main, "--apply")
        self.assertIn("up to date", again.stdout)
        self.hook.write_text(self.hook.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        self.assertEqual(install(self.main, "--apply").returncode, 0)
        self.assertEqual(self.hook.read_bytes(), SCRIPT.read_bytes())
        self.hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        refused = install(self.main, "--apply")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("foreign hook", refused.stderr)
        self.assertEqual(self.hook.read_text(encoding="utf-8"), "#!/bin/sh\nexit 0\n")

    def test_install_refuses_a_linked_worktree(self):
        wt = Path(self.tmp.name, "wt")
        git(self.main, "worktree", "add", "-q", "--detach", str(wt))
        refused = install(wt, "--apply")
        self.assertEqual(refused.returncode, 2)
        self.assertFalse(self.hook.exists())

    def test_main_checkout_ref_moves(self):
        self.guarded()
        head = git(self.main, "rev-parse", "HEAD").stdout.strip()
        git(self.main, "branch", "other", "HEAD~1")
        refused = {
            "commit": ("commit", "-q", "--allow-empty", "-m", "c"),
            "reset --soft": ("reset", "-q", "--soft", "HEAD~1"),
            "update-ref dev": ("update-ref", "refs/heads/dev", "HEAD~1"),
            "branch -f main": ("branch", "-f", "main", "HEAD~1"),
            "update-ref main": ("update-ref", "refs/heads/main", "HEAD~1"),
            "checkout --detach": ("checkout", "-q", "--detach", "HEAD~1"),
            "switch other": ("switch", "-q", "other"),
            "switch -c": ("switch", "-q", "-c", "topic"),
        }
        for name, args in refused.items():
            with self.subTest(name):
                result = git(self.main, *args)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("refused", result.stderr)
                self.assertEqual(git(self.main, "rev-parse", "HEAD").stdout.strip(), head)
        allowed = {
            "branch spare": ("branch", "spare"),
            "branch -d spare": ("branch", "-d", "spare"),
            "pack-refs": ("pack-refs", "--all"),
        }
        for name, args in allowed.items():
            with self.subTest(name):
                result = git(self.main, *args)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_pull_gate_lets_the_main_checkout_move(self):
        self.guarded()
        git(self.main, "branch", "ahead", "HEAD")
        result = git(self.main, "reset", "-q", "--soft", "HEAD~1", env={"LLMORC_MAIN_PULL": "1"})
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_worktree_adds_and_own_commits(self):
        self.guarded()
        head = git(self.main, "rev-parse", "HEAD").stdout.strip()
        feat, det = Path(self.tmp.name, "feat"), Path(self.tmp.name, "det")
        added = git(self.main, "worktree", "add", "-q", "-b", "feat/x", str(feat))
        self.assertEqual(added.returncode, 0, added.stderr)
        added = git(self.main, "worktree", "add", "-q", "--detach", str(det))
        self.assertEqual(added.returncode, 0, added.stderr)
        self.assertEqual(commit(feat, "f").returncode, 0)
        self.assertEqual(commit(det, "d").returncode, 0)
        self.assertEqual(git(det, "switch", "-q", "-c", "other").returncode, 0)
        self.assertEqual(git(det, "checkout", "-q", "--detach", "HEAD~1").returncode, 0)
        self.assertEqual(git(self.main, "rev-parse", "HEAD").stdout.strip(), head)

    def test_worktree_cannot_move_the_main_branch(self):
        self.guarded()
        det = Path(self.tmp.name, "det")
        git(self.main, "worktree", "add", "-q", "--detach", str(det))
        for args in (("update-ref", "refs/heads/dev", "HEAD~1"), ("update-ref", "refs/heads/main", "HEAD~1")):
            with self.subTest(args):
                result = git(det, *args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("refused", result.stderr)

    def test_worktree_add_forcing_the_main_branch_is_refused(self):
        self.guarded()
        wt = Path(self.tmp.name, "wt")
        result = git(self.main, "worktree", "add", "-q", "-B", "dev", str(wt), "HEAD~1")
        self.assertNotEqual(result.returncode, 0)

    def snapshot(self):
        files = sorted(p.name for p in self.main.iterdir() if p.name != ".git")
        return files, git(self.main, "status", "--porcelain").stdout

    def test_refused_switch_leaves_the_tree_unchanged(self):
        self.guarded()
        git(self.main, "branch", "other", "HEAD~1")
        before = self.snapshot()
        self.assertEqual(before, (["a", "b"], ""))
        for args in (("switch", "-q", "other"), ("checkout", "-q", "other"),
                     ("switch", "-q", "-c", "topic", "other"), ("checkout", "-q", "--detach", "HEAD~1")):
            with self.subTest(args):
                result = git(self.main, *args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("refused", result.stderr)
                self.assertIn("restored", result.stderr)
                self.assertEqual(self.snapshot(), before)
                self.assertEqual((self.main / "b").read_text(encoding="utf-8"), "b")
                self.assertEqual(git(self.main, "symbolic-ref", "--short", "HEAD").stdout.strip(), "dev")
        self.assertFalse((self.main / ".git" / "main-ref-guard.refused").exists())

    def divergent_branch(self):
        git(self.main, "switch", "-q", "-c", "other", "HEAD~1")
        Path(self.main, "b").write_text("other b", encoding="utf-8")
        git(self.main, "add", "b")
        commit(self.main, "d")
        git(self.main, "switch", "-q", "dev")

    def test_refused_switch_keeps_an_edit_to_a_file_the_target_shares(self):
        self.divergent_branch()
        self.guarded()
        Path(self.main, "a").write_text("edited a", encoding="utf-8")
        result = git(self.main, "switch", "-q", "other")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refused", result.stderr)
        self.assertEqual((self.main / "a").read_text(encoding="utf-8"), "edited a")
        self.assertEqual((self.main / "b").read_text(encoding="utf-8"), "b")
        self.assertFalse((self.main / "d").exists())
        self.assertEqual(git(self.main, "status", "--porcelain").stdout, " M a\n")
        self.assertFalse((self.main / ".git" / "main-ref-guard.refused").exists())

    def test_refused_reset_hard_leaves_the_tree_unchanged(self):
        self.divergent_branch()
        self.guarded()
        before = self.snapshot()
        for target in ("HEAD~1", "other"):
            with self.subTest(target):
                result = git(self.main, "reset", "--hard", target)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.snapshot(), before)
                self.assertEqual((self.main / "b").read_text(encoding="utf-8"), "b")

    def test_refusal_in_a_worktree_does_not_restore(self):
        self.guarded()
        det = Path(self.tmp.name, "det")
        git(self.main, "worktree", "add", "-q", "--detach", str(det))
        Path(det, "edit").write_text("x", encoding="utf-8")
        result = git(det, "update-ref", "refs/heads/dev", "HEAD~1")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("restored", result.stderr)
        self.assertTrue(Path(det, "edit").exists())


if __name__ == "__main__":
    unittest.main()
