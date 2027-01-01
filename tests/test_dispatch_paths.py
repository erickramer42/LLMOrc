"""What a job's branch changes, checked with no model (ADR-0225): each refusal and each held path beside a case that passes, and git's own diff read as the checks take it."""

import clean_env  # noqa: F401  # isort: skip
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

from tasks import dispatch_config, dispatch_paths  # noqa: E402
from tasks.dispatch_config import DispatchError  # noqa: E402
from tasks.dispatch_paths import CLAUDE_DIR as AGENT_DIR  # noqa: E402
from tasks.dispatch_paths import Change, Policy  # noqa: E402


def text(path, lines=1, status="M"):
    return Change(status, "100644", path, lines)


class Refusals(unittest.TestCase):
    def test_each_refusal_names_its_path_and_the_neighbor_beside_it_passes(self):
        cases = [
            ("a workflow file", [text(".github/workflows/ci.yml")], "a workflow file", [text("docs/github.md"), text(".githubx/ci.yml")]),
            ("a workflow file in other letter case", [text(".GitHub/Workflows/ci.yml", status="A")], "a workflow file", [text("GitHub/ci.yml")]),
            ("a deleted workflow file", [text(".github/workflows/ci.yml", status="D")], "a workflow file", [text("docs/ci.yml", status="D")]),
            ("a submodule", [Change("A", "160000", "vendor/lib")], "a submodule entry", [Change("A", "100644", "vendor/lib.py")]),
            ("a .gitmodules change", [text(".gitmodules")], "a .gitmodules change", [text("docs/gitmodules.md")]),
            ("a new symlink", [Change("A", "120000", "link")], "a symbolic link", [Change("A", "100755", "run.sh"), Change("D", "120000", "link")]),
            ("a .git part", [text("sub/.git/config", status="A")], "a .git part", [text("sub/.gitkeep", status="A"), text("sub/git/config")]),
            ("a .GIT part", [text("sub/.GIT/hooks/pre-push", status="A")], "a .git part", [text("sub/.gitignore", status="A")]),
            ("a .. part", [text("a/../b", status="A")], "leaves the repository", [text("a/..b", status="A"), text("a/b.txt..", status="A")]),
            ("a leading slash", [text("/etc/x", status="A")], "leaves the repository", [text("etc/x", status="A")]),
            ("a backslash", [text("a\\b", status="A")], "leaves the repository", [text("a/b", status="A")]),
            ("two paths in one letter case", [text("docs/Readme.md", status="A"), text("docs/README.md", status="A")],
             "only in letter case", [text("docs/Readme.md", status="A"), text("docs/Readme.txt", status="A"), text("docs/README.md", status="D")]),
            ("a binary file", [Change("A", "100644", "logo.png", 0, True)], "a binary file", [text("logo.txt", status="A")]),
            ("a blob over the cap", [Change("A", "100644", "big.txt", 1, False, 1024 * 1024 + 1)], "a file over 1024 KB",
             [Change("A", "100644", "big.txt", 1, False, 1024 * 1024)]),
        ]
        for name, bad, why, good in cases:
            with self.subTest(name):
                got = dispatch_paths.refusals(bad, Policy(), "x")
                self.assertTrue(got and any(why in line for line in got), got)
                self.assertTrue(all(line.startswith(tuple(c.path for c in bad)) for line in got), got)
                self.assertEqual(dispatch_paths.refusals(good, Policy(), "x"), [])

    def test_an_added_path_is_refused_for_letter_case_against_a_file_the_branch_leaves_alone(self):
        tree = ["docs/README.md", "docs/Guide.md", "src/a.py"]
        cases = [
            ("a new path beside an untouched file", [text("docs/README.MD", status="A")], "docs/README.md", [text("docs/README.txt", status="A")]),
            ("a new path beside a modified file", [text("docs/README.md"), text("docs/readme.md", status="A")], "docs/README.md",
             [text("docs/README.md"), text("docs/Guide.md")]),
            ("a new path of another folder case", [text("DOCS/Guide.md", status="A")], "docs/Guide.md", [text("docs/Guide.md", status="A")]),
        ]
        for name, bad, other, good in cases:
            with self.subTest(name):
                got = dispatch_paths.refusals(bad, Policy(), "x", tree)
                self.assertEqual(len(got), 1, got)
                self.assertIn(f"differs from {other} only in letter case", got[0])
                self.assertEqual(dispatch_paths.refusals(good, Policy(), "x", tree), [])
        self.assertEqual(dispatch_paths.refusals([text("docs/README.MD", status="A")], Policy(), "x"), [])

    def test_the_tree_names_are_read_from_the_tip(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, mock.patch.dict(os.environ, clean_env.GIT_WITHOUT_BACKGROUND_WORK):
            def run(*args):
                return subprocess.run(["git", "-C", tmp, *args], capture_output=True, text=True, encoding="utf-8", check=False)
            run("init", "-q", "-b", "dev")
            for key, value in (("user.name", "Owner"), ("user.email", "o@example.com")):
                run("config", key, value)
            (Path(tmp) / "sub dir").mkdir()
            (Path(tmp) / "sub dir" / "ü.txt").write_text("x\n", encoding="utf-8")
            (Path(tmp) / "a.txt").write_text("x\n", encoding="utf-8")
            run("add", "-A")
            run("commit", "-q", "-m", "seed")
            self.assertEqual(sorted(dispatch_paths.tree_names(run, "HEAD")), ["a.txt", "sub dir/ü.txt"])
            with self.assertRaises(dispatch_paths.PathsError):
                dispatch_paths.tree_names(run, "0" * 40)

    def test_the_counts_refuse_one_past_the_cap_and_pass_the_cap(self):
        policy = Policy(max_files=3, max_lines=10)
        cases = [
            ("files", [text(f"f{n}") for n in range(4)], "4 files", [text(f"f{n}") for n in range(3)]),
            ("lines", [text("a", 6), text("b", 5)], "11 lines", [text("a", 5), text("b", 5)]),
        ]
        for name, bad, why, good in cases:
            with self.subTest(name):
                got = dispatch_paths.refusals(bad, policy)
                self.assertEqual(len(got), 1)
                self.assertIn(why, got[0])
                self.assertEqual(dispatch_paths.refusals(good, policy), [])

    def test_what_the_project_allows_passes_a_change_the_defaults_refuse(self):
        cases = [
            ("a binary file allowed by glob", [Change("A", "100644", "img/logo.png", 0, True)], Policy(binary_allow=("img/*.png",))),
            ("a larger blob", [Change("A", "100644", "a.txt", 1, False, 2 * 2**20)], Policy(max_blob_kb=2048)),
            ("more files", [text(f"f{n}") for n in range(301)], Policy(max_files=301)),
            ("more lines", [text("a", 20001)], Policy(max_lines=20001)),
        ]
        for name, changes, policy in cases:
            with self.subTest(name):
                self.assertTrue(dispatch_paths.refusals(changes, Policy()))
                self.assertEqual(dispatch_paths.refusals(changes, policy), [])

    def test_a_path_the_project_adds_is_refused_and_one_beside_it_is_not(self):
        policy = Policy(refuse_paths=("secrets/**", "*.pem"))
        self.assertEqual(len(dispatch_paths.refusals([text("secrets/a.txt"), text("deep/key.pem")], policy)), 2)
        self.assertEqual(dispatch_paths.refusals([text("secretsy/a.txt"), text("key.pem.md")], policy), [])

    def test_a_workflow_allowance_is_for_the_item_it_names_alone(self):
        policy = Policy(workflows_allow=("ci-work",))
        change = [text(".github/workflows/ci.yml")]
        self.assertEqual(dispatch_paths.refusals(change, policy, "ci-work"), [])
        self.assertTrue(dispatch_paths.refusals(change, policy, "other"))
        self.assertTrue(dispatch_paths.refusals(change, policy, ""))


class Held(unittest.TestCase):
    def test_each_guard_path_is_held_and_its_neighbor_is_not(self):
        cases = [
            (".githooks/pre-push", ".githooksx/pre-push"),
            (".githooks/sub/a.sh", ".githooks"),
            (f"{AGENT_DIR}/settings.json", f"{AGENT_DIR}s/settings.json"),
            ("plugin/hooks/h.py", "plugin/hooksy/h.py"),
            ("deploy/llmorc-job.sh", "deployment/x.sh"),
            (".gitattributes", ".gitignore"),
            ("sub/.gitattributes", "sub/gitattributes.md"),
            (".Githooks/pre-push", "docs/githooks.md"),
        ]
        for guard, plain in cases:
            with self.subTest(guard):
                self.assertEqual(dispatch_paths.held([text(guard), text(plain)], Policy()), [guard])

    def test_a_deleted_guard_file_is_held_too_and_the_policy_adds_paths(self):
        self.assertEqual(dispatch_paths.held([text(f"{AGENT_DIR}/a.json", status="D")], Policy()), [f"{AGENT_DIR}/a.json"])
        policy = Policy(held_paths=("scripts/**",))
        self.assertEqual(dispatch_paths.held([text("scripts/a.py"), text("src/a.py")], policy), ["scripts/a.py"])
        self.assertEqual(dispatch_paths.held([text("scripts/a.py")], Policy()), [])


class Read(unittest.TestCase):
    """`changes` over a real repository: git's modes, statuses, counts and sizes as the checks take them."""

    def setUp(self):
        patch = mock.patch.dict(os.environ, clean_env.GIT_WITHOUT_BACKGROUND_WORK)
        patch.start()
        self.addCleanup(patch.stop)
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.git("init", "-q", "-b", "dev")
        for key, value in (("user.name", "Owner"), ("user.email", "o@example.com")):
            self.git("config", key, value)

    def git(self, *args, data=None):
        return subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, text=data is None, input=data, check=True,
                              encoding="utf-8" if data is None else None).stdout

    def run_git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD").strip()

    def test_a_diff_reads_as_status_mode_lines_binary_and_size(self):
        (self.repo / "keep.txt").write_text("1\n2\n3\n", encoding="utf-8")
        (self.repo / "gone.txt").write_text("x\n", encoding="utf-8")
        (self.repo / "old name.txt").write_text("a\n", encoding="utf-8")
        base = self.commit("chore: seed")
        (self.repo / "keep.txt").write_text("1\n2\n4\n5\n", encoding="utf-8")
        (self.repo / "gone.txt").unlink()
        (self.repo / "new dir").mkdir()
        (self.repo / "new dir" / "with space.txt").write_text("a\nb\n", encoding="utf-8")
        (self.repo / "logo.bin").write_bytes(b"\0\1\2" * 100)
        (self.repo / "run.sh").write_text("#!/bin/sh\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("update-index", "--chmod=+x", "run.sh")
        link = self.git("hash-object", "-w", "--stdin", data=b"keep.txt").decode().strip()
        self.git("update-index", "--add", "--cacheinfo", f"120000,{link},link")
        sub = "1" * 40
        self.git("update-index", "--add", "--cacheinfo", f"160000,{sub},vendor/lib")
        self.git("commit", "-q", "-m", "feat: change")
        tip = self.git("rev-parse", "HEAD").strip()
        got = {c.path: c for c in dispatch_paths.changes(self.run_git, base, tip)}
        self.assertEqual(got["keep.txt"], Change("M", "100644", "keep.txt", 3, False, 8))
        self.assertEqual((got["gone.txt"].status, got["gone.txt"].mode, got["gone.txt"].size), ("D", "100644", 0))
        self.assertEqual(got["new dir/with space.txt"], Change("A", "100644", "new dir/with space.txt", 2, False, 4))
        self.assertEqual((got["logo.bin"].binary, got["logo.bin"].lines, got["logo.bin"].size), (True, 0, 300))
        self.assertEqual(got["run.sh"].mode, "100755")
        self.assertEqual((got["link"].mode, got["link"].status), ("120000", "A"))
        self.assertEqual((got["vendor/lib"].mode, got["vendor/lib"].size), ("160000", 0))
        refused = dispatch_paths.refusals(list(got.values()), Policy())
        self.assertEqual(sorted(line.split(":")[0] for line in refused), ["link", "logo.bin", "vendor/lib"])

    def test_a_rename_is_a_delete_and_an_add_so_the_new_path_is_checked(self):
        (self.repo / "a.txt").write_text("same\n" * 20, encoding="utf-8")
        base = self.commit("chore: seed")
        (self.repo / ".github" / "workflows").mkdir(parents=True)
        self.git("mv", "a.txt", ".github/workflows/ci.yml")
        tip = self.commit("feat: move")
        got = dispatch_paths.changes(self.run_git, base, tip)
        self.assertEqual(sorted((c.status, c.path) for c in got), [("A", ".github/workflows/ci.yml"), ("D", "a.txt")])
        self.assertEqual(len(dispatch_paths.refusals(got, Policy())), 1)

    def test_past_the_file_cap_sizes_are_not_read_and_a_failed_diff_is_a_paths_error(self):
        for n in range(4):
            (self.repo / f"f{n}.txt").write_text("x\n", encoding="utf-8")
        base = self.commit("chore: seed")
        for n in range(4):
            (self.repo / f"f{n}.txt").write_text("xy\n", encoding="utf-8")
        tip = self.commit("feat: change")
        self.assertEqual({c.size for c in dispatch_paths.changes(self.run_git, base, tip, max_files=3)}, {0})
        self.assertEqual({c.size for c in dispatch_paths.changes(self.run_git, base, tip, max_files=4)}, {3})
        with self.assertRaises(dispatch_paths.PathsError):
            dispatch_paths.changes(self.run_git, base, "0" * 40)


class Config(unittest.TestCase):
    def parse(self, block):
        proj = mock.Mock(github="o/r", coordination=None, owner=None)
        proj.name = "demo"
        root = Path(tempfile.gettempdir())
        entry = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}
        return dispatch_config.parse({**entry, **({} if block is None else {"checked_writes": block})}, proj, root, root).checked_writes

    def test_the_block_is_read_and_a_project_without_one_gets_the_defaults(self):
        self.assertEqual(self.parse(None), Policy())
        self.assertEqual(self.parse({}), Policy())
        got = self.parse({"refuse_paths": ["a/**"], "held_paths": ["b/**"], "max_files": 5, "max_lines": 6, "max_blob_kb": 7,
                          "binary_allow": ["*.png"], "workflows_allow": ["ci"],
                          "secrets_allow": [{"path": "tests/*.py", "shape": "a password in a URL"}]})
        self.assertEqual(got, Policy(("a/**",), ("b/**",), 5, 6, 7, ("*.png",), (("tests/*.py", "a password in a URL"),), ("ci",)))

    def test_a_bad_value_is_refused_when_the_config_loads(self):
        bad = ["x", [], {"other": 1}, {"refuse_paths": "a"}, {"refuse_paths": [1]}, {"held_paths": [""]}, {"held_paths": ["/abs"]},
               {"max_files": 0}, {"max_lines": -1}, {"max_blob_kb": True}, {"max_files": "5"}, {"binary_allow": None},
               {"workflows_allow": [None]}, {"secrets_allow": ["a"]}, {"secrets_allow": [{"path": "a"}]},
               {"secrets_allow": [{"path": "a", "shape": "b", "x": "c"}]}, {"secrets_allow": [{"path": "", "shape": "b"}]},
               {"secrets_allow": {"path": "a", "shape": "b"}}]
        for block in bad:
            with self.subTest(block=block), self.assertRaisesRegex(DispatchError, "project 'demo': dispatch.checked_writes takes"):
                self.parse(block)


if __name__ == "__main__":
    unittest.main()
