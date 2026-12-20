"""The merged agent_tools commands: each new form does what its old name did, and the old name stays an alias that says the new form on stderr."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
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
from agent_tools import review  # noqa: E402


def call(*argv: str) -> tuple:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = cli.main(list(argv))
    return status, out.getvalue(), err.getvalue()


def split_notice(err: str) -> tuple:
    lines = err.splitlines()
    notice = [line for line in lines if line.startswith("agent_tools: ") and "is now" in line]
    return notice, [line for line in lines if line not in notice]


class AliasTest(unittest.TestCase):
    CASES = [
        ("lane-status", ["lane-status", "lane1"], ["lanes", "lane1"], "cannot read the lane: boom", "`lanes <lane>`"),
        ("prune", ["prune", "--project", "p"], ["tidy", "--prune", "--project", "p"], "cannot prune: boom", "`tidy --prune`"),
        ("prune install", ["prune", "--install"], ["tidy", "--prune", "--install"], "cannot prune: boom", "`tidy --prune`"),
        ("health", ["health"], ["start", "--health"], "cannot read the health: boom", "`start --health`"),
    ]

    def test_the_new_form_and_the_old_name_give_the_same_output_and_status(self):
        for name, old, new, message, notice in self.CASES:
            with self.subTest(name), mock.patch.object(review, "project", side_effect=review.ReviewError("boom")):
                old_status, old_out, old_err = call(*old)
                new_status, new_out, new_err = call(*new)
                self.assertEqual((old_status, old_out), (new_status, new_out))
                self.assertEqual(split_notice(new_err)[0], [])
                said, rest = split_notice(old_err)
                self.assertEqual((len(said), notice in said[0]), (1, True))
                self.assertEqual(rest, new_err.splitlines())
                self.assertIn(message, new_err)


class ProseModesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.git("init", "-q")
        (self.root / "a.md").write_text("one\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.git("tag", "base")
        (self.root / "a.md").write_text("one\nA robust readme — here.\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", "head")

    def git(self, *args: str):
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        "-c", "core.autocrlf=false", *args], capture_output=True, check=True)

    def test_lines_mode_is_the_unslop_command(self):
        spec = "base..HEAD"
        old = call("unslop", spec, "--repo", str(self.root))
        new = call("prose-check", "--lines", spec, "--repo", str(self.root))
        self.assertEqual(old[:2], new[:2])
        self.assertEqual(old[0], 1)
        self.assertIn("hits", new[1])
        self.assertEqual(split_notice(old[2])[0], ["agent_tools: unslop is now `prose-check --lines RANGE`; the old name stays an alias"])
        self.assertEqual(split_notice(new[2])[0], [])

    def test_create_mode_is_the_pr_create_gate(self):
        body = self.root / "body.txt"
        body.write_text("Adds y.", encoding="utf-8")
        with mock.patch("agent_tools.cli_prose.pr_create.create", return_value=0) as made:
            old = call("pr-create", "--repo", str(self.root), "--title", "feat(x): add y", "--body-file", str(body))
            new = call("prose-check", "--create", "--repo", str(self.root), "--title", "feat(x): add y", "--body-file", str(body))
        self.assertEqual((old[:2], new[:2]), ((0, ""), (0, "")))
        self.assertEqual(new[2], "")
        self.assertEqual(made.call_args_list[0], made.call_args_list[1])

    def test_create_mode_without_a_title_or_body_is_a_misuse(self):
        status, _, err = call("prose-check", "--create", "--repo", str(self.root))
        self.assertEqual((status, "needs --title and --body-file" in err), (2, True))


if __name__ == "__main__":
    unittest.main()
