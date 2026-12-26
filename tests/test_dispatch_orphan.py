"""`dispatch fix` on an open pull request no job holds: it adopts it and queues the fix round once a review item holds at its head."""

import clean_env  # noqa: F401  # isort: skip
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_end, dispatch_state  # noqa: E402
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

    def test_unreadable_items_or_a_closed_pull_request_adopt_nothing(self):
        self.held_items.side_effect = dispatch_end.ReviewUnread("no records")
        self.assertEqual(self.fix(self.hub()), 1)
        self.assertIn("review items could not be read: no records", self.said[-1])
        self.assertEqual(self.fix(self.hub(state="CLOSED")), 1)
        self.assertEqual((self.disk(), self.popen.call_count), ([], 0))


if __name__ == "__main__":
    unittest.main()
