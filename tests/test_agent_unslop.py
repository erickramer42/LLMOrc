"""agent_tools unslop on temp git repositories: only a range's added lines are checked."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import prose_tells, unslop  # noqa: E402

BASE_FILES = {"old.py": "x = 1\n", "README.md": "A robust readme.\n"}
SLOP = "marketing or generated-prose word"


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
        self.base = commit(self.root, BASE_FILES, "feat(x): start")

    def run_range(self, head: str, *flags: str) -> tuple:
        return call("unslop", f"{self.base}..{head}", "--repo", str(self.root), *flags)

    def test_a_hit_names_its_file_line_rule_and_fix(self):
        head = commit(self.root, {"README.md": "A robust readme.\nIt used to be slow.\n"}, "feat(x): add a line")
        status, out, _ = self.run_range(head)
        self.assertEqual(status, 1)
        self.assertEqual(out.splitlines(), [f"unslop {self.base[:12]}..{head[:12]}: 1 files, 1 hits",
                                            "README.md:2: history: " + prose_tells.FIX["history"],
                                            "    It used to be slow."])

    def test_a_line_the_range_does_not_add_is_not_checked(self):
        head = commit(self.root, {"README.md": "A robust readme.\nA plain line.\n"}, "feat(x): add a line")
        status, out, _ = self.run_range(head)
        self.assertEqual((status, out.splitlines()), (0, [f"unslop {self.base[:12]}..{head[:12]}: 1 files, 0 hits"]))

    def test_documents_and_commit_messages_are_read_and_the_json_names_each_hit(self):
        head = commit(self.root, {"README.md": "A robust readme.\nIt is robust.\n"}, "feat(x): add a seamless step")
        status, out, _ = self.run_range(head, "--json")
        self.assertEqual(status, 1)
        self.assertEqual([(h["file"], h["line"], h["rule"], h["text"]) for h in json.loads(out)["hits"]],
                         [("README.md", 2, SLOP, "It is robust."),
                          (f"commit {head[:12]}", 1, SLOP, "feat(x): add a seamless step")])

    def test_code_files_and_records_evidence_are_not_read(self):
        files = {"new.py": "try:\n    f()\nexcept Exception:\n    pass\nprint('here')\n",
                 "docs/fixtures/a.md": "robust\n", "docs/decisions/a.md": "It was renamed and is robust.\n"}
        head = commit(self.root, files, "feat(x): add files")
        self.assertEqual(self.run_range(head)[0], 0)

    def test_a_deleted_document_adds_no_line_to_read(self):
        git(self.root, "rm", "-q", "README.md")
        git(self.root, "commit", "-qm", "feat(x): drop the readme")
        status, out, _ = self.run_range("HEAD")
        head = git(self.root, "rev-parse", "HEAD")
        self.assertEqual((status, out.splitlines()), (0, [f"unslop {self.base[:12]}..{head[:12]}: 0 files, 0 hits"]))

    def test_the_repository_adds_its_own_rules(self):
        rule = {"rules": [{"pattern": r"\bjunk\b", "name": "house word", "fix": "say what it is"}]}
        head = commit(self.root, {prose_tells.EXTRA_FILE: json.dumps(rule), "NOTES.md": "Some junk.\n"},
                      "feat(x): add notes")
        status, out, _ = self.run_range(head)
        self.assertEqual((status, out.splitlines()[1]), (1, "NOTES.md:1: house word: say what it is"))
        commit(self.root, {prose_tells.EXTRA_FILE: "{"}, "feat(x): break the rules file")
        status, _, err = self.run_range("HEAD")
        self.assertEqual(status, 2)
        self.assertIn("prose_rules.json", err)

    def test_commit_messages_can_be_left_to_the_prose_check(self):
        head = commit(self.root, {"NOTES.md": "Plain.\n"}, "added notes")
        spec = f"{self.base}..{head}"
        self.assertEqual(unslop.find(str(self.root), spec).hits[0].rule, prose_tells.SUBJECT_NAME)
        self.assertEqual(unslop.find(str(self.root), spec, messages=False).hits, [])

    def test_docs_only_skips_the_messages_and_still_reads_the_added_markdown(self):
        head = commit(self.root, {"README.md": "A robust readme.\nIt used to be slow.\n"}, "added readme")
        status, out, _ = call("prose-check", "--lines", f"{self.base}..{head}", "--docs-only", "--repo", str(self.root))
        self.assertEqual(status, 1)
        self.assertIn("README.md:2:", out)
        self.assertNotIn("commit ", out)
        head = commit(self.root, {"NOTES.md": "Plain.\n"}, "added notes")
        status, out, _ = call("prose-check", "--lines", f"{head}~1..{head}", "--docs-only", "--repo", str(self.root))
        self.assertEqual((status, out.splitlines()[0].endswith("0 hits")), (0, True))
        self.assertEqual(call("prose-check", "--lines", f"{head}~1..{head}", "--repo", str(self.root))[0], 1)

    def test_an_unreadable_range_exits_2(self):
        status, _, err = call("unslop", "nope..alsonope", "--repo", str(self.root))
        self.assertEqual(status, 2)
        self.assertIn("cannot check", err)


if __name__ == "__main__":
    unittest.main()
