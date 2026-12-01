"""The agent tools' Python unittest digest, and the GitHub Actions log
prefixes it reads through: on a synthetic log shaped like `gh run view
--log-failed` output of this repo's CI. No model, no network.
"""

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
from agent_tools import unittest_log  # noqa: E402
from agent_tools.logtext import clean_lines  # noqa: E402

RULE, DASH = "=" * 70, "-" * 70
OUTPUT = [
    "test_ok (test_a.T.test_ok) ... ok",
    "test_401 (test_http.AuthTests.test_401) ... FAIL",
    "", RULE,
    "FAIL: test_401 (test_http.AuthTests.test_401)", DASH,
    "Traceback (most recent call last):",
    '  File "/home/runner/work/Repo/Repo/tests_mcp/test_http.py", line 137, in test_401',
    '    self.assertEqual([e["status"] for e in refused], [401, 401, 401])',
    "AssertionError: Lists differ: [401, 401] != [401, 401, 401]",
    "", "Second list contains 1 additional elements.", "",
    RULE,
    "ERROR: setUpClass (test_b.Slow)", DASH,
    "Traceback (most recent call last):",
    '  File "/home/runner/work/Repo/Repo/tests/test_b.py", line 12, in setUpClass',
    "    cls.db = open_db()",
    '  File "/home/runner/work/Repo/Repo/store.py", line 40, in open_db',
    "    raise OSError(path)",
    "OSError: /tmp/x", "", DASH,
    "Ran 49 tests in 14.063s", "", "FAILED (failures=1, errors=1)",
    "##[error]Process completed with exit code 1.",
]


def gh_log(lines, job="mcp-server (3.11)", step="MCP server tests"):
    """Lines as gh run view --log prints them: job, step, timestamp; the
    step's first line with a byte order mark, the escape character as ^[."""
    out = [f"{job}\t{step}\t﻿2026-12-01T03:08:52.2321801Z ##[group]Run python -m unittest",
           f"{job}\t{step}\t2026-12-01T03:08:52.2322156Z ^[[36;1mpython -m unittest^[[0m"]
    out += [f"{job}\t{step}\t2026-12-01T03:09:06.9126062Z {x}" for x in lines]
    return "\n".join(out)


class UnittestLogTest(unittest.TestCase):

    def test_a_gh_log_with_a_byte_order_mark_and_caret_escapes_is_cleaned(self):
        lines = clean_lines(gh_log(["Ran 1 test in 0.1s", "OK"]))
        self.assertEqual(lines[:2], ["Run python -m unittest", "python -m unittest"])

    def test_failures_give_the_last_frame_and_the_exception(self):
        runs = unittest_log.parse(clean_lines(gh_log(OUTPUT)))
        self.assertEqual(len(runs), 1)
        run = runs[0]
        self.assertEqual((run.ran, run.secs, run.verdict),
                         (49, 14.063, "FAILED (failures=1, errors=1)"))
        self.assertEqual([(f.kind, f.test) for f in run.failures],
                         [("FAIL", "test_http.AuthTests.test_401"),
                          ("ERROR", "test_b.Slow")])
        self.assertEqual(unittest_log.first_error(run.failures[0].body),
                         ["tests_mcp/test_http.py:137: AssertionError: Lists differ: "
                          "[401, 401] != [401, 401, 401]"])
        self.assertEqual(unittest_log.first_error(run.failures[1].body),
                         ["store.py:40: OSError: /tmp/x"])

    def test_runs_are_kept_apart_and_a_clean_run_is_not_a_failure(self):
        runs = unittest_log.parse(["Ran 3 tests in 0.2s", "", "OK", *OUTPUT])
        self.assertEqual([r.verdict for r in runs], ["OK", "FAILED (failures=1, errors=1)"])
        self.assertFalse(unittest_log.failed(runs[:1]))
        self.assertTrue(unittest_log.failed(runs))

    def test_a_subtest_keeps_its_parameters_and_a_cut_log_its_failures(self):
        runs = unittest_log.parse([RULE, "FAIL: test_x (m.T.test_x) (i=2)", DASH,
                                   "AssertionError: 1 != 2"])
        self.assertEqual(runs[0].failures[0].test, "m.T.test_x (i=2)")
        self.assertEqual(runs[0].verdict, "no totals in the log")
        self.assertTrue(unittest_log.failed(runs))


class UnittestCliTest(unittest.TestCase):

    def digest(self, command, text):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "ci.log"
            log.write_text(text, encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.main([command, str(log)] + (["--no-stale"] if command == "ctest"
                                                       else []))
        return code, out.getvalue().splitlines()

    def test_ctest_and_build_read_a_unittest_log(self):
        for command in ("ctest", "build"):
            code, lines = self.digest(command, gh_log(OUTPUT))
            self.assertEqual(code, 1, command)
            self.assertIn("unittest run: 49 tests, 14.063 s, FAILED (failures=1, errors=1)",
                          lines)
            self.assertIn("FAIL test_http.AuthTests.test_401", lines)
        self.assertTrue(lines[0].startswith("build ci.log"))

    def test_a_python_test_under_ctest_is_digested_once(self):
        ctest = ["Test project B", "      Start  1: PythonTest.cli",
                 " 1/1 Test  #1: PythonTest.cli ....................***Failed    2.10 sec",
                 *OUTPUT, "", "0% tests passed, 1 tests failed out of 1",
                 "Total Test time (real) =   2.20 sec"]
        code, lines = self.digest("ctest", "\n".join(ctest))
        self.assertEqual(code, 1)
        self.assertEqual(lines[1], "Failed #1 PythonTest.cli, 2.1 s")
        self.assertFalse([x for x in lines if x.startswith("unittest run")], lines)
        code, lines = self.digest("ctest", "\n".join(ctest + ["Ran 3 tests in 0.2s", "OK"]))
        self.assertEqual([x for x in lines if x.startswith("unittest run")],
                         ["unittest run: 3 tests, 0.2 s, OK"])

    def test_a_passing_unittest_log_exits_zero(self):
        code, lines = self.digest("ctest", gh_log(["Ran 3 tests in 0.2s", "", "OK"]))
        self.assertEqual(code, 0)
        self.assertEqual(lines[0], "log ci.log (0 KB): no ctest results, 1 Python unittest runs")


if __name__ == "__main__":
    unittest.main()
