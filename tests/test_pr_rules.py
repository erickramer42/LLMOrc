"""Tests of the review rules (ADR-0013, ADR-0026): follow-up rows by where a quote sits, delta re-reads with earlier findings, frozen code, and refutations carried to later heads."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import pr_review, pr_rules  # noqa: E402
from tasks.board import DONE, FAILED  # noqa: E402
from tasks.projects import Project, load_project  # noqa: E402
from test_pr_review import NEW_LINE, PullTestCase, blocker  # noqa: E402
from test_tasks import _git  # noqa: E402

APPROVE, COMMENT, REQUEST_CHANGES = pr_review.APPROVE, pr_review.COMMENT, pr_review.REQUEST_CHANGES


class FollowUpTests(unittest.TestCase):

    def test_a_concern_is_a_follow_up_by_where_its_quote_sits_and_a_blocker_never_is(self):
        proj = Project(name="demo", root=Path("."))
        code, comment = "if (count < limit) count++;", "// count wraps at the limit"
        cases = [("concern", "core/a.cpp", code, False, None),
                 ("concern", "core/a.cpp", comment, False, "comments or prose"),
                 ("concern", "core/a.cpp", " * Counts each tick.\n * Resets per drive.", False,
                  "comments or prose"),
                 ("concern", "core/a.cpp", "#include <limits>", False, None),
                 ("concern", "tools/gen.py", "# the limit is ten", False, "comments or prose"),
                 ("concern", "docs/limits.md", code, False, "documentation"),
                 ("concern", "CHANGELOG.md", code, True, "documentation"),
                 ("concern", "tests/a_test.cpp", code, False, "documentation"),
                 ("concern", "tests/a_test.cpp", code, True, None),
                 ("concern", "tests/a_test.cpp", comment, True, "comments or prose"),
                 ("blocker", "core/a.cpp", comment, False, None),
                 ("blocker", "docs/limits.md", code, False, None)]
        for severity, path, quote, labeled, why in cases:
            with self.subTest(f"{severity} {path} {quote[:12]} labeled={labeled}"):
                item = {"severity": severity, "file": path, "quote": quote}
                got = pr_rules._follow_up(item, proj, labeled, None, "head")
                self.assertTrue(got is None if why is None else why in (got or ""), got)


class DeltaTests(PullTestCase):

    def push(self, line: str) -> str:
        self.fake.pull["head"]["sha"] = self.commit_on(self.fake.pull["head"]["sha"],
                                                       "core/a.cpp", line)
        return self.fake.pull["head"]["sha"]

    def test_a_delta_read_judges_earlier_findings_and_files_new_ones_outside_the_fix(self):
        cases = [("concern", "fixed", APPROVE), ("blocker", "refuted", REQUEST_CHANGES),
                 ("blocker", "fixed", APPROVE)]
        for number, (severity, verdict, event) in enumerate(cases, start=5):
            with self.subTest(f"{severity} {verdict}"):
                self.fake.pull["head"]["sha"] = self.head
                self.fake.pull["labels"] = [{"name": "safety"}]
                first = pr_review.submit(self.board, "demo", number, self.gh)
                self.assertEqual((first["read"], first["round"]), ("full", 1))
                self.answer(first["task_id"], [blocker(severity=severity)])
                pr_review.review(self.board, "demo", number, self.gh)
                self.push("int alpha = 1;\n")
                rec = pr_review.submit(self.board, "demo", number, self.gh)
                self.assertEqual((rec["read"], rec["delta_from"], len(rec["earlier_findings"])),
                                 ("delta", self.head, 1))
                answer = [{"earlier": 0, "verdict": verdict, "file": "core/a.cpp",
                           "quote": "int alpha = 1;", "reason": "alpha bounds every tick."},
                          blocker(severity="concern", claim="tick() drops a tick at 10.")]
                self.answer(rec["task_id"], answer)
                out = pr_review.review(self.board, "demo", number, self.gh)
                gated = COMMENT if event == APPROVE else event
                self.assertEqual(out["review"]["event"], gated)
                self.assertEqual(out["review"].get("read_in_part"),
                                 [pr_review.DELTA_WHOLE] if event == APPROVE else None)
                self.assertEqual([(f["quote"], f["why"]) for f in out["review"]["followups"]],
                                 [(NEW_LINE, self.frozen_why)])
                self.assertEqual(len(out["standing"]), 0 if event == APPROVE else 1)
                if severity == "blocker" and verdict == "refuted":
                    out = pr_review.review(self.board, "demo", number, self.gh,
                                           refuted={pr_rules.kinds.MAX_FINDINGS: "no such line"})
                    self.assertEqual((out["review"]["event"], out["standing"]), (COMMENT, []))
        self.assertIn("Earlier findings this push fixed or refuted:\n\n- `core/a.cpp:2`: "
                      "tick() stops at 10 and nothing reports the dropped ticks. Fixed: alpha "
                      "bounds every tick.", self.fake.posted[1]["body"])

    @property
    def frozen_why(self) -> str:
        return f"frozen code: unchanged since the first full read at {self.head[:12]}"

    def test_after_the_first_full_read_a_new_concern_in_a_file_it_read_in_full_is_a_follow_up(
            self):
        root = self.tmp / "proj"
        cases = [("delta", "full"), ("full", "full"), ("full", "part")]
        for number, (later, mark) in enumerate(cases, start=5):
            with self.subTest(f"{later} after a first read in {mark}"):
                self.fake.pull["head"]["sha"] = self.head
                self.fake.pull["labels"] = [{"name": "safety"}]
                first = pr_review.submit(self.board, "demo", number, self.gh)
                self.assertNotIn("frozen_from", first)
                self.answer(first["task_id"], [], note=f"Read core/a.cpp ({mark}).")
                pr_review.review(self.board, "demo", number, self.gh)
                self.push(f"int alpha{number} = 1;\n")
                self.answer(pr_review.submit(self.board, "demo", number, self.gh)["task_id"], [])
                pr_review.review(self.board, "demo", number, self.gh)
                if later == "delta":
                    self.push(f"int beta{number} = 2;\n")
                else:
                    _git(root, "commit", "-q", "--allow-empty", "-m", "an empty push")
                    self.fake.pull["head"]["sha"] = _git(root, "rev-parse", "HEAD")
                rec = pr_review.submit(self.board, "demo", number, self.gh)
                part = [] if mark == "full" else ["core/a.cpp"]
                self.assertEqual((rec["round"], rec["read"], rec["frozen_from"],
                                  rec["frozen_partial"]), (3, later, self.head, part))
                alpha = f"int alpha{number} = 1;"
                self.answer(rec["task_id"], [
                    blocker(finding=0), blocker(finding=1, severity="concern"),
                    blocker(finding=2, severity="concern", quote=alpha, claim="alpha is unused.")])
                out = pr_review.review(self.board, "demo", number, self.gh)
                self.assertEqual(out["review"]["event"], REQUEST_CHANGES)
                frozen = [(NEW_LINE, self.frozen_why)] if mark == "full" else []
                self.assertEqual([(f["quote"], f["why"]) for f in out["review"]["followups"]],
                                 frozen)
                self.assertEqual([f["quote"] for f in out["standing"]],
                                 [NEW_LINE] * (2 - len(frozen)) + [alpha])

    def test_a_failed_first_read_freezes_nothing(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [], note="")
        self.board.submit_result(rec["task_id"], "lumo", [], "")
        self.assertEqual(pr_review.review(self.board, "demo", 5, self.gh)["review"]["event"],
                         COMMENT)
        self.push("int alpha = 1;\n")
        self.assertNotIn("frozen_from", pr_review.submit(self.board, "demo", 5, self.gh))

    def test_a_delta_read_runs_from_the_last_done_read_past_a_failed_one(self):
        first = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(first["task_id"], [blocker()])
        pr_review.review(self.board, "demo", 5, self.gh)
        self.push("int alpha = 1;\n")
        failed = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(failed["task_id"], [], note="")
        self.board.submit_result(failed["task_id"], "lumo", [], "")
        self.assertEqual(pr_review.review(self.board, "demo", 5, self.gh)["review"]["event"],
                         COMMENT)
        self.push("int beta = 2;\n")
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertEqual((rec["round"], rec["read"], rec["delta_from"],
                          [f["quote"] for f in rec["earlier_findings"]]),
                         (3, "delta", self.head, [NEW_LINE]))

    def test_a_later_read_is_full_only_past_the_size_line_or_with_no_reviewed_full_read(self):
        review = {"posted_utc": "2026-12-04T12:00:00Z"}

        def read(head, kind, reviewed=True, state=DONE):
            return {"task_id": head, "head": head, "round": int(head[1:]), "read": kind,
                    "standing": [], "review": review if reviewed else None, "state": state}

        cases = [("a fourth read of small pushes", 400, 1000, "delta",
                  [read("h1", "full"), read("h2", "delta"), read("h3", "delta")]),
                 ("past 400 lines", 401, 10_000, "full", [read("h1", "full")]),
                 ("past half the pull request", 101, 200, "full", [read("h1", "full")]),
                 ("half the pull request", 100, 200, "delta", [read("h1", "full")]),
                 ("no reviewed full read", 1, 1000, "full",
                  [read("h1", "full", reviewed=False), read("h2", "delta")]),
                 ("past 400 lines since a done full read with a failed one after it", 401,
                  10_000, "full", [read("h1", "full"), read("h2", "full", state=FAILED)])]
        for name, lines, pr_lines, want, records in cases:
            with self.subTest(name):
                diffs = {("h1", "new"): lines}
                proj = SimpleNamespace(git=lambda *a: a[1] if a[0] == "merge-base" else "",
                                       diff=lambda a, b: ("text", [], diffs.get((a, b), 1), 1))
                got = pr_rules.plan(proj, records, "new", lambda r: r["state"], pr_lines)
                self.assertEqual((got["round"], got["read"]), (len(records) + 1, want))

    def test_a_push_that_changes_nothing_since_the_last_read_gets_a_full_read(self):
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [])
        pr_review.review(self.board, "demo", 5, self.gh)
        root = self.tmp / "proj"
        _git(root, "checkout", "-q", "-B", "fix", self.head)
        _git(root, "commit", "-q", "--allow-empty", "-m", "an empty push")
        self.fake.pull["head"]["sha"] = _git(root, "rev-parse", "HEAD")
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertEqual((rec["round"], rec["read"]), (2, "full"))

    def test_the_last_read_is_the_latest_round_when_reviews_share_a_second(self):
        alpha = self.push("int alpha = 1;\n")
        root = self.tmp / "proj"
        _git(root, "commit", "-q", "--allow-empty", "-m", "an empty push")
        review = {"posted_utc": "2026-12-04T12:00:00Z"}
        records = [{"task_id": "t1", "head": self.head, "round": 1, "review": review,
                    "standing": []},
                   {"task_id": "t2", "head": alpha, "round": 2, "review": review, "standing": []}]
        got = pr_rules.plan(load_project("demo", self.projects), records,
                            _git(root, "rev-parse", "HEAD"), lambda r: DONE)
        self.assertEqual((got["round"], got["read"]), (3, "full"))


class CarryTests(PullTestCase):

    push = DeltaTests.push

    def refute(self, number: int) -> None:
        self.fake.pull["head"]["sha"] = self.head
        first = pr_review.submit(self.board, "demo", number, self.gh)
        self.answer(first["task_id"], [blocker()])
        self.assertEqual(pr_review.review(self.board, "demo", number, self.gh)["review"]["event"],
                         REQUEST_CHANGES)
        out = pr_review.review(self.board, "demo", number, self.gh,
                               refuted={0: "deferred to fix/limits, not disproven"})
        self.assertEqual(out["review"]["event"], APPROVE)

    def test_a_blocker_refuted_by_hand_is_a_follow_up_at_a_later_head_while_its_line_is_unchanged(
            self):
        self.refute(5)
        self.push("int alpha = 1;\n")
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertEqual([(r["head"], r["by_hand"], r["quote"]) for r in rec["refuted_before"]],
                         [(self.head, True, NEW_LINE)])
        self.answer(rec["task_id"], [blocker()])
        out = pr_review.review(self.board, "demo", 5, self.gh)
        why = f"refuted at {self.head[:12]}, unchanged: deferred to fix/limits, not disproven"
        self.assertEqual((out["review"]["event"], [f["why"] for f in out["review"]["followups"]]),
                         (APPROVE, [why]))
        self.assertIn(f"tick() stops at 10 and nothing reports the dropped ticks. ({why})",
                      out["review"]["body"])

    def test_a_refutation_carries_by_who_refuted_it_and_while_its_lines_are_unchanged(self):
        root = self.tmp / "proj"
        alpha = self.push("int alpha = 1;\n")
        _git(root, "checkout", "-q", "-B", "edit", self.head)
        target = root / "core" / "a.cpp"
        target.write_text(target.read_text(encoding="utf-8").replace(NEW_LINE, NEW_LINE + " "),
                          encoding="utf-8")
        _git(root, "commit", "-qam", "an edit of the refuted line")
        edited = _git(root, "rev-parse", "HEAD")
        proj = load_project("demo", self.projects)
        item = {k: blocker()[k] for k in pr_rules.STANDING_KEYS}

        def records(by_hand):
            row = {"finding": 0, "how": "ten is the limit", "item": item,
                   **({} if by_hand else {"by": "t9"})}
            review = {"refuted": [row, {"finding": 1, "how": "kept before r6"}]}
            return [{"head": self.head, "created_utc": "1", "review": review,
                     "earlier": [review]},
                    {"head": alpha, "created_utc": "2", "review": review}]

        why = f"refuted at {self.head[:12]}, unchanged: ten is the limit"
        cases = [("blocker", True, alpha, why), ("concern", False, alpha, why),
                 ("blocker", False, alpha, None), ("blocker", True, edited, None)]
        for severity, by_hand, head, want in cases:
            with self.subTest(f"{severity} by_hand={by_hand} edited={head == edited}"):
                record = {"head": head, **pr_rules.carried(records(by_hand), alpha)}
                self.assertEqual(len(record["refuted_before"]), 1)
                key = "blockers" if severity == "blocker" else "concerns"
                view = {"task_id": "t", "state": "done",
                        "result": {"blockers": [], "concerns": [], "unverified": [],
                                   key: [blocker(severity=severity)]}}
                rows = pr_rules.apply(self.board, proj, record, view, False, set())[1]
                self.assertEqual([f["why"] for f in rows["followups"]], [want] if want else [])
