"""Tests of the claim lease (ADR-0022): one claim per worker, a lease per worker, the pool as fallback; stdio covers stdio-* (ADR-0029)."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import re
import sys
import time
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import board as board_module  # noqa: E402
from tasks import board_files, board_worktrees, pool_live, pr_service, worker_pool  # noqa: E402
from tasks.board import TaskError  # noqa: E402
from tasks.projects import ProjectError, SplitRule, load_project  # noqa: E402
from test_tasks import FINDING, BoardTestCase, _git, at, item, stamp  # noqa: E402

POOL = "havne-sub-pool-"


class ClaimLeaseTests(BoardTestCase):

    def configure(self, **fields):
        data = json.loads(self.projects.read_text(encoding="utf-8"))
        data["projects"]["demo"].update(fields)
        self.projects.write_text(json.dumps(data), encoding="utf-8")

    def post_as(self, poster):
        return self.board.submit("second_read", "demo", self.head, {"findings": [FINDING]},
                                 caller=poster)["task_id"]

    def test_a_worker_holds_one_claim_until_it_answers_or_the_claim_ends(self):
        first, second = self.post(), self.post()
        with at(0):
            self.board.claim(first, "stdio")
            self.board.claim(first, "stdio")
            with self.assertRaisesRegex(TaskError, f"you hold task {first} .*end at {stamp(60)}"):
                self.board.claim(second, "stdio")
            self.board.claim(second, "other")
        self.assertEqual(self.record(second)["claim"]["worker"], "other")
        third = self.post()
        with at(60):
            self.board.claim(third, "stdio")
            self.board.submit_result(third, "stdio", [item()])
            self.board.claim(self.post(), "stdio")

    def test_a_second_claim_by_the_worker_waits_for_the_first_to_be_made(self):
        first, second = self.post(), self.post()
        inner = []
        real = board_module.Board._held_by

        def held_by(board, worker, task_id):
            if not inner:
                inner.append(None)
                for name in ("stdio", "other"):
                    try:
                        board.claim(second, name)
                        inner.append(name)
                    except TaskError as exc:
                        inner.append(str(exc))
            return real(board, worker, task_id)
        with mock.patch.object(board_module, "LOCK_WAIT_S", 0.2), \
                mock.patch.object(board_module.Board, "_held_by", held_by):
            self.board.claim(first, "stdio")
        self.assertEqual(inner[1:], ["another claim by stdio is under way; try again", "other"])
        self.assertEqual(self.record(first)["claim"]["worker"], "stdio")

    def test_a_denylist_line_matches_the_text_as_written_not_json_escaped(self):
        deny = self.tmp / "proj" / "local" / "deny.txt"
        deny.write_text("corp\\\\alice\\\\notes\nsay \"hi\"\nline one\\nline two\n", encoding="utf-8")
        for name, text in (("backslash", "the login corp\\alice\\notes leaks"), ("quote", 'they say "hi" here'),
                           ("newline", "line one\nline two")):
            with self.subTest(name), self.assertRaisesRegex(TaskError, "denylist"):
                self.board.submit("second_read", "demo", self.head,
                                  {"findings": [{**FINDING, "claim": text}]})
        self.assertEqual(self.board.list(), [])

    def test_a_denylist_line_also_meets_a_number_leaf_and_a_key_with_its_value(self):
        proj = mock.Mock()
        proj.name = "demo"
        proj.deny_patterns.return_value = [re.compile("5551234567"), re.compile(r"password\W+hunter2")]
        for name, value in (("number leaf", {"items": [{"line": 5551234567}]}), ("key and value", {"password": "hunter2"})):
            with self.subTest(name), self.assertRaisesRegex(TaskError, "denylist"):
                board_files._deny(proj, value, "the read")
        board_files._deny(proj, {"items": [{"line": 12}], "note": "fine"}, "the read")

    def test_a_lock_taken_over_as_stale_is_never_deleted_by_its_first_holder(self):
        lock = self.tmp / "held.lock"
        order = []
        with board_module._lock_file(lock, "busy"):
            old = lock.stat().st_mtime - board_module.LOCK_STALE_S - 1
            os.utime(lock, (old, old))
            second = board_module._lock_file(lock, "busy")
            second.__enter__()
            order.append(lock.read_text(encoding="ascii"))
        self.assertTrue(lock.exists(), "the first holder's exit deleted the second holder's lock")
        self.assertEqual(lock.read_text(encoding="ascii"), order[0])
        with mock.patch.object(board_module, "LOCK_WAIT_S", 0.2), \
                self.assertRaisesRegex(TaskError, "busy"):
            with board_module._lock_file(lock, "busy"):
                pass
        second.__exit__(None, None, None)
        self.assertFalse(lock.exists())

    def test_a_live_holder_keeps_its_lock_fresh_past_the_stale_line(self):
        lock = self.tmp / "held.lock"
        with mock.patch.object(board_module, "LOCK_BEAT_S", 0.05):
            with board_module._lock_file(lock, "busy"):
                old = lock.stat().st_mtime - board_module.LOCK_STALE_S - 1
                os.utime(lock, (old, old))
                time.sleep(0.5)
                self.assertLess(time.time() - lock.stat().st_mtime, board_module.LOCK_STALE_S)
        self.assertFalse(lock.exists())

    def test_a_worker_lease_overrides_the_project_lease(self):
        for bad in ([], {"stdio": 0}, {"": 5}, {"stdio": "5"}):
            self.configure(worker_claim_minutes=bad)
            with self.subTest(bad=bad), self.assertRaisesRegex(ProjectError,
                                                               "worker_claim_minutes"):
                load_project("demo", self.projects)
        self.configure(claim_minutes=90, worker_claim_minutes={"std*": 20, "stdio": 5})
        fast, slow = self.post(), self.post()
        with at(0):
            self.board.claim(fast, "stdio")
            self.board.claim(slow, "pool-1")
        with at(19):
            self.assertEqual(self.board.peek(fast)["state"], "claimed")
        with at(20):
            self.assertEqual(self.board.peek(fast)["state"], "open")
        with at(89):
            self.assertEqual(self.board.peek(slow)["state"], "claimed")
        with at(90):
            self.assertEqual(self.board.peek(slow)["state"], "open")

    def test_a_stdio_pattern_covers_each_local_clients_name(self):
        self.configure(worker_claim_minutes={"stdio": 5})
        project = load_project("demo", self.projects)
        rule = SplitRule(("stdio",), 0, None)
        for name, covered in {"stdio": True, "stdio-0a1b2c3d": True, "stdio-lumo-1": True,
                              "stdiox": False, "other": False, "pool-stdio-1": False}.items():
            with self.subTest(name=name):
                self.assertEqual(project.lease(name), 5 if covered else project.claim_minutes)
                self.assertEqual(rule.splits(name, 1, 1), covered)
        held = self.post()
        self.board.reserve(held, ["stdio"])
        self.assertEqual([r["task_id"] for r in self.board.list("open", worker="stdio-lumo-1")],
                         [held])
        with self.assertRaises(TaskError):
            self.board.claim(held, "stdiox")
        self.assertEqual(self.board.claim(held, "stdio-lumo-1")["task_id"], held)

    def test_a_pull_request_read_whose_claim_ends_unanswered_falls_back_to_the_pool(self):
        self.configure(pool={"workers": POOL})
        read = self.post_as("pr-5")
        with at(0):
            self.board.claim(read, "stdio")
        with at(60):
            view = self.board.peek(read)
            self.assertEqual([r["task_id"] for r in self.board.list("open", worker="stdio")], [])
        self.assertEqual((view["state"], view["workers"]), ("open", [POOL + "*"]))
        self.assertEqual(view["fallbacks"],
                         [{"worker": "stdio", "pool": POOL + "*", "held_utc": stamp(60)}])
        with at(61):
            with self.assertRaisesRegex(TaskError, f"held for workers matching {POOL}"):
                self.board.claim(read, "stdio")
            with self.assertRaisesRegex(TaskError, rf"expired at {stamp(60)}; it is held for "
                                                   rf"workers matching {POOL}\*"):
                self.board.submit_result(read, "stdio", [item()])
            self.board.claim(read, POOL + "1")
        with at(121):
            view = self.board.peek(read)
        self.assertEqual((view["state"], view.get("workers")), ("open", None))
        self.assertEqual(view["fallbacks"][0]["why"],
                         f"the pool's claim by {POOL}1 ended with no answer")
        with at(122):
            self.board.claim(read, "stdio")
            self.assertEqual(self.board.submit_result(read, "stdio", [item()])["state"], "done")

    def test_only_an_unheld_unpaired_pull_request_read_falls_back(self):
        self.configure(pool={"workers": POOL})
        cases = {"experiment": (self.post_as("m36-fast"), "stdio"),
                 "pool's own": (self.post_as("pr-6"), POOL + "2"),
                 "held": (self.post_as("pr-7"), "stdio-c")}
        self.board.reserve(cases["held"][0], ["stdio*"])
        pair = self.board.submit_pair("second_read", "demo", self.head, {"findings": [FINDING]},
                                      [["stdio*"], [POOL + "*"]], caller="pr-8")
        cases["paired"] = (pair["tasks"][0]["task_id"], "stdio-a")
        with at(0):
            for task_id, worker in cases.values():
                self.board.claim(task_id, worker)
        with at(60):
            views = {name: self.board.peek(task_id) for name, (task_id, _) in cases.items()}
        self.configure(pool=None)
        no_pool = self.post_as("pr-9")
        with at(0):
            self.board.claim(no_pool, "stdio")
        with at(60):
            views["no pool"] = self.board.peek(no_pool)
        held = {"held": ["stdio*"], "paired": ["stdio*"]}
        for name, view in views.items():
            with self.subTest(name):
                self.assertEqual((view["state"], view.get("workers"), "fallbacks" in view),
                                 ("open", held.get(name), False))

    def test_a_reserve_ends_a_fallback(self):
        self.configure(pool={"workers": POOL})
        read = self.post_as("pr-5")
        with at(0):
            self.board.claim(read, "stdio")
        with at(60):
            self.assertFalse(self.board.end_fallback(self.post_as("pr-6"), "no fallback"))
            self.assertEqual(self.board.peek(read)["workers"], [POOL + "*"])
            self.board.reserve(read, ["stdio"])
        view = self.board.peek(read)
        self.assertEqual((view["workers"], view["fallbacks"][0]["why"]),
                         (["stdio"], "reserved for stdio"))
        self.assertFalse(self.board.end_fallback(read, "already ended"))

    def post_held(self, poster, workers=None):
        with at(0):
            task_id = self.post_as(poster)
            if workers:
                self.board.reserve(task_id, workers)
        return task_id

    def test_an_unclaimed_pull_request_read_goes_to_the_pool_past_its_stale_minutes(self):
        self.configure(pool={"workers": POOL})
        cases = {"fresh": ("pr-1", ["stdio*"], 14, False),
                 "stale, reserved": ("pr-2", ["stdio*"], 15, True),
                 "stale, unheld": ("pr-3", None, 15, True),
                 "experiment read": ("m36-fast", ["stdio*"], 600, False)}
        ids = {name: self.post_held(poster, workers)
               for name, (poster, workers, _, _) in cases.items()}
        for n, (name, (_, workers, minutes, taken)) in enumerate(cases.items()):
            with self.subTest(name), at(minutes):
                listed = [r["task_id"] for r in self.board.list("open", worker=POOL + str(n))]
                self.assertEqual(ids[name] in listed, taken)
                if taken:
                    self.assertEqual(self.board.claim(ids[name], POOL + str(n))["task_id"],
                                     ids[name])
                    view = self.board.peek(ids[name])
                    self.assertEqual([(f["stale_minutes"], f["pool"]) for f in view.get("fallbacks", [])],
                                     [(15, POOL + "*")] if workers else [])
                else:
                    with self.assertRaisesRegex(TaskError, "held for workers"):
                        self.board.claim(ids[name], POOL + "9")

    def test_only_the_pool_takes_a_stale_read_and_a_claimed_one_stays(self):
        self.configure(pool={"workers": POOL})
        held, claimed = self.post_held("pr-4", ["stdio*"]), self.post_held("pr-5", None)
        with at(1):
            self.board.claim(claimed, "stdio")
        with at(15):
            self.assertEqual([r["task_id"] for r in self.board.list("open", worker=POOL + "1")],
                             [held])
            with self.assertRaisesRegex(TaskError, "held for workers"):
                self.board.claim(held, "other")
            with self.assertRaisesRegex(TaskError, "claimed by another worker"):
                self.board.claim(claimed, POOL + "1")

    def test_the_threshold_is_the_projects_and_a_read_is_taken_once(self):
        self.configure(pool={"workers": POOL, "stale_minutes": 45})
        read = self.post_held("pr-6", ["stdio*"])
        with at(44):
            self.assertEqual(self.board.list("open", worker=POOL + "1"), [])
        with at(45):
            self.board.claim(read, POOL + "1")
        with at(46):
            self.assertEqual(self.board.stale_notice(read)["stale_minutes"], 45)
            self.assertIsNone(self.board.stale_notice(read))
        with at(110):
            self.assertIsNone(self.board.peek(read).get("workers"))
            self.assertEqual(self.board.list("open", worker=POOL + "1")[0]["task_id"], read)
        self.board.reserve(read, ["stdio*"])
        with at(111):
            self.assertEqual(self.board.list("open", worker=POOL + "1"), [])

    def test_a_claim_with_no_answer_ends_at_the_stale_minutes_for_a_worker_outside_the_pool(self):
        cases = {"session": ("pr-1", "stdio", {}, 15, True),
                 "session, shorter project lease": ("pr-2", "stdio", {"claim_minutes": 10}, 10, True),
                 "session named by a lease pattern": ("pr-3", "stdio", {
                     "worker_claim_minutes": {"stdio": 50}}, 50, True),
                 "pool worker": ("pr-4", POOL + "1", {}, 60, False),
                 "experiment read": ("m36-fast", "stdio", {}, 60, False)}
        for name, (poster, worker, extra, minutes, falls) in cases.items():
            with self.subTest(name):
                self.configure(**{"pool": {"workers": POOL}, "claim_minutes": 60,
                                  "worker_claim_minutes": {}, **extra})
                with at(0):
                    read = self.post_as(poster)
                    self.board.claim(read, worker)
                with at(minutes - 1):
                    self.assertEqual(self.board.peek(read)["state"], "claimed")
                with at(minutes):
                    view = self.board.peek(read)
                self.assertEqual(view["state"], "open")
                self.assertEqual(view.get("workers"), [POOL + "*"] if falls else None)
                self.board.withdraw(read, "next case")

    def test_a_session_with_no_pool_keeps_the_projects_lease(self):
        self.configure(claim_minutes=60)
        read = self.post_as("pr-7")
        with at(0):
            self.board.claim(read, "stdio")
        with at(59):
            self.assertEqual(self.board.peek(read)["state"], "claimed")
        with at(60):
            self.assertEqual(self.board.peek(read)["state"], "open")

    def test_a_pool_claim_ends_when_its_pass_no_longer_runs_and_counts_against_the_cap(self):
        self.configure(pool={"workers": POOL})
        lock = worker_pool.paths(self.board, "demo").lock
        self.assertEqual(lock, pool_live.lock_path(self.board.dir, "demo"))
        read = self.post_as("pr-8")
        with at(0):
            self.board.claim(read, POOL + "1")
        with at(1):
            self.assertEqual(self.board.peek(read)["state"], "claimed")
        lock.parent.mkdir(parents=True)
        lock.touch()
        with at(2), pr_service.lock(lock):
            self.assertEqual(self.board.peek(read)["state"], "claimed")
        with at(3):
            view = self.board.peek(read)
        self.assertEqual((view["state"], view["expired_claims"][0]["worker"]), ("open", POOL + "1"))
        self.assertEqual(self.record(read)["claims"][0]["orphaned"], True)
        self.assertEqual([r.get("orphaned_claims") for r in self.board.list("open", worker=POOL + "0")], [1])
        with at(4):
            self.board.claim(read, POOL + "1")
        with at(5):
            self.board.peek(read)
        row = self.board.list("open", worker=POOL + "0")[0]
        self.assertEqual(row["orphaned_claims"], 2)
        spec = mock.Mock(prefix=POOL)
        with mock.patch.object(worker_pool.pr_verify, "ledger", return_value={}):
            self.assertEqual(worker_pool.eligible(self.board, "demo", spec), [])

    def test_a_bad_threshold_is_refused(self):
        for value in (0, "15", True):
            with self.subTest(value=value):
                self.configure(pool={"workers": POOL, "stale_minutes": value})
                with self.assertRaisesRegex(ProjectError, "stale_minutes"):
                    load_project("demo", self.projects)


class ClaimWorktreePruneTests(BoardTestCase):

    def setUp(self):
        super().setUp()
        data = json.loads(self.projects.read_text(encoding="utf-8"))
        data["projects"]["demo"]["worktrees"] = "trees"
        self.projects.write_text(json.dumps(data), encoding="utf-8")
        _git(self.work, "checkout", "-q", "--detach", self.base)

    def made(self, caller=None):
        _git(self.work, "checkout", "-q", "--detach", self.head)
        args = {"caller": caller} if caller else {}
        task_id = self.board.submit("second_read", "demo", self.head,
                                    {"findings": [FINDING]}, **args)["task_id"]
        _git(self.work, "checkout", "-q", "--detach", self.base)
        tree = Path(self.board.claim(task_id, "lumo")["checkout"])
        self.assertEqual(tree.name, f"board-claim-{self.head[:12]}")
        return task_id, tree

    def test_a_finished_task_removes_the_worktree_its_claim_made(self):
        done, tree = self.made()
        self.board.submit_result(done, "lumo", [item()])
        self.assertFalse(tree.exists())
        withdrawn, tree = self.made()
        self.board.withdraw(withdrawn, "not needed")
        self.assertFalse(tree.exists())

    def test_a_worktree_stays_while_it_is_needed_or_not_clean(self):
        task_id, tree = self.made()
        other = self.board.submit("second_read", "demo", self.head,
                                  {"findings": [FINDING]})["task_id"]
        self.board.submit_result(task_id, "lumo", [item()])
        self.assertTrue(tree.exists())
        self.board.withdraw(other, "done with it")
        self.assertFalse(tree.exists())
        task_id, tree = self.made()
        (tree / "scratch.txt").write_text("keep", encoding="utf-8")
        self.board.submit_result(task_id, "lumo", [item()])
        self.assertTrue(tree.exists())

    def test_a_pull_request_reads_worktree_is_left_to_the_pr_prune(self):
        task_id, tree = self.made(caller="pr-5")
        self.board.submit_result(task_id, "lumo", [item()])
        self.assertTrue(tree.exists())

    def test_a_task_file_missing_a_key_is_skipped_by_the_prune(self):
        task_id, tree = self.made()
        for name, body in (("stray.json", {"task_id": "stray"}), ("list.json", [1])):
            (self.board.dir / name).write_text(json.dumps(body), encoding="utf-8")
        self.board.submit_result(task_id, "lumo", [item()])
        self.assertFalse(tree.exists())

    def test_no_task_file_is_read_when_no_claim_worktree_exists_at_the_commit(self):
        task_id = self.board.submit("second_read", "demo", self.base,
                                    {"findings": [FINDING]})["task_id"]
        with mock.patch.object(board_worktrees, "_tasks") as scan:
            self.board.withdraw(task_id, "not needed")
        scan.assert_not_called()
