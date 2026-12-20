"""`dispatch drop`: an ended record becomes dropped; a running or pull-request-backed one is refused."""

import clean_env  # noqa: F401  # isort: skip
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import round_orphans  # noqa: E402
from tasks import dispatch_drop, dispatch_state  # noqa: E402
from tasks.dispatch_config import DispatchError  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402


class DropCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = make_config(Path(tmp.name))
        self.out = []

    def put(self, state, **kw):
        rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None)
        rec.update(state=state, **kw)
        dispatch_state.write(self.cfg.state_dir, rec)

    def newest(self):
        return dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")

    def test_an_ended_record_is_dropped_and_leaves_the_orphans(self):
        self.put("unfinished", worktree="/w/x")
        records = dispatch_state.read_all(self.cfg.state_dir)
        self.assertEqual(len(round_orphans.job_lines(records)), 1)
        dispatch_drop.drop(self.cfg, "x", "obsolete", self.out.append)
        rec = self.newest()
        self.assertEqual((rec["state"], rec["dropped_why"]), ("dropped", "obsolete"))
        self.assertTrue(rec["dropped"] and rec["ended"])
        self.assertEqual(round_orphans.job_lines(dispatch_state.read_all(self.cfg.state_dir)), [])
        self.assertTrue(any("git worktree unlock" in line and "/w/x" in line for line in self.out))

    def test_a_running_or_pull_request_backed_record_is_refused(self):
        for state, extra, word in (("running", {}, "running"), ("failed", {"pr": 5}, "#5")):
            self.put(state, **extra)
            with self.assertRaises(DispatchError) as ctx:
                dispatch_drop.drop(self.cfg, "x", "why", self.out.append)
            self.assertIn(word, str(ctx.exception))
            self.assertEqual(self.newest()["state"], state)

    def test_a_reason_is_required(self):
        self.put("blocked")
        with self.assertRaises(DispatchError):
            dispatch_drop.drop(self.cfg, "x", " ", self.out.append)


if __name__ == "__main__":
    unittest.main()
