"""Deeper fix rounds: failed tests and tracebacks in the fix brief, and the push gate that reruns them or skips another OS."""

import clean_env  # noqa: F401  # isort: skip
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import brief_deep, ci  # noqa: E402
from tasks import dispatch_config, dispatch_job, dispatch_push_guard, dispatch_rerun  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

LOG = "\n".join([
    "test_a (tests.test_x.C.test_a) ... FAIL",
    "test_b (tests.test_x.C.test_b) ... ok",
    "=" * 70,
    "FAIL: test_a (tests.test_x.C.test_a)",
    "-" * 70,
    "Traceback (most recent call last):",
    '  File "/Users/runner/work/r/r/tests/test_x.py", line 9, in test_a',
    "    self.assertEqual(1, 2)",
    "AssertionError: 1 != 2",
    "",
    "-" * 70,
    "Ran 2 tests in 0.1s",
    "",
    "FAILED (failures=1)",
])
CHECK = "import pathlib, sys\nsys.exit(1 if pathlib.Path('broken').exists() else 0)\n"
REAL_CI_RUN = 52093033581
REAL_ID = ("test_repro_runner.EnvironmentTests.test_a_test_s_own_loopback_server_is_reached_past_the_dead_proxy")
REAL_LOG = "\n".join([
    "2026-12-27T11:06:45.1745000Z " + "=" * 70,
    f"2026-12-27T11:06:45.1747100Z FAIL: {REAL_ID.rsplit('.', 1)[1]} ({REAL_ID})",
    "2026-12-27T11:06:45.1747200Z " + "-" * 70,
    "2026-12-27T11:06:45.1747300Z Traceback (most recent call last):",
    '2026-12-27T11:06:45.1747400Z   File "/Users/runner/work/r/r/tests/test_repro_runner.py", line 9, in test_x',
    "2026-12-27T11:06:45.1747500Z AssertionError: False is not true",
    "2026-12-27T11:06:45.1747600Z " + "-" * 70,
    "2026-12-27T11:06:45.1747700Z Ran 1 test in 0.1s",
    "2026-12-27T11:06:45.1747800Z FAILED (failures=1)",
])
HELPER = "import os\nos.environ['GATE_HELPER'] = '1'\n"
REAL_TEST = ("import pathlib\nimport unittest\n\nimport gate_helper  # noqa: F401\n\n\nclass EnvironmentTests(unittest.TestCase):\n"
             f"    def {REAL_ID.rsplit('.', 1)[1]}(self):\n"
             "        self.assertFalse((pathlib.Path(__file__).resolve().parent.parent / 'broken').exists())\n")


def red_job(name="core-macos", labels=("macos-latest",)) -> ci.Job:
    return ci.digest_job({"name": name, "id": 1, "conclusion": "failure", "labels": list(labels), "steps": []}, LOG, [])


class Excerpt(unittest.TestCase):
    def test_a_red_run_shows_its_failed_test_and_first_traceback_in_the_fix_brief(self):
        job = red_job()
        self.assertEqual((job.tests, job.os), (["tests.test_x.C.test_a"], "macos"))
        lines = brief_deep.job_lines(job, "")
        text = "\n".join(lines)
        self.assertIn("failed tests: tests.test_x.C.test_a", text)
        self.assertIn("traceback of tests.test_x.C.test_a:", text)
        self.assertIn("AssertionError: 1 != 2", text)
        self.assertIn("tests/test_x.py", text)
        self.assertNotIn("/Users/runner/work", text)

    def test_the_tracebacks_are_capped_and_the_rest_counted(self):
        job = red_job()
        job.traces = [(f"t{i}", ["x"] * 20) for i in range(brief_deep.TRACES + 2)]
        lines = brief_deep.traces(job)
        self.assertEqual(len(lines), brief_deep.TRACES * 21 + 1)
        self.assertIn("2 more tracebacks", lines[-1])

    def test_the_os_comes_from_the_labels_then_the_name(self):
        for job, want in (({"labels": ["windows-latest"]}, "windows"), ({"name": "core (ubuntu)"}, "linux"),
                          ({"name": "core-macos"}, "macos"), ({"name": "lint"}, "")):
            self.assertEqual(ci.job_os(job), want, job)


class Config(unittest.TestCase):
    def test_rerun_takes_a_command_list(self):
        self.assertEqual(dispatch_config._rerun(["python", "-m", "unittest"], "demo"), (("python", "-m", "unittest"), ""))
        self.assertEqual(dispatch_config._rerun(None, "demo"), ((), ""))
        self.assertEqual(dispatch_config._rerun({"command": ["python", "-m", "unittest"], "cwd": "tests/"}, "demo"),
                         (("python", "-m", "unittest"), "tests"))
        for bad in ("python", [], ["python", ""], [3], {"command": ["python"], "cwd": "../x"}, {"command": ["python"], "cwd": "/abs"},
                    {"command": ["python"], "cwd": "C:/x"}, {"command": ["python"], "dir": "tests"}, {"cwd": "tests"}):
            with self.assertRaisesRegex(dispatch_config.DispatchError, "dispatch.rerun takes a command"):
                dispatch_config._rerun(bad, "demo")


class Gate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.repo, remote, self.folder = root / "repo", root / "remote.git", root / "guard"
        self.git(root, "init", "-q", "--bare", str(remote))
        self.git(root, "init", "-q", str(self.repo))
        (self.repo / "check.py").write_text(CHECK, encoding="utf-8")
        self.git(self.repo, "add", "check.py")
        self.git(self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "one")
        self.git(self.repo, "remote", "add", "origin", str(remote))
        dispatch_push_guard.write(self.folder, "dispatch/x", self.repo / ".git" / "hooks")
        self.git(self.repo, "config", "core.hooksPath", self.folder.as_posix())

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8", timeout=60)

    def gate(self, local):
        text = dispatch_rerun.script([Path(sys.executable).as_posix(), "check.py"], [red_job()], local)
        (self.folder / dispatch_push_guard.GATE).write_text(text, encoding="utf-8", newline="\n")
        return text

    def push(self):
        return self.git(self.repo, "push", "-q", "origin", "HEAD:refs/heads/dispatch/x")

    def test_the_push_is_refused_while_a_named_failing_test_still_fails_here(self):
        self.gate("macos")
        (self.repo / "broken").write_text("", encoding="utf-8")
        out = self.push()
        self.assertNotEqual(out.returncode, 0, out.stderr)
        self.assertIn("running the 1 tests CI failed on core-macos again: tests.test_x.C.test_a", out.stderr)
        self.assertIn("refused: a test CI failed still fails here", out.stderr)
        (self.repo / "broken").unlink()
        out = self.push()
        self.assertEqual(out.returncode, 0, out.stderr)

    def test_a_job_of_another_os_is_skipped_with_a_line(self):
        text = self.gate("windows")
        self.assertNotIn("check.py", text)
        (self.repo / "broken").write_text("", encoding="utf-8")
        out = self.push()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("skipped the 1 failed tests of core-macos: it ran on macos, this machine is windows", out.stderr)

    def test_a_real_ci_log_line_is_rerun_from_tests_where_its_module_and_helper_import(self):
        job = ci.digest_job({"name": "core-macos", "id": 1, "conclusion": "failure", "labels": ["macos-latest"], "steps": []},
                            REAL_LOG, [])
        self.assertEqual(job.tests, [REAL_ID])
        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "gate_helper.py").write_text(HELPER, encoding="utf-8")
        (self.repo / "tests" / "test_repro_runner.py").write_text(REAL_TEST, encoding="utf-8")
        python = Path(sys.executable).as_posix()
        from_root = subprocess.run([python, "-m", "unittest", REAL_ID], cwd=self.repo, capture_output=True, text=True, timeout=60)
        self.assertNotEqual(from_root.returncode, 0, "the id should not import from the root")
        text = dispatch_rerun.script([python, "-m", "unittest"], [job], "macos", "tests")
        self.assertIn("cd -- tests ||", text)
        (self.folder / dispatch_push_guard.GATE).write_text(text, encoding="utf-8", newline="\n")
        (self.repo / "broken").write_text("", encoding="utf-8")
        out = self.push()
        self.assertNotEqual(out.returncode, 0, out.stderr)
        self.assertIn("refused: a test CI failed still fails here", out.stderr)
        self.assertIn("AssertionError", out.stderr)
        (self.repo / "broken").unlink()
        out = self.push()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("Ran 1 test", out.stderr)

    def test_a_gate_whose_command_cannot_start_refuses_the_push_with_the_reason(self):
        missing = (Path(self.tmp.name) / "no-such-python").as_posix()
        text = dispatch_rerun.script([missing, "-m", "unittest"], [red_job()], "macos")
        (self.folder / dispatch_push_guard.GATE).write_text(text, encoding="utf-8", newline="\n")
        out = self.push()
        self.assertNotEqual(out.returncode, 0, out.stderr)
        self.assertIn(f"refused: the rerun command could not start ({missing} -m unittest: not found or not executable)", out.stderr)
        self.assertNotIn("still fails here", out.stderr)

    def test_a_gate_whose_folder_is_missing_refuses_the_push(self):
        text = dispatch_rerun.script(["python"], [red_job()], "macos", "tests")
        (self.folder / dispatch_push_guard.GATE).write_text(text, encoding="utf-8", newline="\n")
        out = self.push()
        self.assertNotEqual(out.returncode, 0, out.stderr)
        self.assertIn("refused: the rerun folder tests is not in this worktree", out.stderr)

    def test_no_gate_file_pushes_as_before_and_no_named_test_writes_none(self):
        self.assertEqual(self.push().returncode, 0)
        self.assertEqual(dispatch_rerun.script(["python"], [ci.Job("lint", 1, "failure", None, "other", "x")], "linux"), "")

    def test_a_fix_round_of_a_project_with_rerun_gets_the_gate_and_its_brief_says_so(self):
        cfg = SimpleNamespace(rerun=("python", "-m", "unittest"), github="o/r", github_host="github.com")
        rep = SimpleNamespace(flows=[SimpleNamespace(red_now=True, jobs=[red_job()])])
        (self.folder / dispatch_push_guard.GATE).unlink(missing_ok=True)
        with mock.patch.object(dispatch_rerun.ci, "report", return_value=rep):
            self.assertEqual(dispatch_rerun.write(cfg, {"kind": "task", "pr": 7}, self.folder), "")
            self.assertFalse((self.folder / dispatch_push_guard.GATE).exists())
            said = dispatch_rerun.write(cfg, {"kind": "fix", "pr": 7}, self.folder, local="linux")
        self.assertEqual(said, "rerun gate: 1 failed tests from 1 red jobs")
        self.assertIn("skipped the 1 failed tests of core-macos", (self.folder / dispatch_push_guard.GATE).read_text(encoding="utf-8"))
        root = Path(self.tmp.name)
        lead = dispatch_job.fix_lead(make_config(root, rerun=cfg.rerun), {"note": "red"})
        self.assertIn("the push hook runs the failed tests CI named again with python -m unittest", lead[1])
        self.assertEqual(dispatch_job.fix_lead(make_config(root), {"note": "red"})[1:], ())
        lead = dispatch_job.fix_lead(make_config(root, rerun=cfg.rerun, rerun_cwd="tests"), {"note": "red"})
        self.assertIn("again with python -m unittest (from tests/)", lead[1])

    def test_this_machines_os(self):
        self.assertEqual([dispatch_rerun.here(p) for p in ("win32", "darwin", "linux")], ["windows", "macos", "linux"])


if __name__ == "__main__":
    unittest.main()
