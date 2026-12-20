"""Tests of two first readers (ADR-0013): the union of both sides, the wait for the second, and what a pair's first read freezes."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import pr_pair, pr_review, pr_watch, quotes  # noqa: E402
from tasks.pr_rules import SIDE_B  # noqa: E402
from tasks.projects import ProjectError, load_project  # noqa: E402
from test_pr_review import NEW_LINE, PullTestCase, blocker  # noqa: E402
from test_pr_watch import TASK  # noqa: E402
from test_tasks import at  # noqa: E402

ALPHA = "int alpha = 1;"
TEXT = f"int count = 0;\n{NEW_LINE}\n{ALPHA}\n"
FULL, UNNAMED, PART = "Read core/a.cpp (full).", "Read the change.", "Read core/a.cpp (part)."


def item(finding, quote, severity="concern", path="core/a.cpp"):
    return {"finding": finding, "severity": severity, "file": path, "quote": quote,
            "claim": f"finding {finding}"}


class UnionTests(unittest.TestCase):

    def test_findings_of_both_sides_merge_by_file_and_overlapping_quote(self):
        show = {"core/a.cpp": TEXT}.get
        two_lines = f"int count = 0;\n{NEW_LINE}"
        cases = [(NEW_LINE, two_lines, "core/a.cpp", True),
                 (NEW_LINE, ALPHA, "core/a.cpp", False),
                 (NEW_LINE, NEW_LINE, "core/b.cpp", True),
                 ("count++;", "if (count < 10) count++;", "core/b.cpp", True),
                 ("count++;", ALPHA, "core/b.cpp", False)]
        for a, b, path, merged in cases:
            with self.subTest(a=a, b=b, path=path):
                self.assertEqual(quotes.same(item(0, a, path=path), item(0, b, path=path), show),
                                 merged)
        self.assertFalse(quotes.same(item(0, NEW_LINE), item(0, NEW_LINE, path="x.cpp"), show))
        side_a = {"blockers": [], "concerns": [item(0, NEW_LINE), item(1, ALPHA)],
                  "unverified": [], "note": FULL, "partial": ["x"], "unread": []}
        side_b = {"blockers": [item(0, two_lines, "blocker")], "concerns": [item(1, ALPHA)],
                  "unverified": [{"finding": 2, "why": "not found"}], "note": PART,
                  "partial": ["x", "core/a.cpp"], "unread": ["y"]}
        sent = {("tb", 2): item(2, "tick(42);")}
        got = pr_pair.union([("A", side_a, "ta"), ("B", side_b, "tb")], show,
                            lambda t, f: sent.get((t, f)))
        self.assertEqual([(i["finding"], i["sides"], i.get("also"))
                          for i in got["blockers"] + got["concerns"]],
                         [(SIDE_B, ["A", "B"], 0), (1, ["A", "B"], SIDE_B + 1)])
        self.assertEqual(got["unverified"], [{"finding": SIDE_B + 2, "why": "not found",
                                              "item": {**item(2, "tick(42);"),
                                                       "finding": SIDE_B + 2}}])
        self.assertEqual((got["partial"], got["partial_any"], got["unread"]),
                         (["x"], ["core/a.cpp", "x"], []))


class FirstReaderTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.configure(pair={"sides": [["havne-sub-*"], ["stdio"]], "first_read": True},
                       worktrees="trees")
        self.fake.pull["head"]["sha"] = self.commit_on(self.head, "core/a.cpp", ALPHA + "\n")
        self.first = self.fake.pull["head"]["sha"]

    def answer_as(self, task_id, worker, items, note=FULL):
        self.board.claim(task_id, worker)
        self.board.submit_result(task_id, worker, items, note)

    def fail(self, task_id, worker):
        self.answer_as(task_id, worker, [], note="")
        self.board.submit_result(task_id, worker, [], "")

    def test_the_rule_is_checked(self):
        for bad, why in (({"first_read": "yes"}, "first_read takes"),
                         ({"first_read": True, "paths": ["core/"]}, "drop pair.paths"),
                         ({"first_read": True, "wait_minutes": 0}, "wait_minutes")):
            with self.subTest(bad=bad), self.assertRaisesRegex(ProjectError, why):
                self.configure(pair={"sides": [["a"], ["b"]], **bad})
                load_project("demo", self.projects)

    def test_the_union_holds_the_first_read_and_a_file_freezes_only_when_both_read_it_full(self):
        for number, mark in ((5, UNNAMED), (6, FULL)):
            with self.subTest(mark=mark):
                self.fake.pull["head"]["sha"] = self.first
                rec = pr_review.submit(self.board, "demo", number, self.gh)
                self.assertEqual(rec["first_readers"]["wait_minutes"], 60)
                self.answer_as(rec["task_id"], "havne-sub-1", [blocker(severity="concern")])
                self.answer_as(rec["pair_task"], "stdio",
                               [blocker(), blocker(finding=1, severity="concern", quote=ALPHA,
                                                   claim="alpha is unused.")], mark)
                if mark == UNNAMED:
                    self.board.submit_result(rec["pair_task"], "stdio", [], mark)
                out = pr_review.review(self.board, "demo", number, self.gh)
                self.assertEqual(out["review"]["event"], "REQUEST_CHANGES")
                self.assertIn("read by two first readers, `havne-sub-1` (side A) and a local MCP "
                              "client (stdio) (side B).", out["review"]["body"])
                self.assertEqual(out["review"]["first_readers"]["both"], [[SIDE_B, 0]])
                self.assertEqual([f["quote"] for f in out["standing"]], [NEW_LINE, ALPHA])
                out = pr_review.review(self.board, "demo", number, self.gh,
                                       refuted={SIDE_B: "ten is the limit by design"})
                self.assertEqual(out["review"]["event"], "APPROVE")
                self.fake.pull["head"]["sha"] = self.unchecked_out(self.first)
                later = pr_review.submit(self.board, "demo", number, self.gh)
                self.assertEqual(later["read"], "full")
                self.assertNotIn("pair_task", later)
                frozen = ["core/a.cpp"] if mark == FULL else []
                self.assertEqual((later["frozen_from"], later["frozen_files"]),
                                 (self.first, frozen))

    def test_after_the_wait_the_review_takes_one_side_and_never_approves_safety_from_it(self):
        for number, labels, event in ((5, [], "APPROVE"), (6, ["safety"], "COMMENT")):
            with self.subTest(labels=labels):
                self.fake.pull["head"]["sha"] = self.first
                self.fake.pull["labels"] = [{"name": n} for n in labels]
                with at(0):
                    rec = pr_review.submit(self.board, "demo", number, self.gh)
                    self.answer_as(rec["task_id"], "havne-sub-1", [])
                with at(59):
                    self.assertEqual(pr_review.review(self.board, "demo", number,
                                                      self.gh)["state"], "open")
                with at(60):
                    out = pr_review.review(self.board, "demo", number, self.gh)
                self.assertEqual(out["review"]["event"], event)
                self.assertIn(f"read by `havne-sub-1` (side A) alone: the other first reader, "
                              f"{rec['pair_task']}, was not claimed within the 60-minute wait, "
                              "so this review rests on one reader.", out["review"]["body"])
                self.assertEqual(self.board.peek(rec["pair_task"])["state"], "withdrawn")
                self.assertEqual(out["review"]["first_readers"]["one_side"], "B")
                self.fake.pull["head"]["sha"] = self.commit_on(self.first, "README.md", "more\n")
                self.assertNotIn("frozen_from",
                                 pr_review.submit(self.board, "demo", number, self.gh))

    def test_a_push_withdraws_either_first_reader_still_open(self):
        line, = pr_watch.watch_once(self.board, "demo", self.gh)
        a, b = line.split()[3], line.split()[-1]
        self.answer_as(a, "havne-sub-1", [])
        self.fake.pull["head"]["sha"] = self.commit_on(self.first, "README.md", "more\n")
        line, = pr_watch.watch_once(self.board, "demo", self.gh)
        self.assertTrue(line.endswith(f" (withdrew {b})"), line)

    def test_a_pair_both_sides_failed_is_paired_again_and_one_answer_with_a_failure_posts(self):
        line, = pr_watch.watch_once(self.board, "demo", self.gh)
        self.assertRegex(line, rf"^#5 submitted: read {TASK} at {self.first[:12]}, "
                               rf"paired with {TASK}$")
        a, b = line.split()[3], line.split()[-1]
        self.fail(a, "havne-sub-1")
        self.assertEqual(pr_watch.watch_once(self.board, "demo", self.gh),
                         [f"#5 waiting: first readers {a} (side A) failed, {b} (side B) open"])
        self.fail(b, "stdio")
        line, = pr_watch.watch_once(self.board, "demo", self.gh)
        self.assertRegex(line, rf"^#5 submitted: read {TASK} at {self.first[:12]}, paired with "
                               rf"{TASK}, replacing {a} \(failed\)$")
        a, b = line.split()[3], line.split()[8].rstrip(",")
        self.answer_as(b, "stdio", [])
        until = json.loads(pr_review.record_path(self.board, "owner/demo", 5, self.first)
                           .read_text(encoding="utf-8"))["first_readers"]["until_utc"]
        self.assertEqual(pr_watch.watch_once(self.board, "demo", self.gh),
                         [f"#5 waiting: first readers {a} (side A) open, {b} (side B) done; "
                          f"the review takes the answered side alone after {until}"])
        self.fail(a, "havne-sub-1")
        self.assertEqual(pr_watch.watch_once(self.board, "demo", self.gh),
                         [f"#5 posted: APPROVE at {self.first[:12]}"])
        self.assertIn(f"read by a local MCP client (stdio) (side B) alone: the other first "
                      f"reader, {a}, failed (no item had the answer's shape)",
                      self.fake.posted[-1]["body"])


if __name__ == "__main__":
    unittest.main()
