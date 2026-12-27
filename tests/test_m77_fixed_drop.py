"""Tests of M-77's count of the fixed answers that review rules r20 turns into holds."""

import clean_env  # noqa: F401  # isort: skip
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_pr_rules  # noqa: E402
from agent_tools import m77_fixed_drop  # noqa: E402
from tasks.projects import load_project  # noqa: E402
from test_pr_review import NEW_LINE, PullTestCase  # noqa: E402

FIXED_LINE = "void tick() { if (count < 10) count++; else report(); }"
DELTA = test_pr_rules.DeltaTests


class CountTests(PullTestCase):

    edit, push, fixed_answer = DELTA.edit, DELTA.push, DELTA.fixed_answer

    def counted(self) -> dict:
        found = m77_fixed_drop.rows(self.board.dir.parent, {"owner__demo": load_project("demo", self.projects)})
        return {"rows": found, **m77_fixed_drop.summary(found)}

    def test_each_fixed_answer_on_a_blocker_is_a_drop_or_a_hold_with_its_cause(self):
        cases = [("a quote gone and the fix in the delta", lambda: self.edit(NEW_LINE, FIXED_LINE), FIXED_LINE,
                  "still_dropped", ""),
                 ("a quote still in the file", lambda: self.push("int alpha = 1;\n"), "int alpha = 1;",
                  "now_held", "the blocker's quote is still in its file"),
                 ("a fix outside the delta", lambda: self.edit(NEW_LINE, FIXED_LINE), "int count = 0;",
                  "now_held", "the answer's quote is outside the delta's hunks")]
        for number, (name, move, quote, key, why) in enumerate(cases, start=5):
            with self.subTest(name):
                self.fixed_answer(number, move, quote)
                got = self.counted()
                self.assertEqual((got["drops_before"], got["replayed"]), (number - 4, number - 4))
                [row] = [r for r in got["rows"] if r["pr"] == number]
                self.assertEqual((row["after"], row["why"]), ("drop" if key == "still_dropped" else "hold", why))

    def test_a_head_the_clone_does_not_hold_is_unreadable_and_left_out_of_the_share(self):
        self.fixed_answer(5, lambda: self.edit(NEW_LINE, FIXED_LINE), FIXED_LINE)
        found = m77_fixed_drop.rows(self.board.dir.parent, {})
        got = m77_fixed_drop.summary(found)
        self.assertEqual((got["drops_before"], got["unreadable"], got["replayed"], got["held_share"]), (1, 1, 0, None))


if __name__ == "__main__":
    unittest.main()
