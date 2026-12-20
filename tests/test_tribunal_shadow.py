"""Tests of pr-watch's tribunal shadow copies (ADR-0056): posted beside a pull request's read, never part of its review."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from llmorch import debate, indexer  # noqa: E402
from tasks import pool_budget, pr_actions, pr_github, pr_review, pr_service, pr_watch, tribunal_worker, worker_pool  # noqa: E402
from tasks.board import OPEN, TaskError  # noqa: E402
from tasks.projects import ProjectError, load_project  # noqa: E402
from test_pr_review import PullTestCase, blocker  # noqa: E402
from test_tasks import at  # noqa: E402
from test_worker_pool import POOL, FakeCli  # noqa: E402

TASK = r"task_\d{8}_\d{6}_[0-9a-f]{6}"


class Helpers(PullTestCase):

    def watch(self):
        return pr_watch.watch_once(self.board, "demo", self.gh)

    def pr_record(self):
        return json.loads(pr_review.record_path(self.board, "owner/demo", 5, self.head)
                          .read_text(encoding="utf-8"))

    def answer_as(self, task_id, worker, items, note="Read core/a.cpp (full)."):
        self.board.claim(task_id, worker)
        self.board.submit_result(task_id, worker, items, note)

    def push(self, head):
        self.fake.pull["head"]["sha"] = head


class ShadowTests(Helpers):

    def setUp(self):
        super().setUp()
        self.configure(tribunal_shadow=True)

    def first_read(self):
        """The pass's line, the pull request's read and its shadow copy."""
        line, = self.watch()
        real, copy = line.split()[3], line.split()[-1]
        self.assertEqual(self.record(copy)["caller"], "shadow-pr-5")
        return line, real, copy

    def test_the_switch_is_off_by_default_and_takes_true_or_false(self):
        self.configure(tribunal_shadow=False)
        line, = self.watch()
        self.assertRegex(line, rf"^#5 submitted: read {TASK} at {self.head[:12]}$")
        self.assertEqual([t["poster"] for t in self.board.list()], ["pr-5"])
        self.assertNotIn("tribunal_shadow", self.pr_record())
        self.configure(tribunal_shadow="yes")
        with self.assertRaisesRegex(ProjectError, "tribunal_shadow takes true or false"):
            load_project("demo", self.projects)

    def test_a_copy_of_the_read_is_held_for_tribunal_workers_unchecked_and_no_index_built(self):
        with mock.patch.object(indexer, "build_index", side_effect=AssertionError("built")):
            line, real, copy = self.first_read()
        self.assertRegex(line, rf"^#5 submitted: read {real} at {self.head[:12]}; "
                               rf"tribunal shadow {copy}$")
        a, b = self.record(real), self.record(copy)
        self.assertEqual(b["workers"], ["tribunal*"])
        self.assertEqual((b["commit"], b["payload"], b["diff"]["base"]),
                         (a["commit"], a["payload"], a["diff"]["base"]))
        self.assertEqual((self.board.dir / b["diff"]["path"]).read_bytes(),
                         (self.board.dir / a["diff"]["path"]).read_bytes())
        entry = self.pr_record()["tribunal_shadow"]
        self.assertEqual((entry["task_id"], entry["eligible"], entry["why"]),
                         (copy, None, tribunal_worker.DEFERRED))
        self.assertEqual([r["task_id"] for r in tribunal_worker.held(self.board, "demo")], [copy])
        self.assertFalse((tribunal_worker.folder(self.board) / "indexes").exists())

    def test_a_copy_the_worker_finds_ineligible_is_withdrawn_with_the_reason(self):
        cases = [("OSError: disk full",
                  mock.patch.object(indexer, "build_index", side_effect=OSError("disk full"))),
                 ("over the limit", mock.patch.object(debate, "NUM_PREDICT", debate.NUM_CTX))]
        for why, patch in cases:
            with self.subTest(why=why):
                _, real, copy = self.first_read()
                with patch:
                    out = tribunal_worker.run_once(self.board, "demo", self.tmp / "debates",
                                                   run=mock.Mock(side_effect=AssertionError))
                self.assertIsNone(out["read"])
                [left] = out["left"]
                self.assertEqual((left["task_id"], left["withdrawn"]), (copy, True))
                self.assertIn(why, left["why"])
                self.assertIn(why, self.board.peek(copy)["withdrawn"]["reason"])
                self.assertEqual([t["poster"] for t in self.board.list(OPEN)], ["pr-5"])
                pr_review.record_path(self.board, "owner/demo", 5, self.head).unlink()
                self.board.withdraw(real, "next case")

    def test_a_failure_to_post_the_copy_is_logged_and_the_read_still_posts(self):
        with mock.patch.object(tribunal_worker, "shadow", side_effect=RuntimeError("board down")), \
                self.assertLogs("tasks.pr_review", "WARNING") as logged:
            line, = self.watch()
        self.assertRegex(line, rf"^#5 submitted: read {TASK} at {self.head[:12]}; "
                               r"no tribunal shadow: RuntimeError: board down$")
        self.assertIn("board down", logged.output[0])
        self.assertEqual([(t["poster"], t["state"]) for t in self.board.list()], [("pr-5", OPEN)])
        self.assertEqual(self.pr_record()["tribunal_shadow"]["error"], "RuntimeError: board down")

    def test_a_fresh_read_at_the_same_head_keeps_the_copy_already_posted(self):
        _, real, copy = self.first_read()
        self.board.withdraw(real, "the reader stopped")
        line, = self.watch()
        self.assertRegex(line, rf"; tribunal shadow {copy}, replacing {real} \(withdrawn\)$")
        self.assertEqual(sum(t["poster"] == "shadow-pr-5" for t in self.board.list()), 1)

    def test_the_review_neither_waits_for_nor_takes_the_copy_and_nothing_is_held(self):
        _, real, copy = self.first_read()
        self.answer_as(copy, "tribunal-x", [blocker()])
        self.assertEqual(self.watch(), [f"#5 waiting: read {real} is open"])
        self.assertEqual(self.fake.posted, [])
        self.answer_as(real, "lumo", [])
        self.assertEqual(self.watch(), [f"#5 posted: APPROVE at {self.head[:12]}"])
        self.assertEqual(self.watch(), [f"#5 reviewed: APPROVE at {self.head[:12]}"])
        self.assertEqual([p["event"] for p in self.fake.posted], ["APPROVE"])
        self.assertNotIn(blocker()["claim"], self.fake.posted[0]["body"])
        self.assertEqual(pr_watch.holds(self.board, "demo"), {})

    def test_an_open_copy_is_no_item_or_open_read_in_the_action_list(self):
        _, real, copy = self.first_read()
        self.answer_as(real, "lumo", [])
        reads, _ = pr_service.waiting(self.board, "demo")
        self.assertEqual([r["task_id"] for r in reads], [copy])
        steps = {5: {"head": self.head, "draft": False, "step": "waiting on checks"}}
        actions = pr_actions.build(self.board, "demo", steps, reads, None,
                                   datetime.now(timezone.utc))
        self.assertEqual([(i["what"], i["pr"], i["open_read"]) for i in actions["items"]],
                         [("pull", 5, False)])

    def test_the_pool_never_claims_a_copy_nor_charges_it_to_the_pull_request(self):
        self.configure(pool=POOL)
        _, real, copy = self.first_read()
        spec = pool_budget.pool_spec(self.board, "demo")
        self.assertEqual([r["task_id"] for r in worker_pool.eligible(self.board, "demo", spec)],
                         [real])
        row = next(r for r in self.board.list() if r["task_id"] == copy)
        read = worker_pool.read_one(self.board, "demo", spec, row, spec.light, run=FakeCli())
        self.assertEqual((read["outcome"], read["pr"]), ("skipped", None))
        when = datetime.now(timezone.utc)
        self.assertEqual(pool_budget.spent_by_pr([pool_budget.entry(read, when)], when), {})
        with at(0):
            self.board.claim(copy, "tribunal-x")
        with at(24 * 60):
            self.assertEqual(self.board.peek(copy)["state"], OPEN)
        self.assertEqual(self.record(copy)["workers"], ["tribunal*"])
        with self.assertRaisesRegex(TaskError, "held for workers matching tribunal"):
            self.board.claim(copy, spec.prefix + "1")


class ShadowReadersTests(Helpers):

    READERS = ["tribunal*", "stdio*"]

    def setUp(self):
        super().setUp()
        self.configure(tribunal_shadow=False, shadow_readers=self.READERS)

    def first_read(self):
        """The pass's line, the pull request's read and its copies by pattern."""
        line, = self.watch()
        real = line.split()[3]
        copies = {c["pattern"]: c["task_id"] for c in self.pr_record()["shadow_copies"]}
        return line, real, copies

    def test_legacy_switch_keeps_its_entry_its_copy_and_its_copy_after_a_push(self):
        self.configure(tribunal_shadow=True, shadow_readers=[])
        _, real, copy = ShadowTests.first_read(self)
        record = self.pr_record()
        self.assertNotIn("shadow_copies", record)
        self.assertEqual(sorted(record["tribunal_shadow"]),
                         ["checked_utc", "eligible", "task_id", "why"])
        self.assertEqual(self.record(copy)["workers"], ["tribunal*"])
        self.push(self.commit_on(self.head, "README.md", "more\n"))
        self.watch()
        self.assertEqual(self.board.peek(copy)["state"], OPEN)
        self.assertEqual(self.board.peek(real)["state"], "withdrawn")

    def test_each_pattern_gets_one_copy_held_for_it_with_its_post_time(self):
        line, real, copies = self.first_read()
        self.assertEqual(sorted(copies), sorted(self.READERS))
        self.assertRegex(line, rf"^#5 submitted: read {real} at {self.head[:12]}; "
                               rf"shadow copy for tribunal\* {copies['tribunal*']}; "
                               rf"shadow copy for stdio\* {copies['stdio*']}$")
        for pattern, task_id in copies.items():
            copy = self.record(task_id)
            self.assertEqual((copy["workers"], copy["caller"]), ([pattern], "shadow-pr-5"))
            self.assertEqual(copy["payload"], self.record(real)["payload"])
        record = self.pr_record()
        self.assertNotIn("tribunal_shadow", record)
        self.assertEqual([(c["pattern"], bool(c["posted_utc"]), c["eligible"])
                          for c in record["shadow_copies"]],
                         [("tribunal*", True, None), ("stdio*", True, True)])
        self.assertEqual([r["task_id"] for r in tribunal_worker.held(self.board, "demo")],
                         [copies["tribunal*"]])

    def test_a_copy_is_no_part_of_the_review_and_a_push_withdraws_both(self):
        _, real, copies = self.first_read()
        self.answer_as(copies["stdio*"], "stdio-9b07", [blocker()])
        self.assertEqual(self.watch(), [f"#5 waiting: read {real} is open"])
        self.answer_as(real, "lumo", [])
        self.assertEqual(self.watch(), [f"#5 posted: APPROVE at {self.head[:12]}"])
        self.assertNotIn(blocker()["claim"], self.fake.posted[0]["body"])
        self.assertEqual(pr_watch.holds(self.board, "demo"), {})
        self.push(self.commit_on(self.head, "README.md", "more\n"))
        self.watch()
        self.assertEqual(self.board.peek(copies["tribunal*"])["state"], "withdrawn")
        self.assertEqual(self.board.peek(copies["stdio*"])["state"], "done")

    def test_a_pattern_that_cannot_copy_is_named_and_the_others_still_post(self):
        posts = tribunal_worker.copy

        def copy(board, project, number, task_id, pattern):
            if pattern == "tribunal*":
                raise RuntimeError("board down")
            return posts(board, project, number, task_id, pattern)
        with mock.patch.object(tribunal_worker, "copy", copy), \
                self.assertLogs("tasks.pr_review", "WARNING"):
            line, _, copies = self.first_read()
        self.assertEqual(sum(t["poster"] == "shadow-pr-5" for t in self.board.list()), 1)
        self.assertRegex(line, r"no shadow copy for tribunal\*: RuntimeError: board down; "
                               rf"shadow copy for stdio\* {copies['stdio*']}$")

    def test_a_fresh_read_at_the_same_head_keeps_the_copies_already_posted(self):
        _, real, copies = self.first_read()
        self.board.withdraw(real, "the reader stopped")
        line, = self.watch()
        self.assertIn(f"shadow copy for stdio* {copies['stdio*']}", line)
        self.assertEqual(sum(t["poster"] == "shadow-pr-5" for t in self.board.list()), 2)

    def test_an_ended_pull_requests_open_and_claimed_copies_are_withdrawn_with_the_reason(self):
        for how, merged_at, sha, shown in (("merged", "2026-12-10T23:40:41Z", "a" * 40, "a" * 12),
                                           ("closed", None, None, None)):
            with self.subTest(how):
                self.tearDown()
                self.setUp()
                shown = shown or self.head[:12]
                _, real, copies = self.first_read()
                self.board.claim(copies["stdio*"], "stdio-9b07")
                self.fake.pull.update(state="closed", merged_at=merged_at, merge_commit_sha=sha)
                with mock.patch.object(pr_github.GitHub, "pulls", return_value=[]):
                    line, = pr_watch.watch_once(self.board, "demo", self.gh)
                self.assertRegex(line, rf"^#5 {how} at {shown} \(withdrew .*\)$")
                for task_id in (real, *copies.values()):
                    self.assertEqual(self.board.peek(task_id)["withdrawn"]["reason"],
                                     f"#5 {how} at {shown}")

    def test_an_ended_pull_requests_finished_copy_is_left_alone_and_the_legacy_copy_is_withdrawn(self):
        _, real, copies = self.first_read()
        self.answer_as(copies["stdio*"], "stdio-9b07", [])
        legacy = self.board.submit("large_diff_read", "demo", self.head, {"base": self.base,
                                   "files": [], "question": "q"}, caller="shadow-pr-5",
                                   workers=["tribunal*"])["task_id"]
        self.fake.pull.update(state="closed", merged_at=None, merge_commit_sha=None)
        with mock.patch.object(pr_github.GitHub, "pulls", return_value=[]):
            pr_watch.watch_once(self.board, "demo", self.gh)
        self.assertEqual(self.board.peek(copies["stdio*"])["state"], "done")
        self.assertEqual(self.board.peek(legacy)["state"], "withdrawn")
        self.assertEqual(self.board.peek(copies["tribunal*"])["state"], "withdrawn")

    def test_the_list_and_the_older_switch_name_one_way(self):
        self.configure(tribunal_shadow=True)
        with self.assertRaisesRegex(ProjectError, "shadow_readers or tribunal_shadow, not both"):
            load_project("demo", self.projects)
        self.configure(tribunal_shadow=False, shadow_readers="stdio*")
        with self.assertRaisesRegex(ProjectError, "shadow_readers takes a list"):
            load_project("demo", self.projects)
