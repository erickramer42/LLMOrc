"""Tests of the worker pool's side route for heads with no tribunal shadow copy (ADR-0077), with the model commands faked."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
from datetime import datetime
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import kinds, pool_budget, pr_review, worker_pool  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402
from test_pr_review import PullTestCase  # noqa: E402
from test_tasks import at  # noqa: E402
from test_worker_pool import LIGHT, NOTE, POOL, STRONG, FakeCli  # noqa: E402

SIDE = "side-model-1"
MAX_OUT = 4000
SIDE_COMMAND = ["side-cli", "--max-tokens", str(MAX_OUT), "--model", "{model}"]
ROUTE = {"command": SIDE_COMMAND, "model": SIDE, "daily_usd": 0.03,
         "prices": {SIDE: {"input": 1.5, "output": 5.0, "cache_read": 0.3}},
         "estimate_from_prompt": True}
SINCE = "2020-01-01T00:00:00+01:00"
SAMPLE = {**POOL, "only_shadow_copied": True, "sample_usd": 3, "sample_since": SINCE}
USED = {"inputTokens": 10_000, "outputTokens": 2_000, "cacheReadInputTokens": 0}
READ_USD = 0.025
MAIN_USD = 0.5


def answer():
    return {"is_error": False, "result": json.dumps({"items": [], "note": NOTE}), "num_turns": 1,
            "duration_ms": 10, "total_cost_usd": 0.5,
            "modelUsage": {STRONG: USED, LIGHT: USED, SIDE: USED}}


def today():
    return pool_budget.day_of(datetime.now())


class PoolRouteTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.configure(pool={**SAMPLE, "uncopied_route": ROUTE})

    def post(self, number, claim_as=None):
        task_id = self.board.submit(kinds.LARGE_DIFF_READ, "demo", self.head,
                                    {"base": self.base, "files": [],
                                     "question": pr_review.QUESTION.format(n=number)},
                                    caller=f"pr-{number}")["task_id"]
        if claim_as:
            self.board.claim(task_id, claim_as)
        return task_id

    def shadow_copied(self, number):
        path = pr_review.record_path(self.board, "owner/demo", number, self.head)
        record = json.loads(path.read_text(encoding="utf-8"))
        pr_review._save(path, {**record, "tribunal_shadow": {"task_id": "shadow-task"}})

    def run_pool(self, cli, max_reads=2):
        return worker_pool.run_pass(self.board, "demo", max_reads=max_reads, run=cli)

    def ledger(self):
        return pool_budget.entries(pool_budget.ledger_path(self.board, "demo"))

    def seed(self, cost):
        pool_budget.append(pool_budget.ledger_path(self.board, "demo"), [
            {"day": today(), "time": datetime.now().astimezone().isoformat(), "outcome": "done",
             "cost_usd": cost, "model": SIDE, "pr": 1, "task_id": "t", "route": pool_budget.ROUTE}])

    def test_the_route_claims_only_reads_at_uncopied_heads_and_never_a_copied_one(self):
        copied = pr_review.submit(self.board, "demo", 5, self.gh)["task_id"]
        self.shadow_copied(5)
        uncopied = [pr_review.submit(self.board, "demo", 7, self.gh)["task_id"], self.post(8)]
        cli = FakeCli(answer(), answer(), answer())
        health = self.run_pool(cli, max_reads=3)
        self.assertEqual(sorted(r["task_id"] for r in health["last_pass"]["reads"]),
                         sorted([copied, *uncopied]))
        self.assertEqual(self.record(copied)["attempts"][0]["model"], STRONG)
        for task_id in uncopied:
            self.assertEqual(self.record(task_id)["attempts"][0]["model"], SIDE)
            self.assertTrue(self.record(task_id)["claim"]["worker"].startswith(POOL["workers"]))
        self.assertEqual(sorted(c["args"][0] for c in cli.calls),
                         ["model-cli", "side-cli", "side-cli"])
        self.assertEqual([c["args"][-1] for c in cli.calls if c["args"][0] == "model-cli"],
                         [STRONG])
        rows = {e["task_id"]: e.get("route") for e in self.ledger()}
        self.assertEqual(rows, {copied: None, uncopied[0]: pool_budget.ROUTE,
                                uncopied[1]: pool_budget.ROUTE})
        self.assertEqual(health["uncopied_route"], {"day": today(), "daily_usd": 0.03,
                                                    "spent_usd": 2 * READ_USD})

    def test_the_route_stops_at_its_own_cap_and_reserves_each_read_it_takes(self):
        self.seed(0.01)
        reads = [self.post(n) for n in (6, 7, 8)]
        health = self.run_pool(FakeCli(answer(), answer()), max_reads=3)
        self.assertEqual(len(health["last_pass"]["reads"]), 2)
        self.assertEqual(sorted(self.board.peek(t)["state"] for t in reads),
                         ["done", "done", "open"])
        self.run_pool(FakeCli())
        self.assertEqual(sorted(self.board.peek(t)["state"] for t in reads),
                         ["done", "done", "open"])
        log = worker_pool.paths(self.board, "demo").log.read_text(encoding="utf-8")
        self.assertIn("uncopied route cap reached: $0.06 of $0.03 spent today; no read claimed, "
                      "1 wait", log)

    def test_a_fallen_back_uncopied_read_is_the_routes_until_its_cap_is_reached(self):
        with at(0):
            first = self.post(6, claim_as="stdio")
        with at(61):
            health = self.run_pool(FakeCli(answer()))
        self.assertEqual([r["task_id"] for r in health["last_pass"]["reads"]], [first])
        self.assertEqual(self.record(first)["attempts"][0]["model"], SIDE)
        self.seed(0.03)
        with at(0):
            second = self.post(7, claim_as="stdio")
        with at(61):
            health = self.run_pool(FakeCli())
        self.assertEqual(health["last_pass"]["reads"], [])
        self.assertIsNone(self.board.peek(second).get("workers"))
        log = worker_pool.paths(self.board, "demo").log.read_text(encoding="utf-8")
        self.assertIn("returned to every worker (the pool reads only shadow-copied heads): "
                      + second, log)
        self.assertNotIn(first, log.split("returned to every worker")[-1])

    def test_the_routes_spend_is_neither_the_sample_nor_the_pools_day(self):
        self.seed(9.0)
        copied = pr_review.submit(self.board, "demo", 5, self.gh)["task_id"]
        self.shadow_copied(5)
        health = self.run_pool(FakeCli(answer()))
        self.assertEqual([r["task_id"] for r in health["last_pass"]["reads"]], [copied])
        self.assertEqual(health["sample"]["spent_usd"], MAIN_USD)
        self.assertEqual((health["budget"]["spent_usd"], health["budget"]["reads"]),
                         (MAIN_USD, 1))

    def test_with_the_route_unset_or_the_mode_off_nothing_changes(self):
        for name, pool in (("unset", SAMPLE), ("mode off", {**POOL, "uncopied_route": ROUTE})):
            with self.subTest(name):
                self.configure(pool=pool)
                copied = pr_review.submit(self.board, "demo", 5, self.gh)["task_id"]
                self.shadow_copied(5)
                other = pr_review.submit(self.board, "demo", 7, self.gh)["task_id"]
                cli = FakeCli(answer(), answer())
                health = self.run_pool(cli)
                wanted = [copied] if name == "unset" else sorted([copied, other])
                self.assertEqual(sorted(r["task_id"] for r in health["last_pass"]["reads"]), wanted)
                self.assertEqual({c["args"][0] for c in cli.calls}, {"model-cli"})
                self.assertNotIn("uncopied_route", health)
                self.assertFalse([e for e in self.ledger() if "route" in e])
                self.assertIsNone(pool_budget.pool_spec(self.board, "demo").route)
            self.tearDown()
            self.setUp()

    def test_the_route_entry_is_checked_and_names_the_fix(self):
        for name, entry, why in (
                ("not an object", [ROUTE], "takes an object"),
                ("no model slot", {**ROUTE, "command": ["side-cli", "--max-tokens", "9"]},
                 "pool.uncopied_route.command takes a list of strings"),
                ("no model", {**ROUTE, "model": " "}, "model takes a non-empty string"),
                ("no cap", {**ROUTE, "daily_usd": 0}, "daily_usd takes a positive number"),
                ("flag cap", {**ROUTE, "daily_usd": True}, "daily_usd takes a positive number"),
                ("no prices", {k: v for k, v in ROUTE.items() if k != "prices"},
                 f"prices takes a price for {SIDE!r}"),
                ("price of another model", {**ROUTE, "prices": {"other": {"input": 1, "output": 1}}},
                 f"pool.uncopied_route.prices names no price for strong_model {SIDE!r}"),
                ("no estimate", {k: v for k, v in ROUTE.items() if k != "estimate_from_prompt"},
                 "takes estimate_from_prompt true and a positive --max-tokens"),
                ("estimate off", {**ROUTE, "estimate_from_prompt": False},
                 "takes estimate_from_prompt true"),
                ("no max tokens", {**ROUTE, "command": ["side-cli", "--model", "{model}"]},
                 "a positive --max-tokens N")):
            with self.subTest(name):
                self.configure(pool={**SAMPLE, "uncopied_route": entry})
                with self.assertRaisesRegex(ProjectError, why):
                    pool_budget.pool_spec(self.board, "demo")
        self.configure(pool={**SAMPLE, "uncopied_route": ROUTE})
        spec = pool_budget.pool_spec(self.board, "demo")
        self.assertEqual((spec.route.model, spec.route.max_output_tokens, spec.route.daily_usd),
                         (SIDE, MAX_OUT, 0.03))
