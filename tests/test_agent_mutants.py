"""The mutant runner on a temporary git worktree with Python build and test commands."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import mutants, proc_tree, runlog  # noqa: E402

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

HANG = TEST.replace("ok = ", "import time\nif ns['limit'](10):\n    time.sleep(300)\nok = ")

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

    def test_a_killed_run_is_put_back_byte_identical_at_the_next_start(self):
        self.write_plan([{"old": "x < 10", "new": "x <= 10"}], test=HANG)
        flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        proc = subprocess.Popen([sys.executable, str(REPO_ROOT / "agent_tools"), "mutants", str(self.plan_file),
                                 "--worktree", str(self.root)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)
        self.addCleanup(proc.wait)
        tree = proc_tree.Tree(proc, proc_tree.job_for(proc))
        deadline = time.monotonic() + 120
        while self.source.read_bytes() == SOURCE.encode() and time.monotonic() < deadline:
            time.sleep(0.05)
        if os.name == "nt":
            proc.kill()
            proc.wait()
            tree.stop()
        else:
            runlog.kill_tree(proc)
        proc.wait()
        self.assertNotEqual(self.source.read_bytes(), SOURCE.encode())
        self.assertTrue((mutants.state_dir(self.root) / "pending.json").exists())
        out, status = self.run_plan([{"old": "x < 10", "new": "x <= 10"}])
        self.assertEqual(status, 0, out)
        self.assertIn("a killed run left a mutant: restored src/calc.py (mutant M1) and touched it", out)
        self.assert_restored()

    def test_a_file_edited_after_a_kill_is_refused_and_recover_overwrites_it(self):
        plan = self.write_plan([{"old": "x < 10", "new": "x <= 10"}])
        mutants._backup(plan, plan.mutants[0], SOURCE.encode(), mutants._mutated(plan.mutants[0], SOURCE.encode()))
        edited = b"def limit(x):\n    return x < 11\n"
        self.source.write_bytes(edited)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            status = cli.main(["mutants", str(self.plan_file), "--worktree", str(self.root)])
        self.assertEqual(status, 3)
        self.assertIn("RESTORE FAILED: src/calc.py was edited after a killed run", err.getvalue())
        self.assertEqual(self.source.read_bytes(), edited)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["mutants", "--recover", "--worktree", str(self.root)]), 0)
        self.assertIn("restored src/calc.py (mutant M1)", out.getvalue())
        self.assert_restored()

    def test_a_live_planter_or_an_unreadable_journal_is_refused_and_recover_names_the_folder(self):
        plan = self.write_plan([{"old": "x < 10", "new": "x <= 10"}])
        mutated = mutants._mutated(plan.mutants[0], SOURCE.encode())
        pending = mutants.state_dir(self.root) / "pending.json"
        for name, change, force, says in (
                ("this live run", None, False, "still runs"),
                ("a reused pid", {"started": -1}, False, None),
                ("truncated", "{\"file\": \"src/c", False, "cannot be read"),
                ("truncated, recover", "{\"file\": \"src/c", True, "cannot be read")):
            with self.subTest(name):
                mutants._backup(plan, plan.mutants[0], SOURCE.encode(), mutated)
                self.source.write_bytes(mutated)
                if isinstance(change, dict):
                    pending.write_text(json.dumps({**json.loads(pending.read_text(encoding="utf-8")), **change}), encoding="utf-8")
                elif change:
                    pending.write_text(change, encoding="utf-8")
                if says:
                    with self.assertRaisesRegex(mutants.RestoreError, says):
                        mutants.restore_pending(self.root, force)
                    self.assertEqual(self.source.read_bytes(), mutated)
                else:
                    self.assertIn("restored src/calc.py", mutants.restore_pending(self.root))
                    self.assert_restored()
                for leftover in mutants.state_dir(self.root).glob("pending.*"):
                    leftover.unlink()
        self.source.write_bytes(SOURCE.encode())

    def test_a_second_run_never_takes_the_first_runs_mutant_for_the_original(self):
        plan = self.write_plan([{"old": "x < 10", "new": "x <= 10"}])
        mutated = mutants._mutated(plan.mutants[0], SOURCE.encode())
        logs = mutants.state_dir(self.root) / "logs"
        logs.mkdir(parents=True)
        first_builds, let_first_finish, builds = threading.Event(), threading.Event(), []

        def build_and_test(plan, m, logs, tag, mutated_run):
            builds.append(tag)
            if len(builds) == 1:
                first_builds.set()
                let_first_finish.wait(30)
            return {"outcome": mutants.SURVIVED, "why": "stub"}
        first = threading.Thread(target=mutants.run_step, args=(plan, plan.mutants[0], logs))
        with mock.patch.object(mutants, "_build_and_test", build_and_test):
            first.start()
            try:
                self.assertTrue(first_builds.wait(30))
                self.assertEqual(self.source.read_bytes(), mutated)
                with mock.patch.object(mutants, "_pending", return_value=""):
                    for mutate in (True, False):
                        with self.subTest(mutate=mutate), self.assertRaisesRegex(mutants.RestoreError, "another mutants run holds"):
                            mutants.run_step(plan, plan.mutants[0], logs, mutate)
                self.assertEqual(self.source.read_bytes(), mutated)
                self.assertEqual(builds, ["M1"])
            finally:
                let_first_finish.set()
                first.join(30)
        self.assert_restored()
        self.assertEqual(mutants.run_step(plan, plan.mutants[0], logs)["outcome"], mutants.KILLED)
        self.assert_restored()

    def test_a_planter_windows_will_not_open_for_us_still_runs(self):
        info = {"pid": 4, "started": None}
        for alive, denied, want in ((False, False, False), (False, True, True), (True, False, True)):
            with self.subTest(alive=alive, denied=denied), mock.patch.object(mutants.lane_status, "alive", return_value=alive), \
                    mock.patch.object(mutants.lane_status, "denied", return_value=denied):
                self.assertEqual(mutants._planter_runs(info), want)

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


class GitBashTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.git = self.base / "Git"
        self.wsl = self.base / "System32"
        for folder in (self.git / "bin", self.wsl, self.git / "mingw64" / "libexec" / "git-core"):
            folder.mkdir(parents=True)
        (self.git / "bin" / "bash.exe").write_bytes(b"")
        (self.wsl / "bash.exe").write_bytes(b"")

    def tearDown(self):
        self.tmp.cleanup()

    def runner(self, exec_path=None):
        def run(argv, **kw):
            if exec_path is None:
                raise FileNotFoundError("git")
            return subprocess.CompletedProcess(argv, 0, stdout=exec_path + "\n", stderr="")
        return run

    def test_git_bash_beats_the_system32_bash_on_path(self):
        exec_path = str(self.git / "mingw64" / "libexec" / "git-core")
        env = {"PATH": str(self.wsl)}
        self.assertEqual(mutants.git_bash("win32", env, self.runner(exec_path)),
                         str(self.git / "bin" / "bash.exe"))
        self.assertEqual(mutants.git_bash("win32", dict(env, ProgramFiles=str(self.base)),
                                          self.runner()),
                         str(self.git / "bin" / "bash.exe"))

    def test_a_missing_git_bash_names_the_fix_and_never_falls_back_to_path(self):
        env = {"PATH": str(self.wsl), "ProgramFiles": str(self.base / "nowhere")}
        with self.assertRaises(mutants.PlanError) as ctx:
            mutants.git_bash("win32", env, self.runner())
        self.assertIn("Git Bash not found", str(ctx.exception))
        self.assertIn('"shell"', str(ctx.exception))

    def test_off_windows_the_shell_is_bash(self):
        self.assertEqual(mutants.git_bash("linux", {}, self.runner()), "bash")

    def test_a_plan_with_string_commands_resolves_the_shell_and_a_list_plan_does_not(self):
        root = self.base / "wt"
        root.mkdir()
        subprocess.run(["git", "-C", str(root), "init", "-q"], check=True, capture_output=True)
        plan_file = self.base / "plan.json"
        mutant = {"file": "a.py", "line": 1, "old": "a", "new": "b", "kill": "k"}
        for build, shell, called in ((["x"], None, False), ("make", None, True),
                                     ("make", ["sh", "-c"], False)):
            plan_file.write_text(json.dumps({"build": build, "test": ["t"], "mutants": [mutant],
                                             **({"shell": shell} if shell else {})}),
                                 encoding="utf-8")
            with mock.patch.object(mutants, "git_bash", return_value="GB") as resolver:
                plan = mutants.load_plan(plan_file, root)
            self.assertEqual(resolver.called, called)
            self.assertEqual(plan.shell, ["GB", "-c"] if called else shell)
        with mock.patch.object(mutants, "git_bash", side_effect=mutants.PlanError("no Git Bash")):
            plan_file.write_text(json.dumps({"build": "make", "test": ["t"],
                                             "mutants": [mutant]}), encoding="utf-8")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                status = cli.mutants_command(mock.Mock(recover=False, plan=str(plan_file),
                                                       worktree=str(root), step=None))
        self.assertEqual(status, 2)
        self.assertIn("cannot run mutants: no Git Bash", err.getvalue())


if __name__ == "__main__":
    unittest.main()
