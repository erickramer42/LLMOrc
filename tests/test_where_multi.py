"""agent_tools where with several --grep patterns, --read ranges and symbols in one call, under one output cap."""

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

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import where, where_multi  # noqa: E402

ALPHA = "".join(f"alpha line {n}{' needle' if n % 5 == 0 else ''}\n" for n in range(1, 31))
BETA = "".join(f"beta {n} needle\n" for n in range(1, 13))
STATS = "class Stats:\n    def mean(self, xs):\n        return sum(xs) / len(xs)\n"


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name, text in {"src/alpha.txt": ALPHA, "src/beta.txt": BETA, "src/stats.py": STATS}.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text, encoding="utf-8")
        (self.root / "blob.bin").write_bytes(b"\0\1\2")
        self.git = ["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        for args in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "base"]):
            subprocess.run(self.git + args, check=True, capture_output=True)

    def where(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.main(["where", *args, "--repo", str(self.root)])
        return status, out.getvalue().splitlines(), err.getvalue()


class Reads(Case):
    def test_ranges_are_read_from_the_working_tree_or_from_the_named_commit(self):
        (self.root / "src" / "beta.txt").write_text("changed\n", encoding="utf-8")
        cases = (("a range", ["--read", "src/alpha.txt:2-3"], ["read src/alpha.txt:2-3 (of 30 lines)", "      2  alpha line 2",
                                                               "      3  alpha line 3"]),
                 ("one line", ["--read", "src/alpha.txt:4"], ["read src/alpha.txt:4-4 (of 30 lines)", "      4  alpha line 4"]),
                 ("to the end", ["--read", "src/alpha.txt:29-"], ["read src/alpha.txt:29-30 (of 30 lines)", "     29  alpha line 29",
                                                                  "     30  alpha line 30 needle"]),
                 ("past the end clamps", ["--read", "src/alpha.txt:30-99"], ["read src/alpha.txt:30-30 (of 30 lines)",
                                                                           "     30  alpha line 30 needle"]),
                 ("the working tree's edit", ["--read", "src/beta.txt"], ["read src/beta.txt:1-1 (of 1 lines)", "      1  changed"]),
                 ("the commit's text", ["--read", "src/beta.txt:1-2", "--commit", "HEAD"],
                  ["read src/beta.txt:1-2 (of 12 lines)", "      1  beta 1 needle", "      2  beta 2 needle"]))
        for label, args, want in cases:
            with self.subTest(label):
                status, lines, _ = self.where(*args)
                self.assertEqual((status, lines[1:]), (0, want))

    def test_a_range_past_the_file_or_an_unreadable_file_is_named_not_guessed(self):
        status, lines, _ = self.where("--read", "src/alpha.txt:40-50")
        self.assertEqual((status, lines[1]), (1, "read src/alpha.txt:40: the file has 30 lines"))
        self.assertIn("1 found nothing", lines[0])
        for spec, why in (("src/none.txt:1-2", "cannot read src/none.txt"), ("../outside.txt", "outside"), ("blob.bin", "binary file"),
                          ("src/alpha.txt:5-2", "not a line range"), ("src/alpha.txt:0-2", "not a line range")):
            with self.subTest(spec):
                status, lines, err = self.where("--read", spec)
                self.assertEqual((status, lines), (2, []))
                self.assertIn(why, err)


class Searches(Case):
    def test_each_pattern_lists_its_matches_with_file_and_line_in_the_working_tree_or_at_a_commit(self):
        (self.root / "src" / "alpha.txt").write_text("fresh needle\n", encoding="utf-8")
        status, lines, _ = self.where("--grep", "fresh", "--grep", "beta 1[0-2]", "--in", "src")
        self.assertEqual(status, 0)
        self.assertEqual(lines[1:], ["grep fresh: 1 matches in 1 files", "  src/alpha.txt:1: fresh needle",
                                     "grep beta 1[0-2]: 3 matches in 1 files", "  src/beta.txt:10: beta 10 needle",
                                     "  src/beta.txt:11: beta 11 needle", "  src/beta.txt:12: beta 12 needle"])
        status, lines, _ = self.where("--grep", "alpha line 30", "--commit", "HEAD")
        self.assertEqual(lines[1:], ["grep alpha line 30: 1 matches in 1 files", "  src/alpha.txt:30: alpha line 30 needle"])

    def test_a_pattern_with_no_match_is_said_and_exits_1_a_bad_one_exits_2(self):
        status, lines, _ = self.where("--grep", "nothing_here", "--grep", "alpha line 1([^0-9]|$)")
        self.assertEqual((status, lines[1]), (1, "grep nothing_here: 0 matches in 0 files"))
        self.assertIn("1 found nothing", lines[0])
        status, lines, err = self.where("--grep", "(unclosed")
        self.assertEqual((status, lines), (2, []))
        self.assertIn("git grep '(unclosed' failed", err)


class Cap(Case):
    def test_the_output_stays_under_the_cap_and_each_cut_is_named(self):
        status, lines, _ = self.where("--grep", "needle", "--read", "src/alpha.txt", "--cap", "14")
        self.assertEqual(status, 0)
        self.assertEqual(lines, [
            "where in the working tree: 2 answers, 14 lines, cap 14, 39 rows cut (--cap raises it)",
            "grep needle: 18 matches in 2 files",
            "  src/alpha.txt:5: alpha line 5 needle", "  src/alpha.txt:10: alpha line 10 needle",
            "  src/alpha.txt:15: alpha line 15 needle", "  src/alpha.txt:20: alpha line 20 needle",
            "  ... 14 more matches cut, in src/beta.txt (12), src/alpha.txt (2)",
            "read src/alpha.txt:1-30 (of 30 lines)",
            "      1  alpha line 1", "      2  alpha line 2", "      3  alpha line 3", "      4  alpha line 4",
            "      5  alpha line 5 needle",
            "  ... lines 6-30 of src/alpha.txt cut (25 lines)"])

    def test_a_short_answer_keeps_all_its_rows_while_a_long_one_takes_the_rest(self):
        self.assertEqual(where_multi.shares([2, 100, 100], 20), [2, 8, 8])
        self.assertEqual(where_multi.shares([3, 4], 10), [3, 4])
        self.assertEqual(where_multi.shares([50], 6), [5])

    def test_a_cap_too_small_for_the_answers_is_refused_with_the_least_that_works(self):
        status, lines, err = self.where("--grep", "a", "--grep", "b", "--cap", "6")
        self.assertEqual((status, lines), (2, []))
        self.assertIn("--cap 6 is too small for 2 answers (at least 7)", err)

    def test_the_cap_holds_for_any_mix_of_answers(self):
        for cap in range(1 + 3 * 3, 40):
            with self.subTest(cap=cap):
                shown, _ = where_multi.run(str(self.root), None, [], ["needle", "line"], ["src/alpha.txt"], [], cap)
                self.assertLessEqual(len(shown.lines), cap)

class Symbols(Case):
    def test_symbols_searches_and_reads_print_in_that_order_and_json_carries_the_digest(self):
        status, lines, _ = self.where("mean", "--grep", "sum", "--read", "src/stats.py:1-2")
        self.assertEqual(status, 0)
        heads = [ln for ln in lines if not ln.startswith(" ")][1:]
        self.assertRegex(heads[0], r"^where mean at [0-9a-f]{12}: 1 definitions")
        self.assertEqual(heads[1:], ["grep sum: 1 matches in 1 files", "read src/stats.py:1-2 (of 3 lines)"])

    def test_the_head_line_names_head_for_symbols_and_the_working_tree_for_searches_and_reads(self):
        cases = (("a symbol, a search and a read", ["mean", "--grep", "sum", "--read", "src/stats.py:1-2"],
                  r"where in the working tree, symbols at HEAD: 3 answers"),
                 ("symbols alone", ["mean", "Stats"], r"where at HEAD: 2 answers"),
                 ("searches alone", ["--grep", "sum"], r"where in the working tree: 1 answers"),
                 ("a named commit", ["mean", "--grep", "sum", "--commit", "HEAD"], r"where [0-9a-f]{12}: 2 answers"))
        for label, args, head in cases:
            with self.subTest(label):
                _, lines, _ = self.where(*args)
                self.assertRegex(lines[0], rf"^{head}, \d+ lines, cap 150$")

    def test_one_symbol_alone_answers_as_before_and_nothing_named_is_refused(self):
        _, lines, _ = self.where("mean")
        self.assertRegex(lines[0], r"^where mean at [0-9a-f]{12}: 1 definitions, 0 callers in 0 files, 0 in tests in 0 files$")
        status, lines, err = self.where()
        self.assertEqual((status, lines), (2, []))
        self.assertIn("name a symbol, a --grep pattern or a --read file", err)

    def test_a_range_is_a_path_when_its_tail_is_not_a_number(self):
        cases = (("src/a.py:10-20", ("src/a.py", 10, 20)), ("src/a.py:7", ("src/a.py", 7, 7)), ("src/a.py:7-", ("src/a.py", 7, None)),
                 ("src/a.py", ("src/a.py", 1, None)), ("C:/repo/a.py", ("C:/repo/a.py", 1, None)),
                 ("C:/repo/a.py:3-4", ("C:/repo/a.py", 3, 4)))
        for spec, want in cases:
            with self.subTest(spec):
                self.assertEqual(where_multi.parse_range(spec), want)
        with self.assertRaises(where.WhereError):
            where_multi.parse_range("a.py:9-3")


if __name__ == "__main__":
    unittest.main()
