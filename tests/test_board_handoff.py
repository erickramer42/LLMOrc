"""Tests of stranded claims and parts, a withdrawn claim, and a pull request read handed to named workers with a brief (ADR-0042)."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import __main__ as cli  # noqa: E402
from tasks import board_handoff  # noqa: E402
from tasks.board import TaskError  # noqa: E402
from test_board_split import LD, SplitTestCase  # noqa: E402
from test_tasks import at, item, stamp  # noqa: E402


class StrandedTests(SplitTestCase):

    def test_a_claim_and_a_part_idle_past_the_minutes_with_no_live_worker_are_stranded(self):
        with at(0):
            read, _, parts = self.split()
        with at(10):
            self.assertEqual(board_handoff.stranded(self.board), {
                "minutes": 30, "live": ["stdio"], "claims": [], "parts": []})
        with at(45):
            out = board_handoff.stranded(self.board)
        self.assertEqual(out["claims"], [{"task_id": parts[0], "read": read, "part": "1 of 2",
                                          "pr": 5, "poster": "pr-5", "worker": "stdio",
                                          "claimed_utc": stamp(0), "last_utc": stamp(0),
                                          "minutes": 45}])
        self.assertEqual([(r["task_id"], r["workers"], r["held_utc"]) for r in out["parts"]],
                         [(parts[1], ["stdio"], stamp(0))])
        other = self.post()
        with at(40):
            self.board.claim(other, "stdio-5e1f")
        with at(45):
            out = board_handoff.stranded(self.board)
        self.assertEqual(([r["task_id"] for r in out["claims"]], out["parts"]), ([parts[0]], []))

    def test_a_withdrawn_claim_reopens_the_task_and_refuses_its_worker_late_answer(self):
        task_id = self.post()
        self.board.claim(task_id, "lumo")
        view = self.board.release(task_id, "no answer for an hour")
        self.assertEqual((view["state"], view["withdrawn_claims"][0]["reason"]),
                         ("open", "no answer for an hour"))
        with self.assertRaisesRegex(TaskError, "your claim was withdrawn at .*: no answer"):
            self.board.submit_result(task_id, "lumo", [item()])
        with self.assertRaisesRegex(TaskError, "is open"):
            self.board.release(task_id, "again")
        with self.assertRaisesRegex(TaskError, "waits on a retry"):
            self.board.release(self.retry_pending(), "stale")


class HandOffTests(SplitTestCase):

    def test_a_split_read_goes_to_one_named_worker_with_a_brief_and_is_not_stranded(self):
        with at(0):
            read, _, parts = self.split()
        with at(45):
            out = board_handoff.hand_off(self.board, parts[1], "helper", scratch=self.tmp)
        self.assertEqual((out["read"], out["released"], out["left"]), (read, [parts[0]], []))
        [held] = out["reservations"]
        self.assertEqual((held["worker"], held["tasks"]), ("helper-5a", parts))
        for part in parts:
            self.assertEqual(self.record(part)["workers"], ["helper-5a"])
        self.assertEqual(self.record(parts[0])["withdrawn_claims"][0]["worker"], "stdio")
        for text in (f"- {parts[0]}: part 1 of 2, files core/a.cpp, core/b.cpp; scratch file "
                     f"{self.tmp / (parts[0] + '.json')}",
                     f"LLMORCH_RECORDS_DIR={self.board.dir.parent} python -m tasks claim "
                     "<task_id> --worker helper-5a",
                     "every listed file whole", "exactly (full) or (part)", "m36-hold"):
            self.assertIn(text, held["brief"])
        with at(46):
            self.assertEqual(board_handoff.stranded(self.board)["parts"], [])
            with self.assertRaisesRegex(TaskError, "held for workers matching helper-5a"):
                self.board.claim(parts[0], "stdio")
            self.assertEqual(self.board.claim(parts[0], "helper-5a")["part"]["number"], 1)

    def test_a_whole_read_keeps_a_live_claim_then_goes_to_the_next_free_name(self):
        read = self.post_read()
        with at(0):
            self.board.claim(read, "pool-1")
        with at(10):
            out = board_handoff.hand_off(self.board, read, "helper", scratch=self.tmp)
        self.assertEqual((out["left"][0]["worker"], out["reservations"]), ("pool-1", []))
        with at(45):
            first = board_handoff.hand_off(self.board, read, "helper", scratch=self.tmp)
            again = board_handoff.hand_off(self.board, read, "helper", scratch=self.tmp)
        self.assertEqual(first["released"], [read])
        self.assertEqual([r["worker"] for r in first["reservations"] + again["reservations"]],
                         ["helper-5a", "helper-5b"])
        self.assertIn(f"- {read}: the whole read;", again["reservations"][0]["brief"])

    def test_an_experiment_read_or_one_side_of_a_pair_is_not_handed_off(self):
        experiment = self.post_read("m36-fast")
        pair = self.board.submit_pair(LD, "demo", self.head, {"base": self.base},
                                      [["pool-*"], ["stdio"]], caller="pr-5")["pair"]
        for task_id, why in ((experiment, "posted by m36-fast"), (pair, "side A of a pair")):
            with self.subTest(why), self.assertRaisesRegex(TaskError, why):
                board_handoff.hand_off(self.board, task_id, "helper", scratch=self.tmp)

    def test_tasks_go_in_order_in_as_few_even_groups_of_about_four_as_fit(self):
        for count, sizes in ((1, [1]), (4, [4]), (5, [3, 2]), (8, [4, 4]), (9, [3, 3, 3])):
            with self.subTest(count):
                groups = board_handoff._groups(list(range(count)))
                self.assertEqual([len(g) for g in groups], sizes)
                self.assertEqual(sum(groups, []), list(range(count)))

    def test_the_command_line_prints_stranded_lines_and_each_brief(self):
        env = {"LLMORCH_RECORDS_DIR": str(self.tmp / "records"),
               "LLMORCH_PROJECTS_FILE": str(self.projects)}
        with at(0):
            read, _, parts = self.split()

        def run(*argv):
            out = io.StringIO()
            with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), at(45):
                return cli.main(list(argv)), out.getvalue()
        code, text = run("stranded")
        self.assertEqual(code, 0)
        self.assertIn(f"claim {parts[0]} (pr 5, part 1 of 2 of {read}): stdio claimed", text)
        code, text = run("hand-off", read, "--to", "helper", "--scratch", str(self.tmp))
        self.assertEqual(code, 0)
        self.assertIn(f"=== brief for helper-5a: {parts[0]}, {parts[1]} ===\n"
                      "You are task board worker helper-5a.", text)


if __name__ == "__main__":
    unittest.main()
