"""Tests of M-60's replay harness: the sample rule, matching, scores and ship rule, the cost estimate, and posting and reading a replay on a fixture board; no model, no network."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from eval_harness import m60_replay, m60_sample  # noqa: E402
from tasks import kinds, pool_budget, pr_review, worker_pool  # noqa: E402
from tasks.board import Board, TaskError  # noqa: E402
from test_pr_review import NEW_LINE, PullTestCase, _git, blocker  # noqa: E402
from test_worker_pool import LIGHT, NOTE, POOL, STRONG, FakeCli  # noqa: E402

CUT = m60_sample.CUTOFF
ITEM = {"finding": 0, "severity": "blocker", "file": "core/a.txt", "quote": "q0", "claim": "c"}


def head_of(n):
    return f"{n:012x}" + "0" * 28


def record(n, cls="standard", read="full", created="2026-12-10T10:00:00Z", event="REQUEST_CHANGES",
           standing=(), refuted=()):
    return {"repo": "o/demo", "pr": n, "head": head_of(n), "task_id": f"t{n}", "round": 1, "read": read,
            "created_utc": created, "route": {"class": cls}, "standing": list(standing),
            "review": {"event": event, "id": f"r{n}", "posted_utc": created,
                       **({"refuted": [{"finding": 0, "item": i} for i in refuted]} if refuted else {})}}


class SampleTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "tasks").mkdir()
        (self.root / "pr_reviews").mkdir()
        self.board = Board(self.root / "tasks")
        self.records = [
            record(1, standing=[ITEM]), record(2, standing=[{**ITEM, "file": "b.txt"}]),
            record(3, refuted=[ITEM]), record(4), record(5), record(6), record(7), record(8),
            record(9, cls="labeled", standing=[ITEM]), record(10, cls="labeled"),
            record(11, cls="small", standing=[ITEM]), record(12, standing=[ITEM], created="2026-12-17T00:00:00Z"),
            record(13, read="small", standing=[ITEM]), record(14, event=None, standing=[ITEM])]
        self.records[-1]["review"] = None
        for rec in self.records:
            (self.root / "pr_reviews" / f"o__demo_pr{rec['pr']}_{rec['head'][:12]}.json").write_text(
                json.dumps(rec), encoding="utf-8")

    def found(self):
        return m60_sample.heads(self.board, "demo", "o/demo")

    def test_the_sample_takes_posted_full_or_delta_reads_of_the_two_classes_created_by_the_cutoff(self):
        got = {h["pr"]: h for h in self.found()}
        self.assertEqual(set(got), {1, 2, 3, 4, 5, 6, 7, 8, 9, 10})
        self.assertEqual([len(got[n]["valid"]) for n in (1, 2, 3, 4, 9)], [1, 1, 0, 0, 1])
        self.assertEqual(got[1]["valid"], [{"file": "core/a.txt", "quote": "q0"}])

    def test_every_valid_head_then_controls_by_the_sha1_of_the_head_in_each_class(self):
        got = m60_sample.select(self.found(), controls=3)
        mine = [(h["class"], h["pr"], h["control"]) for h in got]
        self.assertEqual(mine[:2], [("standard", 1, False), ("standard", 2, False)])
        none = sorted((n for n in (3, 4, 5, 6, 7, 8)), key=lambda n: hashlib.sha1(head_of(n).encode()).hexdigest())
        self.assertEqual(mine[2:5], [("standard", n, True) for n in none[:3]])
        self.assertEqual(mine[5:], [("labeled", 9, False), ("labeled", 10, True)])

    def test_a_blocker_refuted_by_hand_leaves_its_head_a_control_candidate(self):
        got = {h["pr"]: h["control"] for h in m60_sample.select(self.found(), controls=10)}
        self.assertTrue(got[3])
        self.assertFalse(got[1])

    def test_a_replay_blocker_matches_by_file_and_one_quote_containing_the_other(self):
        orig = {"file": "a.c", "quote": "if (x) {\n  y();"}
        cases = [("equal", "a.c", "if (x) {\n  y();", True), ("replay inside", "a.c", "  y();", True),
                 ("replay wider", "a.c", "if (x) {\n  y();\n}", True), ("other file", "b.c", "  y();", False),
                 ("other text", "a.c", "z();", False), ("empty", "a.c", "  ", False)]
        for name, file, quote, want in cases:
            with self.subTest(name):
                self.assertEqual(m60_sample.matches(orig, {"file": file, "quote": quote}), want)

    def test_an_original_with_an_empty_quote_matches_nothing(self):
        self.assertFalse(m60_sample.matches({"file": "a.c", "quote": ""}, {"file": "a.c", "quote": "x"}))


def row(pr, cls, valid, control=False, task="r"):
    return {"class": cls, "pr": pr, "head": head_of(pr), "control": control,
            "valid": [{"file": f, "quote": q} for f, q in valid], "replay_task": f"{task}{pr}"}


def done(*blockers):
    return {"state": "done", "blockers": [{"file": f, "quote": q} for f, q in blockers]}


class ScoreTests(unittest.TestCase):

    def test_recovery_is_the_valid_blockers_matched_and_unmatched_replay_blockers_are_listed(self):
        rows = [row(1, "standard", [("a.c", "x"), ("b.c", "y")]), row(2, "standard", [], control=True)]
        outcomes = {"r1": done(("a.c", "x"), ("z.c", "new")), "r2": done(("c.c", "ctl"))}
        got = m60_sample.score_class("standard", rows, outcomes, {"r1": 1.5, "r2": 0.5}, {})
        self.assertEqual((got["valid_blockers"], got["recovered"], got["recovery"]), (2, 1, 0.5))
        self.assertEqual([(e["pr"], e["file"], e["control"]) for e in got["unmatched_replay_blockers"]],
                         [(1, "z.c", False), (2, "c.c", True)])
        self.assertEqual((got["reads_done"], got["controls"], got["cost_usd"]), (2, 1, 2.0))

    def test_an_unposted_or_unfinished_replay_misses_its_blockers(self):
        rows = [row(1, "standard", [("a.c", "x")]), {**row(2, "standard", [("a.c", "x")]), "replay_task": None}]
        got = m60_sample.score_class("standard", rows, {"r1": {"state": "open", "blockers": []}}, {}, {})
        self.assertEqual((got["recovered"], got["reads_done"]), (0, 0))

    def test_the_ship_rule_needs_20_valid_blockers_90_percent_and_no_escape_linked_miss(self):
        def run(valid, hit, linked=()):
            rows = [row(n, "standard", [(f"f{n}.c", "x")]) for n in range(valid)]
            outcomes = {f"r{n}": done((f"f{n}.c", "x")) if n < hit else done() for n in range(valid)}
            escapes = {n: {f"f{n}.c"} for n in linked}
            return m60_sample.score_class("standard", rows, outcomes, {}, escapes)
        cases = [("all of 20", run(20, 20), True), ("18 of 20", run(20, 18), True), ("17 of 20", run(20, 17), False),
                 ("19 valid, all found", run(19, 19), False),
                 ("a linked miss", run(20, 18, linked=[19]), False),
                 ("a linked blocker found", run(20, 18, linked=[0]), True)]
        for name, got, want in cases:
            with self.subTest(name):
                self.assertEqual(got["allowed"], want)
        self.assertEqual(run(20, 18, linked=[0, 19])["escape_linked_missed"], 1)
        self.assertEqual(run(20, 18, linked=[0, 19])["escape_linked"], 2)

    def test_an_escape_link_is_the_file_blamed_for_the_same_pull_request_only(self):
        rows = [row(1, "standard", [("a.c", "x")])]
        got = m60_sample.score_class("standard", rows, {"r1": done()}, {}, {2: {"a.c"}, 1: {"b.c"}})
        self.assertEqual(got["escape_linked"], 0)

    def test_costs_sum_every_ledger_row_of_a_task_failed_ones_included(self):
        ledger = [{"task_id": "r1", "cost_usd": 0.5}, {"task_id": "r1", "cost_usd": 0.25},
                  {"task_id": "other", "cost_usd": 9.0}]
        self.assertEqual(m60_sample.costs(ledger, ["r1", "r2"]), {"r1": 0.75})

    def test_a_heads_light_cost_follows_the_model_that_read_it_else_the_class_mean(self):
        rows = [row(n, "standard", []) | {"task_id": f"o{n}"} for n in (1, 2, 3)]
        ledger = [{"task_id": "o1", "cost_usd": 2.0, "model": "S", "outcome": "done"},
                  {"task_id": "o2", "cost_usd": 1.0, "model": "L", "outcome": "done"}]
        got = m60_sample.estimate(rows, ledger, "S", "L")
        self.assertEqual([(e["usd"], e["from"]) for e in got],
                         [(1.14, "ledger"), (1.0, "ledger"), (1.07, "class mean")])


class ReplayTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.configure(pool=POOL)
        self.rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(self.rec["task_id"], [blocker()])
        self.row = {"class": "standard", "pr": 5, "head": self.head, "task_id": self.rec["task_id"],
                    "read": "full", "control": False,
                    "valid": [{"file": "core/a.cpp", "quote": NEW_LINE}]}
        self.before = sorted(p.name for p in self.board.dir.glob("task_*.json"))

    def tasks(self):
        return sorted(p.name for p in self.board.dir.glob("task_*.json"))

    def ledger(self):
        return pool_budget.entries(pool_budget.ledger_path(self.board, "demo"))

    def test_a_replay_is_the_original_payload_at_its_commit_held_for_its_own_workers_and_posts_nothing(self):
        got = m60_replay.post(self.board, "demo", m60_replay.LIGHT, self.row)
        task = self.record(got["replay_task"])
        orig = self.record(self.rec["task_id"])
        self.assertEqual((task["payload"], task["commit"], task["kind"]), (orig["payload"], orig["commit"], orig["kind"]))
        self.assertEqual((task["caller"], task["workers"]), ("m60-replay-5", ["m60-light-*"]))
        with self.assertRaisesRegex(TaskError, "held for workers"):
            self.board.claim(got["replay_task"], "havne-sub-pool-1")
        self.assertEqual(self.fake.posted, [])
        self.assertEqual(len(self.tasks()), len(self.before) + 1)
        self.assertEqual(self.record(self.rec["task_id"])["state"], orig["state"])

    def test_the_lumo_reader_is_held_for_stdio_workers(self):
        got = m60_replay.post(self.board, "demo", m60_replay.LUMO, self.row)
        self.assertEqual(self.record(got["replay_task"])["workers"], ["stdio*"])

    def test_a_missing_original_is_not_posted(self):
        with self.assertRaisesRegex(TaskError, "not on the board"):
            m60_replay.post(self.board, "demo", m60_replay.LIGHT, {**self.row, "task_id": "task_missing"})

    def test_the_light_reader_answers_on_the_light_model_and_its_ledger_row_is_outside_the_caps(self):
        cli = FakeCli({"items": [blocker()], "note": NOTE})
        out = m60_replay.run_reads(self.board, "demo", m60_replay.LIGHT, [self.row], 5.0, cli)
        self.assertEqual((out["posted"], out["of"], out["spent_usd"], out["notes"]), (1, 1, 0.5, []))
        self.assertEqual(cli.calls[0]["args"][-1], LIGHT)
        self.assertNotEqual(LIGHT, STRONG)
        got = self.ledger()[0]
        self.assertEqual((got["route"], got["pr"], got["model"], got["cost_usd"]), ("m60", 5, LIGHT, 0.5))
        self.assertTrue(got["worker"].startswith("m60-light-"))
        spec = pool_budget.pool_spec(self.board, "demo")
        self.assertEqual(pool_budget.today(pool_budget.ledger_path(self.board, "demo"),
                                           worker_pool.datetime.now(), spec.limits)["spent_usd"], 0.0)
        self.assertEqual(m60_replay.load_manifest(self.board, "light")["registration"], "79d9b7f")

    def test_a_rerun_posts_no_head_twice_and_the_spend_cap_stops_the_next_read(self):
        second = {**self.row, "pr": 6}
        cli = FakeCli({"items": [], "note": NOTE})
        out = m60_replay.run_reads(self.board, "demo", m60_replay.LIGHT, [self.row, second], 0.4, cli)
        self.assertEqual((out["posted"], len(cli.calls), out["spent_usd"]), (2, 1, 0.5))
        self.assertIn("stopped at $0.4", out["notes"][0])
        made = self.tasks()
        again = m60_replay.run_reads(self.board, "demo", m60_replay.LIGHT, [self.row, second], 5.0,
                                     FakeCli({"items": [], "note": NOTE}))
        self.assertEqual((self.tasks(), again["spent_usd"]), (made, 1.0))

    def test_the_score_reads_the_manifest_the_replays_and_the_ledger(self):
        m60_replay.run_reads(self.board, "demo", m60_replay.LIGHT, [self.row], 5.0,
                             FakeCli({"items": [blocker()], "note": NOTE}))
        got = m60_replay.scored(self.board, "demo", "light", "HEAD", False)["classes"][0]
        self.assertEqual((got["class"], got["valid_blockers"], got["recovered"], got["cost_usd"], got["reads_done"]),
                         ("standard", 1, 1, 0.5, 1))
        self.assertFalse(got["allowed"])
        self.assertEqual(m60_sample.score([], {}, {}, {})[1]["valid_blockers"], 0)

    def test_a_worktree_made_for_a_replay_is_removed_after_its_read_finished_or_failed(self):
        head = self.unchecked_out(self.head)
        self.configure(worktrees="trees")
        proj = pr_review.github_project(self.board, "demo")
        keep = proj.add_worktree(head, "original")
        payload = self.record(self.rec["task_id"])["payload"]
        orig = self.board.submit(kinds.LARGE_DIFF_READ, "demo", head, payload, caller="pr-6")["task_id"]
        self.answer(orig, [])
        proj.remove_worktree(keep, head)
        row = {**self.row, "pr": 6, "head": head, "task_id": orig}
        tree = proj.root / "trees" / f"board-pr6-{head[:12]}"
        failing = FakeCli(OSError("the model command is gone"))
        out = m60_replay.run_reads(self.board, "demo", m60_replay.LIGHT, [row], 5.0, failing)
        self.assertIn("error", out["notes"][0])
        self.assertFalse(tree.exists())
        self.assertEqual(m60_replay.load_manifest(self.board, "light")["rows"][0].get("worktree"), None)
        out = m60_replay.run_reads(self.board, "demo", m60_replay.LIGHT, [row], 5.0,
                                   FakeCli({"items": [], "note": NOTE}))
        self.assertEqual((out["spent_usd"] > 0, out["notes"]), (True, []))
        self.assertFalse(tree.exists())
        self.assertNotIn(str(tree.resolve()).replace("\\", "/"), _git(proj.root, "worktree", "list").replace("\\", "/"))

    def test_the_lumo_replays_worktree_stays_until_its_task_is_over(self):
        head = self.unchecked_out(self.head)
        self.configure(worktrees="trees")
        proj = pr_review.github_project(self.board, "demo")
        keep = proj.add_worktree(head, "original")
        payload = self.record(self.rec["task_id"])["payload"]
        orig = self.board.submit(kinds.LARGE_DIFF_READ, "demo", head, payload, caller="pr-6")["task_id"]
        proj.remove_worktree(keep, head)
        row = {**self.row, "pr": 6, "head": head, "task_id": orig}
        m60_replay.run_reads(self.board, "demo", m60_replay.LUMO, [row], 0.0)
        tree = proj.root / "trees" / f"board-pr6-{head[:12]}"
        self.assertTrue(tree.is_dir())
        replay = m60_replay.load_manifest(self.board, "lumo")["rows"][0]["replay_task"]
        self.board.withdraw(replay, "test")
        self.board.withdraw(orig, "test")
        m60_replay.run_reads(self.board, "demo", m60_replay.LUMO, [row], 0.0)
        self.assertFalse(tree.exists())

    def test_the_command_posts_and_reads_nothing_without_go_and_lists_the_plan_with_dry_run(self):
        def command(*args):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = m60_replay.main(["--project", "demo", *args], board=self.board)
            return code, out.getvalue(), err.getvalue()
        code, _, err = command("run")
        self.assertEqual((code, "--dry-run" in err), (2, True))
        code, _, err = command("run", "--go")
        self.assertEqual((code, "--max-usd" in err), (2, True))
        code, out, _ = command("run", "--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["registration"], "79d9b7f")
        self.assertEqual(self.tasks(), self.before)
        self.assertIsNone(m60_replay.load_manifest(self.board, "light"))
        self.assertEqual(self.fake.posted, [])


if __name__ == "__main__":
    unittest.main()
