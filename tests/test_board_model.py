"""Tests of the board protocol model (ADR-0131): its properties, its broken variants, and its agreement with the board."""

import clean_env  # noqa: F401  # isort: skip
import random
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import board_model as model  # noqa: E402
from tasks.board import TaskError  # noqa: E402
from test_tasks import FINDING, BoardTestCase, at, item  # noqa: E402

TICK_MINUTES = 60 // model.LEASE_TICKS


class ProtocolModelTests(unittest.TestCase):

    def test_the_protocol_holds_for_two_and_three_workers(self):
        for workers in (2, 3):
            with self.subTest(workers=workers):
                result = model.check(model.Variant(), workers)
                self.assertIsNone(result.violation, result.trace)
                self.assertGreater(result.states, 100)

    def test_each_broken_variant_is_caught_with_a_short_trace(self):
        cases = (
            (model.Variant(locked_claim=False), "double_grant",
             [("claim_read", 0), ("claim_read", 1), ("claim_write", 0), ("claim_write", 1)]),
            (model.Variant(locked_answer=False), "stale_finish",
             [("claim", 0), ("answer_read", 0, "final"), ("release",), ("answer_write", 0)]),
            (model.Variant(checks_lease=False), "stale_finish",
             [("claim", 0), ("tick",), ("tick",), ("answer", 0, "final")]),
            (model.Variant(lapse_reopens=False), "liveness", [("claim", 0)]),
        )
        for variant, violation, trace in cases:
            with self.subTest(variant=variant):
                result = model.check(variant, 2)
                self.assertEqual((result.violation, list(result.trace)), (violation, trace))

    def test_a_finish_after_a_second_claim_is_a_double_finish(self):
        s = model.initial(2)
        variant = model.Variant(locked_answer=False)
        for move in (("claim", 0), ("answer_read", 0, "final"), ("tick",), ("tick",),
                     ("claim", 1), ("answer_read", 1, "final"), ("answer_write", 0),
                     ("answer_write", 1)):
            s = model.step(s, move, variant)[0]
        self.assertEqual(s.flags, {"stale_finish", "double_finish"})


class ModelAgreesWithBoardTests(BoardTestCase):

    def replay(self, seed):
        rng = random.Random(seed)
        variant = model.Variant()
        self.workers = (f"w0-{seed}", f"w1-{seed}")
        s = model.initial(len(self.workers))
        task_id = self.post([FINDING, dict(FINDING, claim="count is never reset")])
        self.minutes = 0
        for number in range(14):
            options = [(m, got) for m in model.moves(len(self.workers), variant)
                       if (got := model.step(s, m, variant)) is not None]
            move, (s, accepted) = rng.choice(options)
            seen = self.apply(task_id, move)
            self.assertEqual(seen, accepted, f"seed {seed} step {number}: {move}")
            self.assertEqual(self.observe(task_id), self.abstract(s),
                             f"seed {seed} step {number}: {move}")

    def apply(self, task_id, move):
        name = move[0]
        with at(self.minutes):
            if name == "tick":
                self.minutes += TICK_MINUTES
                return True
            if name == "read":
                self.board.get(task_id)
                return True
            try:
                if name == "claim":
                    self.board.claim(task_id, self.workers[move[1]])
                elif name == "release":
                    self.board.release(task_id, "the model's release")
                else:
                    self.board.submit_result(task_id, self.workers[move[1]],
                                             self.answer(task_id, move[2]))
            except TaskError:
                return False
            return True

    def answer(self, task_id, kind):
        sent = bool(self.record(task_id)["attempts"])
        good = item(finding=1, verdict="supported", quote="int count = 0;",
                    reason="count is set to 0 only where it is declared.")
        if sent:
            return [good]
        return [item(), good if kind == model.FINAL else item(
            finding=1, verdict="supported", reason="It might never be reset.")]

    def observe(self, task_id):
        task = self.record(task_id)
        claimed = task["state"] == "claimed"
        held = self.workers.index(task["claim"]["worker"]) if claimed else model.NOBODY
        return (task["state"], held, claimed and bool(task["attempts"]))

    def abstract(self, s):
        state = {model.OPEN: "open", model.CLAIMED: "claimed", model.DONE: "done"}[s.state]
        claimed = s.state == model.CLAIMED
        return (state, s.holder if claimed else model.NOBODY, claimed and s.answered)

    def test_random_walks_end_where_the_model_ends(self):
        for seed in range(8):
            with self.subTest(seed=seed):
                self.replay(seed)


if __name__ == "__main__":
    unittest.main()
