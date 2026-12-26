"""Tests of scripts/docs_size.py: the Markdown file cap, the line cap and the ratchet on the files over it."""
import clean_env  # noqa: F401  # isort: skip
import contextlib
import importlib.util
import io
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("docs_size", ROOT / "scripts" / "docs_size.py")
docs_size = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(docs_size)

BIG = "docs/big.md"
NEW = "docs/new.md"


class DocsSizeTests(unittest.TestCase):
    def test_caps_and_ratchet(self):
        many = {f"d/{i}.md": 1 for i in range(4)}
        cases = [
            ("empty", {}, {}, []),
            ("at both caps", {f"d/{i}.md": 10 for i in range(3)}, {}, []),
            ("one file too many", many, {}, ["4 Markdown files, the cap is 3: fold a file"]),
            ("one line too many", {NEW: 11}, {}, ["docs/new.md: 11 lines, over the 10-line cap: split by purpose"]),
            ("fixtures and third party are exempt", {"docs/fixtures/a.md": 99, "third_party/b.md": 99}, {}, []),
            ("not Markdown", {"docs/a.txt": 99, "docs/a.mdx": 99}, {}, []),
            ("exempt files add no count", {**{f"d/{i}.md": 1 for i in range(3)}, "docs/fixtures/x.md": 1}, {}, []),
            ("ratcheted at its record", {BIG: 15}, {BIG: 15}, []),
            ("ratcheted grown", {BIG: 16}, {BIG: 15}, ["over its ratchet of 15: it can't grow"]),
            ("ratcheted shrunk", {BIG: 12}, {BIG: 15}, ["lower the ratchet, set its RATCHET entry in scripts/docs_size.py to 12"]),
            ("ratcheted under the cap", {BIG: 9}, {BIG: 15}, ["lower the ratchet by removing its RATCHET entry"]),
            ("ratchet entry of no file", {}, {BIG: 15}, ["in RATCHET but not a committed Markdown file"]),
        ]
        for name, sizes, ratchet, want in cases:
            with self.subTest(name):
                got = docs_size.problems(sizes, files=3, lines=10, ratchet=ratchet)
                self.assertEqual(len(got), len(want), got)
                for line, part in zip(got, want):
                    self.assertIn(part, line)

    def test_check_and_count_read_the_tracked_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "-C", tmp, "init", "-q"], check=True)
            for rel, text in {"a.md": "x\ny", "docs/fixtures/f.md": "x\n" * 999, "b.txt": "x\n"}.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_bytes(text.encode())
            (root / "untracked.md").write_text("x\n", encoding="utf-8")
            subprocess.run(["git", "-C", tmp, "add", "a.md", "docs", "b.txt"], check=True)
            self.assertEqual(docs_size.tracked_sizes(root), {"a.md": 2})
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(docs_size.main(["count", tmp]), 0)
            self.assertEqual(out.getvalue().strip(), "1 files, 2 lines, 0 over 300")

    def test_a_conflict_marker_in_tracked_markdown_fails_the_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "-C", tmp, "init", "-q"], check=True)
            text = "fine\r\n<<<<<<< HEAD\r\na\r\n=======\r\nb\r\n>>>>>>> main\r\nSetup\r\n=====\r\n"
            (root / "a.md").write_bytes(text.encode())
            subprocess.run(["git", "-C", tmp, "add", "a.md"], check=True)
            self.assertEqual(
                [line.split(":")[1] for line in docs_size.conflict_markers(root)], ["2", "4", "6"])
            self.assertIn("delete the marker line", docs_size.conflict_markers(root)[0])
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(docs_size.main(["check", tmp]), 1)

    def test_a_setext_heading_and_a_bare_fenced_example_are_not_conflict_markers(self):
        cases = (
            ("a heading and a bare example", "Summary\n=======\n\n```\n<<<<<<<\na\n=======\nb\n>>>>>>>\n```\n", []),
            ("after a closed fence", "```\nx\n```\n<<<<<<< HEAD\n=======\n>>>>>>> main\n", ["4", "5", "6"]),
            ("git's markers inside a fence", "```\n<<<<<<< HEAD\na\n=======\nb\n>>>>>>> main\n```\n", ["2", "4", "6"]),
            ("after an unclosed fence", "```\nx\n<<<<<<< HEAD\n=======\n>>>>>>> 1a2b3c4\n", ["3", "4", "5"]),
            ("a bare marker hidden by an unclosed fence", "```\nx\n<<<<<<<\n=======\n>>>>>>>\n", ["3"]),
            ("a bare example in a closed fence after an unclosed-looking text", "```\n<<<<<<<\n```\nok\n", []),
        )
        for name, text, want in cases:
            with self.subTest(name):
                self.assertEqual([m.split(":")[1] for m in docs_size.marker_lines("a.md", text)], want)

    def test_the_repository_passes_and_a_bad_command_exits_2(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(docs_size.main(["check"]), 0, out.getvalue())
            self.assertEqual(docs_size.main(["nope"]), 2)
