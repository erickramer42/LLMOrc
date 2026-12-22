"""A start held for the build slot runs again by itself: fill spawns one waiter that reruns fill when the slot frees (ADR-0143)."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_hold, dispatch_queue  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

SLOT = "the build slot is held by other-tree 4m"
ITEM = dispatch_queue.Item("a", "do a", "sonnet", "low", False, None, None, None)


def entry(blocker):
    return dispatch_queue.Entry(ITEM, blocker)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = make_config(self.root)
        self.cfg.state_dir.mkdir(parents=True)

    def mark(self, pid):
        (self.cfg.state_dir / dispatch_hold.MARK).write_text(json.dumps({"runner_pid": pid, "runner_start": None}), encoding="utf-8")

    def marked(self):
        path = self.cfg.state_dir / dispatch_hold.MARK
        return json.loads(path.read_text(encoding="utf-8"))["runner_pid"] if path.exists() else None


class StartsTheWaiter(Base):
    def test_a_waiter_is_spawned_only_for_an_item_held_by_the_build_slot_and_only_when_none_waits(self):
        cases = (
            ("slot held", [entry(SLOT)], None, True),
            ("slot held, a waiter alive", [entry(SLOT)], 99, False),
            ("slot held, the marked waiter dead", [entry(SLOT)], 98, True),
            ("one of two items held", [entry("waits for b: no merged pull request for it yet"), entry(SLOT)], None, True),
            ("gpu loaded", [entry("the GPU holds ollama x 1 GB")], None, False),
            ("job slots full", [entry("all 2 job slots are in use")], None, False),
            ("memory low", [entry("free memory 1.0 GB is under min_free_gb 4")], None, False),
            ("nothing held", [entry(None)], None, False),
        )
        for name, entries, marked, want in cases:
            with self.subTest(name):
                if marked:
                    self.mark(marked)
                popen = mock.Mock(return_value=mock.Mock(pid=4242))
                self.assertEqual(dispatch_hold.start(self.cfg, entries, popen, alive=lambda pid: pid == 99), want)
                self.assertEqual(popen.call_count, int(want))
                if want:
                    self.assertEqual(popen.call_args.args[0][3:], ["dispatch", "wait", "--project", "demo"])
                    self.assertEqual(self.marked(), 4242)
                (self.cfg.state_dir / dispatch_hold.MARK).unlink(missing_ok=True)

    def test_a_spawn_that_fails_leaves_no_mark(self):
        popen = mock.Mock(side_effect=OSError("no process"))
        self.assertFalse(dispatch_hold.start(self.cfg, [entry(SLOT)], popen))
        self.assertIsNone(self.marked())


class FillStartsTheWaiter(Base):
    def fill(self, dry=False, held=SLOT):
        popen = mock.Mock(return_value=mock.Mock(pid=os.getpid()))
        said = []
        with mock.patch("tasks.dispatch.lines_of", return_value=["- one [ready: sonnet low]"]), \
                mock.patch("tasks.stop_writes.reason", return_value=None):
            started = dispatch.fill(self.cfg, said.append, dry, popen=popen, run=mock.Mock(), free=lambda: 64.0,
                                    machine=lambda cfg: held)
        return started, popen, said

    def test_fill_that_finds_a_start_held_for_the_slot_spawns_one_waiter_and_a_second_fill_spawns_none(self):
        started, popen, said = self.fill()
        self.assertEqual(started, 0)
        self.assertEqual(popen.call_count, 1)
        self.assertEqual(popen.call_args.args[0][3:5], ["dispatch", "wait"])
        self.assertTrue(any("a waiter runs fill when it frees" in line for line in said))
        _, again, _ = self.fill()
        again.assert_not_called()

    def test_fill_spawns_no_waiter_for_a_dry_run_or_a_hold_that_is_not_the_slot(self):
        for name, kwargs in (("dry run", {"dry": True}), ("gpu", {"held": "the GPU holds ollama x 1 GB"})):
            with self.subTest(name):
                _, popen, _ = self.fill(**kwargs)
                popen.assert_not_called()
                self.assertIsNone(self.marked())


class WaitsForTheSlot(Base):
    def run_wait(self, holders, limit=None):
        clock = [0.0]
        sleeps = []
        calls = []

        def sleep(seconds):
            sleeps.append(seconds)
            clock[0] += seconds

        def fill():
            calls.append(self.marked())

        with mock.patch("tasks.dispatch_hold.dispatch_gate.slot_holder", side_effect=holders), \
                mock.patch.object(dispatch_hold, "LIMIT_S", limit or dispatch_hold.LIMIT_S):
            got = dispatch_hold.wait(self.cfg, fill, sleep, lambda: clock[0])
        return got, sleeps, calls

    def test_fill_runs_once_when_the_slot_frees_with_the_waiter_already_ended(self):
        for name, holders, polls in (("free at once", [""], 0), ("freed later", ["a 1m", "a 2m", ""], 2)):
            with self.subTest(name):
                self.mark(os.getpid())
                got, sleeps, calls = self.run_wait(holders)
                self.assertTrue(got)
                self.assertEqual(len(sleeps), polls)
                self.assertEqual(calls, [None])

    def test_a_slot_held_to_the_limit_ends_the_waiter_without_running_fill(self):
        self.mark(os.getpid())
        got, sleeps, calls = self.run_wait(["a 1m"] * 100, limit=3 * dispatch_hold.POLL_S)
        self.assertFalse(got)
        self.assertEqual((len(sleeps), calls), (3, []))
        self.assertIsNone(self.marked())

    def test_the_waiter_leaves_another_waiters_mark_alone(self):
        self.mark(os.getpid() + 1)
        self.run_wait([""])
        self.assertEqual(self.marked(), os.getpid() + 1)


if __name__ == "__main__":
    unittest.main()
