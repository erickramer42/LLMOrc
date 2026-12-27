"""Tests of a blocker's anchor (llmorch/anchor.py): the hunk the judge stores, its shape check, and the region it holds at a later head."""

import clean_env  # noqa: F401  # isort: skip
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from llmorch import anchor  # noqa: E402

HEAD = "b" * 40
DIFF = ("diff --git a/a.cpp b/a.cpp\n--- a/a.cpp\n+++ b/a.cpp\n"
        "@@ -1,3 +1,3 @@\n int a = 0;\n-int b = 1;\n+int b = 2;\n int c = 3;\n"
        "@@ -20,2 +20,3 @@ void f()\n int d = 4;\n+int e = 5;\n+--x;\n int g = 6;\n"
        "diff --git a/b.cpp b/b.cpp\n--- a/b.cpp\n+++ b/b.cpp\n@@ -1 +1,2 @@\n int c = 3;\n+int h = 7;\n")


class FindTests(unittest.TestCase):

    def test_the_anchor_is_the_one_hunk_whose_side_holds_the_quote(self):
        self.assertEqual(anchor.find(DIFF, "a.cpp", "int e = 5;\n--x;", HEAD),
                         {"file": "a.cpp", "side": "new", "hunk": [20, 2, 20, 3], "lines": [21, 22], "head": HEAD})
        self.assertEqual(anchor.find(DIFF, "a.cpp", "int  b = 2;", HEAD)["lines"], [2, 2])

    def test_a_removed_line_anchors_on_the_old_side(self):
        got = anchor.find(DIFF, "a.cpp", "int b = 1;", HEAD)
        self.assertEqual((got["side"], got["hunk"], got["lines"]), ("old", [1, 3, 1, 3], [2, 2]))

    def test_a_quote_in_no_hunk_or_in_two_has_no_anchor(self):
        self.assertIsNone(anchor.find(DIFF, "a.cpp", "int z = 9;", HEAD))
        self.assertIsNone(anchor.find(DIFF, "a.cpp", "int", HEAD))
        self.assertIsNone(anchor.find(DIFF, "c.cpp", "int a = 0;", HEAD))
        self.assertEqual(anchor.find(DIFF, "b.cpp", "int c = 3;", HEAD)["file"], "b.cpp")

    def test_a_stored_anchor_is_read_only_in_find_s_shape(self):
        mark = anchor.find(DIFF, "a.cpp", "int e = 5;", HEAD)
        self.assertTrue(anchor.readable(mark))
        for bad in (None, {}, {**mark, "side": "both"}, {**mark, "hunk": [20, 2, 20]}, {**mark, "lines": [True, 2]},
                    {**mark, "head": " "}, {k: v for k, v in mark.items() if k != "head"}, [mark]):
            with self.subTest(bad=bad):
                self.assertFalse(anchor.readable(bad))

    def test_the_hunk_span_at_a_head_holds_the_line(self):
        self.assertEqual(anchor.hunk_span(DIFF, "a.cpp", 21), (20, 22))
        self.assertIsNone(anchor.hunk_span(DIFF, "a.cpp", 10))


class CarryTests(unittest.TestCase):

    @staticmethod
    def diff(*hunks: str) -> str:
        return "diff --git a/a.cpp b/a.cpp\n--- a/a.cpp\n+++ b/a.cpp\n" + "".join(hunks)

    def test_a_region_no_hunk_touches_has_not_changed(self):
        self.assertIsNone(anchor.carry(self.diff("@@ -2,0 +3,2 @@\n+x\n+y\n"), "a.cpp", (10, 14)))
        self.assertIsNone(anchor.carry(self.diff("@@ -20 +20 @@\n-x\n+y\n"), "a.cpp", (10, 14)))

    def test_a_changed_region_moves_with_the_lines_above_it_and_takes_the_added_lines(self):
        got = anchor.carry(self.diff("@@ -2,0 +3,2 @@\n+x\n+y\n", "@@ -12 +14,2 @@\n-a\n+b\n+c\n"), "a.cpp", (10, 14))
        self.assertEqual(got, set(range(12, 18)))
        self.assertEqual(anchor.carry(self.diff("@@ -14,0 +15 @@\n+z\n"), "a.cpp", (10, 14)), set(range(10, 16)))

    def test_a_region_removed_whole_holds_no_line(self):
        self.assertEqual(anchor.carry(self.diff("@@ -9,7 +8,0 @@\n" + "-x\n" * 7), "a.cpp", (10, 14)), set())


if __name__ == "__main__":
    unittest.main()
