"""agent_tools.bounded kills a hung child and everything it started at the deadline."""

import clean_env  # noqa: F401  # isort: skip
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import bounded, lane_status, owner, prune  # noqa: E402
from tests.test_agent_board_check import RULES  # noqa: E402
from tests.test_agent_lanes import LANES, ProjectCase, call  # noqa: E402

HOLDS_THE_PIPE = ("import subprocess, sys, time\n"
                  "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
                  "time.sleep(120)\n")


class BoundedTest(unittest.TestCase):
    def test_a_child_and_the_grandchild_holding_its_pipes_are_killed_at_the_deadline(self):
        started = time.monotonic()
        with mock.patch.object(bounded, "DRAIN_SECS", 30):
            with self.assertRaises(subprocess.TimeoutExpired):
                bounded.run([sys.executable, "-c", HOLDS_THE_PIPE], timeout=2)
        self.assertLess(time.monotonic() - started, 20)

    def test_a_finished_call_gives_its_status_and_output(self):
        done = bounded.run([sys.executable, "-c", "import sys; print('out'); sys.stderr.write('err'); sys.exit(3)"],
                           timeout=60)
        self.assertEqual((done.returncode, done.stdout.strip(), done.stderr.strip()), (3, b"out", b"err"))

    def test_git_that_never_answers_is_refused_with_the_call_and_the_fix(self):
        def hung(args, **kw):
            raise subprocess.TimeoutExpired(args, kw["timeout"])
        with self.assertRaises(owner.OwnerError) as caught:
            owner.git_read(".", ("worktree", "list", "--porcelain"), hung)
        self.assertEqual(str(caught.exception), "git worktree gave no answer in 30 s and was stopped: wait for the "
                         "disk to go idle or stop the git process holding the tree, then rerun")


def hung(args, **kw):
    if kw.get("timeout") is None:
        raise AssertionError(f"{' '.join(args[:4])} was started with no timeout and would hang")
    raise subprocess.TimeoutExpired(args, kw["timeout"])


class StalledGitTest(ProjectCase):
    def test_each_caller_of_a_git_read_turns_a_timeout_into_its_own_answer(self):
        self.write_lanes(LANES | {"board": LANES["board"] | RULES})

        def board():
            with mock.patch.object(bounded, "run", hung):
                return call("board", "check")

        def pruned():
            with self.assertRaises(prune.PruneError) as caught:
                prune._protected(self.root, [], [], hung)
            return str(caught.exception)

        def marked():
            ran = []
            with lane_status.marked(self.root, "range", "", hung):
                ran.append(True)
            return ran

        said = "gave no answer in 30 s and was stopped: wait for the disk to go idle"
        status, out, err = board()
        self.assertEqual((status, out), (2, ""))
        self.assertIn("cannot check the board: git rev-parse in ", err)
        self.assertIn(said, err)
        self.assertIn(said, pruned())
        self.assertEqual(marked(), [True])


if __name__ == "__main__":
    unittest.main()
