"""The mutant runner on a temporary git worktree whose "build" and "test"
are small Python commands: outcomes, refusals, the restore and its
checksum, recovery after a dead run, and the lock path. No model, no
network, no compiler.
"""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import mutants  # noqa: E402

SOURCE = "def limit(x):\n    return x < 10\n"

BUILD = """
import pathlib, sys
src = pathlib.Path('src/calc.py').read_text()
if 'BROKEN' in src:
    print('FAILED: build/out.py')
    print('src/calc.py:2:12: error: BROKEN is not a name')
    sys.exit(1)
pathlib.Path('build').mkdir(exist_ok=True)
pathlib.Path('build/out.py').write_text(src)
"""

TEST = """
import runpy, sys
ns = runpy.run_path('build/out.py')
ok = ns['limit'](9) and not ns['limit'](10)
status = 'Passed' if ok else '***Failed'
print(' 1/1 Test  #1: Calc.Limit ......   ' + status + '    0.01 sec')
print()
print(('100% tests passed, 0' if ok else '0% tests passed, 1') + ' tests failed out of 1')
sys.exit(0 if ok else 8)
"""

PASS_THROUGH_LOCK = [sys.executable, "-c",
                     "import subprocess, sys; sys.exit(subprocess.call(sys.argv[1:]))"]


class MutantsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "wt"
        (self.root / "src").mkdir(parents=True)
        self.source = self.root / "src" / "calc.py"
        self.source.write_bytes(SOURCE.encode())
        git = ["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        for args in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "base"]):
            subprocess.run(git + args, check=True, capture_output=True)
        self.plan_file = Path(self.tmp.name) / "plan.json"

    def tearDown(self):
        self.tmp.cleanup()

    def write_plan(self, items, test=TEST, lock=None):
        plan = {"build": [sys.executable, "-c", BUILD], "test": [sys.executable, "-c", test],
                "mutants": [dict({"file": "src/calc.py", "line": 2, "kill": "^Calc\\.Limit$"},
                                 **item) for item in items]}
        if lock:
            plan["lock"] = lock
        self.plan_file.write_text(json.dumps(plan), encoding="utf-8")
        return mutants.load_plan(self.plan_file, self.root)

    def run_plan(self, items, **kw):
        plan = self.write_plan(items, **kw)
        return mutants.run_plan(plan, self.plan_file)

    def assert_restored(self):
        self.assertEqual(self.source.read_bytes(), SOURCE.encode())
        self.assertFalse((mutants.state_dir(self.root) / "pending.json").exists())

    def test_killed_survived_and_stillborn(self):
        before = self.source.stat().st_mtime
        time.sleep(0.05)
        out, status = self.run_plan([{"old": "x < 10", "new": "x <= 10"},
                                     {"old": "x < 10", "new": "10 > x"},
                                     {"old": "x < 10", "new": "x < BROKEN"}])
        self.assertEqual(status, 1)
        self.assertTrue(out[0].startswith(
            "mutants: 3 run, 1 killed, 1 survived, 1 stillborn, 0 error;"), out[0])
        self.assertIn("KILLED (failed: Calc.Limit)", out[1])
        self.assertIn("SURVIVED (1 tests passed)", out[2])
        self.assertIn("STILLBORN (src/calc.py:2: BROKEN is not a name)", out[3])
        self.assert_restored()
        self.assertGreater(self.source.stat().st_mtime, before)

    def test_all_killed_exits_zero_through_the_lock(self):
        out, status = self.run_plan([{"old": "x < 10", "new": "x <= 10"}],
                                    lock=PASS_THROUGH_LOCK)
        self.assertEqual(status, 0, out)
        self.assertIn("KILLED", out[1])
        self.assert_restored()

    def test_an_ambiguous_or_misplaced_mutant_refuses_the_plan(self):
        out, status = self.run_plan([{"old": "x", "new": "y"},
                                     {"old": "x < 10", "new": "x > 10", "line": 1}])
        self.assertEqual(status, 2)
        self.assertEqual(out, ["refused, nothing ran:",
                               "M1: old text occurs 2 times in src/calc.py, not once",
                               "M2: old text is on line 2, not 1"])
        self.assertFalse(mutants.state_dir(self.root).exists())

    def test_a_test_command_that_ran_no_test_is_an_error(self):
        out, status = self.run_plan([{"old": "x < 10", "new": "x <= 10"}],
                                    test="print('No tests were found!!!')")
        self.assertEqual(status, 1)
        self.assertIn("baseline for '^Calc\\\\.Limit$' does not pass unmutated: ERROR "
                      "(the test command ran no test)", out[-1])

    def test_a_failing_baseline_stops_before_any_mutant(self):
        self.source.write_bytes(b"def limit(x):\n    return x <= 10\n")
        plan = self.write_plan([{"old": "x <= 10", "new": "x < 10"}])
        out, status = mutants.run_plan(plan, self.plan_file)
        self.assertEqual(status, 1)
        self.assertIn("does not pass unmutated: KILLED", out[-1])
        self.assertEqual(len(out), 1)

    def test_a_dead_runs_backup_blocks_runs_until_recovered(self):
        plan = self.write_plan([{"old": "x < 10", "new": "x <= 10"}])
        mutants._backup(plan, plan.mutants[0], SOURCE.encode())
        self.source.write_bytes(b"def limit(x):\n    return x <= 10\n")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            status = cli.main(["mutants", str(self.plan_file), "--worktree", str(self.root)])
        self.assertEqual(status, 3)
        self.assertIn("RESTORE FAILED: a backup from a run that died", err.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["mutants", "--recover", "--worktree", str(self.root)]), 0)
        self.assertIn("restored src/calc.py (mutant M1)", out.getvalue())
        self.assert_restored()

    def test_a_multi_line_mutant_applies_to_a_crlf_file(self):
        crlf = SOURCE.replace("\n", "\r\n").encode()
        self.source.write_bytes(crlf)
        plan = self.write_plan([{"old": "(x):\n    return x < 10", "new": "(x):\n    return x <= 10",
                                 "line": 1}])
        self.assertEqual(mutants._mutated(plan.mutants[0], crlf),
                         b"def limit(x):\r\n    return x <= 10\r\n")

    def test_templates_fill_only_their_placeholders(self):
        m = mutants.Mutant(1, "a b.cpp", 3, "<", "<=", "^S\\.C$", "test_core")
        self.assertEqual(mutants._fill("cmake --target {target} && echo ${HOME} -R {kill}", m,
                                       ["bash", "-c"]),
                         ["bash", "-c", "cmake --target test_core && echo ${HOME} -R '^S\\.C$'"])
        self.assertEqual(mutants._fill(["ctest", "-R", "{kill}"], m, []),
                         ["ctest", "-R", "^S\\.C$"])


if __name__ == "__main__":
    unittest.main()
