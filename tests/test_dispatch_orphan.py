"""`dispatch fix` on an open pull request no job holds: it adopts it and queues the fix round once a review item holds at its head."""

import clean_env  # noqa: F401  # isort: skip
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import lane_config, lane_status, lanes, owner  # noqa: E402
from tasks import dispatch, dispatch_end, dispatch_state  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402

HEAD = "a" * 40
ITEMS = ["blocker src/a.py:3: the guard is missing", "nit src/b.py:9: a name"]


class Orphan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_config(Path(self.tmp.name))
        self.said = []
        self.popen = mock.Mock(return_value=SimpleNamespace(pid=4242))
        for name, value in (("held_items", ITEMS), ("reason", None)):
            patcher = mock.patch(f"tasks.{'dispatch_end' if name == 'held_items' else 'stop_writes'}.{name}", return_value=value)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        self.lanes = self.patch("tasks.dispatch_orphan.lanes.read", return_value=lanes.Lanes("demo"))
        self.project = self.patch("tasks.dispatch_orphan.load_project", return_value=SimpleNamespace(root=Path(self.tmp.name)))
        self.patch("tasks.dispatch_orphan.lane_config.status", return_value={})
        self.patch("tasks.dispatch_orphan.lane_status.trunk_name", return_value="origin/dev")
        self.cell = self.patch("tasks.dispatch_orphan.lane_open.status_text", side_effect=lambda proj, key, text: text)

    def patch(self, target, **kw):
        patcher = mock.patch(target, **kw)
        started = patcher.start()
        self.addCleanup(patcher.stop)
        return started

    def disk(self):
        return dispatch_state.read_all(self.cfg.state_dir)

    def fix(self, hub, asked=True, dry=False):
        return dispatch.handle_pull(self.cfg, 486, self.said.append, hub, lambda key, text: text, self.popen, None, asked, dry)

    def hub(self, **kw):
        return FakeHub(raw_pull(number=486, head=HEAD, branch="llmorc2/fix-x", **kw))

    def test_a_held_item_adopts_the_pull_request_and_starts_the_fix_round_on_its_own_branch(self):
        hub = self.hub()
        self.assertEqual(self.fix(hub), 0, self.said)
        first, fix = self.disk()
        self.assertEqual((first["item"], first["state"], first["pr"], first["branch"], first["head"]),
                         ("pr-486", "held", 486, "llmorc2/fix-x", HEAD))
        self.assertEqual((fix["kind"], fix["pr"], fix["branch"], fix["head"], fix["round"]), ("fix", 486, "llmorc2/fix-x", HEAD, 1))
        self.assertTrue(fix["note"].startswith("held: 2 review items hold at the head: blocker src/a.py:3"))
        self.assertEqual(self.popen.call_count, 1)
        self.assertIn("fix job 1 for #486 started", self.said[-1])

    def test_nothing_holding_adopts_nothing_and_says_so(self):
        self.held_items.return_value = []
        self.assertEqual(self.fix(self.hub()), 1)
        self.assertEqual((self.disk(), self.popen.call_count), ([], 0))
        self.assertEqual(self.said[-1], "#486 is not a dispatcher job's pull request, and no review item holds at its head")

    def test_an_event_never_adopts_it(self):
        self.assertEqual(self.fix(self.hub(), asked=False), 1)
        self.assertEqual((self.disk(), self.popen.call_count), ([], 0))

    def test_a_dry_run_names_the_round_and_writes_nothing(self):
        self.assertEqual(self.fix(self.hub(), dry=True), 0)
        self.assertEqual((self.disk(), self.popen.call_count), ([], 0))
        self.assertIn("dry run: would start a fix job: held: 2 review items", self.said[-1])

    def test_a_job_running_on_the_branch_adopts_nothing(self):
        live = dispatch_state.new_record("other", "task", "t", "sonnet", "high", False, None)
        live.update(branch="llmorc2/fix-x", state="running", runner_pid=os.getpid())
        dispatch_state.write(self.cfg.state_dir, live)
        self.assertEqual(self.fix(self.hub()), 1)
        self.assertIn("a job is running on llmorc2/fix-x", self.said[-1])
        self.assertEqual(([r["item"] for r in self.disk()], self.popen.call_count), (["other"], 0))

    def test_a_live_lane_on_the_branch_adopts_nothing(self):
        tree = owner.Tree("x/lane-tree", "b" * 40, "llmorc2/fix-x", None, False)
        row = lanes.Row(lane_status.Status("llmorc2", "fix x", tree=tree, committed=time.time()), changes=0)
        self.lanes.return_value = lanes.Lanes("demo", rows=[row])
        self.assertEqual(self.fix(self.hub()), 1)
        self.assertEqual(self.said[-1], "#486: lane llmorc2 holds llmorc2/fix-x, so it is not adopted")
        self.assertEqual((self.disk(), self.popen.call_count), ([], 0))

    def test_a_quiet_lane_on_the_branch_does_not_hold_it(self):
        tree = owner.Tree("x/lane-tree", "b" * 40, "llmorc2/fix-x", None, False)
        row = lanes.Row(lane_status.Status("llmorc2", "fix x", tree=tree, committed=time.time() - 99 * 3600), changes=0)
        self.lanes.return_value = lanes.Lanes("demo", rows=[row])
        self.assertEqual(self.fix(self.hub()), 0, self.said)
        self.assertEqual(self.popen.call_count, 1)

    def test_a_closed_row_with_a_fresh_worktree_left_behind_does_not_hold_the_branch(self):
        tree = owner.Tree("x/lane-tree", "b" * 40, "llmorc2/fix-x", None, False)
        row = lanes.Row(lane_status.Status("havne4", "docs/adr-kline-recovery", tree=tree, committed=time.time()), changes=0)
        self.lanes.return_value = lanes.Lanes("demo", rows=[row])
        self.cell.side_effect = lambda proj, key, text: "CLOSED"
        self.assertEqual(self.fix(self.hub()), 0, self.said)
        self.assertEqual(self.popen.call_count, 1)

    def test_a_closed_row_that_also_reads_running_still_holds_the_branch(self):
        tree = owner.Tree("x/lane-tree", "b" * 40, "llmorc2/fix-x", None, False)
        row = lanes.Row(lane_status.Status("havne4", "fix x", tree=tree, committed=time.time()), changes=0)
        self.lanes.return_value = lanes.Lanes("demo", rows=[row])
        self.cell.side_effect = lambda proj, key, text: "running; closed #3"
        self.assertEqual(self.fix(self.hub()), 1)
        self.assertIn("lane havne4 holds llmorc2/fix-x", self.said[-1])

    def test_an_unnamed_worktree_is_never_read_as_closed(self):
        tree = owner.Tree("x/lane-tree", "b" * 40, "llmorc2/fix-x", None, False)
        row = lanes.Row(lane_status.Status(lanes.NO_ROW, "", tree=tree, committed=time.time()), changes=0)
        self.lanes.return_value = lanes.Lanes("demo", rows=[row])
        self.cell.side_effect = lambda proj, key, text: "CLOSED"
        self.assertEqual(self.fix(self.hub()), 1)
        self.assertIn("an unnamed worktree holds llmorc2/fix-x", self.said[-1])

    def test_a_status_cell_that_cannot_be_read_adopts_nothing(self):
        tree = owner.Tree("x/lane-tree", "b" * 40, "llmorc2/fix-x", None, False)
        row = lanes.Row(lane_status.Status("havne4", "x", tree=tree, committed=time.time() - 99 * 3600), changes=0)
        self.lanes.return_value = lanes.Lanes("demo", rows=[row])
        self.cell.side_effect = lane_config.LaneConfigError("no board")
        self.assertEqual(self.fix(self.hub()), 1)
        self.assertIn("the lanes could not be read (no board)", self.said[-1])

    def test_a_project_with_no_board_judges_the_row_by_busy_alone(self):
        tree = owner.Tree("x/lane-tree", "b" * 40, "llmorc2/fix-x", None, False)
        row = lanes.Row(lane_status.Status("havne4", "fix x", tree=tree, committed=time.time()), changes=0)
        self.lanes.return_value = lanes.Lanes("demo", rows=[row])
        self.cell.side_effect = lane_config.NoBoard("lanes.json has no board")
        self.assertEqual(self.fix(self.hub()), 1)
        self.assertIn("lane havne4 holds llmorc2/fix-x", self.said[-1])

    def test_a_lane_named_by_the_pull_request_number_holds_it(self):
        row = lanes.Row(lane_status.Status("llmorc3", "review #486", committed=time.time()), changes=0, pr={"number": 486})
        self.lanes.return_value = lanes.Lanes("demo", rows=[row])
        self.assertEqual(self.fix(self.hub()), 1)
        self.assertIn("lane llmorc3 holds llmorc2/fix-x", self.said[-1])

    def test_each_unreadable_input_adopts_nothing_and_names_the_read_that_failed(self):
        down = self.hub()
        down.down = True
        cases = [
            ("GitHub", down, None, None, "#486: not adopted, the pull request could not be read: network down"),
            ("review items", self.hub(), self.held_items, dispatch_end.ReviewUnread("no records"),
             "#486: not adopted, the review items could not be read: no records"),
            ("lanes", self.hub(), self.lanes, lane_config.LaneConfigError("no lanes.json"),
             "#486: the lanes could not be read (no lanes.json) and no lane is ruled out, so it is not adopted"),
            ("project", self.hub(), self.project, ProjectError("no project"),
             "#486: the lanes could not be read (no project) and no lane is ruled out, so it is not adopted"),
        ]
        for name, hub, patched, error, line in cases:
            with self.subTest(name):
                if patched is not None:
                    patched.side_effect = error
                self.assertEqual(self.fix(hub), 1)
                self.assertEqual(self.said[-1], line)
                self.assertEqual((self.disk(), self.popen.call_count), ([], 0))
                if patched is not None:
                    patched.side_effect = None

    def test_a_closed_pull_request_adopts_nothing(self):
        self.assertEqual(self.fix(self.hub(state="CLOSED")), 1)
        self.assertEqual((self.disk(), self.popen.call_count), ([], 0))


if __name__ == "__main__":
    unittest.main()
