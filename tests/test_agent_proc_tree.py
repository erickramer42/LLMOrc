"""agent_tools proc_tree: a step stopped by a timeout, an interrupt or the end of the process that runs it leaves none of the processes it started, a wsl.exe script's Linux ones included."""

import clean_env  # noqa: F401  # isort: skip
import os
import random
import shutil
import signal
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

from agent_tools import lane_status, mutants, precheck, proc_tree, turn  # noqa: E402

CHILD = """import subprocess, sys, time
grand = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
open(sys.argv[1] + ".tmp", "w").write(str(grand.pid))
__import__("os").replace(sys.argv[1] + ".tmp", sys.argv[1])
time.sleep(600)
"""
PARENT = """import sys
sys.path.insert(0, sys.argv[1])
from unittest import mock
from agent_tools import turn
q = mock.Mock()
q.held = None
turn.execute(q, [sys.executable, sys.argv[2], sys.argv[3]], ".", None, turn.Run("run"))
"""
WAIT_S = 30


def wait_for(check, secs: float = WAIT_S) -> bool:
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.1)
    return check()


def wsl_works() -> bool:
    if os.name != "nt" or shutil.which("wsl.exe") is None:
        return False
    try:
        return subprocess.run(["wsl.exe", "-e", "true"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


class GrandchildCase(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="proc-tree-"))
        self.child = self.dir / "child.py"
        self.child.write_text(CHILD, encoding="utf-8")
        self.pid_file = self.dir / "grand.pid"
        self.pids = []

    def tearDown(self):
        for pid in self.pids:
            if lane_status.alive(pid):
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
        shutil.rmtree(self.dir, ignore_errors=True)

    def argv(self) -> list:
        return [sys.executable, str(self.child), str(self.pid_file)]

    def grandchild(self) -> int:
        self.assertTrue(wait_for(self.pid_file.is_file), "the child never started its grandchild")
        pid = int(self.pid_file.read_text(encoding="utf-8"))
        self.pids.append(pid)
        return pid

    def assert_gone(self, pid: int) -> None:
        self.assertTrue(wait_for(lambda: not lane_status.alive(pid), 10), f"grandchild {pid} still runs")


class StoppedStep(GrandchildCase):
    def test_a_precheck_step_past_its_timeout_leaves_no_grandchild(self):
        with mock.patch.object(precheck, "TIMEOUT", 5):
            code, out = precheck.run_process(self.argv(), str(self.dir))
        self.assertEqual(code, 124, out)
        self.assert_gone(self.grandchild())

    def test_an_interrupted_turn_step_leaves_no_grandchild(self):
        started = []

        def popen(argv, cwd, env):
            child = proc_tree.popen(argv, cwd=cwd, env=env)
            started.append(child.pid)
            real = child.wait

            def wait(timeout=None):
                if len(started) == 1:
                    started.append(self.grandchild())
                    raise KeyboardInterrupt
                return real(timeout)

            child.wait = wait
            return child

        q = mock.Mock()
        q.held = None
        with self.assertRaises(KeyboardInterrupt):
            turn.execute(q, self.argv(), str(self.dir), None, turn.Run("run"), popen)
        self.pids.append(started[0])
        self.assert_gone(started[1])
        self.assert_gone(started[0])

    def test_the_end_of_the_process_running_a_turn_step_ends_its_grandchild(self):
        parent_py = self.dir / "parent.py"
        parent_py.write_text(PARENT, encoding="utf-8")
        parent = subprocess.Popen([sys.executable, str(parent_py), str(REPO_ROOT), str(self.child), str(self.pid_file)],
                                  stdin=subprocess.DEVNULL)
        self.pids.append(parent.pid)
        grand = self.grandchild()
        os.kill(parent.pid, signal.SIGTERM)
        parent.wait(WAIT_S)
        self.assert_gone(grand)

    @unittest.skipUnless(os.name == "nt", "Git Bash and job objects are Windows only")
    def test_a_native_program_git_bash_starts_stays_in_the_steps_job(self):
        """Git Bash starts a native program to break away from a job that lets it, so the job never allows
        breakaway: a stop ends a program a step's bash script runs."""
        script = f"'{Path(sys.executable).as_posix()}' '{self.child.as_posix()}' '{self.pid_file.as_posix()}'"
        tree = proc_tree.start(mutants.with_git_bash(["bash", "-c", script]), str(self.dir), None)
        grand = self.grandchild()
        tree.stop()
        tree.child.wait(WAIT_S)
        self.assert_gone(grand)


class PdbServer(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "MSVC's PDB server is Windows only")
    def test_each_step_gets_a_pdb_server_endpoint_of_its_own(self):
        """A step's MSVC compiles use a mspdbsrv.exe no other build shares, so the stop that ends it with the step's
        job never fails another build's compile (C1090)."""
        seen = []

        def popen(argv, cwd, env, **kw):
            seen.append(env[proc_tree.PDB_SERVER])
            return mock.Mock(_handle=None)

        for env in (None, {"PATH": os.environ.get("PATH", "")}, {proc_tree.PDB_SERVER: "shared"}):
            proc_tree.start(["cmd"], None, env, popen)
        self.assertEqual(len(set(seen) - {"shared"}), 3, seen)


@unittest.skipUnless(wsl_works(), "no WSL here")
class StoppedWslStep(unittest.TestCase):
    def found(self, seconds: int) -> list:
        done = subprocess.run(["wsl.exe", "-e", "sh", "-c", f"pgrep -f '^sleep {seconds}$' || true"],
                              capture_output=True, text=True, timeout=60)
        return [int(p) for p in done.stdout.split() if p.isdigit()]

    def test_a_stopped_wsl_step_leaves_no_linux_process_a_hangup_would_miss(self):
        seconds = random.randint(700000, 799999)
        tree = proc_tree.start(["wsl.exe", "-e", "bash", "-lc", f"nohup sleep {seconds} >/dev/null 2>&1 & wait"],
                               None, None)
        try:
            self.assertTrue(wait_for(lambda: self.found(seconds)), "the WSL step never started")
            tree.stop()
            tree.child.wait(WAIT_S)
            self.assertTrue(wait_for(lambda: not self.found(seconds), 10), "the WSL grandchild still runs")
        finally:
            for pid in self.found(seconds):
                subprocess.run(["wsl.exe", "-e", "kill", "-KILL", str(pid)], capture_output=True, timeout=60)

    def test_a_guarded_script_exits_and_prints_as_it_does_unguarded_in_each_form_it_takes(self):
        """Exit code, output and login or interactive shell, each as the plain run's."""
        script = "shopt -q login_shell && echo login; [[ $- == *i* ]] && echo interactive; echo out; exit 4"
        for form in (["-e", "bash", "-c"], ["--exec", "bash", "-lc"], ["-e", "bash", "-ic"], ["-e", "bash", "-lic"],
                     ["-e", "sh", "-c"]):
            with self.subTest(form=form):
                argv = ["wsl.exe", *form, script if form[1] == "bash" else "echo out; exit 4"]
                plain = subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
                tree = proc_tree.start(argv, None, None, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE)
                out, _ = tree.child.communicate(timeout=60)
                tree.close()
                self.assertTrue(tree.kill_argv)
                self.assertEqual((tree.child.returncode, out), (plain.returncode, plain.stdout))
                self.assertEqual(plain.returncode, 4)


class WslForms(unittest.TestCase):
    def test_only_a_script_wsl_exe_runs_as_given_is_guarded(self):
        """Without `-e` wsl.exe parses the line again in the default shell, which would expand the guard's own
        variables and lose the script's exit code; such a form runs unguarded."""
        for argv, guarded in ((["wsl.exe", "-e", "bash", "-lc", "x"], True),
                              (["C:/Windows/System32/wsl.exe", "-d", "Ubuntu", "--exec", "bash", "-ic", "x"], True),
                              (["wsl", "-e", "sh", "-c", "x"], True),
                              (["wsl.exe", "bash", "-c", "x"], False),
                              (["wsl.exe", "--", "bash", "-c", "x"], False),
                              (["wsl.exe", "-e", "bash", "-l"], False),
                              (["bash", "-e", "bash", "-c", "x"], False)):
            with self.subTest(argv=argv):
                self.assertIs(proc_tree.wsl_script(argv), guarded)


if __name__ == "__main__":
    unittest.main()
