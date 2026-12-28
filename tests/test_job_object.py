"""A detached runner outlives the close of the job its starter is in, with or without breakaway; the job still ends the rest."""

import clean_env  # noqa: F401  # isort: skip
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


@unittest.skipUnless(os.name == "nt", "job objects are Windows only")
class RunnerOutlivesTheSupervisorsJob(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def runner_under(self, job):
        """The pid of a sleeper started the way a webhook fill starts a runner, from a process assigned to the job, and that process."""
        log = Path(self.tmp.name) / "runner.log"
        parent = subprocess.Popen([sys.executable, "-c", CHILD, str(REPO_ROOT), str(log)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=str(REPO_ROOT))
        self.addCleanup(parent.kill)
        job.assign(parent)
        parent.stdin.write("go" + NL)
        parent.stdin.flush()
        said = parent.stdout.readline().strip()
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

    def test_a_breakaway_runner_outlives_the_supervisors_stop_and_the_job_still_ends_the_listener(self):
        from tasks.job_object import KillOnClose
        job = KillOnClose(breakaway=True)
        pid, parent = self.runner_under(job)
        job.close()
        parent.wait(timeout=10)
        self.assertFalse(self.gone(pid, 3.0), "the runner died with the supervisor's job")

    def test_a_runner_started_in_a_job_that_refuses_breakaway_outlives_the_jobs_kill_with_its_log_and_environment(self):
        from tasks.job_object import KillOnClose
        job = KillOnClose()
        pid, parent = self.runner_under(job)
        job.close()
        parent.wait(timeout=10)
        self.assertFalse(self.gone(pid, 3.0), "the runner died with a job that refuses breakaway")
        log = Path(self.tmp.name) / "runner.log"
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and "up" not in log.read_text(encoding="utf-8", errors="replace"):
            time.sleep(0.2)
        self.assertEqual(log.read_text(encoding="utf-8", errors="replace").split(), ["up", "kept"])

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


if __name__ == "__main__":
    unittest.main()
