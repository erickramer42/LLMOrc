"""A detached runner outlives the close of the job its starter is in, with or without breakaway; the job still ends the rest."""

import clean_env  # noqa: F401  # isort: skip
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import lane_status  # noqa: E402

NL = chr(10)
CHILD = NL.join([
    "import os, sys",
    "sys.path.insert(0, sys.argv[1])",
    "from tasks import dispatch_detach, hidden_console",
    "sys.stdin.readline()",
    "argv = [sys.executable, '-c', 'import os, time; print(\"up\", os.environ.get(\"DETACH_MARK\"), flush=True); time.sleep(120)']",
    "os.environ['DETACH_MARK'] = 'kept'",
    "pid = dispatch_detach.start(argv, sys.argv[2], sys.argv[1], dict(os.environ), hidden_console.flags(new_group=True, breakaway=True),",
    "                            hidden_console.flags(new_group=True))",
    "print(pid, flush=True)",
    "sys.stdin.readline()",
])
MOST_DETACH = 3
NAMED = ("Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
         "ForEach-Object { [string]$_.ProcessId + ' ' + $_.CommandLine }")


def named_processes(folder):
    """[(pid, command line)] of the live python processes whose command line names folder; OSError when the table cannot be read."""
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", NAMED], capture_output=True, text=True,
                          errors="replace", timeout=120, check=False)
    if done.returncode != 0:
        raise OSError(f"the process table cannot be read: {done.stderr.strip()[-300:]}")
    rows = (line.strip().split(" ", 1) for line in done.stdout.splitlines() if line.strip())
    return [(int(row[0]), row[1]) for row in rows if len(row) == 2 and row[0].isdigit() and folder.lower() in row[1].lower()]


def end(pids):
    for at in range(0, len(pids), 50):
        subprocess.run(["taskkill", "/F", *(arg for pid in pids[at:at + 50] for arg in ("/PID", str(pid)))],
                       capture_output=True, check=False)


class DetachWatch(threading.Thread):
    """Counts the live dispatch_detach.py processes that name folder twice a second until stopped; above MOST_DETACH it
    ends every process that names folder, and keeps doing so, so a start that starts itself again cannot run without end."""
    def __init__(self, folder):
        super().__init__(daemon=True)
        self.folder, self.most, self.error, self.stopped = folder, 0, None, threading.Event()

    def run(self):
        while not self.stopped.is_set():
            try:
                named = named_processes(self.folder)
            except (OSError, subprocess.SubprocessError) as exc:
                self.error = exc
                return
            count = sum("dispatch_detach.py" in command for _, command in named)
            self.most = max(self.most, count)
            if count > MOST_DETACH:
                end([pid for pid, _ in named])
            self.stopped.wait(0.5)

    def finish(self):
        """Stop counting, then end every process that still names the folder."""
        self.stopped.set()
        self.join(timeout=180)
        for _ in range(5):
            left = [pid for pid, _ in named_processes(self.folder)]
            if not left:
                return
            end(left)
            time.sleep(0.5)


@unittest.skipUnless(os.name == "nt", "job objects are Windows only")
class RunnerOutlivesTheSupervisorsJob(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.watch = None

    def watched(self):
        """A DetachWatch on this test's folder, ended with every process that names it at cleanup."""
        self.watch = DetachWatch(self.tmp.name)
        self.watch.start()
        self.addCleanup(self.watch.finish)
        return self.watch

    def assert_no_runaway(self):
        self.assertIsNone(self.watch.error, "the watch on the start's processes went blind")
        self.assertLessEqual(self.watch.most, MOST_DETACH, f"{self.watch.most} dispatch_detach.py processes at once: a middle "
                             "process started another without end, and the watch ended them all")

    def runner_under(self, job):
        """The pid of a sleeper started the way a webhook fill starts a runner, from a process assigned to the job, and that process."""
        log = Path(self.tmp.name) / "runner.log"
        self.watched()
        parent = subprocess.Popen([sys.executable, "-c", CHILD, str(REPO_ROOT), str(log)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=str(REPO_ROOT))
        self.addCleanup(parent.kill)
        job.assign(parent)
        parent.stdin.write("go" + NL)
        parent.stdin.flush()
        said = parent.stdout.readline().strip()
        self.assert_no_runaway()
        if not said.isdigit():
            parent.kill()
            self.fail(f"the start gave no pid: {parent.communicate()[1][-800:]}")
        pid = int(said)
        self.addCleanup(subprocess.run, ["taskkill", "/F", "/PID", str(pid)], capture_output=True, check=False)
        return pid, parent

    def gone(self, pid, wait_s=10.0):
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            if not lane_status.alive(pid):
                return True
            time.sleep(0.2)
        return False

    def parent_of(self, pid):
        import ctypes

        from tasks import dispatch_detach
        return dispatch_detach._parents(ctypes.WinDLL("kernel32", use_last_error=True)).get(pid)

    def test_a_breakaway_runner_outlives_the_supervisors_stop_and_the_job_still_ends_the_listener(self):
        from tasks.job_object import KillOnClose
        job = KillOnClose(breakaway=True)
        pid, parent = self.runner_under(job)
        job.close()
        parent.wait(timeout=10)
        self.assertFalse(self.gone(pid, 3.0), "the runner died with the supervisor's job")
        self.assert_no_runaway()

    def test_a_runner_started_in_a_job_that_refuses_breakaway_outlives_the_jobs_kill_with_its_log_and_environment(self):
        from tasks.job_object import KillOnClose
        job = KillOnClose()
        pid, parent = self.runner_under(job)
        job.close()
        parent.wait(timeout=10)
        self.assertFalse(self.gone(pid, 3.0), "the runner died with a job that refuses breakaway")
        ppid = self.parent_of(pid)
        self.assertNotEqual(ppid, os.getpid(), "the runner is a child of the test process, so a walk of its tree ends it")
        self.assertTrue(ppid is None or self.gone(ppid, 3.0), f"the runner's parent {ppid} is alive, so a walk of its tree ends it")
        log = Path(self.tmp.name) / "runner.log"
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and "up" not in log.read_text(encoding="utf-8", errors="replace"):
            time.sleep(0.2)
        self.assertEqual(log.read_text(encoding="utf-8", errors="replace").split(), ["up", "kept"])
        self.assert_no_runaway()

    def test_the_job_without_breakaway_still_ends_a_process_started_in_it_the_plain_way(self):
        from tasks.job_object import KillOnClose
        job = KillOnClose()
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        self.addCleanup(child.kill)
        job.assign(child)
        job.close()
        child.wait(timeout=10)


class Ancestors(unittest.TestCase):
    def test_the_parent_chain_is_nearest_first_and_ends_at_a_loop_or_pid_zero(self):
        from tasks import dispatch_detach
        self.assertEqual(dispatch_detach.ancestors({5: 4, 4: 3, 3: 0}, 5), [4, 3])
        self.assertEqual(dispatch_detach.ancestors({5: 4, 4: 5}, 5), [4])
        self.assertEqual(dispatch_detach.ancestors({5: 4, 4: 3, 3: 4}, 5), [4, 3])
        self.assertEqual(dispatch_detach.ancestors({}, 5), [])


class RefusedStart(unittest.TestCase):
    """main() on Windows with the flags start refused, Popen and outside mocked only: no real process starts."""

    def refused(self, relay, environ, outside_raises=None):
        """main()'s pid line, stderr, the creation flags and environments Popen got, and the outside mock."""
        import io
        import json
        from unittest import mock

        from tasks import dispatch_detach
        tried, envs = [], []

        def popen(argv, creationflags=0, env=None, **_):
            tried.append(creationflags)
            envs.append(env)
            if creationflags == 8:
                raise PermissionError("breakaway refused")
            return mock.Mock(pid=4242)

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(dispatch_detach.subprocess, "Popen", popen), \
                mock.patch.object(dispatch_detach, "outside", side_effect=outside_raises, return_value=None) as outside, \
                mock.patch("sys.stdout", new_callable=io.StringIO) as said, \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            args = [str(Path(tmp) / "runner.log"), tmp, "8", "1", "runner"]
            self.assertEqual(dispatch_detach.main([dispatch_detach.RELAY, *args] if relay else args, name="nt",
                                                  environ=environ), 0)
        return json.loads(said.getvalue().splitlines()[-1]), err.getvalue(), tried, envs, outside

    def test_a_start_outside_the_job_that_raises_falls_back_to_the_start_in_it(self):
        import ctypes
        said, err, tried, _, outside = self.refused(False, {"KEEP": "x"}, ctypes.ArgumentError("bad handle"))
        outside.assert_called_once()
        self.assertEqual(tried, [8, 1])
        self.assertEqual(said, {"pid": 4242})
        self.assertIn("bad handle", err)

    def test_after_the_relay_argument_with_no_depth_a_refused_start_never_calls_outside(self):
        said, _, tried, envs, outside = self.refused(True, {"KEEP": "x"})
        outside.assert_not_called()
        self.assertEqual((said, tried, envs), ({"pid": 4242}, [8, 1], [{"KEEP": "x"}] * 2))

    def test_with_the_depth_and_no_relay_argument_a_refused_start_never_calls_outside_and_argv_gets_no_depth(self):
        from tasks import dispatch_detach
        said, _, tried, envs, outside = self.refused(False, {"KEEP": "x", dispatch_detach.DEPTH: "1"})
        outside.assert_not_called()
        self.assertEqual((said, tried, envs), ({"pid": 4242}, [8, 1], [{"KEEP": "x"}] * 2))

    def test_the_second_middle_process_gets_both_guards(self):
        from tasks import dispatch_detach
        line = dispatch_detach.relay_argv("runner.log", "here", 8, 1, ["runner"])
        self.assertEqual(Path(line[2]).name, "dispatch_detach.py")
        self.assertEqual(line[3:], [dispatch_detach.RELAY, "runner.log", "here", "8", "1", "runner"])
        self.assertEqual(dispatch_detach.relay_env({"KEEP": "x"}), {"KEEP": "x", dispatch_detach.DEPTH: "1"})
        self.assertEqual(dispatch_detach.relay_env({dispatch_detach.DEPTH: "1"}), {dispatch_detach.DEPTH: "2"})


if __name__ == "__main__":
    unittest.main()
