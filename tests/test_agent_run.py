"""agent_tools run on small local commands that replay recorded logs."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import runlog  # noqa: E402

REMOTE = REPO_ROOT / "docs" / "fixtures" / "agent_run_remote"
REPLAY = ("import sys; sys.stdout.buffer.write(open(sys.argv[1], 'rb').read()); "
          "sys.exit(int(sys.argv[2]))")

CTEST = """\
Test project /nonexistent/build
      Start  1: Suite.Passes
 1/2 Test  #1: Suite.Passes .......................   Passed    0.10 sec
      Start  2: CoreTest.OnTime
 2/2 Test  #2: CoreTest.OnTime ....................***Failed    4.78 sec
[ RUN      ] CoreTest.OnTime
\\tests\\test_clock.cpp(81): error: Value of: on_time(got)
  Actual: false
[  FAILED  ] CoreTest.OnTime (4221 ms)

50% tests passed, 1 tests failed out of 2

Total Test time (real) =   4.90 sec

The following tests FAILED:
\t  2 - CoreTest.OnTime (Failed)
Errors while running CTest
"""

BUILD = """\
[1/9] Building CXX object core\\a.cpp.obj
FAILED: core/CMakeFiles/core.dir/a.cpp.obj
cl.exe /nologo ... /c E:\\src\\core\\a.cpp
E:\\src\\core\\include\\x.h(12): error C2065: 'n': undeclared identifier
ninja: build stopped: subcommand failed.
"""

UNITTEST_FAILED = """\
test_401 (test_http.AuthTests.test_401) ... FAIL

======================================================================
FAIL: test_401 (test_http.AuthTests.test_401)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/w/tests/test_http.py", line 137, in test_401
    self.assertEqual(codes, [401, 401])
AssertionError: Lists differ: [401] != [401, 401]

----------------------------------------------------------------------
Ran 1 test in 0.010s

FAILED (failures=1)
"""

PYTEST_PASSED = "tests/test_cli.py ....    [100%]\n\n4 passed in 0.31s\n"


def ctest_failing(count: int) -> str:
    rows = []
    for n in range(1, count + 1):
        rows += [f"      Start {n}: Suite.Case{n}",
                 f"{n}/{count} Test #{n}: Suite.Case{n} ........***Failed    0.10 sec",
                 f"\\tests\\test_case.cpp({n}): error: Value of: case_{n}_holds()",
                 f"[  FAILED  ] Suite.Case{n} (1 ms)"]
    rows.append(f"0% tests passed, {count} tests failed out of {count}")
    return "\n".join(rows) + "\n"


class RunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            status = cli.main(list(argv))
        return status, out.getvalue().splitlines()

    def replay(self, text: str | bytes, code: int, *options):
        recorded = self.dir / "recorded.txt"
        recorded.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        log = self.dir / "run.log"
        status, out = self.cli("run", "--log", str(log), *options, "--", sys.executable, "-c",
                               REPLAY, str(recorded), str(code))
        return status, out, log

    def test_each_log_gets_the_digest_that_fits_it_and_the_status_counts_both(self):
        cases = [
            (CTEST, 8, 1, "ctest run.log", "CoreTest.OnTime"),
            (BUILD, 1, 1, "build run.log", "C2065"),
            (UNITTEST_FAILED, 0, 1, "unittest run: 1 tests", "test_401"),
            (PYTEST_PASSED, 0, 0, "tests run.log", "4 passed"),
            ("linking done\nsomething odd\n", 3, 1, "no build errors or test results",
             "something odd"),
        ]
        for text, code, status, digest, detail in cases:
            with self.subTest(digest=digest):
                got, out, log = self.replay(text, code)
                self.assertEqual(got, status, out)
                self.assertTrue(out[0].startswith(f"run: exit {code} after "), out[0])
                self.assertEqual(out[1].split(" (")[0], f"log: {log}")
                self.assertTrue(any(line.startswith(digest) for line in out[2:]), out)
                self.assertIn(detail, "\n".join(out[2:]))
                self.assertEqual(log.read_bytes(), text.encode("utf-8"))

    def test_a_remote_log_through_a_terminal_digests_as_on_the_host(self):
        for name, code, where in (("ctest", 8, "fails.cpp:3: Failure"),
                                  ("ninja", 1, "passes.cpp:1: ")):
            with self.subTest(log=name):
                digests = []
                for form in ("host", "pty"):
                    raw = (REMOTE / f"{name}_{form}.txt").read_bytes()
                    status, out, _ = self.replay(raw, code)
                    digests.append((status, [re.sub(r" \(\d+ KB\)", "", line)
                                             for line in out[2:]]))
                self.assertEqual(digests[0], digests[1])
                self.assertEqual(digests[0][0], 1)
                self.assertIn(where, "\n".join(digests[0][1]))

    def test_a_clean_run_with_nothing_to_digest_prints_only_its_status_and_log(self):
        status, out, _ = self.replay("compiled 12 files\nerror count: 0\n", 0)
        self.assertEqual((status, len(out)), (0, 2))

    def test_the_summary_stays_near_one_kilobyte_and_names_the_full_digest(self):
        status, out, log = self.replay(ctest_failing(40), 8)
        self.assertEqual(status, 1)
        self.assertLessEqual(len("\n".join(out[:-1]).encode("utf-8")) + 1, runlog.SUMMARY_BYTES)
        self.assertRegex(out[-1], r"^\.\.\. \d+ more lines: python -m agent_tools ctest ")
        self.assertTrue(out[-1].endswith(str(log)))

    def test_the_command_runs_in_cwd_and_a_relative_log_is_printed_absolute(self):
        work = self.dir / "work"
        work.mkdir()
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.chdir(self.dir):
            status = cli.main(["run", "--log", "cwd.log", "--cwd", str(work), "--json", "--",
                               sys.executable, "-c",
                               "import os, sys; print(os.getcwd()); sys.exit(5)"])
        answer = json.loads(out.getvalue())
        self.assertEqual((status, answer["exit"], answer["timed_out"]), (1, 5, False))
        self.assertEqual(Path(answer["digest"][-1]).resolve(), work.resolve())
        self.assertTrue(Path(answer["log"]).is_absolute(), answer["log"])
        self.assertEqual(Path(answer["log"]).resolve(), (self.dir / "cwd.log").resolve())
        self.assertEqual(answer["digest"][1].split(" (")[0], f"log: {answer['log']}")

    def test_a_command_reading_stdin_gets_end_of_file_not_the_callers_open_pipe(self):
        reader = "import sys; print(repr(sys.stdin.read()))"
        proc = subprocess.Popen([sys.executable, str(REPO_ROOT / "agent_tools"), "run", "--log",
                                 str(self.dir / "in.log"), "--timeout", "3", "--", sys.executable,
                                 "-c", reader], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                text=True, encoding="utf-8",
                                env=os.environ | {"AGENT_TOOLS_USAGE_LOG": "off"})
        with proc.stdin:
            out = proc.stdout.read()
            proc.wait(timeout=30)
        proc.stdout.close()
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("''", (self.dir / "in.log").read_text(encoding="utf-8"))

    def test_a_timeout_kills_the_whole_process_tree(self):
        marker = self.dir / "grandchild_lived"
        grandchild = f"import time; time.sleep(2); open({str(marker)!r}, 'w').close()"
        child = (f"import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', "
                 f"{grandchild!r}]); print('spawned', flush=True); time.sleep(60)")
        started = time.monotonic()
        status, out = self.cli("run", "--log", str(self.dir / "t.log"), "--timeout", "1", "--",
                               sys.executable, "-c", child)
        self.assertEqual(status, 1)
        self.assertTrue(out[0].startswith("run: killed at the 1 s timeout"), out[0])
        self.assertIn("spawned", out)
        time.sleep(max(0.0, 3.5 - (time.monotonic() - started)))
        self.assertFalse(marker.exists())

    def test_no_command_or_one_that_cannot_start_is_a_usage_error(self):
        self.assertEqual(self.cli("run", "--log", str(self.dir / "x.log"), "--")[0], 2)
        self.assertEqual(self.cli("run", "--log", str(self.dir / "x.log"), "--",
                                  str(self.dir / "no_such_program"))[0], 2)

    def test_without_log_a_new_file_goes_to_the_default_folder_and_only_the_newest_stay(self):
        old = []
        for n in range(3):
            path = self.dir / f"run_2026010{n}_000000_1_old.log"
            path.write_text("old", encoding="utf-8")
            os.utime(path, (1_000_000 + n, 1_000_000 + n))
            old.append(path)
        with mock.patch.object(runlog, "DEFAULT_DIR", self.dir), \
                mock.patch.object(runlog, "KEEP", 3):
            status, out = self.cli("run", "--", sys.executable, "-c", "print('fresh')")
        self.assertEqual(status, 0)
        new = Path(out[1][len("log: "):].split(" (")[0])
        self.assertEqual(new.parent, self.dir)
        self.assertEqual(sorted(self.dir.glob("run_*.log")), sorted(old[1:] + [new]))

    def test_the_usage_log_counts_run_with_the_log_as_its_input(self):
        usage = self.dir / "usage.jsonl"
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"AGENT_TOOLS_USAGE_LOG": str(usage)}), \
                mock.patch.object(runlog, "DEFAULT_DIR", self.dir / "runs"), \
                contextlib.redirect_stdout(out):
            cli.run(["run", "--", sys.executable, "-c", "print('x' * 3000)"])
        log = Path(out.getvalue().splitlines()[1][len("log: "):].split(" (")[0])
        row = json.loads(usage.read_text(encoding="utf-8"))
        self.assertEqual((row["command"], row["in_bytes"]), ("run", log.stat().st_size))


if __name__ == "__main__":
    unittest.main()
