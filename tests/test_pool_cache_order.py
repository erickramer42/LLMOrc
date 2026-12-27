"""Tests of the pool's cache ordering (ADR-0127): the prompt's order, the groups that run in turn, and the token counts in the ledger."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_worker_pool as pool_tests  # noqa: E402
from llmorch.data_fence import fence  # noqa: E402
from tasks import pool_budget, worker_pool  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402
from test_pr_review import PullTestCase  # noqa: E402
from test_worker_pool import NOTE, POOL, FakeCli  # noqa: E402

USED = {"inputTokens": 100, "outputTokens": 40, "cacheReadInputTokens": 900,
        "cacheCreationInputTokens": 300}


def bundle(task_id="t1", directory=None):
    path = Path(directory) / "a.cpp"
    path.write_text("int a;\n", encoding="utf-8")
    return {"instructions": "INSTR", "task_id": task_id, "commit": "abc", "question": "Q?",
            "files": [{"path": "core/a.cpp", "read_from": str(path)}]}


class PromptOrderTests(PullTestCase):
    post, run_pool = pool_tests.PoolTests.post, pool_tests.PoolTests.run_pool

    def setUp(self):
        super().setUp()
        self.configure(pair={"sides": [["havne-sub-*"], ["stdio", "havne-*"]], "paths": ["core/"]},
                       pool=POOL)

    def test_the_default_prompt_is_byte_for_byte_the_old_order_and_diff_first_moves_the_task_lines(self):
        b = bundle(directory=self.tmp)
        head = f"INSTR\n{worker_pool.NO_TOOLS}\n"
        own = "Task t1, commit abc.\nQuestion: Q?\n\n"
        diff = "=== DIFF ===\n" + fence("D") + "\n"
        files = "=== FILE core/a.cpp ===\n" + fence("int a;\n") + "\n"
        self.assertEqual(worker_pool.prompt(b, "D"), head + own + diff + files)
        self.assertEqual(worker_pool.prompt(b, "D", False), worker_pool.prompt(b, "D"))
        self.assertEqual(worker_pool.prompt(b, "D", True), head + diff + own + files)

    def test_a_reread_prompt_is_the_same_in_either_order(self):
        b = {**bundle(directory=self.tmp), "findings": [{"index": 1}], "replies": []}
        self.assertEqual(worker_pool.prompt(b, None, True), worker_pool.prompt(b, None))

    def test_two_reads_of_one_commit_share_the_prompt_through_the_diff_only_when_diff_first(self):
        a, c = bundle("t1", self.tmp), bundle("t2", self.tmp)
        shared = {}
        for first in (False, True):
            x, y = worker_pool.prompt(a, "DIFFTEXT", first), worker_pool.prompt(c, "DIFFTEXT", first)
            same = next(i for i, (p, q) in enumerate(zip(x, y)) if p != q)
            shared[first] = "DIFFTEXT" in x[:same]
        self.assertEqual(shared, {False: False, True: True})

    def test_the_switch_reads_a_boolean_and_defaults_off(self):
        self.assertFalse(pool_budget.pool_spec(self.board, "demo").cache_order)
        self.configure(pool={**POOL, "cache_order": True})
        self.assertTrue(pool_budget.pool_spec(self.board, "demo").cache_order)
        for bad in ("yes", {"on_days": "2026-12-24"}, {"on_days": ["12/24"]},
                    {"on_days": [], "off_days": []}, {}):
            self.configure(pool={**POOL, "cache_order": bad})
            with self.assertRaisesRegex(ProjectError, "pool.cache_order takes true or false"):
                pool_budget.pool_spec(self.board, "demo")
        self.configure(pool={**POOL, "cache_order": {"on_days": ["2026-12-24", "2026-12-26"]}})
        spec = pool_budget.pool_spec(self.board, "demo")
        self.assertEqual((spec.cache_order, spec.cache_days), (False, ("2026-12-24", "2026-12-26")))

    def test_reads_of_one_head_and_model_run_in_turn_only_with_the_switch(self):
        spec = pool_budget.pool_spec(self.board, "demo")
        on = spec._replace(cache_order=True)
        row = {"poster": "pr-5", "commit": "c1"}
        other = {"poster": "pr-5", "commit": "c2"}
        jobs = lambda s: [(s, row, "m1", ""), (s, row, "m1", ""), (s, row, "m2", ""),
                          (s, other, "m1", ""), (s, row, "m1", "uncopied")]
        self.assertEqual([len(g) for g in worker_pool.in_turns(jobs(on))], [2, 1, 1, 1])
        self.assertEqual([len(g) for g in worker_pool.in_turns(jobs(spec))], [1] * 5)

    def test_a_pass_with_the_switch_orders_the_prompt_and_records_tokens_and_the_flag(self):
        self.configure(pool={**POOL, "cache_order": True})
        first, second = self.post(5), self.post(5)
        used = {STRONG_MODEL: USED}
        reply = {"is_error": False, "result": json.dumps({"items": [], "note": NOTE}),
                 "num_turns": 1, "total_cost_usd": 0.5, "modelUsage": used}
        cli = FakeCli(reply, reply)
        health = self.run_pool(cli)
        self.assertEqual(health["last_pass"]["prompt_version"], worker_pool.CACHE_ORDER_PROMPT_VERSION)
        self.assertEqual([c["input"].index("=== DIFF ===") < c["input"].index("Task ")
                          for c in cli.calls], [True, True])
        rows = [json.loads(x) for x in pool_budget.ledger_path(self.board, "demo").read_text(
            encoding="utf-8").splitlines()]
        self.assertEqual(sorted(r["task_id"] for r in rows), sorted([first, second]))
        for r in rows:
            self.assertEqual((r["input_tokens"], r["output_tokens"], r["cache_read_tokens"],
                              r["cache_write_tokens"], r["cache_order"]), (100, 40, 900, 300, True))

    def test_the_flag_follows_the_local_date_of_the_pass_when_the_switch_lists_days(self):
        self.configure(pool={**POOL, "cache_order": {"on_days": ["2026-12-24"]}})
        seen = []
        for day in (23, 24, 25):
            self.post(5)
            cli = FakeCli({"items": [], "note": NOTE})
            health = worker_pool.run_pass(self.board, "demo", run=cli,
                                          now=lambda d=day: datetime(2026, 12, d, 12, 0))
            seen.append((day, health["last_pass"]["prompt_version"],
                         cli.calls[0]["input"].index("=== DIFF ===")
                         < cli.calls[0]["input"].index("Task ")))
        flags = [json.loads(x).get("cache_order", False) for x in pool_budget.ledger_path(
            self.board, "demo").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(seen, [(23, worker_pool.POOL_PROMPT_VERSION, False),
                                (24, worker_pool.CACHE_ORDER_PROMPT_VERSION, True),
                                (25, worker_pool.POOL_PROMPT_VERSION, False)])
        self.assertEqual(flags, [False, True, False])

    def test_a_pass_without_the_switch_keeps_the_old_order_and_a_ledger_without_the_flag(self):
        self.post(5)
        cli = FakeCli({"items": [], "note": NOTE})
        health = self.run_pool(cli)
        self.assertEqual(health["last_pass"]["prompt_version"], worker_pool.POOL_PROMPT_VERSION)
        self.assertLess(cli.calls[0]["input"].index("Task "), cli.calls[0]["input"].index("=== DIFF ==="))
        row = json.loads(pool_budget.ledger_path(self.board, "demo").read_text(encoding="utf-8"))
        self.assertNotIn("cache_order", row)
        self.assertNotIn("cache_read_tokens", row)

    def test_the_ledger_sums_the_tokens_of_every_call_of_a_read(self):
        read = {"task_id": "t", "pr": 5, "worker": "w", "outcome": "done", "calls": [
            {"total_cost_usd": 1.0, "tokens": {"inputTokens": 10, "cacheReadInputTokens": 5}},
            {"total_cost_usd": 1.0, "tokens": {"inputTokens": 7, "cacheCreationInputTokens": 2}},
            {"total_cost_usd": 1.0}]}
        row = pool_budget.entry(read, __import__("datetime").datetime.now().astimezone())
        self.assertEqual((row["input_tokens"], row["cache_read_tokens"], row["cache_write_tokens"]),
                         (17, 5, 2))
        self.assertNotIn("output_tokens", row)

    def test_the_answer_reports_the_models_token_counts(self):
        out = SimpleNamespace(returncode=0, stdout=json.dumps({
            "is_error": False, "result": "r", "num_turns": 1, "duration_ms": 3,
            "total_cost_usd": 0.5, "modelUsage": {"m-1-20261201": USED, "title": {"inputTokens": 9}}
        }).encode(), stderr=b"")
        self.assertEqual(worker_pool._answer(out, "m-1")[1]["tokens"], USED)


STRONG_MODEL = "strong-model-1"
