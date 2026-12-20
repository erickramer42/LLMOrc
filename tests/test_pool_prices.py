"""Tests of the worker pool pricing a call from its tokens (ADR-0074), with the model command faked."""

import clean_env  # noqa: F401  # isort: skip
import json
import subprocess
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import kinds, pool_budget, worker_pool  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402
from test_pr_review import PullTestCase  # noqa: E402
from test_worker_pool import LIGHT, NOTE, POOL, STRONG, FakeCli  # noqa: E402

PRICE = {"input": 1.5, "output": 5.0, "cache_read": 0.3}
PRICED = {**POOL, "prices": {STRONG: PRICE, LIGHT[:-2]: {"input": 0.5, "output": 2.0}}}
TOKENS = {"inputTokens": 600_000, "outputTokens": 200_000, "cacheReadInputTokens": 400_000}
SPEND = round(0.6 * 1.5 + 0.2 * 5.0 + 0.4 * 0.3, 6)
GUESS = round(worker_pool.FAILED_CALL_TOKENS * 1.5 / 1_000_000, 6)
MAX_OUT = 8000
SINGLE = {**PRICED, "estimate_from_prompt": True,
          "command": [*POOL["command"], "--max-tokens", str(MAX_OUT)]}
OUT_PRICE = 5.0


def usage_answer(reply=None, error=False, **extra):
    text = json.dumps({"items": [], "note": NOTE}) if reply is None else reply
    return {"is_error": error, "result": text, "num_turns": 1, "duration_ms": 10,
            "modelUsage": {STRONG: TOKENS, LIGHT: TOKENS}, **extra}


class PoolPriceTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.configure(pool=PRICED)
        self.spec = pool_budget.pool_spec(self.board, "demo")

    def test_a_pool_price_table_is_checked_and_must_cover_both_models(self):
        for name, prices, why in (
                ("not a table", [PRICE], "pool.prices takes"),
                ("no strong model", {LIGHT: PRICE}, "names no price for strong_model"),
                ("no light model", {STRONG: PRICE}, "names no price for light_model"),
                ("no input price", {STRONG: {"output": 5}, LIGHT: PRICE}, "input and output"),
                ("text price", {STRONG: {**PRICE, "input": "1.5"}, LIGHT: PRICE}, "input and output"),
                ("negative", {STRONG: {**PRICE, "output": -1}, LIGHT: PRICE}, "input and output"),
                ("flag", {STRONG: {**PRICE, "cache_read": True}, LIGHT: PRICE}, "cache_read"),
                ("not an entry", {STRONG: 1.5, LIGHT: PRICE}, "input and output")):
            with self.subTest(name):
                self.configure(pool={**POOL, "prices": prices})
                with self.assertRaisesRegex(ProjectError, why):
                    pool_budget.pool_spec(self.board, "demo")
        self.configure(pool=POOL)
        self.assertEqual(pool_budget.pool_spec(self.board, "demo").prices, ())

    def test_a_priced_call_costs_its_tokens_at_the_longest_matching_model_price(self):
        cli = FakeCli(usage_answer(total_cost_usd=99.0), usage_answer())
        reply, usage = worker_pool.ask(self.spec, STRONG, "text", run=cli)
        self.assertEqual((json.loads(reply)["note"], usage["total_cost_usd"]), (NOTE, SPEND))
        self.assertEqual(worker_pool.ask(self.spec, LIGHT, "text", run=cli)[1]["total_cost_usd"],
                         round(0.6 * 0.5 + 0.2 * 2.0 + 0.4 * 0.5, 6))

    def test_a_priced_call_with_no_token_counts_is_estimated_from_the_price_table(self):
        for name, answer in (
                ("empty", {**usage_answer(), "modelUsage": {STRONG: {}}}),
                ("text", {**usage_answer(), "modelUsage": {STRONG: {"inputTokens": "9",
                                                                    "outputTokens": 1}}}),
                ("no output", {**usage_answer(), "modelUsage": {STRONG: {"inputTokens": 9}}}),
                ("no usage", {"is_error": True, "result": "overloaded"}),
                ("timeout", subprocess.TimeoutExpired("model-cli", 1800))):
            with self.subTest(name):
                with self.assertRaises(worker_pool.PoolError) as caught:
                    worker_pool.ask(self.spec, STRONG, "text", run=FakeCli(answer))
                self.assertEqual((caught.exception.usage["total_cost_usd"],
                                  caught.exception.usage["estimated"]), (GUESS, True))

    def test_a_failed_priced_call_that_reported_tokens_counts_their_cost_not_the_estimate(self):
        failed = usage_answer(reply="", error=True)
        with self.assertRaises(worker_pool.PoolError) as caught:
            worker_pool.ask(self.spec, STRONG, "text", run=FakeCli(failed))
        self.assertEqual(caught.exception.usage["total_cost_usd"], SPEND)
        self.assertNotIn("estimated", caught.exception.usage)

    def test_the_daily_cap_stops_claims_at_the_line_with_priced_calls(self):
        self.configure(pool={**PRICED, "daily_usd": 3, "light_overflow_usd": 0})
        reads = [self.board.submit(kinds.LARGE_DIFF_READ, "demo", self.head, {"base": self.base},
                                   caller=f"havne{n}")["task_id"] for n in (6, 7, 8)]
        cli = FakeCli(usage_answer(), usage_answer())
        health = worker_pool.run_pass(self.board, "demo", max_reads=2, run=cli)
        self.assertEqual(len(health["last_pass"]["reads"]), 2)
        self.assertEqual((health["budget"]["spent_usd"], health["budget"]["stage"]),
                         (round(2 * SPEND, 4), pool_budget.REACHED))
        rows = pool_budget.entries(pool_budget.ledger_path(self.board, "demo"))
        self.assertEqual([e["cost_usd"] for e in rows], [round(SPEND, 4)] * 2)
        worker_pool.run_pass(self.board, "demo", max_reads=2, run=FakeCli())
        left = [self.board.peek(t)["state"] for t in reads]
        self.assertEqual(sorted(left), ["done", "done", "open"])

    def test_the_daily_cap_stops_claims_at_the_line_with_estimated_priced_calls(self):
        self.configure(pool={**PRICED, "daily_usd": 2 * GUESS, "light_overflow_usd": 0})
        reads = [self.board.submit(kinds.LARGE_DIFF_READ, "demo", self.head, {"base": self.base},
                                   caller=f"havne{n}")["task_id"] for n in (6, 7, 8)]
        timeout = subprocess.TimeoutExpired("model-cli", 1800)
        health = worker_pool.run_pass(self.board, "demo", max_reads=2,
                                      run=FakeCli(timeout, {"is_error": True, "result": "x"}))
        self.assertEqual((health["budget"]["spent_usd"], health["budget"]["stage"]),
                         (round(2 * GUESS, 4), pool_budget.REACHED))
        rows = pool_budget.entries(pool_budget.ledger_path(self.board, "demo"))
        self.assertEqual([(e["cost_usd"], e["estimated"]) for e in rows],
                         [(round(GUESS, 4), True)] * 2)
        worker_pool.run_pass(self.board, "demo", max_reads=2, run=FakeCli())
        left = [self.board.peek(t)["state"] for t in reads]
        self.assertEqual(sorted(left), ["open", "open", "open"])


class PromptEstimateTests(PullTestCase):

    def spec_of(self, pool, **extra):
        self.configure(pool={**pool, **extra})
        return pool_budget.pool_spec(self.board, "demo")

    def failures(self, spec, text):
        out = []
        for answer in (subprocess.TimeoutExpired("model-cli", 1800),
                       {"is_error": True, "result": "overloaded"},
                       {**usage_answer(), "modelUsage": {STRONG: {}}}):
            with self.assertRaises(worker_pool.PoolError) as caught:
                worker_pool.ask(spec, STRONG, text, run=FakeCli(answer))
            out.append(caught.exception.usage)
        return out

    def test_the_field_is_a_flag_and_off_by_default(self):
        self.assertFalse(self.spec_of(PRICED).estimate_from_prompt)
        self.assertTrue(self.spec_of(SINGLE).estimate_from_prompt)
        for bad in ("yes", 1, None):
            with self.subTest(bad):
                self.configure(pool={**PRICED, "estimate_from_prompt": bad})
                with self.assertRaisesRegex(ProjectError, "estimate_from_prompt takes true or false"):
                    pool_budget.pool_spec(self.board, "demo")

    def test_a_failed_call_with_no_counts_costs_the_prompt_bytes_plus_the_max_output(self):
        text = "é" * 50_000
        want = round((len(text.encode("utf-8")) * 1.5 + MAX_OUT * OUT_PRICE) / 1_000_000, 6)
        spec = self.spec_of(SINGLE)
        for usage in self.failures(spec, text):
            self.assertEqual((usage["total_cost_usd"], usage["estimated"]), (want, True))
        self.assertLess(want, GUESS)

    def test_the_command_max_tokens_sets_the_output_figure(self):
        for argv in (["--max-tokens", "4000"], ["--max-tokens=4000"]):
            with self.subTest(argv):
                spec = self.spec_of(SINGLE, command=[*POOL["command"], *argv])
                want = round((100 * 1.5 + 4000 * OUT_PRICE) / 1_000_000, 6)
                self.assertEqual(self.failures(spec, "x" * 100)[0]["total_cost_usd"], want)

    def test_the_field_with_a_price_table_needs_a_positive_max_tokens_in_the_command(self):
        for argv in ([], ["--max-tokens"], ["--max-tokens", "lots"], ["--max-tokens=0"],
                     ["--max-tokens", "-5"], ["--max-tokens="]):
            with self.subTest(argv):
                self.configure(pool={**SINGLE, "command": [*POOL["command"], *argv]})
                with self.assertRaisesRegex(ProjectError, "add --max-tokens N to pool.command"):
                    pool_budget.pool_spec(self.board, "demo")

    def test_without_the_field_the_failed_call_keeps_the_flat_token_estimate(self):
        self.assertEqual(self.failures(self.spec_of(PRICED), "x" * 100)[0]["total_cost_usd"], GUESS)

    def test_a_field_with_no_price_table_keeps_the_flat_dollar_estimate(self):
        spec = self.spec_of(POOL, estimate_from_prompt=True)
        self.assertEqual(spec.max_output_tokens, 0)
        self.assertEqual(self.failures(spec, "x")[0]["total_cost_usd"], worker_pool.FAILED_CALL_USD)

    def test_a_failed_call_that_reported_tokens_still_counts_them(self):
        failed = usage_answer(reply="", error=True)
        with self.assertRaises(worker_pool.PoolError) as caught:
            worker_pool.ask(self.spec_of(SINGLE), STRONG, "text", run=FakeCli(failed))
        self.assertEqual(caught.exception.usage["total_cost_usd"], SPEND)
        self.assertNotIn("estimated", caught.exception.usage)

    def test_the_daily_cap_stops_claims_at_the_line_with_prompt_estimates(self):
        self.configure(pool=SINGLE)
        reads = [self.board.submit(kinds.LARGE_DIFF_READ, "demo", self.head, {"base": self.base},
                                   caller=f"havne{n}")["task_id"] for n in (6, 7, 8)]
        timeout = subprocess.TimeoutExpired("model-cli", 1800)
        worker_pool.run_pass(self.board, "demo", max_reads=1, run=FakeCli(timeout))
        path = pool_budget.ledger_path(self.board, "demo")
        one = pool_budget.entries(path)[0]["cost_usd"]
        self.configure(pool={**SINGLE, "daily_usd": 2 * one, "light_overflow_usd": 0})
        health = worker_pool.run_pass(self.board, "demo", max_reads=1, run=FakeCli(timeout))
        rows = pool_budget.entries(path)
        self.assertEqual([(e["cost_usd"], e["estimated"]) for e in rows], [(one, True)] * 2)
        self.assertEqual((health["budget"]["spent_usd"], health["budget"]["stage"]),
                         (round(2 * one, 4), pool_budget.REACHED))
        worker_pool.run_pass(self.board, "demo", max_reads=2, run=FakeCli())
        left = [self.board.peek(t)["state"] for t in reads]
        self.assertEqual(sorted(left), ["open", "open", "open"])
