"""The agent tools' pytest digest on synthetic pytest output, alone and in a CI log."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import pytest_log  # noqa: E402

OUTPUT = [
    "============================= test session starts ==============================",
    "platform linux -- Python 3.12.3, pytest-8.3.4, pluggy-1.5.0",
    "collected 6 items",
    "",
    "tests/test_stats.py .FE.                                                 [ 66%]",
    "tests/test_cli.py F.                                                     [100%]",
    "",
    "==================================== ERRORS ====================================",
    "_____________________ ERROR at setup of test_reads_a_file ______________________",
    "",
    "    @pytest.fixture",
    "    def numbers(tmp_path):",
    ">       raise OSError(\"no disk\")",
    "E       OSError: no disk",
    "",
    "/home/runner/work/toy/toy/tests/conftest.py:9: OSError",
    "=================================== FAILURES ===================================",
    "____________________________ test_mean_of_one[2] _____________________________",
    "",
    "value = 2",
    "",
    "    def test_mean_of_one(value):",
    ">       assert mean([value]) == value + 1",
    "E       assert 2 == 3",
    "E        +  where 2 = mean([2])",
    "",
    "/home/runner/work/toy/toy/tests/test_stats.py:14: AssertionError",
    "----------------------------- Captured stdout call -----------------------------",
    "tests/test_stats.py:99: not a location",
    "_____________________________ MainTests.test_usage _____________________________",
    "",
    "self = <test_cli.MainTests testMethod=test_usage>",
    "",
    "    def test_usage(self):",
    ">       self.assertEqual(main([\"x\"]), 2)",
    "E       AssertionError: 1 != 2",
    "",
    "tests/test_cli.py:21: AssertionError",
    "=========================== short test summary info ============================",
    "FAILED tests/test_stats.py::test_mean_of_one[2] - assert 2 == 3",
    "FAILED tests/test_cli.py::MainTests::test_usage - AssertionError: 1 != 2",
    "ERROR tests/test_stats.py::test_reads_a_file - OSError: no disk",
    "=============== 2 failed, 3 passed, 1 error in 0.42s (0:00:00) ================",
]
QUIET = ["FAILED tests/test_cli.py::test_main - SystemExit: 1", "1 failed, 4 passed in 0.31s"]


def digest(argv_head, text):
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "ci.log"
        log.write_text(text, encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv_head + [str(log)])
    return code, out.getvalue().splitlines(), err.getvalue()


class PytestLogTest(unittest.TestCase):

    def test_blocks_are_named_by_node_id_with_location_and_e_lines(self):
        runs = pytest_log.parse(OUTPUT)
        self.assertEqual(len(runs), 1)
        self.assertEqual(pytest_log.describe(runs, 15), [
            "pytest run: 2 failed, 3 passed, 1 error in 0.42s",
            "ERROR tests/test_stats.py::test_reads_a_file (at setup)",
            "  tests/conftest.py:9: OSError: no disk",
            "FAIL tests/test_stats.py::test_mean_of_one[2]",
            "  tests/test_stats.py:14: assert 2 == 3",
            "    +  where 2 = mean([2])",
            "FAIL tests/test_cli.py::MainTests::test_usage",
            "  tests/test_cli.py:21: AssertionError: 1 != 2",
        ])

    def test_summary_lines_alone_count_and_a_clean_run_passes(self):
        cases = ((QUIET, True, ["pytest run: 1 failed, 4 passed in 0.31s",
                                "FAIL tests/test_cli.py::test_main", "  SystemExit: 1"]),
                 (["===== 5 passed, 1 warning in 0.03s ====="], False,
                  ["pytest run: 5 passed, 1 warning in 0.03s"]),
                 (["FAILED tests_mcp/test_web.py::StaleDashboardTests::test_a_build_older_than_its_sources_is_named",
                   "1 failed, 96 passed, 9 skipped, 3 warnings, 3 subtests passed in 110.57s (0:01:50)"], True,
                  ["pytest run: 1 failed, 96 passed, 9 skipped, 3 warnings, 3 subtests passed in 110.57s",
                   "FAIL tests_mcp/test_web.py::StaleDashboardTests::test_a_build_older_than_its_sources_is_named"]),
                 (OUTPUT[:-1], True, None),
                 (["Ran 3 tests in 0.2s", "FAILED (failures=1)"], False, []))
        for lines, failed, described in cases:
            with self.subTest(lines[-1]):
                runs = pytest_log.parse(lines)
                self.assertEqual(pytest_log.failed(runs), failed)
                if described is not None:
                    self.assertEqual(pytest_log.describe(runs, 15), described)
        cut = pytest_log.describe(pytest_log.parse(OUTPUT[:-1]), 1)
        self.assertEqual((cut[0], cut[-1]), ("pytest run: totals not in the log", "... 2 more failed"))


class PytestCliTest(unittest.TestCase):

    def test_tests_reads_pytest_and_unittest_and_refuses_an_empty_log(self):
        text = "\n".join(OUTPUT + ["Ran 3 tests in 0.2s", "", "OK"])
        code, lines, _ = digest(["tests"], text)
        self.assertEqual(code, 1)
        self.assertRegex(lines[0], r"^tests ci\.log \(\d+ KB\): 1 Python unittest runs, 1 pytest runs$")
        self.assertIn("FAIL tests/test_cli.py::MainTests::test_usage", lines)
        self.assertEqual(digest(["tests"], "4 passed in 0.31s\n")[0], 0)
        code, _, err = digest(["tests"], "building...\ndone\n")
        self.assertEqual(code, 2)
        self.assertRegex(err, r"^no pytest, unittest or ctest results in ci\.log: a build log reads with "
                              r"agent_tools build \S+ci\.log\n$")

    def test_tests_reads_a_ctest_log_as_ctest_does(self):
        text = "\n".join([
            "1/2 Test #1: a.one ............................   Passed    0.01 sec",
            "2/2 Test #2: a.two ............................***Failed    0.02 sec",
            "", "50% tests passed, 1 tests failed out of 2"])
        code, lines, _ = digest(["tests"], text)
        self.assertEqual((code, lines), digest(["ctest", "--no-stale"], text)[:2])
        self.assertEqual(code, 1)
        self.assertTrue(lines[0].startswith("ctest ci.log"))

    def test_ctest_and_build_digest_pytest_runs(self):
        code, lines, _ = digest(["ctest", "--no-stale"], "\n".join(QUIET))
        self.assertEqual((code, lines[0]), (1, "log ci.log (0 KB): no ctest results, 1 pytest runs"))
        code, lines, _ = digest(["build"], "\n".join(QUIET))
        self.assertEqual(code, 1)
        self.assertIn("FAIL tests/test_cli.py::test_main", lines)


if __name__ == "__main__":
    unittest.main()
