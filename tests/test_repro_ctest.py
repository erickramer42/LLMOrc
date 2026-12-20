"""Tests of reading one named case's result from a ctest log (ADR-0105): its own line, the failure list, a sibling's failure, an absent case."""

import clean_env  # noqa: F401  # isort: skip
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import repro_ctest  # noqa: E402

SIBLING_FAILS = """\
      Start 1: Suite.Named
1/3 Test #1: Suite.Named ......................   Passed    0.01 sec
      Start 2: Suite.Named2
2/3 Test #2: Suite.Named2 .....................***Failed    0.02 sec
      Start 3: Suite.Slow
3/3 Test #3: Suite.Slow .......................***Timeout 300.01 sec

The following tests FAILED:
\t  2 - Suite.Named2 (Failed)
\t  3 - Suite.Slow (Timeout)
Errors while running CTest
"""
CUT = "Suite.Named2 (Failed)\n\nThe following tests FAILED:\n\t  2 - Suite.Named2 (Failed)\n\t  4 - Suite.Crash (SEGFAULT)\n"


class CaseResultTests(unittest.TestCase):

    def test_a_case_is_read_from_its_own_result_and_a_sibling_says_nothing_about_it(self):
        for name, log, case, want in (
                ("passes beside failing siblings", SIBLING_FAILS, "Suite.Named", ("passed", "Passed")),
                ("a longer name is another case", SIBLING_FAILS, "Suite.Named2", ("failed", "Failed")),
                ("a timeout is not a failure", SIBLING_FAILS, "Suite.Slow", ("timeout", "Timeout")),
                ("not in the log", SIBLING_FAILS, "Suite.Other", ("absent", "")),
                ("a prefix of a name is not it", SIBLING_FAILS, "Suite", ("absent", "")),
                ("only the failure list names it", CUT, "Suite.Crash", ("failed", "SEGFAULT")),
                ("the list says nothing of a passing one", CUT, "Suite.Named", ("absent", "")),
                ("the list's timeout", "\t  5 - A.slow (Timeout)\n", "A.slow", ("timeout", "Timeout")),
                ("the list's not run", "\t  5 - A.gone (Not Run)\n", "A.gone", ("unrunnable", "Not Run")),
                ("no tests", "No tests were found!!!\n", "A.b", ("absent", "")),
                ("empty", "", "A.b", ("absent", ""))):
            with self.subTest(name):
                self.assertEqual(repro_ctest.case_result(log, case), want)

    def test_each_word_ctest_prints_maps_to_one_result_and_only_a_failure_or_a_crash_fails(self):
        for word, want in (("Passed", "passed"), ("Failed", "failed"), ("Failed  - Required regular expression not found", "failed"),
                           ("Exception: SegFault", "failed"), ("Exception: Child aborted", "failed"), ("SEGFAULT", "failed"),
                           ("Subprocess aborted", "failed"), ("Timeout", "timeout"), ("Not Run", "unrunnable"),
                           ("Not Run (Disabled)", "unrunnable"), ("Disabled", "unrunnable"), ("Skipped", "unrunnable"),
                           ("Interrupt", "unrunnable"), ("Something New", "unrunnable"), ("", "unrunnable")):
            with self.subTest(word):
                self.assertEqual(repro_ctest.word_result(word), want)
                stars = "" if word == "Passed" else "***"
                line = f"1/1 Test #1: A.b ......{stars}{word}   0.10 sec\n"
                if word:
                    self.assertEqual(repro_ctest.case_result(line, "A.b")[0], want)


if __name__ == "__main__":
    unittest.main()
