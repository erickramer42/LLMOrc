"""Tests of the headless worker pool (ADR-0006) with the model command and gh faked."""

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import kinds, pr_review, pr_service, worker_pool  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402
from test_pr_review import PullTestCase, blocker  # noqa: E402

NOTE = "Read core/a.cpp."
STRONG, LIGHT = "strong-model-1", "light-model-1"
POOL = {"command": ["model-cli", "--print", "--no-tools", "--model", "{model}"],
        "strong_model": STRONG, "light_model": LIGHT, "strong_paths": ["core/"],
        "workers": "havne-sub-pool-"}


class FakeCli:
    """Stands in for subprocess.run of the model command: answers in order,
    each answer an {items, note} dict, a raw reply string, a result dict or an
    exception. With hold, each call waits up to 5 s for a second one."""

    def __init__(self, *answers, hold=False):
        self.answers, self.calls, self.hold = list(answers), [], hold
        self.lock, self.in_flight, self.peak = threading.Lock(), 0, 0
        self.pair = threading.Event()

    def __call__(self, args, input=None, capture_output=True, cwd=None, env=None,
                 timeout=None, check=False):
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
        with mock.patch.dict(os.environ, {pr_review.TOKEN_VAR: "ghp_secret", "GH_TOKEN": "x"}):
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
            self.assertFalse({pr_review.TOKEN_VAR, "GH_TOKEN"} & set(call["env"]))
            self.assertIn("=== FILE core/a.cpp ===", call["input"])
            self.assertIn("+void tick() { if (count < 10) count++; }", call["input"])
            self.assertNotIn(str(self.tmp), call["input"])
        log = worker_pool.paths(self.board, "demo").log.read_text(encoding="utf-8")
        self.assertIn(f"#5 {pair['task_id']}, side A as havne-sub-pool-", log)
        self.assertIn(f"on {STRONG}: done, 1 blockers, 0 concerns, 0 unverified", log)
        self.assertIn(f"{other} posted by havne6 as havne-sub-pool-", log)
        self.assertEqual(self.run_pool(FakeCli())["last_pass"]["reads"], [])

    def test_the_model_follows_the_paths_and_labels(self):
        spec = worker_pool.pool_spec(self.board, "demo")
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
                ("bad paths", {**POOL, "strong_paths": "core/"}, "strong_paths")):
            with self.subTest(name):
                self.configure(pool=pool)
                with self.assertRaisesRegex(ProjectError, why):
                    worker_pool.pool_spec(self.board, "demo")
        self.post(6)
        health = self.run_pool(FakeCli())
        self.assertEqual(health["last_pass"]["errors"], ["error: project 'demo': pool.strong_paths "
                                                         "takes a list of paths"])

    def test_rejected_items_go_back_once(self):
        task_id = self.post(6)
        bad = blocker(quote="void tock() {}")
        cli = FakeCli({"items": [bad], "note": NOTE},
                      "```json\n" + json.dumps({"items": [blocker()], "note": NOTE}) + "\n```")
        read = self.run_pool(cli)["last_pass"]["reads"][0]
        self.assertEqual((read["outcome"], read["blockers"], len(read["calls"])), ("done", 1, 2))
        retry = cli.calls[1]["input"]
        self.assertTrue(retry.startswith(cli.calls[0]["input"]))
        self.assertIn("=== THE BOARD SENT BACK ===", retry)
        self.assertIn("is not in core/a.cpp", retry)
        self.assertEqual([a["model"] for a in self.record(task_id)["attempts"]], [STRONG] * 2)

    def test_a_failed_worker_sends_nothing_and_leaves_the_claim(self):
        wrong = {"is_error": False, "result": "{}", "modelUsage": {LIGHT: {}}}
        for name, answer, why in (
                ("timeout", subprocess.TimeoutExpired("model-cli", 1800), "timed out"),
                ("error", {"is_error": True, "result": "overloaded"}, "gave no reply"),
                ("prose", "The change looks fine.", "not one JSON object"),
                ("no items", {"note": NOTE}, "no items list"),
                ("model", wrong, f"did not answer with {STRONG}")):
            with self.subTest(name):
                task_id = self.post(6)
                health = self.run_pool(FakeCli(answer))
                self.assertEqual(health["last_pass"]["result"], pr_service.ERROR)
                self.assertIn(why, health["last_pass"]["errors"][0])
                self.assertIn("the claim is left to lapse", health["last_pass"]["errors"][0])
                task = self.record(task_id)
                self.assertEqual((task["state"], task["attempts"]), ("claimed", []))
                self.board.withdraw(task_id, "next case")
        self.assertEqual(health["errors_in_a_row"], 5)

    def test_at_most_max_reads_run_at_once(self):
        tasks = [self.post(n) for n in (6, 7, 8)]
        cli = FakeCli(*[{"items": [], "note": NOTE}] * 2, hold=True)
        reads = self.run_pool(cli)["last_pass"]["reads"]
        self.assertEqual((len(reads), cli.peak), (2, 2))
        self.assertEqual(sorted(self.record(t)["state"] for t in tasks), ["done", "done", "open"])
