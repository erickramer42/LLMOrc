"""`dispatch requeue`: a dropped job's item runs again under its own id, the old records kept as superseded."""

import clean_env  # noqa: F401  # isort: skip
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_queue, dispatch_requeue, dispatch_stale, dispatch_state  # noqa: E402
from tasks.dispatch_config import DispatchError  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

LINE = "- do x [ready: sonnet high slug=x]"


class RequeueCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = make_config(Path(tmp.name))
        self.out = []

    def put(self, state, rnd=0, item="x", **kw):
        rec = dispatch_state.new_record(item, "task", "do x", "sonnet", "high", False, None, rnd)
        rec.update(state=state, **kw)
        dispatch_state.write(self.cfg.state_dir, rec)

    def records(self):
        return dispatch_state.read_all(self.cfg.state_dir)

    def plan(self):
        items, _ = dispatch_queue.parse([LINE])
        entries, have = dispatch_queue.plan(items, self.records(), 3, 3)
        return entries, have

    def test_a_dropped_item_is_listed_as_having_a_job_until_it_is_requeued(self):
        self.put("dropped")
        self.assertEqual(self.plan(), ([], ["x"]))
        dispatch_requeue.requeue(self.cfg, "x", "prepare fixed", self.out.append)
        entries, have = self.plan()
        self.assertEqual(([e.item.id for e in entries], [e.blocker for e in entries], have), (["x"], [None], ["x-was1"]))

    def test_the_records_are_kept_renamed_and_marked_superseded(self):
        self.put("unfinished", rnd=0, branch="dispatch/x")
        self.put("dropped", rnd=1, branch="dispatch/x")
        dispatch_requeue.requeue(self.cfg, "x", " prepare fixed ", self.out.append)
        recs = self.records()
        self.assertEqual([(r["item"], r["round"], r["state"]) for r in recs], [("x-was1", 0, "unfinished"), ("x-was1", 1, "dropped")])
        for rec in recs:
            self.assertEqual((rec["superseded_why"], rec["requeued"], rec["branch"]), ("prepare fixed", "x", "dispatch/x"))
            self.assertTrue(rec["superseded"])
        self.assertEqual(sorted(p.name for p in dispatch_state.jobs_dir(self.cfg.state_dir).glob("*.json")), ["x-was1-0.json", "x-was1-1.json"])
        self.assertIn("x requeued", self.out[0])

    def test_a_second_requeue_takes_the_next_name(self):
        self.put("dropped")
        dispatch_requeue.requeue(self.cfg, "x", "one", self.out.append)
        self.put("dropped")
        dispatch_requeue.requeue(self.cfg, "x", "two", self.out.append)
        self.assertEqual(sorted({r["item"] for r in self.records()}), ["x-was1", "x-was2"])

    def test_only_a_dropped_item_is_requeued(self):
        for state in ("running", "blocked", "merged", "unfinished"):
            with self.subTest(state):
                self.put(state)
                with self.assertRaises(DispatchError) as ctx:
                    dispatch_requeue.requeue(self.cfg, "x", "why", self.out.append)
                self.assertIn(f"x is {state}", str(ctx.exception))
                self.assertEqual({r["item"] for r in self.records()}, {"x"})

    def test_it_needs_a_reason_a_record_and_no_batch(self):
        with self.assertRaises(DispatchError):
            dispatch_requeue.requeue(self.cfg, "x", " ", self.out.append)
        with self.assertRaises(DispatchError) as ctx:
            dispatch_requeue.requeue(self.cfg, "x", "why", self.out.append)
        self.assertIn("no job record", str(ctx.exception))
        self.put("dropped", batch="batch-1")
        with self.assertRaises(DispatchError) as ctx:
            dispatch_requeue.requeue(self.cfg, "x", "why", self.out.append)
        self.assertIn("batch", str(ctx.exception))

    def test_a_dry_run_writes_nothing(self):
        self.put("dropped")
        dispatch_requeue.requeue(self.cfg, "x", "why", self.out.append, dry_run=True)
        self.assertEqual({r["item"] for r in self.records()}, {"x"})
        self.assertIn("would be requeued", self.out[0])

    def test_a_pull_request_of_the_dropped_job_is_named_and_left(self):
        self.put("dropped", pr=5)
        dispatch_requeue.requeue(self.cfg, "x", "why", self.out.append)
        self.assertTrue(any("#5" in line and "not touched" in line for line in self.out))

    def test_the_new_job_takes_a_branch_and_a_worktree_folder_the_old_one_did_not(self):
        self.put("dropped", branch="dispatch/x")
        dispatch_requeue.requeue(self.cfg, "x", "why", self.out.append)
        item = dispatch_queue.parse([LINE])[0][0]
        rec = dispatch._new(self.cfg, item, self.records())
        self.assertEqual((rec["item"], rec["branch"], dispatch_state.tree_stem(rec)), ("x", "dispatch/x-2", "x-2"))
        dispatch_state.write(self.cfg.state_dir, rec)
        self.assertEqual(dispatch_state.branch_for("x", self.records()), "dispatch/x-3")

    def test_an_item_never_requeued_keeps_its_plain_branch_and_folder(self):
        item = dispatch_queue.parse([LINE])[0][0]
        rec = dispatch._new(self.cfg, item, self.records())
        self.assertEqual((rec["branch"], dispatch_state.tree_stem(rec)), ("dispatch/x", "x"))

    def test_the_stale_check_reads_the_new_branch_not_the_old_one(self):
        self.put("dropped", branch="dispatch/x")
        dispatch_requeue.requeue(self.cfg, "x", "why", self.out.append)
        item = dispatch_queue.parse([LINE])[0][0]
        asked = []

        def run(cmd, **kw):
            asked.append(cmd[-1])
            return type("R", (), {"returncode": 0, "stdout": ""})()

        self.assertIsNone(dispatch_stale.reason(self.cfg, item, self.records(), run))
        self.assertEqual(asked, ["dispatch/x-2"])


if __name__ == "__main__":
    unittest.main()
