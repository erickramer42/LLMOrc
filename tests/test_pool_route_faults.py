"""Tests of the side route's failures (ADR-0077): a failed read reopens at once, a head that failed twice and a route out of credit go to the pool, with the model commands faked."""

import clean_env  # noqa: F401  # isort: skip
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_pool_route as route  # noqa: E402
import test_pr_review  # noqa: E402
from tasks import pool_budget, pr_review, worker_pool  # noqa: E402
from test_pool_route import ROUTE, SAMPLE, SIDE, answer  # noqa: E402
from test_worker_pool import LIGHT, POOL, STRONG, FakeCli  # noqa: E402

WIDE = {**ROUTE, "daily_usd": 50}
GATEWAY = SimpleNamespace(returncode=1, stdout=b"", stderr=b"openai_chat_cli: HTTP 504: <html>"
                          b"<body><h1>504 Gateway Time-out</h1></body></html>")
NO_CREDIT = SimpleNamespace(returncode=1, stdout=b"", stderr=b'openai_chat_cli: HTTP 429: '
                            b'{"Code":2011,"Error":"This account has no Lumo API credit remaining"}')
NO_QUOTA = SimpleNamespace(returncode=1, stdout=b"", stderr=b"openai_chat_cli: HTTP 402: pay")
TIMEOUT = subprocess.TimeoutExpired("side-cli", 1)
EMPTY = {**answer(), "result": ""}
NO_ITEMS = {**answer(), "result": '{"note": "no items here"}'}


def in_days(n):
    return lambda: datetime.now() + timedelta(days=n)


class PoolRouteFaultTests(test_pr_review.PullTestCase):
    post, shadow_copied, run_pool, ledger, seed = (
        route.PoolRouteTests.post, route.PoolRouteTests.shadow_copied, route.PoolRouteTests.run_pool,
        route.PoolRouteTests.ledger, route.PoolRouteTests.seed)

    def setUp(self):
        super().setUp()
        self.configure(pool={**SAMPLE, "uncopied_route": WIDE})

    def test_a_failed_route_read_reopens_at_once_and_is_read_again_on_the_next_pass(self):
        for name, failure in (("5xx", GATEWAY), ("timeout", TIMEOUT), ("empty reply", EMPTY),
                              ("no items list", NO_ITEMS)):
            with self.subTest(name):
                task_id = self.post(5)
                health = self.run_pool(FakeCli(failure))
                self.assertEqual(health["last_pass"]["result"], "error")
                self.assertEqual(self.board.peek(task_id)["state"], "open")
                self.assertIsNone(self.record(task_id)["claim"])
                self.assertIn("the read failed", self.record(task_id)[
                    "withdrawn_claims"][0]["reason"])
                log = worker_pool.paths(self.board, "demo").log.read_text(encoding="utf-8")
                self.assertIn("the read is reopened for the next pass", log)
                self.assertNotIn("left to lapse", log)
                row = self.ledger()[-1]
                self.assertEqual((row["route"], row["fault"], row["pr"], row["commit"]),
                                 (pool_budget.ROUTE, pool_budget.FAULT_FAILURE, 5, self.head[:12]))
                health = self.run_pool(FakeCli(answer()))
                self.assertEqual([r["outcome"] for r in health["last_pass"]["reads"]], ["done"])
            self.tearDown()
            self.setUp()

    def test_a_head_that_failed_twice_goes_to_the_pool_and_a_head_that_failed_once_does_not(self):
        heads = [self.post(5), self.post(6)]
        self.run_pool(FakeCli(GATEWAY, GATEWAY))
        second = self.run_pool(FakeCli(TIMEOUT), max_reads=1)
        twice = second["last_pass"]["reads"][0]["task_id"]
        once = next(t for t in heads if t != twice)
        self.assertEqual([self.board.peek(t)["state"] for t in (twice, once)], ["open", "open"])
        cli = FakeCli(answer(), answer())
        self.run_pool(cli)
        args = {t: next(c["args"] for c in cli.calls if f"Task {t}," in c["input"])
                for t in (twice, once)}
        self.assertEqual((args[twice][0], args[twice][-1]), ("model-cli", STRONG))
        self.assertEqual(args[once][0], "side-cli")
        self.assertEqual(self.record(twice)["attempts"][0]["model"], STRONG)
        self.assertEqual(self.record(once)["attempts"][0]["model"], SIDE)
        done = {e["task_id"]: e.get("route") for e in self.ledger() if e["outcome"] == "done"}
        self.assertEqual(done, {twice: None, once: pool_budget.ROUTE})

    def test_a_head_the_pool_takes_still_waits_for_the_sample_cap(self):
        self.configure(pool={**SAMPLE, "sample_usd": 0.4, "uncopied_route": WIDE})
        task_id = self.post(5)
        self.run_pool(FakeCli(GATEWAY))
        self.run_pool(FakeCli(GATEWAY))
        pool_budget.append(pool_budget.ledger_path(self.board, "demo"), [{
            "day": pool_budget.day_of(datetime.now()), "time": datetime.now().astimezone()
            .isoformat(), "outcome": "done", "cost_usd": 0.5, "model": STRONG, "pr": 1,
            "task_id": "t"}])
        health = self.run_pool(FakeCli())
        self.assertEqual(health["last_pass"]["reads"], [])
        self.assertEqual(self.board.peek(task_id)["state"], "open")

    def test_a_credit_error_turns_the_route_off_for_the_day_and_sends_one_inbox_line(self):
        first, second, third = self.post(5), self.post(6), self.post(7)
        with mock.patch.object(worker_pool, "send_inbox", return_value="") as inbox:
            health = self.run_pool(FakeCli(NO_CREDIT, NO_CREDIT), max_reads=2)
        self.assertEqual(inbox.call_count, 1)
        text = inbox.call_args.args[2][0]
        self.assertIn("HTTP 429", text)
        self.assertIn("no Lumo API credit remaining", text)
        self.assertEqual([self.board.peek(t)["state"] for t in (first, second)], ["open", "open"])
        self.assertEqual({e["fault"] for e in self.ledger()}, {pool_budget.FAULT_CREDIT})
        self.assertIn("HTTP 429", health["uncopied_route"]["off"])
        cli = FakeCli(answer(), answer(), answer())
        with mock.patch.object(worker_pool, "send_inbox") as inbox:
            self.run_pool(cli, max_reads=3)
        self.assertEqual(inbox.call_count, 0)
        self.assertEqual({c["args"][0] for c in cli.calls}, {"model-cli"})
        for task_id in (first, second, third):
            self.assertIn(self.record(task_id)["attempts"][0]["model"], (STRONG, LIGHT))
        self.assertEqual([e.get("route") for e in self.ledger()[2:]], [None] * 3)

    def test_an_http_402_or_429_is_a_credit_error_and_any_other_failure_is_not(self):
        for name, failure, off in (("429", NO_CREDIT, True), ("402", NO_QUOTA, True),
                                   ("504", GATEWAY, False)):
            with self.subTest(name):
                task_id = self.post(5)
                with mock.patch.object(worker_pool, "send_inbox", return_value=""):
                    self.run_pool(FakeCli(failure))
                self.assertEqual(pool_budget.route_off(self.ledger(), datetime.now()) is not None,
                                 off)
                self.assertEqual(self.board.peek(task_id)["state"], "open")
            self.tearDown()
            self.setUp()

    def test_the_route_is_back_the_next_day_and_a_credit_error_is_no_failure_of_the_head(self):
        task_id = self.post(5)
        with mock.patch.object(worker_pool, "send_inbox", return_value=""):
            for day in (0, 1):
                worker_pool.run_pass(self.board, "demo", run=FakeCli(NO_CREDIT), now=in_days(day))
        self.assertEqual([e["fault"] for e in self.ledger()], [pool_budget.FAULT_CREDIT] * 2)
        cli = FakeCli(answer())
        health = worker_pool.run_pass(self.board, "demo", run=cli, now=in_days(2))
        self.assertEqual([c["args"][0] for c in cli.calls], ["side-cli"])
        self.assertEqual(self.board.peek(task_id)["state"], "done")
        self.assertNotIn("off", health["uncopied_route"])

    def test_a_credit_check_before_the_route_claims_turns_it_off_with_no_read_sent(self):
        first = self.post(5)
        cli = FakeCli(answer(), credit=NO_CREDIT)
        with mock.patch.object(worker_pool, "send_inbox", return_value="") as inbox:
            health = self.run_pool(cli)
        self.assertEqual(len(cli.checks), 1)
        self.assertEqual(cli.checks[0][cli.checks[0].index("--max-tokens") + 1], "1")
        self.assertEqual([c["args"][0] for c in cli.calls], ["model-cli"])
        self.assertEqual(inbox.call_count, 1)
        self.assertIn("HTTP 429", inbox.call_args.args[2][0])
        self.assertEqual(self.board.peek(first)["state"], "done")
        self.assertIn("HTTP 429", health["uncopied_route"]["off"])
        self.assertEqual([(e["fault"], e["route"]) for e in self.ledger()[:1]],
                         [(pool_budget.FAULT_CREDIT, pool_budget.ROUTE)])
        again = FakeCli(answer(), credit=NO_CREDIT)
        self.post(6)
        self.run_pool(again)
        self.assertEqual(again.checks, [])

    def test_a_credit_check_that_fails_otherwise_or_passes_lets_the_route_read(self):
        for name, check in (("passes", None), ("gateway", GATEWAY), ("timeout", TIMEOUT)):
            with self.subTest(name):
                self.post(5)
                cli = FakeCli(answer(), credit=check)
                health = self.run_pool(cli)
                self.assertEqual(len(cli.checks), 1)
                self.assertEqual([c["args"][0] for c in cli.calls], ["side-cli"])
                self.assertNotIn("off", health["uncopied_route"])
            self.tearDown()
            self.setUp()

    def test_the_second_failure_at_a_head_sends_one_inbox_line_and_the_first_none(self):
        self.post(5)
        with mock.patch.object(worker_pool, "send_inbox", return_value="") as inbox:
            self.run_pool(FakeCli(GATEWAY))
            self.assertEqual(inbox.call_count, 0)
            health = self.run_pool(FakeCli(GATEWAY))
            self.assertEqual(inbox.call_count, 1)
            self.assertIn(f"#5 at {self.head[:12]}: the uncopied route failed twice; the pool "
                          "reads it", inbox.call_args.args[2][0])
            self.assertEqual(health["last_pass"]["result"], "error")
            self.run_pool(FakeCli(answer()))
            self.assertEqual(inbox.call_count, 1)

    def test_an_inbox_that_fails_is_logged_and_the_route_is_still_off(self):
        self.post(5)
        with mock.patch.object(worker_pool, "send_inbox", return_value="pipe closed"):
            self.run_pool(FakeCli(NO_CREDIT))
        log = worker_pool.paths(self.board, "demo").log.read_text(encoding="utf-8")
        self.assertIn("(not sent: pipe closed)", log)
        self.assertIsNotNone(pool_budget.route_off(self.ledger(), datetime.now()))

    def test_a_pool_read_reopens_on_a_failure_with_no_route_fault_whatever_the_shadow_only_setting(self):
        for name, pool in (("copied head", {**SAMPLE, "uncopied_route": WIDE}),
                           ("mode off", {**POOL, "uncopied_route": WIDE})):
            with self.subTest(name):
                self.configure(pool=pool)
                if name == "copied head":
                    task_id = pr_review.submit(self.board, "demo", 5, self.gh)["task_id"]
                    self.shadow_copied(5)
                else:
                    task_id = self.post(5)
                health = self.run_pool(FakeCli(GATEWAY))
                self.assertEqual(health["last_pass"]["reads"][0]["outcome"], "error")
                self.assertEqual(self.board.peek(task_id)["state"], "open")
                self.assertEqual([e.get("fault") for e in self.ledger()], [None])
                self.assertIn("the read is reopened", worker_pool.paths(
                    self.board, "demo").log.read_text(encoding="utf-8"))
            self.tearDown()
            self.setUp()
