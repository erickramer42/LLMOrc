"""Tests of a safety pull request's read held for the pool and read again from outside it (pr_pool_read), on a fake gh."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import pr_pool_read, pr_review, pr_watch  # noqa: E402
from tasks.board import TaskError  # noqa: E402
from test_pr_review import PullTestCase  # noqa: E402
from test_worker_pool import POOL  # noqa: E402

TASK = r"task_\d{8}_\d{6}_[0-9a-f]{6}"
PATTERN = POOL["workers"] + "*"
SHADOW = "stdio-d7a34c9c0dcb47ae"


class PoolReadTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.configure(pool=POOL)
        self.fake.pull["labels"] = [{"name": "safety"}]

    def mark(self, label="safety"):
        """Gives the project its coordination rule, with the safety label."""
        self.configure(coordination={"lane_prefix": "lane", "coordinator": "lane1",
                                     "state_dir": str(self.tmp), "safety_label": label})

    def test_a_labeled_pull_requests_read_is_held_for_the_pool_and_a_stdio_claim_is_refused(self):
        self.mark()
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertEqual(rec["held_for"], [PATTERN])
        self.assertEqual(self.record(rec["task_id"])["workers"], [PATTERN])
        for worker in (SHADOW, "lumo"):
            with self.subTest(worker=worker), self.assertRaisesRegex(
                    TaskError, rf"held for workers matching {POOL['workers']}\*"):
                self.board.claim(rec["task_id"], worker)
        self.board.claim(rec["task_id"], POOL["workers"] + "1")
        self.assertEqual(self.record(rec["task_id"])["claim"]["worker"], POOL["workers"] + "1")

    def unheld(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertNotIn("held_for", rec)
        self.assertIsNone(self.record(rec["task_id"]).get("workers"))

    def test_a_read_with_no_coordination_rule_is_any_workers(self):
        self.unheld()

    def test_a_read_labeled_other_than_the_projects_safety_label_is_any_workers(self):
        self.mark("danger")
        self.unheld()

    def test_only_a_pool_worker_outside_stdio_and_the_shadow_readers_is_a_pool_reader(self):
        proj = pr_review.github_project(self.board, "demo")
        self.assertTrue(pr_pool_read.pool_reader(proj, POOL["workers"] + "1"))
        for worker in (SHADOW, "stdio", "lumo", ""):
            self.assertFalse(pr_pool_read.pool_reader(proj, worker), worker)

    def test_a_comment_a_reader_outside_the_pool_posted_is_read_again_held_at_the_same_head(self):
        old = pr_review.submit(self.board, "demo", 5, self.gh)["task_id"]
        self.board.claim(old, SHADOW)
        self.board.submit_result(old, SHADOW, [], "Read core/a.cpp (full).")
        path = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        record = json.loads(path.read_text(encoding="utf-8"))
        posted = {"event": pr_review.COMMENT, "body": "A read.", "commit_id": self.head}
        pr_review._save(path, {**record, "review": posted})
        self.mark()
        line, *_ = pr_watch.watch_pull(self.board, "demo", 5, self.gh)
        self.assertRegex(line, rf"^#5 submitted: read ({TASK}) at {self.head[:12]} held for "
                               rf"{POOL['workers']}\*, replacing {old} \(read by {SHADOW}, not a pool "
                               r"reader, on a safety pull request\)$")
        new = line.split()[3]
        record = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((record["task_id"], record["head"], record["held_for"], record["review"]),
                         (new, self.head, [PATTERN], None))
        self.assertEqual(record["earlier_reads"][-1]["task_id"], old)
        self.assertEqual(record["earlier_reads"][-1]["review"], posted)
        with self.assertRaisesRegex(TaskError, "held for workers matching"):
            self.board.claim(new, SHADOW)
        again, *_ = pr_watch.watch_pull(self.board, "demo", 5, self.gh)
        self.assertEqual(again, f"#5 waiting: read {new} is open")

    def test_a_read_by_the_pool_or_held_for_it_or_a_request_for_changes_is_not_read_again(self):
        self.mark()
        proj = pr_review.github_project(self.board, "demo")
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.board.claim(rec["task_id"], POOL["workers"] + "1")
        self.board.submit_result(rec["task_id"], POOL["workers"] + "1", [], "Read core/a.cpp (full).")
        posted = {**rec, "review": {"event": pr_review.COMMENT}}
        self.assertIsNone(pr_pool_read.off_pool(self.board, proj, ["safety"], posted))
        unheld = {k: v for k, v in posted.items() if k != "held_for"}
        self.assertIsNone(pr_pool_read.off_pool(self.board, proj, ["safety"], unheld))
        self.assertIsNone(pr_pool_read.off_pool(self.board, proj, [], unheld))
        changes = {**unheld, "review": {"event": pr_review.REQUEST_CHANGES}}
        self.assertIsNone(pr_pool_read.off_pool(self.board, proj, ["safety"], changes))
