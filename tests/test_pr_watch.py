"""Tests of pr-watch (ADR-0013): each open pull request's next safe step, against a fake gh."""

import sys
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import pr_watch  # noqa: E402
from test_pr_review import PullTestCase, blocker  # noqa: E402

TASK = r"task_\d{8}_\d{6}_[0-9a-f]{6}"
PENDING = [{"context": "ci", "state": "pending"}]


class WatchTests(PullTestCase):

    def watch(self):
        return pr_watch.watch_once(self.board, "demo", self.gh)

    def push(self, head):
        self.fake.pull["head"]["sha"] = head

    def test_each_push_gets_the_next_safe_step(self):
        self.configure(worktrees="trees")
        first, = self.watch()
        self.assertRegex(first, rf"^#5 submitted: read ({TASK}) at {self.head[:12]}$")
        task_id = first.split()[3]
        self.assertEqual(self.watch(), [f"#5 waiting: read {task_id} is open"])
        self.answer(task_id, [blocker(severity="concern")])
        with mock.patch.dict(self.fake.status, statuses=PENDING):
            self.assertEqual(self.watch(), ["#5 waiting on checks for the approval: ci=pending"])
        self.assertEqual(self.watch(), [f"#5 posted: APPROVE at {self.head[:12]}"])
        self.assertEqual(self.watch(), [f"#5 reviewed: APPROVE at {self.head[:12]}"])

        fix = self.commit_on(self.head, "core/a.cpp", "int fixed = 1;\n")
        self.push(fix)
        with mock.patch.dict(self.fake.status, statuses=[{"context": "ci", "state": "error"}]):
            self.assertEqual(self.watch(),
                             ["#5 checks failed, a re-approval is not posted: ci=error"])
        self.assertEqual(self.watch(),
                         [f"#5 reapproved: {fix[:12]} from the approval at {self.head[:12]}"])

        other = self.commit_on(fix, "README.md", "more\n")
        self.push(other)
        line, = self.watch()
        self.assertRegex(line, rf"^#5 submitted: read {TASK} at {other[:12]}$")
        again = self.unchecked_out(other)
        self.push(again)
        line, tree = self.watch(), f"board-pr5-{again[:12]}"
        self.assertRegex(line[0], rf"^#5 submitted: read ({TASK}) at {again[:12]} in {tree} "
                                  rf"\(withdrew {TASK}\)$")
        self.answer(line[0].split()[3], [], note="Read core/a.cpp and README.md.")
        lines = self.watch()
        self.assertEqual(lines[0], f"#5 posted: APPROVE at {again[:12]}")
        self.assertRegex(lines[1], rf"^removed .*{tree}$")
        self.assertEqual([p["event"] for p in self.fake.posted], ["APPROVE"] * 3)

    def test_held_draft_and_unfetched_pull_requests_are_left_alone(self):
        pr_watch.hold(self.board, "demo", 5, "lane D lands first")
        self.assertEqual(self.watch(), ["#5 held: lane D lands first"])
        self.assertEqual(pr_watch.hold(self.board, "demo", 5, None), {})
        self.fake.pull["draft"] = True
        self.assertEqual(self.watch(), ["#5 skipped: a draft"])
        self.fake.pull["draft"] = False
        self.push("f" * 40)
        self.assertEqual(self.watch(), [f"#5 fetch: {'f' * 12} is not in the clone "
                                        "(git fetch origin pull/5/head)"])
        self.assertEqual((self.board.list(), self.fake.posted), ([], []))


if __name__ == "__main__":
    unittest.main()
