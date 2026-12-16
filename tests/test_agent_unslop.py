"""agent_tools unslop on temp git repositories: only a range's added lines are checked."""

import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import unslop  # noqa: E402

OLD = "try:\n    f()\nexcept Exception:\n    pass\n"
SLOPPY = ("# increment the counter\ncounter += 1\n"
          "def run(a):\n    return real(a)\n")


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "core.autocrlf=false", *args], capture_output=True, check=True
                          ).stdout.decode().strip()


def commit(root: Path, files: dict, message: str = "c") -> str:
    for path, body in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(body, encoding="utf-8", newline="\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", message)
    return git(root, "rev-parse", "HEAD")


def call(*argv: str) -> tuple:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = cli.main(list(argv))
    return status, out.getvalue(), err.getvalue()


class UnslopTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        git(self.root, "init", "-q")
        self.base = commit(self.root, {"old.py": OLD, "README.md": "A plain readme.\n"})

    def run_range(self, head: str, *flags: str) -> tuple:
        every = [] if "--rules" in flags else ["--rules", "all"]
        return call("unslop", f"{self.base}..{head}", "--repo", str(self.root), *every, *flags)

    def test_a_hit_names_its_file_line_rule_and_fix(self):
        head = commit(self.root, {"new.py": SLOPPY})
        status, out, _ = self.run_range(head)
        self.assertEqual(status, 1)
        lines = out.splitlines()
        self.assertEqual(lines[0], f"unslop {self.base[:12]}..{head[:12]}: 1 files, 2 hits")
        self.assertEqual(lines[1], "new.py:1: restating-comment: " + unslop.FIX["restating-comment"])
        self.assertEqual(lines[2], "    # increment the counter")
        self.assertEqual(lines[3], "new.py:3: forwarding-wrapper: " + unslop.FIX["forwarding-wrapper"])

    def test_a_line_the_range_does_not_add_is_not_checked(self):
        head = commit(self.root, {"old.py": OLD + "x = 1\n"})
        status, out, _ = self.run_range(head)
        self.assertEqual((status, out.splitlines()), (0, [f"unslop {self.base[:12]}..{head[:12]}: 1 files, 0 hits"]))

    def test_a_multi_line_hit_counts_when_any_of_its_lines_is_added(self):
        head = commit(self.root, {"old.py": OLD.replace("pass", "x = 1\n    pass")})
        status, out, _ = self.run_range(head, "--json")
        self.assertEqual(status, 1)
        self.assertEqual([(h["file"], h["line"], h["rule"]) for h in json.loads(out)["hits"]],
                         [("old.py", 3, "swallowed-exception")])

    def test_prose_words_in_docs_and_in_commit_messages(self):
        head = commit(self.root, {"README.md": "A plain readme.\nIt is robust.\n"}, "feat(x): add a seamless step")
        status, out, _ = self.run_range(head, "--json")
        self.assertEqual(status, 1)
        self.assertEqual([(h["file"], h["line"], h["rule"], h["text"]) for h in json.loads(out)["hits"]],
                         [("README.md", 2, "slop-word", "robust"),
                          (f"commit {head[:12]}", 1, "slop-word", "seamless")])

    def test_files_without_patterns_and_deleted_files_are_skipped(self):
        head = commit(self.root, {"notes.txt": "# TODO later\n", "data.json": "{}\n"})
        self.assertEqual(self.run_range(head)[0], 0)
        git(self.root, "rm", "-q", "old.py")
        git(self.root, "commit", "-qm", "d")
        self.assertEqual(self.run_range("HEAD")[0], 0)

    def test_rules_choose_the_patterns(self):
        head = commit(self.root, {"new.py": SLOPPY})
        status, out, _ = self.run_range(head, "--rules", "forwarding-wrapper", "--json")
        self.assertEqual([h["rule"] for h in json.loads(out)["hits"]], ["forwarding-wrapper"])
        self.assertEqual(self.run_range(head, "--rules", "nonsense")[0], 2)

    def test_the_default_runs_the_shipped_patterns_and_the_prose_words(self):
        files = {"new.py": SLOPPY, "README.md": "It is robust.\n", "w.cpp": "int f(int a) { return g(a); }\n"}
        head = commit(self.root, files)
        shipped = frozenset({("forwarding-wrapper", "py")})
        with mock.patch.object(unslop, "SHIPPED", shipped):
            status, out, _ = call("unslop", f"{self.base}..{head}", "--repo", str(self.root), "--json")
        self.assertEqual(status, 1)
        self.assertEqual([(h["file"], h["rule"]) for h in json.loads(out)["hits"]],
                         [("README.md", "slop-word"), ("new.py", "forwarding-wrapper")])
        with mock.patch.object(unslop, "SHIPPED", frozenset()):
            self.assertEqual([h["rule"] for h in json.loads(call(
                "unslop", f"{self.base}..{head}", "--repo", str(self.root), "--json")[1])["hits"]], ["slop-word"])

    def test_an_unreadable_range_exits_2(self):
        status, _, err = call("unslop", "nope..alsonope", "--repo", str(self.root))
        self.assertEqual(status, 2)
        self.assertIn("cannot check", err)


if __name__ == "__main__":
    unittest.main()
