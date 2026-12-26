"""A runner detached from a process in the webhook supervisor's job outlives the job's close at a main pull; one in a job without breakaway ends with it."""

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
    "argv = [sys.executable, '-c', 'import time; time.sleep(120)']",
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

    def test_without_breakaway_the_job_ends_the_runner_too_as_a_runner_keeps_its_client_tree(self):
        from tasks.job_object import KillOnClose
        job = KillOnClose()
        pid, parent = self.runner_under(job)
        job.close()
        parent.wait(timeout=10)
        self.assertTrue(self.gone(pid), "a runner in a job without breakaway outlived its close")


if __name__ == "__main__":
    unittest.main()
