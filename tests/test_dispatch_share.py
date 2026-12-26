"""The machine share of dispatch starts: free memory sizes one cap, the places go round-robin between projects, a trunk item goes first."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_queue, dispatch_share, dispatch_state  # noqa: E402
from tasks.dispatch_config import DispatchError  # noqa: E402
from tests.dispatch_fakes import completed, make_config  # noqa: E402

NOW = datetime(2026, 12, 26, 12, 0).astimezone()


def entry(line):
    item, problem = dispatch_queue.parse_line(1, line)
    assert item is not None, problem
    return dispatch_queue.Entry(item, None)


def ids(entries):
    return [e.item.id for e in entries]


class Allot(unittest.TestCase):
    def test_places_go_round_robin_between_two_projects_from_the_one_after_the_last_served(self):
        wants = {"havne": [False] * 3, "llmorch": [False] * 2}
        self.assertEqual(dispatch_share.allot(wants, 3, None), {"havne": 2, "llmorch": 1})
        self.assertEqual(dispatch_share.allot(wants, 3, "havne"), {"havne": 1, "llmorch": 2})
        self.assertEqual(dispatch_share.allot(wants, 1, "llmorch"), {"havne": 1, "llmorch": 0})
        self.assertEqual(dispatch_share.allot(wants, 9, "havne"), {"havne": 3, "llmorch": 2})

    def test_a_trunk_item_on_either_project_takes_the_place_ahead_of_the_turn(self):
        wants = {"havne": [False, False], "llmorch": [True, False]}
        self.assertEqual(dispatch_share.allot(wants, 1, "llmorch"), {"havne": 0, "llmorch": 1})
        self.assertEqual(dispatch_share.allot({"havne": [True], "llmorch": [False]}, 1, "havne"), {"havne": 1, "llmorch": 0})

    def test_unread_free_memory_starts_every_ready_item(self):
        self.assertEqual(dispatch_share.allot({"a": [False, False], "b": [True]}, None, None), {"a": 2, "b": 1})


class Places(unittest.TestCase):
    def test_free_memory_over_the_floor_sizes_the_places_at_job_gb_each(self):
        self.assertEqual(dispatch_share.places(6.5, 4.0, 1.0), 2)
        self.assertEqual(dispatch_share.places(8.5, 4.0, 2.0), 2)
        self.assertEqual(dispatch_share.places(6.0, 4.0, 1.0), 2)
        self.assertEqual(dispatch_share.places(3.0, 4.0, 1.0), 0)
        self.assertEqual(dispatch_share.places(9.0, 4.0, 1.0, young=2), 3)
        self.assertIsNone(dispatch_share.places(None, 4.0, 1.0))

    def test_a_job_started_minutes_ago_counts_against_the_places(self):
        fresh = dispatch_state.new_record("a", "task", "a", "opus", "high", False, None)
        old = dict(fresh, started=(NOW - timedelta(minutes=20)).isoformat())
        fresh["started"] = (NOW - timedelta(minutes=1)).isoformat()
        done = dict(fresh, state="draft")
        self.assertEqual(dispatch_share.young([fresh, old, done], NOW, live=lambda r: True), 1)

    def test_the_machine_block_is_checked(self):
        self.assertEqual(dispatch_share.parse(None), dispatch_share.Machine(1.0, None))
        self.assertEqual(dispatch_share.parse({"job_gb": 2, "floor_gb": 3}), dispatch_share.Machine(2.0, 3.0))
        for bad in ({"job_gb": 0}, {"job_gb": True}, {"floor_gb": -1}, {"jobs": 1}, []):
            with self.subTest(bad=bad), self.assertRaises(DispatchError):
                dispatch_share.parse(bad)


class Take(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / "projects.json"
        self.file.write_text(json.dumps({"machine": {"job_gb": 2, "floor_gb": 4},
                                         "projects": {"demo": {"dispatch": {}}, "havne": {"dispatch": {}}}}), encoding="utf-8")
        self.cfg = make_config(self.root, projects_file=self.file, min_free_gb=1.0)
        self.share = self.root / "share.json"
        self.said = []
        self.mine = [entry("- one [ready: sonnet high]"), entry("- two [ready: sonnet high]")]
        self.theirs = [dispatch_share.Other("havne", (entry("- h one [ready: opus high]"), entry("- h two [ready: opus high]")), ())]

    def take(self, free, mine=None, others=None, now=NOW, dry=False):
        return dispatch_share.take(self.cfg, self.mine if mine is None else mine, [], free,
                                   self.theirs if others is None else others, self.said.append, dry=dry, now=now, path=self.share)

    def test_two_projects_take_turns_at_the_places_free_memory_sizes(self):
        self.assertEqual(ids(self.take(8.5)), ["one"])
        self.assertEqual(json.loads(self.share.read_text(encoding="utf-8"))["last"], "demo")
        self.assertIn("havne", json.loads(self.share.read_text(encoding="utf-8"))["owed"])
        self.assertEqual(ids(self.take(6.5)), [])
        self.assertTrue(self.said[-1].startswith("two waits: free memory 6.5 GB takes 1 more job(s)"), self.said)
        self.assertTrue(self.said[-1].endswith("the turn gives places to havne"), self.said)

    def test_a_trunk_item_starts_first_and_keeps_the_turn(self):
        mine = [entry("- one [ready: sonnet high]"), entry("- fix the red trunk [ready: sonnet high trunk slug=fix]")]
        self.share.write_text(json.dumps({"last": "demo", "owed": {}}), encoding="utf-8")
        self.assertEqual(ids(self.take(6.5, mine=mine)), ["fix"])
        self.assertEqual(json.loads(self.share.read_text(encoding="utf-8"))["last"], "demo")

    def test_a_project_that_leaves_its_place_untaken_gives_up_its_turn(self):
        late = (NOW - timedelta(minutes=dispatch_share.OWED_MIN + 1)).isoformat()
        self.share.write_text(json.dumps({"last": "demo", "owed": {"havne": late}}), encoding="utf-8")
        self.assertEqual(ids(self.take(8.5)), ["one", "two"])
        self.assertEqual(json.loads(self.share.read_text(encoding="utf-8"))["owed"], {"havne": late})

    def test_free_memory_under_the_floor_starts_nothing_and_says_why(self):
        self.assertEqual(ids(self.take(5.0, others=[])), [])
        self.assertIn("takes 0 more job(s) over the floor 4 GB", self.said[0])
        self.assertFalse(self.share.exists())

    def test_a_dry_run_writes_no_turn(self):
        self.assertEqual(ids(self.take(8.5, dry=True)), ["one"])
        self.assertFalse(self.share.exists())


class Plan(unittest.TestCase):
    def test_a_trunk_item_is_planned_ahead_of_the_queue_order(self):
        items = [entry("- one [ready: sonnet high]").item, entry("- fix [ready: sonnet high trunk]").item]
        out, _ = dispatch_queue.plan(items, [], 1, 4)
        self.assertEqual([(e.item.id, e.blocker is None) for e in out], [("fix", True), ("one", False)])


class Fill(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = make_config(Path(tmp.name), max_jobs=3, min_free_gb=4.0)
        for patch in (mock.patch("tasks.dispatch.lines_of", return_value=["- one [ready: sonnet high]", "- two [ready: sonnet high]"]),
                      mock.patch("tasks.stop_writes.reason", return_value=None)):
            patch.start()
            self.addCleanup(patch.stop)
        self.popen = mock.Mock(side_effect=[SimpleNamespace(pid=101), SimpleNamespace(pid=102)])

    def test_the_fill_starts_only_as_many_jobs_as_free_memory_takes_under_max_jobs(self):
        said = []
        self.assertEqual(dispatch.fill(self.cfg, said.append, popen=self.popen, run=lambda *a, **k: completed(), free=lambda: 5.5), 1)
        self.assertEqual(self.popen.call_count, 1)
        self.assertTrue(any(line.startswith("two waits: free memory 5.5 GB") for line in said), said)


if __name__ == "__main__":
    unittest.main()
