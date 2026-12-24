"""Tests of merge-review's cold reads of merged commits (ADR-0080), with the route's command faked and no network."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import merge_review, pool_budget, pr_review  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402
from test_pool_route import ROUTE, SIDE, USED  # noqa: E402
from test_pr_review import NEW_LINE, PullTestCase, blocker  # noqa: E402
from test_tasks import _git  # noqa: E402
from test_worker_pool import NOTE, POOL, FakeCli  # noqa: E402

READ_USD = 0.025
SINCE = datetime(2030, 1, 1, 9, 0, tzinfo=timezone.utc)
OTHER = {"finding": 1, "severity": "concern", "file": "core/a.cpp", "quote": "int count = 0;",
         "claim": "count = 0 is never reset after tick() stops at 10."}


def reply(items=(), note=NOTE):
    return {"is_error": False, "result": json.dumps({"items": list(items), "note": note}),
            "num_turns": 1, "duration_ms": 10, "modelUsage": {SIDE: USED}}


def commit(root, *args, hour):
    when = f"2030-01-01T{hour:02d}:00:00+00:00"
    env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                   cwd=root, env=env, check=True, capture_output=True)
    return _git(root, "rev-parse", "HEAD")


class MergeReviewTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.configure(pool={**POOL, "uncopied_route": ROUTE, "merge_review": {"daily_usd": 1}},
                       worktrees="../trees")
        root = self.root = self.tmp / "proj"
        (root / "core" / "a.cpp").write_text(
            (self.work / "core" / "a.cpp").read_text(encoding="utf-8"), encoding="utf-8")
        self.squash = commit(root, "commit", "-qam", "bound the counter (#5)", hour=10)
        _git(root, "checkout", "-qb", "docs")
        (root / "README.md").write_text("A bounded counter.\n", encoding="utf-8")
        commit(root, "commit", "-qam", "say it is bounded", hour=11)
        _git(root, "checkout", "-q", "main")
        self.merge = commit(root, "merge", "--no-ff", "-q", "-m",
                            "Merge pull request #6 from owner/docs", "docs", hour=12)

    def run_pass(self, cli, **kw):
        return merge_review.run_pass(self.board, "demo", since=SINCE, ref="main", run=cli, **kw)

    def ledger(self):
        return pool_budget.entries(pool_budget.ledger_path(self.board, "demo"))

    def seed(self, cost, route):
        pool_budget.append(pool_budget.ledger_path(self.board, "demo"), [
            {"day": pool_budget.day_of(datetime.now()), "time": datetime.now().astimezone()
             .isoformat(), "outcome": "done", "cost_usd": cost, "model": SIDE, "pr": None,
             "task_id": "t", "route": route}])

    def record(self, sha):
        path = merge_review.record_path(self.board, "owner/demo", sha)
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

    def test_each_merge_is_read_once_from_its_first_parent_through_the_route(self):
        cli = FakeCli(reply([blocker()]), reply(note="Read README.md (full)."))
        out = self.run_pass(cli)
        self.assertEqual([(m["pr"], m["status"]) for m in out["merges"]], [(5, "done"), (6, "done")])
        self.assertFalse(merge_review.failed(out))
        self.assertEqual([c["args"][0] for c in cli.calls], ["side-cli", "side-cli"])
        tasks = [self.board.peek(m["task_id"]) for m in out["merges"]]
        self.assertEqual([t["diff"]["base"] for t in tasks], [self.main_tip, self.squash])
        self.assertEqual([t["diff"]["changed_files"] for t in tasks], [1, 1])
        raw = [super(MergeReviewTests, self).record(m["task_id"]) for m in out["merges"]]
        self.assertEqual({(t["caller"], tuple(t["workers"])) for t in raw},
                         {("merge-review", ("merge-review-*",))})
        self.assertTrue(all(t["claim"]["worker"].startswith("merge-review-") for t in raw))
        self.assertNotIn("merge-review-", _git(self.root, "worktree", "list"))
        found = self.record(self.squash)["findings"]
        self.assertEqual(found, [{"severity": "blocker", "file": "core/a.cpp", "line": 2,
                                  "quote": NEW_LINE, "claim": blocker()["claim"],
                                  "named_in": None}])
        self.assertEqual(self.record(self.merge)["findings"], [])
        self.assertEqual([(e["route"], e["pr"], e["cost_usd"]) for e in self.ledger()],
                         [(pool_budget.MERGE_ROUTE, None, READ_USD)] * 2)
        text = Path(out["digest"]).read_text(encoding="utf-8")
        self.assertIn("blocker core/a.cpp:2 (no review of the pull request on record)", text)
        self.assertIn(f"    | {NEW_LINE}", text)
        again = self.run_pass(FakeCli())
        self.assertEqual({m["status"] for m in again["merges"]}, {merge_review.READ_BEFORE})

    def test_a_finding_says_whether_the_pull_requests_own_reviews_named_it(self):
        pr_task = pr_review.submit(self.board, "demo", 5, self.gh)["task_id"]
        self.answer(pr_task, [blocker()])
        inbox = self.tmp / "inbox.json"
        inbox.write_text(json.dumps({"socket": "pipe", "token": "tok"}), encoding="utf-8")
        self.configure(notify={"inbox_file": str(inbox)})
        with mock.patch("tasks.pr_notify.send") as send:
            out = self.run_pass(FakeCli(reply([blocker(), OTHER]),
                                        reply(note="Read README.md (full).")))
        found = self.record(self.squash)["findings"]
        self.assertEqual([f["named_in"] for f in found], [[pr_task], []])
        self.assertEqual(self.record(self.squash)["pr_reads"], 1)
        self.assertEqual(self.record(self.merge)["pr_reads"], None)
        line = ("merge-review demo: 2 findings in 1 merges (#5), 1 not named in their reviews; "
                f"digest {out['digest']}")
        self.assertEqual(out["notified"], line)
        sent = [json.loads(x) for x in send.call_args[0][1].splitlines()]
        self.assertEqual([m["message"]["content"] for m in sent[1:]], [line])
        text = Path(out["digest"]).read_text(encoding="utf-8")
        self.assertIn(f"blocker core/a.cpp:2 (named in its review read {pr_task})", text)
        self.assertIn("concern core/a.cpp:1 (not in its reviews)", text)

    def test_the_cap_is_its_own_ledger_key_and_past_it_a_merge_is_skipped_unread(self):
        self.seed(9.0, pool_budget.ROUTE)
        self.seed(0.985, pool_budget.MERGE_ROUTE)
        out = self.run_pass(FakeCli(reply([blocker()])))
        self.assertEqual([m["status"] for m in out["merges"]], ["done", "cap reached"])
        self.assertEqual(out["merges"][1]["why"], "$1.01 of $1 spent today; not read")
        self.assertIsNone(self.record(self.merge))
        now = datetime.now()
        self.assertEqual(pool_budget.route_spent(self.ledger(), now), 9.0)
        self.assertEqual(pool_budget.route_spent(self.ledger(), now, pool_budget.MERGE_ROUTE),
                         round(0.985 + READ_USD, 4))
        self.assertIn("cap reached: $1.01 of $1 spent today; not read",
                      Path(out["digest"]).read_text(encoding="utf-8"))

    def test_a_failed_call_is_priced_withdrawn_and_left_to_read_again(self):
        down = SimpleNamespace(returncode=1, stdout=b"", stderr=b"boom")
        out = self.run_pass(FakeCli(down, down))
        self.assertEqual([m["status"] for m in out["merges"]], ["error", "error"])
        self.assertTrue(merge_review.failed(out))
        self.assertEqual([self.board.peek(m["task_id"])["state"] for m in out["merges"]],
                         ["withdrawn"] * 2)
        rows = self.ledger()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(e["estimated"] and e["cost_usd"] > 0 for e in rows))
        self.assertIsNone(self.record(self.squash))
        self.assertNotIn("merge-review-", _git(self.root, "worktree", "list"))
        again = self.run_pass(FakeCli(reply([blocker()]), reply(note="Read README.md (full).")))
        self.assertEqual([m["status"] for m in again["merges"]], ["done", "done"])

    def test_a_dry_run_reads_records_and_writes_nothing(self):
        out = self.run_pass(FakeCli(), dry_run=True)
        self.assertEqual([m["status"] for m in out["merges"]], ["would read"] * 2)
        self.assertEqual(self.board.list(), [])
        self.assertEqual(self.ledger(), [])
        self.assertFalse(merge_review.folder(self.board).exists())

    def test_a_diff_over_the_read_cap_is_recorded_unread_once(self):
        with mock.patch("tasks.kinds.MAX_DIFF_LINES", 1):
            out = self.run_pass(FakeCli())
        self.assertEqual([m["status"] for m in out["merges"]], ["not read"] * 2)
        self.assertEqual(self.record(self.squash)["why"], "2 changed lines in 1 files, over the "
                         "read cap of 1 lines and 80 files")
        self.assertEqual({m["status"] for m in self.run_pass(FakeCli())["merges"]},
                         {merge_review.READ_BEFORE})
        self.assertEqual(self.ledger(), [])

    def test_the_route_and_the_cap_are_checked_and_name_the_fix(self):
        for name, pool, why in (
                ("no route", {**POOL, "merge_review": {"daily_usd": 1}},
                 "merge-review reads through pool.uncopied_route"),
                ("no cap", {**POOL, "uncopied_route": ROUTE}, "pool.merge_review takes"),
                ("zero cap", {**POOL, "uncopied_route": ROUTE, "merge_review": {"daily_usd": 0}},
                 "pool.merge_review takes")):
            with self.subTest(name):
                self.configure(pool=pool)
                with self.assertRaisesRegex(ProjectError, why):
                    self.run_pass(FakeCli())
        self.assertEqual(self.ledger(), [])
