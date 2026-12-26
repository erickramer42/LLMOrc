import clean_env  # noqa: F401  # isort: skip
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from plugin.hooks import deny_rules


class RestoreCleanTrackedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.here, self.tree = base / "here", base / "tree"
        for repo in (self.here, self.tree):
            repo.mkdir()
            self.git(repo, "init", "-q", "-b", "main")
            self.git(repo, "config", "user.email", "a@b")
            self.git(repo, "config", "user.name", "n")
            for name in ("a.txt", "b.txt", "c.txt"):
                (repo / name).write_text("x\n", encoding="utf-8")
            self.git(repo, "add", ".")
            self.git(repo, "commit", "-qm", "c")
        root = Path(__file__).resolve().parent.parent
        files = [root / "profiles" / "havne" / "coordination-deny.json", root / "plugin" / "hooks" / "deny.example.json"]
        self.rule_sets = [deny_rules.load_rules(f) for f in files]

    @staticmethod
    def git(repo, *args, check=True):
        return subprocess.run(["git", *args], cwd=repo, check=check, capture_output=True, text=True)

    def asks(self, command, cwd=None, tool="Bash"):
        data = {"tool_name": tool, "tool_input": {"command": command}, "cwd": str(cwd or self.here)}
        got = [bool(deny_rules.hits(rules, data)) for rules in self.rule_sets]
        self.assertEqual(got[0], got[1], command)
        return got[0]

    def conflict(self, rebase):
        self.git(self.tree, "checkout", "-qb", "side")
        for name in ("a.txt", "b.txt"):
            (self.tree / name).write_text(f"side{int(rebase)}\n", encoding="utf-8")
        self.git(self.tree, "commit", "-qam", "side")
        self.git(self.tree, "checkout", "-q", "main")
        for name in ("a.txt", "b.txt"):
            (self.tree / name).write_text(f"main{int(rebase)}\n", encoding="utf-8")
        self.git(self.tree, "commit", "-qam", "main")
        if rebase:
            self.git(self.tree, "checkout", "-q", "side")
            self.git(self.tree, "rebase", "main", check=False)
        else:
            self.git(self.tree, "merge", "side", check=False)
        self.assertIn("UU", self.git(self.tree, "status", "--porcelain").stdout)

    def test_a_branch_checkout_in_another_tree_does_not_ask(self):
        tree = self.tree.as_posix()
        (self.here / "a.log").write_text("x\n", encoding="utf-8")
        for command in (f"cd {tree} && git checkout -q --detach HEAD && git log --oneline -1",
                        f"cd {tree} && git checkout -q main && git log --oneline -1"):
            with self.subTest(command):
                self.assertFalse(self.asks(command))
        (self.tree / "a.txt").write_text("y\n", encoding="utf-8")
        self.assertFalse(self.asks(f"cd {tree} && git checkout -q --detach HEAD"))

    def test_an_untracked_file_does_not_make_a_restore_ask(self):
        tree = self.tree.as_posix()
        (self.tree / "new.log").write_text("x\n", encoding="utf-8")
        (self.tree / "c.txt").unlink()
        self.git(self.tree, "checkout", "--", "c.txt")
        for command, asks in [(f"cd {tree} && git restore .", False),
                              (f"cd {tree} && git checkout HEAD -- .", False),
                              (f"cd {tree} && git restore new.log", False),
                              (f"cd {tree} && git checkout HEAD -- a.txt new.log", False)]:
            with self.subTest(command):
                self.assertEqual(self.asks(command), asks)
        (self.tree / "b.txt").write_text("y\n", encoding="utf-8")
        for command in (f"cd {tree} && git restore .", f"cd {tree} && git checkout HEAD -- b.txt new.log"):
            with self.subTest(command):
                self.assertTrue(self.asks(command))

    def test_a_checkout_in_a_tree_made_in_the_same_command_or_clean_does_not_ask_and_one_with_changes_does(self):
        here, tree, new = self.here.as_posix(), self.tree.as_posix(), (self.here.parent / "parent").as_posix()
        (self.here / "b.txt").write_text("y\n", encoding="utf-8")
        whole = f"git -C {tree} checkout -q --detach HEAD && git -C {tree} checkout HEAD -- a.txt"
        self.assertFalse(self.asks(whole))
        (self.tree / "c.txt").write_text("y\n", encoding="utf-8")
        for command, asks in [
            (f"git worktree add --detach {new} HEAD~0 && git -C {new} checkout HEAD -- b.txt", False),
            (f"git worktree add --detach {new} HEAD && cd {new} && git checkout HEAD -- b.txt", False),
            (f"git worktree add -b x {new} HEAD && cd {new}/sub && git restore --source=HEAD b.txt", False),
            (f"git -C {here} worktree add --detach {new} && git -C {new} log -1 && git -C {new} restore b.txt", False),
            (f"git worktree add --detach {new} HEAD && git -C {new} checkout -q --detach HEAD && git -C {new} checkout HEAD -- b.txt", False),
            (f"git worktree add --detach {new} HEAD; git -C {new} checkout HEAD -- b.txt", True),
            (f"git worktree add --detach {new} HEAD; cd {new}; git checkout HEAD -- b.txt", True),
            (f"git worktree add --detach {new} HEAD && cd {new}; git checkout HEAD -- b.txt", True),
            (f"git worktree add --detach {new} HEAD && cd {new} && git checkout HEAD -- a.txt\ngit restore b.txt", True),
            (f"git worktree add --detach {tree} HEAD && git -C {tree} checkout HEAD -- c.txt", True),
            (f"git worktree add --detach {new} HEAD && echo y > {new}/b.txt && git -C {new} checkout HEAD -- b.txt", True),
            (f"git worktree add --detach {new} HEAD && git -C {new} apply p.diff && git -C {new} restore b.txt", True),
            (f"git worktree add --detach {new} HEAD && git -C {new} show HEAD:a.txt > {new}/b.txt && git -C {new} restore b.txt", True),
            (whole, True),
            ("git checkout HEAD -- b.txt", True),
        ]:
            with self.subTest(command):
                self.assertEqual(self.asks(command), asks)

    def test_a_tree_named_by_a_variable_the_command_sets_is_followed_and_a_tree_with_changes_still_asks(self):
        here, tree, new = self.here.as_posix(), self.tree.as_posix(), (self.here.parent / "parent").as_posix()
        (self.here / "b.txt").write_text("y\n", encoding="utf-8")
        (self.tree / "c.txt").write_text("y\n", encoding="utf-8")
        add = f"git -C {here} worktree add -q --detach"
        for command, asks in [
            (f"W={new}; {add} $W HEAD && git -C $W checkout -q HEAD -- b.txt && echo done; echo x", False),
            (f'cd {here} && P={new} && git worktree add -q --detach "$P" HEAD && git -C "$P" checkout HEAD -- b.txt; ls', False),
            (f"cd {here} && W={new} && git worktree add --detach $W HEAD && cd ${{W}} && git checkout HEAD -- b.txt", False),
            (f'T={tree}; git -C "$T" checkout HEAD -- a.txt', False),
            (f"{add} {new} HEAD && git -C {new} checkout HEAD -- b.txt; echo done", False),
            (f'T={tree}; git -C "$T" checkout HEAD -- c.txt', True),
            (f"W={tree}; {add} {new} HEAD && git -C $W checkout HEAD -- c.txt", True),
            (f"W={new}; {add} $W HEAD; git -C $W checkout HEAD -- b.txt", True),
            (f'true && W={new}; {add} {new} HEAD && git -C "$W" checkout HEAD -- b.txt', True),
            (f"W={new} | true; {add} {new} HEAD && git -C $W checkout HEAD -- b.txt", True),
            (f"false || W={new}; {add} {new} HEAD && git -C $W checkout HEAD -- b.txt", True),
            (f"W={new}; read W; {add} {new} HEAD && git -C $W checkout HEAD -- b.txt", True),
            (f"W={new}; {add} $W HEAD && git -C '$W' checkout HEAD -- b.txt", True),
            (f"W={new}; true && W={tree}; {add} {new} HEAD && git -C $W checkout HEAD -- c.txt", True),
            (f"W={new}; {add} {new} HEAD && git -C $Wx checkout HEAD -- b.txt", True),
            (f"W=; {add} {new} HEAD && git -C \"$W\" checkout HEAD -- b.txt", True),
            (f"{add} {new} HEAD; git -C {new} checkout HEAD -- b.txt", True),
        ]:
            with self.subTest(command):
                self.assertEqual(self.asks(command), asks)

    def test_a_variable_the_shell_owns_or_a_powershell_line_is_not_followed_and_ifs_or_cdpath_set_asks(self):
        here, tree = self.here.as_posix(), self.tree.as_posix()
        (self.here / "a.txt").write_text("y\n", encoding="utf-8")
        (self.tree / "here").mkdir()
        for command, asks in [
            (f"T={tree}; git -C $T checkout HEAD -- a.txt", False),
            (f"PWD={tree}; cd {here}; git -C $PWD checkout HEAD -- a.txt", True),
            (f"PWD={tree}; git -C $PWD checkout HEAD -- a.txt", True),
            (f"OLDPWD={tree}; cd {here}; cd {tree}; git -C $OLDPWD checkout HEAD -- a.txt", True),
            (f"_={tree}; git -C {tree} status -s {here}; git -C $_ checkout HEAD -- a.txt", True),
            (f"RANDOM={tree}; git -C $RANDOM checkout HEAD -- a.txt", True),
            (f"CDPATH={tree}; git -C $CDPATH checkout HEAD -- a.txt", True),
            (f"IFS=,; F=b.txt,a.txt; git -C {tree} checkout HEAD -- $F", True),
            (f"IFS=,; git -C {tree} checkout HEAD -- b.txt", True),
            (f"CDPATH={self.here.parent.as_posix()}; cd here && git checkout HEAD -- a.txt", True),
            (f"CDPATH={self.here.parent.as_posix()}; cd ./here && git checkout HEAD -- ../a.txt", False),
        ]:
            with self.subTest(command):
                self.assertEqual(self.asks(command, cwd=self.tree), asks)
        self.assertFalse(self.asks("cd here && git checkout HEAD -- ../a.txt", cwd=self.tree))
        for command, asks in [(f"git -C {tree} checkout HEAD -- a.txt", False),
                              (f"T={tree}; git -C $T checkout HEAD -- a.txt", True),
                              (f"PWD={tree}; git -C $PWD checkout HEAD -- a.txt", True),
                              ("F=x; git checkout HEAD -- .$F", True)]:
            with self.subTest(command, tool="PowerShell"):
                self.assertEqual(self.asks(command, tool="PowerShell"), asks)
        with mock.patch.dict(os.environ, {"CDPATH": self.here.parent.as_posix()}):
            self.assertTrue(self.asks("cd here && git checkout HEAD -- a.txt", cwd=self.tree))

    def test_a_conflicted_path_in_a_merge_or_rebase_does_not_ask(self):
        for rebase in (False, True):
            with self.subTest(rebase=rebase):
                self.conflict(rebase)
                tree = self.tree.as_posix()
                for command in (f"cd {tree} && git checkout --ours -- a.txt b.txt", f"cd {tree} && git checkout --theirs -- a.txt",
                                f"cd {tree} && git restore --ours a.txt", f"cd {tree} && git restore --theirs b.txt",
                                f"cd {tree} && git restore -m a.txt"):
                    self.assertFalse(self.asks(command), command)
                (self.tree / "c.txt").write_text("y\n", encoding="utf-8")
                self.assertTrue(self.asks(f"cd {tree} && git checkout -- c.txt"))
                self.assertTrue(self.asks(f"cd {tree} && git checkout --ours -- a.txt c.txt"))
                self.git(self.tree, "rebase" if rebase else "merge", "--abort")
                self.git(self.tree, "checkout", "-q", "main")
                self.git(self.tree, "reset", "-q", "--hard")
                self.git(self.tree, "branch", "-qD", "side")


if __name__ == "__main__":
    unittest.main()
