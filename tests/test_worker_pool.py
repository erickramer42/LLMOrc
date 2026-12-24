"""Tests of the headless worker pool (ADR-0006) with the model command and gh faked."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import (  # noqa: E402
    kinds,
    pool_budget,
    pool_parse,
    pool_replay,
    pr_github,
    pr_notify,
    pr_review,
    pr_rules,
    pr_service,
    worker_pool,
)
from tasks.board import TaskError  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402
from test_pr_review import NEW_LINE, PullTestCase, blocker  # noqa: E402
from test_tasks import at  # noqa: E402

NOTE = "Read core/a.cpp (full)."
STRONG, LIGHT = "strong-model-1", "light-model-1"
POOL = {"command": ["model-cli", "--print", "--no-tools", "--model", "{model}"],
        "strong_model": STRONG, "light_model": LIGHT, "strong_paths": ["core/"],
        "workers": "havne-sub-pool-", "daily_usd": 75, "light_overflow_usd": 25}


class FakeCli:
    """Stands in for subprocess.run of the model command: answers in order,
    each answer an {items, note} dict, a raw reply string, a result dict or an
    exception. With hold, each call waits up to 5 s for a second one."""

    def __init__(self, *answers, hold=False, credit=None):
        self.answers, self.calls, self.hold = list(answers), [], hold
        self.checks, self.credit = [], credit
        self.lock, self.in_flight, self.peak = threading.Lock(), 0, 0
        self.pair = threading.Event()

    def __call__(self, args, input=None, capture_output=True, cwd=None, env=None,
                 timeout=None, check=False):
        if input == b"ok":
            self.checks.append(list(args))
            if isinstance(self.credit, Exception):
                raise self.credit
            return self.credit or SimpleNamespace(returncode=0, stdout=json.dumps({
                "is_error": False, "result": "ok", "num_turns": 1, "total_cost_usd": 0.0,
                "modelUsage": {args[-1]: {}}}).encode(), stderr=b"")
        with self.lock:
            self.calls.append({"args": args, "input": input.decode("utf-8"), "cwd": cwd,
                               "env": env, "empty": not any(Path(cwd).iterdir())})
            answer = self.answers.pop(0)
            self.in_flight += 1
            self.peak = max(self.peak, self.in_flight)
            if self.in_flight > 1:
                self.pair.set()
        if self.hold:
            self.pair.wait(5)
        with self.lock:
            self.in_flight -= 1
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, SimpleNamespace):
            return answer
        model = args[-1]
        if isinstance(answer, dict) and "is_error" in answer:
            result = answer
        else:
            reply = answer if isinstance(answer, str) else json.dumps(answer)
            result = {"is_error": False, "result": reply, "num_turns": 1,
                      "total_cost_usd": 0.5, "modelUsage": {model: {}, "title-model": {}}}
        return SimpleNamespace(returncode=0, stdout=json.dumps(result).encode(), stderr=b"")


class PoolTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.configure(pair={"sides": [["havne-sub-*"], ["stdio", "havne-*"]], "paths": ["core/"]},
                       pool=POOL)

    def post(self, number, claim_as=None):
        task_id = self.board.submit(kinds.LARGE_DIFF_READ, "demo", self.head,
                                    {"base": self.base, "files": [],
                                     "question": pr_review.QUESTION.format(n=number)},
                                    caller=f"pr-{number}")["task_id"]
        if claim_as:
            self.board.claim(task_id, claim_as)
        return task_id

    def run_pool(self, cli, max_reads=2):
        return worker_pool.run_pass(self.board, "demo", max_reads=max_reads, run=cli)

    def test_a_pass_answers_unpaired_side_a_and_other_posters_reads_never_side_b(self):
        pair = pr_review.submit(self.board, "demo", 5, self.gh)
        unpaired = self.post(6)
        held = self.post(7, claim_as="lumo")
        other = self.board.submit(kinds.LARGE_DIFF_READ, "demo", self.head, {"base": self.base},
                                  caller="havne6")["task_id"]
        cli = FakeCli({"items": [blocker()], "note": NOTE}, {"items": [], "note": NOTE},
                      {"items": [], "note": NOTE})
        with mock.patch.dict(os.environ, {pr_github.TOKEN_VAR: "ghp_secret", "GH_TOKEN": "x"}):
            health = self.run_pool(cli, max_reads=4)
        self.assertEqual(health["last_pass"]["result"], pr_service.OK, health)
        self.assertEqual({(r["task_id"], r["outcome"]) for r in health["last_pass"]["reads"]},
                         {(pair["task_id"], "done"), (unpaired, "done"), (other, "done")})
        for task_id in (pair["task_id"], unpaired, other):
            task = self.record(task_id)
            self.assertTrue(task["claim"]["worker"].startswith("havne-sub-pool-"))
            self.assertEqual(task["attempts"][0]["model"], STRONG)
        self.assertNotEqual(*(self.record(t)["claim"]["worker"] for t in (pair["task_id"],
                                                                          unpaired)))
        self.assertEqual(self.board.peek(pair["pair_task"])["state"], "open")
        self.assertEqual(self.record(held)["claim"]["worker"], "lumo")
        for call in cli.calls:
            self.assertEqual(call["args"], ["model-cli", "--print", "--no-tools", "--model", STRONG])
            self.assertTrue(call["empty"])
            self.assertFalse({pr_github.TOKEN_VAR, "GH_TOKEN"} & set(call["env"]))
            self.assertIn("=== FILE core/a.cpp ===", call["input"])
            self.assertIn("+void tick() { if (count < 10) count++; }", call["input"])
            self.assertNotIn(str(self.tmp), call["input"])
        log = worker_pool.paths(self.board, "demo").log.read_text(encoding="utf-8")
        self.assertIn(f"#5 {pair['task_id']}, side A as havne-sub-pool-", log)
        self.assertIn(f"on {STRONG}: done, 1 blockers, 0 concerns, 0 unverified", log)
        self.assertIn(f"{other} posted by havne6 as havne-sub-pool-", log)
        self.assertEqual(self.run_pool(FakeCli())["last_pass"]["reads"], [])

    def test_side_b_of_two_first_readers_is_claimed_on_the_other_model_and_counted(self):
        self.configure(pair={"sides": [["havne-sub-*"], ["havne-sub-*"]], "first_read": True})
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        health = self.run_pool(FakeCli({"items": [], "note": NOTE}, {"items": [], "note": NOTE}))
        self.assertEqual(sorted((r["side"], r["model"]) for r in health["last_pass"]["reads"]),
                         [("A", STRONG), ("B", LIGHT)])
        self.assertEqual({self.board.peek(t)["state"] for t in (rec["task_id"], rec["pair_task"])},
                         {"done"})
        spent = pool_budget.ledger_path(self.board, "demo").read_text(encoding="utf-8")
        self.assertEqual(sorted(json.loads(x)["side"] for x in spent.splitlines()), ["A", "B"])

    def test_the_model_follows_the_paths_and_labels(self):
        spec = pool_budget.pool_spec(self.board, "demo")
        for changed, labels, model in ((["core/a.cpp"], [], STRONG),
                                       (["app/Main.qml"], ["safety"], STRONG),
                                       (["app/Main.qml"], ["abi"], STRONG),
                                       (["app/Main.qml", "docs/x.md"], None, STRONG),
                                       ([], [], STRONG),
                                       ([".github/workflows/ci.yml"], ["docs"], LIGHT)):
            with self.subTest(changed=changed, labels=labels):
                self.assertEqual(worker_pool.choose_model(changed, labels, spec), model)
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertEqual(worker_pool.labels_of(self.board, "demo", 5, self.head), [])
        self.assertIsNone(worker_pool.labels_of(self.board, "demo", 6, self.head))
        self.assertEqual(rec["labels"], [])

    def test_a_pool_entry_is_checked(self):
        for name, pool, why in (
                ("missing", None, "has no pool"),
                ("no model slot", {**POOL, "command": ["model-cli", "--model", "x"]}, "once"),
                ("two model slots", {**POOL, "command": ["{model}", "{model}"]}, "once"),
                ("blank model", {**POOL, "light_model": " "}, "non-empty"),
                ("no workers", {k: v for k, v in POOL.items() if k != "workers"}, "workers"),
                ("no cap", {k: v for k, v in POOL.items() if k != "daily_usd"}, "daily_usd"),
                ("cap as text", {**POOL, "daily_usd": "75"}, "daily_usd"),
                ("negative overflow", {**POOL, "light_overflow_usd": -1}, "light_overflow_usd"),
                ("bad paths", {**POOL, "strong_paths": "core/"}, "strong_paths")):
            with self.subTest(name):
                self.configure(pool=pool)
                with self.assertRaisesRegex(ProjectError, why):
                    pool_budget.pool_spec(self.board, "demo")
        self.post(6)
        health = self.run_pool(FakeCli())
        self.assertEqual(health["last_pass"]["errors"], ["error: project 'demo': pool.strong_paths "
                                                         "takes a list of paths"])

    def test_a_delta_read_shows_the_model_its_earlier_findings_and_a_fixed_one_drops(self):
        earlier = [{"severity": "concern", "file": "core/a.cpp", "quote": "int count = 0;",
                    "claim": "count is never bounded."}]
        task_id = self.board.submit(kinds.LARGE_DIFF_READ, "demo", self.head,
                                    {"base": self.base, "files": [], "earlier": earlier,
                                     "question": pr_review.QUESTION.format(n=6)},
                                    caller="pr-6")["task_id"]
        fixed = {"earlier": 0, "verdict": "fixed", "file": "core/a.cpp", "quote": NEW_LINE,
                 "reason": "tick() now checks its limit."}
        cli = FakeCli({"items": [fixed], "note": NOTE})
        self.assertEqual(self.run_pool(cli)["last_pass"]["reads"][0]["outcome"], "done")
        self.assertIn('=== EARLIER FINDINGS ===\n[\n  {\n    "index": 0,\n    "severity": '
                      '"concern",', cli.calls[0]["input"])
        self.assertIn('"claim": "count is never bounded."', cli.calls[0]["input"])
        stand, dropped = pr_rules._earlier({"earlier_findings": earlier},
                                           self.record(task_id)["result"])
        self.assertEqual((stand, [d["by"]["verdict"] for d in dropped]), ([], ["fixed"]))

    def test_a_missing_quote_goes_back_before_sending_and_a_rejected_item_after(self):
        cases = [("a quote the pool cannot find", blocker(quote="void tock() {}"),
                  "=== NOT SENT: QUOTES NOT FOUND ===", "is not in core/a.cpp", 1),
                 ("a blocker the board finds hedged", blocker(claim="tick() might stop at 10."),
                  "=== THE BOARD SENT BACK ===", "hedges", 2)]
        for number, (name, bad, heading, why, attempts) in enumerate(cases, start=6):
            with self.subTest(name):
                task_id = self.post(number)
                cli = FakeCli({"items": [bad], "note": NOTE}, "```json\n"
                              + json.dumps({"items": [blocker()], "note": NOTE}) + "\n```")
                read = self.run_pool(cli)["last_pass"]["reads"][0]
                self.assertEqual((read["outcome"], read["blockers"], len(read["calls"])),
                                 ("done", 1, 2))
                retry = cli.calls[1]["input"]
                self.assertTrue(retry.startswith(cli.calls[0]["input"]))
                self.assertIn(heading, retry)
                self.assertIn(why, retry)
                self.assertEqual([a["model"] for a in self.record(task_id)["attempts"]],
                                 [STRONG] * attempts)

    def test_a_restarted_read_replays_the_calls_it_finished_at_cost_zero_and_marks_the_ledger(self):
        task_id = self.post(6)
        bad = {"items": [blocker(quote="void tock() {}")], "note": NOTE}
        good = {"items": [blocker()], "note": NOTE}
        ledger = pool_budget.ledger_path(self.board, "demo")
        crashed = self.run_pool(FakeCli(bad, subprocess.TimeoutExpired("model-cli", 1)))
        self.assertEqual(crashed["last_pass"]["result"], pr_service.ERROR)
        journal = pool_replay.journal_of(self.board, "demo", task_id)
        self.assertEqual(len(journal.entries), 1)
        cli = FakeCli(good)
        read = self.run_pool(cli)["last_pass"]["reads"][0]
        self.assertEqual((read["outcome"], len(cli.calls), len(read["calls"])), ("done", 1, 2))
        self.assertEqual([(c.get("replayed"), c["total_cost_usd"]) for c in read["calls"]],
                         [(True, 0.0), (None, 0.5)])
        self.assertEqual(read["calls"][0]["original_cost_usd"], 0.5)
        row = pool_budget.entries(ledger)[-1]
        self.assertEqual((row["replayed"], row["replayed_calls"], row["cost_usd"], row["calls"]),
                         (True, 1, 0.5, 2))
        self.assertFalse(pool_replay.journal_of(self.board, "demo", task_id).path.exists())

    def test_a_kept_call_is_replayed_only_for_the_same_task_head_model_and_text(self):
        task_id = self.post(6)
        spec = pool_budget.pool_spec(self.board, "demo")
        journal = pool_replay.journal_of(self.board, "demo", task_id)
        base = ("v", task_id, self.head, STRONG, list(spec.command), spec.max_output_tokens, "text")
        key = pool_replay.key_of(*base)
        pool_replay.keep(journal, key, json.dumps({"items": []}), {"total_cost_usd": 1.0})
        for place, other in ((1, "other-task"), (2, "0" * 40), (3, LIGHT), (4, ["x"]), (5, 9),
                             (6, "other text")):
            with self.subTest(place):
                changed = base[:place] + (other,) + base[place + 1:]
                self.assertIsNone(pool_replay.lookup(journal, pool_replay.key_of(*changed), json.loads))
        self.assertEqual(pool_replay.lookup(journal, key, json.loads)[1]["total_cost_usd"], 0.0)
        self.assertIsNone(pool_replay.lookup(journal, key, lambda reply: worker_pool.parse("prose")))

    def test_a_journal_is_pruned_once_its_task_is_no_longer_open_or_claimed(self):
        open_id, gone_id = self.post(6), self.post(7)
        for task_id in (open_id, gone_id):
            pool_replay.keep(pool_replay.journal_of(self.board, "demo", task_id), "k", "r", {})
        self.board.withdraw(gone_id, "done with it")
        self.assertEqual(pool_replay.prune(self.board, "demo"), 1)
        self.assertTrue(pool_replay.journal_of(self.board, "demo", open_id).path.exists())
        self.assertFalse(pool_replay.journal_of(self.board, "demo", gone_id).path.exists())

    def test_a_journal_is_kept_while_its_task_is_busy_and_pruned_once_it_is_gone(self):
        task_id = self.post(6)
        pool_replay.keep(pool_replay.journal_of(self.board, "demo", task_id), "k", "r", {})
        stray = pool_replay.journal_of(self.board, "demo", "task_20200101_000000_abcdef")
        pool_replay.keep(stray, "k", "r", {})
        real = self.board.peek

        def peek(tid):
            if tid == task_id:
                raise TaskError(f"task {task_id} is busy; try again")
            return real(tid)

        with mock.patch.object(self.board, "peek", side_effect=peek):
            self.assertEqual(pool_replay.prune(self.board, "demo"), 1)
        self.assertTrue(pool_replay.journal_of(self.board, "demo", task_id).path.exists())
        self.assertFalse(stray.path.exists())

    def test_a_reply_is_read_for_its_one_object_whether_bare_fenced_or_among_prose(self):
        answer = json.dumps({"items": [blocker()], "note": NOTE})
        braces = json.dumps({"items": [], "note": 'a "}" and a "{" in the note'})
        example = '{"items": "the items", "note": "your note"}'
        cases = [("bare", answer), ("fenced", f"```json\n{answer}\n```"),
                 ("prose before", f"I read the diff.\n\n{answer}"),
                 ("prose after", f"{answer}\n\nThe quote is from a.cpp."),
                 ("fence in the middle", f"Here is my answer:\n```json\n{answer}\n```\nDone."),
                 ("a plain fence among prose", f"Answer:\n```\n{answer}\n```\nThanks."),
                 ("a stray object first", f'The shape is {{"a": 1}}, so:\n{answer}'),
                 ("a bad example first", f"Not {example} but {{oops}} and:\n{answer}")]
        for name, reply in cases:
            with self.subTest(name):
                self.assertEqual(worker_pool.parse(reply), ([blocker()], NOTE))
        self.assertEqual(worker_pool.parse(f"Note:\n{braces}\nEnd")[0], [])

    def test_a_reply_without_exactly_one_answer_is_an_error_never_a_guess(self):
        answer = json.dumps({"items": [blocker()], "note": NOTE})
        other = json.dumps({"items": [], "note": "none"})
        for name, reply, why in (
                ("two answers", f"First {answer}\nthen {other}", "more than one JSON object"),
                ("two fenced", f"```json\n{answer}\n```\n```json\n{other}\n```",
                 "more than one JSON object"),
                ("the same twice", f"{answer}\n{answer}", "more than one JSON object"),
                ("prose only", "The change looks fine.", "not one JSON object"),
                ("empty", "  ", "not one JSON object"),
                ("cut off", answer[:-20], "no items list"),
                ("no items", '{"note": "x"} and {"items": "none"}', "no items list"),
                ("a note not text", '{"items": [], "note": 3}', "note is not text")):
            with self.subTest(name):
                with self.assertRaisesRegex(worker_pool.PoolError, why):
                    worker_pool.parse(reply)

    def test_a_note_over_the_board_limit_is_cut_in_the_pool_and_the_items_are_kept(self):
        long = NOTE + " " + "x" * (kinds.MAX_NOTE * 2)
        items, note = worker_pool.parse(json.dumps({"items": [blocker()], "note": long}))
        self.assertEqual(items, [blocker()])
        self.assertEqual(len(note), kinds.MAX_NOTE)
        self.assertTrue(note.startswith(NOTE) and note.endswith(worker_pool.NOTE_CUT))
        exact = "y" * kinds.MAX_NOTE
        self.assertEqual(worker_pool.parse(json.dumps({"items": [], "note": exact}))[1], exact)
        task_id = self.post(6)
        body = json.dumps({"items": [blocker()], "note": long})
        read = self.run_pool(FakeCli(f"Here you go.\n```json\n{body}\n```"))["last_pass"]["reads"][0]
        self.assertEqual((read["outcome"], read["blockers"]), ("done", 1))
        self.assertEqual(len(self.record(task_id)["attempts"][0]["note"]), kinds.MAX_NOTE)
        with self.assertRaises(kinds.PayloadError):
            kinds.note(long)

    def test_a_read_whose_reply_twice_does_not_parse_is_kept_and_left_for_another_reader(self):
        task_id = self.post(6)
        long = '{"note": "x"} ' + "y" * (pool_parse.MAX_SAVED * 2)
        self.run_pool(FakeCli(long, {"items": [], "note": NOTE}), max_reads=1)
        kept = sorted(pool_parse.folder(self.board, "demo").glob("*.txt"))
        self.assertEqual(len(kept), 1)
        text = kept[0].read_text(encoding="utf-8")
        self.assertTrue(text.startswith("the reply has no items list\n\n{\"note\""))
        self.assertLess(len(text), pool_parse.MAX_SAVED + 200)
        self.assertEqual(self.record(task_id)["state"], "open")
        health = self.run_pool(FakeCli('{"note": "again"}'), max_reads=1)
        self.assertEqual(len(list(pool_parse.folder(self.board, "demo").glob("*.txt"))), 2)
        self.assertIn("stops reading this after 2 unparsable replies", health["last_pass"]["errors"][0])
        task = self.record(task_id)
        self.assertEqual(task["state"], "open")
        self.assertIn("stops reading this after 2", task["withdrawn_claims"][-1]["reason"])
        cli = FakeCli()
        self.run_pool(cli, max_reads=2)
        self.assertEqual(cli.calls, [])
        self.assertEqual(self.record(task_id)["attempts"], [])

    def test_a_failed_worker_sends_nothing_reopens_the_read_and_its_spend_is_counted(self):
        wrong = {"is_error": False, "result": "{}", "modelUsage": {LIGHT: {}}}
        fixed = (worker_pool.FAILED_CALL_USD, True)
        ledger = pool_budget.ledger_path(self.board, "demo")
        for name, answer, why, spend in (
                ("timeout", subprocess.TimeoutExpired("model-cli", 1800), "timed out", fixed),
                ("error", {"is_error": True, "result": "overloaded"}, "gave no reply", fixed),
                ("error with its cost", {"is_error": True, "result": "overloaded",
                                         "total_cost_usd": 0.7}, "gave no reply", (0.7, False)),
                ("exit", SimpleNamespace(returncode=1, stdout=b"", stderr=b"boom"), "exited 1",
                 fixed),
                ("prose", "The change looks fine.", "not one JSON object", (0.5, False)),
                ("no items", {"note": NOTE}, "no items list", (0.5, False)),
                ("model", wrong, f"did not answer with {STRONG}", fixed),
                ("no cost", {**wrong, "modelUsage": {STRONG: {}}}, "no total_cost_usd", fixed),
                ("a quote not text", {"items": [blocker(quote=["void tick() {}"])], "note": NOTE},
                 "AttributeError", (0.5, False)),
                ("not run", FileNotFoundError("model-cli"), "could not run", None)):
            with self.subTest(name):
                task_id = self.post(6)
                before = pool_budget.entries(ledger)
                health = self.run_pool(FakeCli(answer))
                self.assertEqual(health["last_pass"]["result"], pr_service.ERROR)
                self.assertIn(why, health["last_pass"]["errors"][0])
                self.assertIn("the read is reopened for the next pass", health["last_pass"]["errors"][0])
                task = self.record(task_id)
                self.assertEqual((task["state"], task["attempts"]), ("open", []))
                rows = pool_budget.entries(ledger)[len(before):]
                self.assertEqual([(e["task_id"], e["cost_usd"], e["estimated"]) for e in rows],
                                 [(task_id, *spend)] if spend else [])
                self.assertEqual(health["budget"]["spent_usd"],
                                 round(sum(e["cost_usd"] for e in before + rows), 4))
                self.board.withdraw(task_id, "next case")
        self.assertEqual(health["errors_in_a_row"], 10)
        log = worker_pool.paths(self.board, "demo").log.read_text(encoding="utf-8")
        self.assertIn("timed out after 1800s; the read is reopened for the next pass; 0 turns, $6.00 estimated",
                      log)

    def test_the_day_budget_warns_once_then_holds_strong_reads_then_claims_nothing(self):
        self.configure(pool={**POOL, "strong_paths": ["app/"], "daily_usd": 10,
                             "light_overflow_usd": 2})
        self.fake.pull["labels"] = [{"name": "safety"}]
        first = pr_review.submit(self.board, "demo", 5, self.gh)["task_id"]
        light = self.board.submit(kinds.LARGE_DIFF_READ, "demo", self.head, {"base": self.base},
                                  caller="havne6")["task_id"]
        ledger = pool_budget.ledger_path(self.board, "demo")
        today = pool_budget.day_of(datetime.now())
        pool_budget.append(ledger, [{"day": "2000-01-01", "cost_usd": 50.0},
                                    {"day": today, "cost_usd": 7.0}])
        answer = {"items": [], "note": NOTE}
        health = self.run_pool(FakeCli(answer, answer))
        self.assertEqual({k: health["budget"][k] for k in ("spent_usd", "reads", "usd_per_read",
                                                            "stage")},
                         {"spent_usd": 8.0, "reads": 3, "usd_per_read": 2.67, "stage": "warning"})
        strong = pr_review.submit(self.board, "demo", 7, self.gh)["task_id"]
        light = self.board.submit(kinds.LARGE_DIFF_READ, "demo", self.head, {"base": self.base},
                                  caller="havne6")["task_id"]
        pool_budget.append(ledger, [{"day": today, "cost_usd": 2.0}])
        health = self.run_pool(FakeCli(answer))
        self.assertEqual([(r["task_id"], r["model"]) for r in health["last_pass"]["reads"]],
                         [(light, LIGHT)])
        self.assertEqual(health["budget"]["stage"], "light only")
        pool_budget.append(ledger, [{"day": today, "cost_usd": 1.5}])
        self.assertEqual(self.run_pool(FakeCli())["budget"]["stage"], "budget reached")
        self.assertEqual(self.board.peek(strong)["state"], "open")
        log = worker_pool.paths(self.board, "demo").log.read_text(encoding="utf-8")
        self.assertEqual(log.count("pool budget warning: $8.00 of $12 cap ($10 + $2 light) spent"),
                         1)
        self.assertIn("budget light only: 1 strong-model reads wait", log)
        self.assertIn("budget reached: no read claimed, 1 wait", log)
        self.assertIn(f"on {STRONG}: done, 0 blockers, 0 concerns, 0 unverified; 1 turns, $0.50", log)
        spent = [json.loads(x) for x in ledger.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(sorted((e["model"], e["cost_usd"]) for e in spent if e.get("task_id")),
                         [(LIGHT, 0.5), (LIGHT, 0.5), (STRONG, 0.5)])
        self.assertIn((first, STRONG), [(e.get("task_id"), e.get("model")) for e in spent])
        with open(ledger, "a", encoding="utf-8") as f:
            f.write("not a ledger entry\n")
        health = self.run_pool(FakeCli(answer))
        self.assertEqual(health["last_pass"]["errors"],
                         [f"error: {ledger.name} line 8 is not a ledger entry"])
        self.assertEqual(self.board.peek(strong)["state"], "open")

    def test_a_read_in_flight_reserves_its_estimate_so_the_next_waits(self):
        self.configure(pool={**POOL, "daily_usd": 10, "light_overflow_usd": 0})
        first, second = self.post(6), self.post(7)
        ledger = pool_budget.ledger_path(self.board, "demo")
        today = pool_budget.day_of(datetime.now())
        pool_budget.append(ledger, [{"day": "2000-01-01", "cost_usd": 5.0, "model": STRONG},
                                    {"day": today, "cost_usd": 4.0, "model": LIGHT, "pr": 3},
                                    {"day": today, "cost_usd": 2.0, "model": LIGHT, "pr": 4}])
        health = self.run_pool(FakeCli({"items": [], "note": NOTE}))
        (read,) = health["last_pass"]["reads"]
        self.assertEqual(self.board.peek(({first, second} - {read["task_id"]}).pop())["state"],
                         "open")
        log = worker_pool.paths(self.board, "demo").log.read_text(encoding="utf-8")
        self.assertIn("budget reserved: 1 reads wait on $5.00 reserved for the reads in flight", log)
        self.assertEqual(health["budget"]["top_prs"],
                         [{"pr": 3, "spent_usd": 4.0, "reads": 1},
                          {"pr": 4, "spent_usd": 2.0, "reads": 1},
                          {"pr": read["pr"], "spent_usd": 0.5, "reads": 1}])

    def test_a_pull_request_past_its_flag_line_is_read_and_flagged_once_a_day(self):
        self.configure(pool={**POOL, "pr_daily_usd": 0})
        with self.assertRaisesRegex(ProjectError, "pr_daily_usd takes a positive number"):
            pool_budget.pool_spec(self.board, "demo")
        inbox = self.tmp / "home" / "inbox.json"
        inbox.parent.mkdir(parents=True, exist_ok=True)
        inbox.write_text(json.dumps({"socket": "pipe-1", "token": "t"}), encoding="utf-8")
        self.configure(pool={**POOL, "pr_daily_usd": 3}, notify={"inbox_file": str(inbox)})
        ledger = pool_budget.ledger_path(self.board, "demo")
        today = pool_budget.day_of(datetime.now())
        pool_budget.append(ledger, [{"day": today, "cost_usd": 2.0, "model": STRONG, "pr": 6},
                                    {"day": today, "cost_usd": 3.0, "model": STRONG, "pr": 7},
                                    {"day": "2000-01-01", "cost_usd": 9.0, "model": STRONG,
                                     "pr": 6}])
        sent = []
        send = lambda address, data: sent.append([json.loads(x)["message"]["content"]
                                                  for x in data.splitlines()[1:]])
        answer = {"items": [], "note": NOTE}
        with mock.patch.object(pr_notify, "send", side_effect=send):
            tasks = [self.post(6), self.post(7)]
            first = self.run_pool(FakeCli(answer, answer), max_reads=3)
            tasks.append(self.post(6))
            second = self.run_pool(FakeCli(answer), max_reads=3)
        self.assertEqual([self.board.peek(t)["state"] == "open" for t in tasks], [False] * 3)
        self.assertEqual(sent, [["#7 passed $3 today: $3.50 in pool reads"],
                                ["#6 passed $3 today: $3.00 in pool reads"]])
        self.assertEqual([first["pr_flagged"], second["pr_flagged"]],
                         [{"day": today, "prs": [7]}, {"day": today, "prs": [6, 7]}])
        log = worker_pool.paths(self.board, "demo").log.read_text(encoding="utf-8")
        self.assertIn("pull request flag: #7 passed $3 today: $3.50 in pool reads", log)

    def test_a_read_is_estimated_by_its_pull_requests_last_full_read_else_the_model_median(self):
        full = pr_review.submit(self.board, "demo", 5, self.gh)["task_id"]
        not_full = self.post(5)
        ledger = [{"cost_usd": 9.0, "model": STRONG, "pr": 9, "task_id": not_full},
                  {"cost_usd": 2.0, "model": STRONG, "pr": 5, "task_id": full},
                  {"cost_usd": 3.0, "model": STRONG, "pr": 5, "task_id": not_full},
                  {"cost_usd": 1.0, "model": LIGHT, "pr": 5, "task_id": full},
                  {"cost_usd": 6.0, "model": STRONG, "pr": 5, "task_id": full,
                   "estimated": True}]
        cases = [("its last full read on the model", "pr-5", STRONG, 2.0),
                 ("the model's median", "pr-6", STRONG, 3.0),
                 ("not a pull request read", "havne6", STRONG, 3.0),
                 ("its full read on the other model", "pr-5", LIGHT, 1.0),
                 ("no read of the model", "pr-6", "other-model", 0.0)]
        for name, poster, model, want in cases:
            with self.subTest(name):
                self.assertEqual(worker_pool.estimate(self.board, "demo", ledger,
                                                      {"poster": poster}, model), want)

    def test_a_read_that_fell_back_returns_to_every_worker_when_the_budget_holds_it(self):
        ledger = pool_budget.ledger_path(self.board, "demo")
        today = pool_budget.day_of(datetime.now())
        for spent, why in ((75.0, "the pool's budget allows the light model only"),
                           (25.0, "the pool's budget is reached")):
            with at(0):
                read = self.post(6, claim_as="stdio")
            with at(60):
                self.assertEqual(self.board.peek(read)["workers"], ["havne-sub-pool-*"])
            pool_budget.append(ledger, [{"day": today, "cost_usd": spent}])
            with self.subTest(why), at(61):
                self.assertEqual(self.run_pool(FakeCli())["last_pass"]["reads"], [])
                view = self.board.peek(read)
                self.assertEqual((view.get("workers"), view["fallbacks"][0]["why"]), (None, why))
                log = worker_pool.paths(self.board, "demo").log.read_text(encoding="utf-8")
                self.assertIn(f"returned to every worker ({why}): {read}", log)
                self.board.claim(read, "stdio")
                self.board.submit_result(read, "stdio", [], NOTE)

    def test_a_reserved_read_unclaimed_past_the_stale_minutes_is_read_and_told_once(self):
        inbox = self.tmp / "home" / "inbox.json"
        inbox.parent.mkdir(parents=True, exist_ok=True)
        inbox.write_text(json.dumps({"socket": "pipe-1", "token": "t"}), encoding="utf-8")
        self.configure(pool=POOL, notify={"inbox_file": str(inbox)})
        sent = []
        send = lambda address, data: sent.append([json.loads(x)["message"]["content"]
                                                  for x in data.splitlines()[1:]])
        answer = {"items": [], "note": NOTE}
        with mock.patch.object(pr_notify, "send", side_effect=send):
            with at(0):
                read = self.post(21)
                self.board.reserve(read, ["stdio*"])
            for minutes, state in ((14, "open"), (15, "done")):
                with at(minutes):
                    self.run_pool(FakeCli(answer))
                    self.assertEqual(self.board.peek(read)["state"], state)
        self.assertEqual(sent, [[f"#21 at {self.head[:12]}: unclaimed 15 minutes, so the pool "
                                 f"reads it ({read})"]])
        log = worker_pool.paths(self.board, "demo").log.read_text(encoding="utf-8")
        self.assertIn(f"unclaimed 15 minutes, so the pool reads it ({read})", log)

    def test_at_most_max_reads_run_at_once(self):
        tasks = [self.post(n) for n in (6, 7, 8)]
        cli = FakeCli(*[{"items": [], "note": NOTE}] * 2, hold=True)
        reads = self.run_pool(cli)["last_pass"]["reads"]
        self.assertEqual((len(reads), cli.peak), (2, 2))
        self.assertEqual(sorted(self.record(t)["state"] for t in tasks), ["done", "done", "open"])

    def shadow_copied(self, number):
        path = pr_review.record_path(self.board, "owner/demo", number, self.head)
        record = json.loads(path.read_text(encoding="utf-8"))
        pr_review._save(path, {**record, "tribunal_shadow": {"task_id": "shadow-task"}})

    def test_the_sample_mode_reads_only_shadow_copied_heads_until_its_done_reads_reach_the_cap(self):
        since = "2020-01-01T00:00:00+01:00"
        self.configure(pool={**POOL, "only_shadow_copied": True, "sample_usd": 3,
                             "sample_since": since})
        copied = pr_review.submit(self.board, "demo", 5, self.gh)["task_id"]
        self.shadow_copied(5)
        other = pr_review.submit(self.board, "demo", 7, self.gh)["task_id"]
        with at(0):
            fell_back = self.post(6, claim_as="stdio")
        ledger = pool_budget.ledger_path(self.board, "demo")
        pool_budget.append(ledger, [
            {"day": "2020-01-01", "time": "2019-12-31T23:59:59+01:00", "outcome": "done",
             "cost_usd": 9.0},
            {"day": "2020-01-01", "time": "2020-01-01T00:00:00+01:00", "outcome": "error",
             "cost_usd": 9.0},
            {"day": "2020-01-01", "time": "2019-12-31T23:00:00+00:00", "outcome": "done",
             "cost_usd": 2.0}])
        with at(61):
            health = self.run_pool(FakeCli({"items": [], "note": NOTE}), max_reads=3)
        self.assertEqual([r["task_id"] for r in health["last_pass"]["reads"]], [copied])
        self.assertEqual(self.board.peek(other)["state"], "open")
        self.assertIsNone(self.board.peek(fell_back).get("workers"))
        self.assertEqual(health["sample"], {"since": since, "usd": 3.0, "spent_usd": 2.5})
        later = self.post(5)
        pool_budget.append(ledger, [{"day": "2020-01-01", "time": "2020-01-01T01:00:00+01:00",
                                     "outcome": "done", "cost_usd": 0.5}])
        self.assertEqual(self.run_pool(FakeCli())["last_pass"]["reads"], [])
        self.assertEqual(self.board.peek(later)["state"], "open")
        log = worker_pool.paths(self.board, "demo").log.read_text(encoding="utf-8")
        self.assertIn("returned to every worker (the pool reads only shadow-copied heads): "
                      + fell_back, log)
        self.assertIn(f"sample cap reached: $3.00 of $3 spent on done reads since {since}; "
                      "no read claimed, 3 wait", log)

    def test_the_sample_mode_is_checked_and_off_claims_as_before(self):
        for name, extra, want in (
                ("not a flag", {"only_shadow_copied": "yes"}, "only_shadow_copied takes true"),
                ("no cap", {"only_shadow_copied": True, "sample_since": "2020-01-01T00:00:00+01:00"},
                 "takes sample_usd"),
                ("no offset", {"only_shadow_copied": True, "sample_usd": 100,
                               "sample_since": "2020-01-01T00:00:00"}, "takes sample_usd")):
            with self.subTest(name):
                self.configure(pool={**POOL, **extra})
                with self.assertRaisesRegex(ProjectError, want):
                    pool_budget.pool_spec(self.board, "demo")
        self.configure(pool={**POOL, "only_shadow_copied": False, "sample_usd": 0})
        tasks = [pr_review.submit(self.board, "demo", 5, self.gh)["task_id"], self.post(6)]
        health = self.run_pool(FakeCli(*[{"items": [], "note": NOTE}] * 2))
        self.assertEqual(sorted(r["task_id"] for r in health["last_pass"]["reads"]), sorted(tasks))
        self.assertNotIn("sample", health)


class LedgerCostTests(unittest.TestCase):
    """A ledger cost that is not a spend fails closed (an unreadable ledger claims nothing)."""

    def test_a_nan_infinite_or_negative_ledger_cost_raises_and_the_cap_holds(self):
        when = datetime.now().astimezone()
        day = pool_budget.day_of(when)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ledger = Path(tmp.name) / "ledger.jsonl"
        for name, bad in (("NaN", "NaN"), ("infinity", "Infinity"), ("minus infinity", "-Infinity"),
                          ("negative", "-25.0")):
            with self.subTest(name):
                ledger.write_text(json.dumps({"day": day, "cost_usd": 30.0}) + "\n"
                                  + '{"day": "' + day + '", "cost_usd": ' + bad + "}\n", encoding="utf-8")
                with self.assertRaisesRegex(TaskError, "line 2 is not a ledger entry"):
                    pool_budget.entries(ledger)
                with self.assertRaises(TaskError):
                    pool_budget.today(ledger, when, pool_budget.Limits(10.0, 5.0))

    def test_a_reported_cost_that_is_not_a_spend_is_no_cost(self):
        for bad in (float("nan"), float("inf"), float("-inf"), -1.0, True):
            with self.subTest(bad):
                self.assertIsNone(worker_pool._cost({"total_cost_usd": bad}))
        self.assertEqual(worker_pool._cost({"total_cost_usd": 0.25}), 0.25)
