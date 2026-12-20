"""Tests of the Fortieth Measurement's F2 and F3 claim checks and its replay's task match."""

import clean_env  # noqa: F401  # isort: skip
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval_harness import claim_checks, m40_replay  # noqa: E402

HEADER = "int open_store(const char *path);\n"
BODY = "int open_store(const char *path)\n{\n    return  fchmod(path,\n        0600);\n}\n"
DIFF = ("diff --git a/a.c b/a.c\n--- a/a.c\n+++ b/a.c\n@@ -1,3 +1,2 @@\n"
        "-    old_call(x,\n-        y);\n+    new_call(x);\n context();\n")


class QuotedSpans(unittest.TestCase):
    def test_spans(self):
        cases = [
            ("calls `fchmod(path, 0600)` here", ["fchmod(path, 0600)"]),
            ("says \"the store is gone\" twice", ["the store is gone"]),
            ("says “the store is gone”", ["the store is gone"]),
            ("short `a  b c d e f g` and `abcdefg`", []),
            ("`open_store(...)` and `first_part ... second_part`",
             ["open_store(", "first_part", "second_part"]),
        ]
        for claim, want in cases:
            with self.subTest(claim=claim):
                self.assertEqual(claim_checks.quoted_spans(claim), want)


class UnfoundQuotes(unittest.TestCase):
    def test_found_where(self):
        given = {"a.c": BODY}
        cases = [
            ("calls `fchmod(path, 0600);` across lines", []),
            ("the removed `old_call(x, y);` call", []),
            ("quotes \"the store is missing\" here", ["the store is missing"]),
            ("quotes `context();` only from the diff's context", ["context();"]),
        ]
        for claim, want in cases:
            with self.subTest(claim=claim):
                self.assertEqual(claim_checks.unfound_quotes(claim, given, DIFF), want)


class UnreadNames(unittest.TestCase):
    def test_names(self):
        main = {"main.c": "int main(void) { return open_store(0); }\n"}
        cases = [
            ("open_store refuses a read-only path", main, {"b.c": BODY}, {"open_store"}),
            ("`open_store` refuses a read-only path", main, {"b.c": BODY}, {"open_store"}),
            ("open_store refuses a read-only path", {**main, "a.h": HEADER}, {"b.c": BODY},
             set()),
            ("open_store refuses a read-only path", {**main, "b.c": BODY}, {"b.c": BODY},
             set()),
            ("calls fchmod with the wrong mode", main, {"b.c": BODY}, set()),
            ("missing_name is never set", main, {"b.c": BODY}, set()),
        ]
        for claim, given, elsewhere, want in cases:
            with self.subTest(claim=claim, given=sorted(given)):
                self.assertEqual(claim_checks.unread_names(claim, given, elsewhere), want)


class TaskFor(unittest.TestCase):
    def test_match_by_head_and_claim(self):
        item = {"item": {"claim": "the  claim\ntext"}}
        tasks = [{"task_id": "t1", "commit": "bbbb" * 10, "attempts": [{"outcomes": [item]}]},
                 {"task_id": "t2", "commit": "aaaa" * 10, "attempts": [{"outcomes": [item]}]}]
        finding = {"head": "aaaa" * 10, "claim": "the claim text"}
        self.assertEqual(m40_replay.task_for(finding, tasks)["task_id"], "t2")
        self.assertIsNone(m40_replay.task_for({**finding, "claim": "other"}, tasks))


if __name__ == "__main__":
    unittest.main()
