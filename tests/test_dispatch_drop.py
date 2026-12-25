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
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402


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

    def test_a_running_record_is_refused(self):
        self.put("running")
        with self.assertRaises(DispatchError) as ctx:
            dispatch_drop.drop(self.cfg, "x", "why", self.out.append)
        self.assertIn("running", str(ctx.exception))
        self.assertEqual(self.newest()["state"], "running")

    def test_without_close_an_open_pull_request_stays_open_and_the_output_says_so(self):
        for safety in (False, True):
            with self.subTest(safety=safety):
                self.out.clear()
                self.put("blocked", pr=5, safety=safety)
                hub = FakeHub(raw_pull(5))
                dispatch_drop.drop(self.cfg, "x", "why", self.out.append, hub)
                self.assertFalse([c for c in hub.calls if c.startswith("close")])
                self.assertEqual(self.newest()["state"], "dropped")
                self.assertTrue(any("#5 stays open" in line for line in self.out))

    def test_a_dry_run_without_close_says_the_pull_request_is_left_open(self):
        self.put("blocked", pr=5)
        dispatch_drop.drop(self.cfg, "x", "why", self.out.append, FakeHub(raw_pull(5)), dry_run=True)
        self.assertIn("leaving pull request #5 open", self.out[0])

    def test_an_open_pull_request_is_closed_with_close_then_the_record_is_dropped(self):
        for state in ("blocked", "ready", "armed"):
            with self.subTest(state):
                self.put(state, pr=5)
                hub = FakeHub(raw_pull(5))
                dispatch_drop.drop(self.cfg, "x", "obsolete", self.out.append, hub, close=True)
                self.assertIn("close 5: obsolete", hub.calls)
                self.assertEqual(self.newest()["state"], "dropped")

    def test_a_safety_job_with_an_open_pull_request_is_refused_and_nothing_is_closed(self):
        self.put("blocked", pr=5, safety=True)
        hub = FakeHub(raw_pull(5))
        with self.assertRaises(DispatchError) as ctx:
            dispatch_drop.drop(self.cfg, "x", "why", self.out.append, hub, close=True)
        self.assertIn("owner", str(ctx.exception))
        self.assertFalse([c for c in hub.calls if c.startswith("close")])
        self.assertEqual(self.newest()["state"], "blocked")

    def test_a_safety_pull_request_or_an_unreadable_one_is_refused_and_nothing_is_closed(self):
        cases = (
            ("labeled", "blocked", raw_pull(5, labels=("safety",)), False, "owner"),
            ("safety file", "ready", raw_pull(5, files=("src/a.py", "src/safe/lock.py")), False, "owner"),
            ("hub down", "blocked", raw_pull(5), True, "could not be read"),
            ("no access", "blocked", None, False, "no GitHub access"),
            ("wrong state", "done", raw_pull(5), False, "only blocked"),
        )
        for name, state, pull, down, says in cases:
            with self.subTest(name):
                self.put(state, pr=5)
                hub = None if pull is None else FakeHub(pull)
                if hub:
                    hub.down = down
                with self.assertRaises(DispatchError) as ctx:
                    dispatch_drop.drop(self.cfg, "x", "why", self.out.append, hub, close=True)
                self.assertIn(says, str(ctx.exception))
                self.assertFalse([c for c in (hub.calls if hub else []) if c.startswith("close")])
                self.assertEqual(self.newest()["state"], state)

    def test_a_missing_record_is_refused(self):
        with self.assertRaises(DispatchError) as ctx:
            dispatch_drop.drop(self.cfg, "x", "why", self.out.append, FakeHub())
        self.assertIn("no job record", str(ctx.exception))

    def test_a_pull_request_that_will_not_close_leaves_the_record_as_it_was(self):
        self.put("blocked", pr=5)
        hub = FakeHub(raw_pull(5))
        hub.close_fails = True
        with self.assertRaises(DispatchError):
            dispatch_drop.drop(self.cfg, "x", "why", self.out.append, hub, close=True)
        self.assertEqual(self.newest()["state"], "blocked")

    def test_a_dry_run_closes_no_pull_request(self):
        self.put("blocked", pr=5)
        hub = FakeHub(raw_pull(5))
        dispatch_drop.drop(self.cfg, "x", "why", self.out.append, hub, dry_run=True, close=True)
        self.assertFalse([c for c in hub.calls if c.startswith("close")])
        self.assertIn("closing pull request #5", self.out[0])

    def test_a_blocked_record_of_a_merged_or_closed_pull_request_is_dropped_without_a_close(self):
        for state, dropped in (("MERGED", True), ("CLOSED", True)):
            with self.subTest(state):
                self.put("blocked", pr=5)
                hub = FakeHub(raw_pull(5, state=state))
                if dropped:
                    dispatch_drop.drop(self.cfg, "x", "landed", self.out.append, hub)
                    self.assertEqual(self.newest()["state"], "dropped")
                    self.assertFalse([c for c in hub.calls if c.startswith("close")])

    def test_dry_run_prints_the_drop_and_writes_nothing(self):
        self.put("blocked")
        dispatch_drop.drop(self.cfg, "x", "obsolete", self.out.append, dry_run=True)
        self.assertEqual(self.newest()["state"], "blocked")
        self.assertTrue(self.out and "would be dropped" in self.out[0])

    def test_a_reason_is_required(self):
        self.put("blocked")
        with self.assertRaises(DispatchError):
            dispatch_drop.drop(self.cfg, "x", " ", self.out.append)


if __name__ == "__main__":
    unittest.main()
