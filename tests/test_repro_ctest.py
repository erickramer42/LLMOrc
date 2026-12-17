"""Tests of reading one named case's result from a ctest log (ADR-0105): its own line, the failure list, a sibling's failure, an absent case."""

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
                ("passes beside failing siblings", SIBLING_FAILS, "Suite.Named", "passed"),
                ("a longer name is another case", SIBLING_FAILS, "Suite.Named2", "failed"),
                ("a timeout fails", SIBLING_FAILS, "Suite.Slow", "failed"),
                ("not in the log", SIBLING_FAILS, "Suite.Other", "absent"),
                ("a prefix of a name is not it", SIBLING_FAILS, "Suite", "absent"),
                ("only the failure list names it", CUT, "Suite.Crash", "failed"),
                ("the list says nothing of a passing one", CUT, "Suite.Named", "absent"),
                ("an exception fails", "1/1 Test #1: A.b ...***Exception: SegFault  0.10 sec\n", "A.b", "failed"),
                ("not run fails", "1/1 Test #1: A.b ...***Not Run   0.00 sec\n", "A.b", "failed"),
                ("no tests", "No tests were found!!!\n", "A.b", "absent"),
                ("empty", "", "A.b", "absent")):
            with self.subTest(name):
                self.assertEqual(repro_ctest.case_result(log, case), want)


if __name__ == "__main__":
    unittest.main()
