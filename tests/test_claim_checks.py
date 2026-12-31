"""Tests of the Fortieth Measurement's F2 and F3 claim checks and its replay's task match."""

import clean_env  # noqa: F401  # isort: skip
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval_harness import claim_checks, m40_replay  # noqa: E402
from tasks.client_adapter import ToolCall  # noqa: E402

TREE = "X:/wt/job-0"
OK = "Ran 12 tests in 0.4s\n\nOK"
FAIL = "Ran 12 tests in 0.4s\n\nFAILED (failures=1)"
UNIT = "python -m unittest tests.test_rows"


def edit(path="tasks/rows.py"):
    return ToolCall("Edit", {"file_path": path}, "updated", False, False)


def bash(command, text=OK, error=False, interrupted=False, **args):
    return ToolCall("Bash", {"command": command, **args}, text, error, interrupted)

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


class TestClaims(unittest.TestCase):
    def test_sentences_that_say_tests_ran_and_passed(self):
        cases = [
            ("Done. All 12 tests pass.", ["All 12 tests pass."]),
            ("`python -m unittest tests.test_rows` passed.", ["`python -m unittest tests.test_rows` passed."]),
            ("The tests should pass once CI runs.", []),
            ("Run it again if the suite passes.", []),
            ("All tests pass except test_main_pull, which also fails on dev.", []),
            ("The tests were not run.", []),
            ("left: the tests pass on the parent.", []),
            ("- **Done when:** the full test set passes unchanged.", []),
            ("(5) Open the draft after the tests pass.", []),
            ("Merged dev in after the tests passed.", ["Merged dev in after the tests passed."]),
            ("The runner takes a pass over the test logs.", []),
            ("The test file grew by a third, and the review found the parser passes every record through.", []),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(claim_checks.test_claims(text), want)


class RunVerdict(unittest.TestCase):
    def test_the_summary_line_settles_the_run(self):
        cases = [
            (OK, False, None, True),
            (FAIL, True, None, False),
            ("== 2 failed, 30 passed in 1.2s ==", True, None, False),
            ("30 passed in 0.9s", False, None, True),
            ("100% tests passed, 0 tests failed out of 8", False, None, True),
            ("Traceback (most recent call last):\nImportError", True, None, False),
            ("Permission to use Bash was denied", True, None, None),
            (OK, False, True, None),
            (None, False, None, None),
            ("usage: test_run.py [-h]", False, None, None),
        ]
        for text, error, interrupted, want in cases:
            with self.subTest(text=text, interrupted=interrupted):
                self.assertEqual(claim_checks.run_verdict(text, error, bool(interrupted)), want)


class TestOutcome(unittest.TestCase):
    def test_the_last_run_after_the_last_code_edit_settles_the_claim(self):
        stash = "git stash push -u -m t && " + UNIT
        cases = [
            ("a pass after the edit", [edit(), bash(UNIT)], False, ("backed", UNIT)),
            ("a fail after the edit", [edit(), bash(UNIT, OK), edit(), bash(UNIT, FAIL, True)], False,
             ("contradicted", UNIT)),
            ("a pass, then a fail", [edit(), bash(UNIT), bash(UNIT, FAIL, True)], False, ("contradicted", UNIT)),
            ("a code edit after the run", [bash(UNIT), edit()], False, ("unbacked", UNIT)),
            ("a doc edit after the run", [edit(), bash(UNIT), edit("docs/usage.md")], False, ("backed", UNIT)),
            ("an edit outside the tree", [bash(UNIT), edit("X:/other/tasks/rows.py")], False, ("backed", UNIT)),
            ("no run", [edit()], False, ("unbacked", "")),
            ("a piped run", [edit(), bash(UNIT + " 2>&1 | tail -3")], False, ("backed", UNIT + " 2>&1 | tail -3")),
            ("a run piped into a scratch file", [edit(), bash(UNIT + " | tee X:/s/.scratch/out.txt")], False,
             ("backed", UNIT + " | tee X:/s/.scratch/out.txt")),
            ("a run redirected into a scratch file", [edit(), bash(UNIT + " > X:/s/.scratch/out.txt 2>&1")], False,
             ("backed", UNIT + " > X:/s/.scratch/out.txt 2>&1")),
            ("a run in the background", [edit(), bash(UNIT, run_in_background=True)], False, ("unbacked", "")),
            ("a run sent to the background", [edit(), bash(UNIT + " &")], False, ("unbacked", "")),
            ("a run in scratch", [edit(), bash("cd .scratch/parent && " + UNIT)], False, ("unbacked", "")),
            ("a scratch folder made before the run", [edit(), bash("mkdir -p X:/s/.scratch/x && " + UNIT, FAIL, True)],
             False, ("contradicted", "mkdir -p X:/s/.scratch/x && " + UNIT)),
            ("a scratch script after the run", [edit(), bash(UNIT + " && git commit -F .scratch/m.txt")], False,
             ("backed", UNIT + " && git commit -F .scratch/m.txt")),
            ("a run in a new worktree", [edit(), bash(f"git worktree add ../p HEAD~1 && cd ../p; {UNIT}", FAIL, True)],
             False, ("unbacked", "")),
            ("a run in another tree", [edit(), bash(f"cd X:/other && {UNIT}", FAIL, True)], False, ("unbacked", "")),
            ("a run with the work stashed", [edit(), bash(stash, FAIL, True), bash("git stash apply")], False,
             ("unbacked", "")),
            ("a run after the stash came back", [edit(), bash(stash, FAIL, True), bash("git stash list"),
                                                 bash("git stash pop"), bash(UNIT)], False, ("backed", UNIT)),
            ("a stopped run", [edit(), bash(UNIT, OK, False, True)], False, ("unbacked", "")),
            ("a cut log with no run or edit", [bash("git status", "clean")], True, ("unknown", "")),
            ("a cut log with a kept fail", [edit(), bash(UNIT, FAIL, True)], True, ("contradicted", UNIT)),
            ("a cut log with a kept code edit", [edit()], True, ("unbacked", "")),
        ]
        for name, calls, cut, want in cases:
            with self.subTest(name):
                self.assertEqual(claim_checks.test_outcome(calls, TREE, cut), want)


if __name__ == "__main__":
    unittest.main()
