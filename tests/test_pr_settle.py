"""Tests of settled heads (ADR-0024): a later head waits for its checks or fifteen quiet minutes, and a head replaced first is skipped, one in three with a shadow read."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import pool_budget, pr_review, pr_settle, pr_watch, worker_pool  # noqa: E402
from test_pr_review import PullTestCase, blocker  # noqa: E402
from test_pr_watch import TASK  # noqa: E402
from test_worker_pool import LIGHT, POOL  # noqa: E402

T0 = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


class SettleTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.now = T0
        patcher = mock.patch.object(pr_settle, "clock", lambda: self.now)
        patcher.start()
        self.addCleanup(patcher.stop)

    def checks(self, state):
        self.fake.status["statuses"] = [{"context": "ci-result", "state": state}]

    def watch(self):
        line, = pr_watch.watch_once(self.board, "demo", self.gh)
        return line

    def push(self, line):
        self.fake.pull["head"]["sha"] = self.commit_on(self.fake.pull["head"]["sha"],
                                                       "core/a.cpp", line)
        return self.fake.pull["head"]["sha"]

    def read_and_hold(self):
        """The head's read answered with a blocker and its REQUEST_CHANGES posted,
        or from the third round on, its COMMENT for the owner (ADR-0034)."""
        rec = json.loads(pr_review.record_path(self.board, "owner/demo", 5,
                                               self.fake.pull["head"]["sha"]).read_text())
        self.answer(rec["task_id"], [blocker()])
        self.assertRegex(self.watch(), r"^#5 posted: (REQUEST_CHANGES|COMMENT)")

    def test_a_later_head_settles_then_is_read_only_once_its_checks_pass(self):
        self.checks("pending")
        self.assertRegex(self.watch(), rf"^#5 skipped: no pool read: checks running at {self.head[:12]}")
        self.checks("success")
        self.assertRegex(self.watch(), rf"^#5 submitted: read {TASK} at {self.head[:12]}")
        self.read_and_hold()
        cases = [("quiet minutes", timedelta(minutes=15), "pending", "checks running at {} (1 pending)"),
                 ("checks finished", timedelta(minutes=1), "failure", "checks failed at {} (ci-result=failure)")]
        for name, wait, then, held in cases:
            with self.subTest(name):
                self.checks("pending")
                head = self.push(f"int {name.split()[0]} = 1;\n")
                start = self.now
                self.assertTrue(self.watch().startswith(
                    f"#5 settling: {head[:12]} waits for its checks (1 pending) or 15 more quiet minutes"))
                self.now = start + timedelta(minutes=14, seconds=30)
                self.assertRegex(self.watch(), r"or 1 more quiet minutes$")
                self.now, _ = start + wait, self.checks(then)
                self.assertTrue(self.watch().startswith(f"#5 skipped: no pool read: {held.format(head[:12])}; "))
                self.assertFalse(pr_review.record_path(self.board, "owner/demo", 5, head).is_file())
                self.checks("success")
                self.assertRegex(self.watch(), rf"^#5 submitted: read {TASK} at {head[:12]}")
                self.read_and_hold()

    def test_a_head_replaced_before_it_settles_is_skipped_one_in_three_with_a_shadow_read(self):
        self.configure(pool=POOL, worktrees="trees")
        self.watch()
        self.read_and_hold()
        cases = [("every head", 1, True), ("no head", 2 ** 200, False)]
        for name, every, shadowed in cases:
            with self.subTest(name), mock.patch.object(pr_settle, "SHADOW_EVERY", every):
                self.checks("pending")
                skipped = self.push(f"int {name.split()[0]}_a = 1;\n")
                self.assertRegex(self.watch(), r"^#5 settling: ")
                head = self.push(f"int {name.split()[0]}_b = 1;\n")
                line = self.watch()
                self.assertIn(f"(skipped {skipped[:12]}, replaced before it settled", line)
                rows = pr_settle.skipped_path(self.board).read_text().splitlines()
                row = json.loads(rows[-1])
                self.assertEqual((row["pr"], row["head"], row["replaced_by"]), (5, skipped, head))
                self.assertEqual(row["shadow_task"] is not None, shadowed, row)
                if shadowed:
                    self.assertIn(f"; shadow read {row['shadow_task']})", line)
                    self.assert_shadow(row["shadow_task"], skipped)
                self.now += timedelta(minutes=15)
                self.checks("success")
                self.assertRegex(self.watch(), rf"^#5 submitted: read {TASK} at {head[:12]}")
                self.read_and_hold()
        self.push("int read = 1;\n")
        self.assertNotIn("skipped", self.watch())

    def assert_shadow(self, task_id, head):
        task = self.record(task_id)
        self.assertEqual((task["caller"], task["workers"], task["commit"]),
                         ("pr-shadow-5", ["havne-sub-pool-*"], head))
        self.assertEqual(task["payload"]["question"], pr_review.QUESTION.format(n=5))
        row = next(r for r in worker_pool.eligible(self.board, "demo",
                                                   pool_budget.pool_spec(self.board, "demo"))
                   if r["task_id"] == task_id)
        self.assertEqual(worker_pool.planned_model(
            self.board, "demo", pool_budget.pool_spec(self.board, "demo"), row), LIGHT)
        self.assertNotIn(task_id, [r["task_id"] for r in self.board.list("open", 10 ** 6,
                                                                         worker="stdio")])
        proj = pr_review.github_project(self.board, "demo")
        tree = json.loads(pr_settle.skipped_path(self.board).read_text().splitlines()[-1])
        self.assertEqual(pr_settle.prune(self.board, proj), [])
        self.board.claim(task_id, "havne-sub-pool-1")
        self.board.submit_result(task_id, "havne-sub-pool-1", [], "Read core/a.cpp (full).")
        self.assertEqual(pr_settle.prune(self.board, proj), [f"removed {tree['worktree']}"])
        self.assertFalse(Path(tree["worktree"]).exists())


if __name__ == "__main__":
    unittest.main()
