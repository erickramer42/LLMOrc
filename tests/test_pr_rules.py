"""Tests of the review rules (ADR-0013, ADR-0026): follow-up rows by where a quote sits, delta re-reads with earlier findings, frozen code, and refutations carried to later heads."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import kinds, pr_hand_check, pr_review, pr_rules  # noqa: E402
from tasks.board import DONE, FAILED, TaskError  # noqa: E402
from tasks.projects import Project, ProjectError, load_project  # noqa: E402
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


class NoCommentTests(unittest.TestCase):

    CLAIMS = [
        ("the new row carries no comment naming the feature, its release and its evidence", True),
        ("The added entry has no explanatory comment for the new flag.", True),
        ("Add a comment explaining why the limit is 16.", True),
        ("The function should have a docstring describing its units.", True),
        ("This branch needs a comment on why it skips the check.", True),
        ("The constant is undocumented and its source is unclear.", True),
        ("The new rule should be documented in a comment above the row.", True),
        ("The comment above says the limit is 8 but the code uses 16.", False),
        ("The existing comment no longer matches the new row.", False),
        ("comment_check refuses the new line because it is not a directive.", False),
        ("tick() drops the stale comment_check marker and the hook then fails.", False),
        ("The added comment names a release the code does not ship.", False),
        ("count wraps at the limit and nothing reports the dropped ticks.", False),
        ("The loop requires the existing comment block to stay in sync.", False)]

    def test_a_claim_that_asks_for_a_comment_is_told_from_one_about_a_comment_that_is_wrong(self):
        for claim, asks in self.CLAIMS:
            with self.subTest(claim[:40]):
                self.assertEqual(pr_rules.asks_for_comment(claim), asks)

    def test_a_follow_up_drops_a_comment_ask_of_either_severity_only_where_comments_are_forbidden(self):
        proj = Project(name="demo", root=Path("."))
        ask, wrong = self.CLAIMS[0][0], self.CLAIMS[7][0]
        for severity in ("blocker", "concern"):
            for claim, forbidden, why in ((ask, True, "forbids"), (ask, False, None),
                                          (wrong, True, None)):
                with self.subTest(f"{severity} {claim[:20]} forbidden={forbidden}"):
                    item = {"severity": severity, "file": "core/a.cpp", "quote": "if (n < 4) n++;",
                            "claim": claim}
                    got = pr_rules._follow_up(item, proj, False, None, "head", no_comments=forbidden)
                    self.assertTrue(got is None if why is None else why in (got or ""), got)


class NoCommentReviewTests(PullTestCase):

    def test_a_review_keeps_a_comment_ask_as_a_follow_up_row_only_when_the_profile_forbids_comments(self):
        folder = self.tmp / "profile"
        folder.mkdir()
        (folder / "profile.json").write_text('{"comments": "forbidden"}', encoding="utf-8")
        for number, (profile, held) in enumerate(((None, True), ("profile", False)), start=5):
            with self.subTest(profile=profile):
                self.configure(**({"profile": profile} if profile else {}))
                self.fake.pull["head"]["sha"] = self.head
                rec = pr_review.submit(self.board, "demo", number, self.gh)
                self.answer(rec["task_id"], [blocker(claim="the new row carries no comment naming the feature.")])
                out = pr_review.review(self.board, "demo", number, self.gh)
                self.assertEqual(len(out["standing"]), 1 if held else 0)
                self.assertEqual([f["why"] for f in out["review"]["followups"]],
                                 [] if held else ["it asks for a comment the project forbids"])


class DeltaTests(PullTestCase):

    def push(self, line: str) -> str:
        self.fake.pull["head"]["sha"] = self.commit_on(self.fake.pull["head"]["sha"],
                                                       "core/a.cpp", line)
        return self.fake.pull["head"]["sha"]

    def edit(self, old: str, new: str) -> str:
        """A push that rewrites a line of core/a.cpp, so the line it replaced is gone at the new head."""
        root = self.tmp / "proj"
        _git(root, "checkout", "-q", "-B", "fix", self.fake.pull["head"]["sha"])
        target = root / "core" / "a.cpp"
        target.write_text(target.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
        _git(root, "commit", "-qam", "an edit")
        self.fake.pull["head"]["sha"] = _git(root, "rev-parse", "HEAD")
        return self.fake.pull["head"]["sha"]

    def pushed_past_a_review(self):
        """The line count of a one-line push after a reviewed full read, with the whole pull request larger."""
        first = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(first["task_id"], [blocker(severity="concern")])
        pr_review.review(self.board, "demo", 5, self.gh)
        head = self.push("int alpha = 1;\n")
        proj = load_project("demo", self.projects)
        delta = proj.diff(self.head, head)[2]
        self.assertLess(delta, proj.diff(proj.git("merge-base", self.main_tip, head).strip(), head)[2])
        return delta

    def test_a_delta_read_that_fits_the_cap_is_read_though_the_whole_pull_request_does_not(self):
        delta = self.pushed_past_a_review()
        with mock.patch.object(kinds, "MAX_DIFF_LINES", delta):
            rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertEqual((rec["read"], rec["task_id"] is None), ("delta", False))

    def test_a_delta_that_cannot_be_diffed_is_sized_as_the_whole_pull_request(self):
        delta = self.pushed_past_a_review()
        real = Project.diff

        def diff(proj, base, head, *rest):
            if base == self.head:
                raise ProjectError("unknown base")
            return real(proj, base, head, *rest)

        with mock.patch.object(kinds, "MAX_DIFF_LINES", delta), \
                mock.patch.object(Project, "diff", diff):
            rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.assertIsNone(rec["task_id"])
        self.assertIn("over the review cap", self.fake.posted[-1]["body"])

    def test_a_delta_read_judges_earlier_findings_and_files_new_ones_outside_the_fix(self):
        cases = [("blocker", "refuted", REQUEST_CHANGES), ("blocker", "fixed", APPROVE)]
        for number, (severity, verdict, event) in enumerate(cases, start=5):
            with self.subTest(f"{severity} {verdict}"):
                self.pad()
                self.fake.pull["labels"] = [{"name": "safety"}]
                first = pr_review.submit(self.board, "demo", number, self.gh)
                self.assertEqual((first["read"], first["round"]), ("full", 1))
                self.answer(first["task_id"], [blocker(severity=severity)])
                pr_review.review(self.board, "demo", number, self.gh)
                fixed_line = "void tick() { if (count < 10) count++; else report(); }"
                elsewhere = "int count = 0;" if verdict == "fixed" else NEW_LINE
                (self.edit(NEW_LINE, fixed_line) if verdict == "fixed" else self.push("int alpha = 1;\n"))
                self.fake.pull["labels"] = []
                rec = pr_review.submit(self.board, "demo", number, self.gh)
                self.fake.pull["labels"] = [{"name": "safety"}]
                self.assertEqual((rec["read"], rec["delta_from"], len(rec["earlier_findings"])),
                                 ("delta", self.head, 1))
                answer = [{"earlier": 0, "verdict": verdict, "file": "core/a.cpp",
                           "quote": fixed_line if verdict == "fixed" else "int alpha = 1;",
                           "reason": "alpha bounds every tick."},
                          blocker(severity="concern", claim="tick() drops a tick at 10.", quote=elsewhere)]
                self.answer(rec["task_id"], answer)
                out = pr_review.review(self.board, "demo", number, self.gh)
                gated = COMMENT if event == APPROVE else event
                self.assertEqual(out["review"]["event"], gated)
                self.assertEqual(out["review"].get("read_in_part"),
                                 [pr_review.DELTA_WHOLE] if event == APPROVE else None)
                self.assertEqual([(f["quote"], f["why"]) for f in out["review"]["followups"]],
                                 [(elsewhere, pr_rules.NO_HOLD)])
                self.assertEqual(len(out["standing"]), 0 if event == APPROVE else 1)
                if severity == "blocker" and verdict == "refuted":
                    out = pr_review.review(self.board, "demo", number, self.gh,
                                           refuted={pr_rules.kinds.MAX_FINDINGS: "no such line"})
                    self.assertEqual((out["review"]["event"], out["standing"]), (COMMENT, []))
        self.assertIn("Earlier findings this push fixed or refuted:\n\n- `core/a.cpp`: "
                      "tick() stops at 10 and nothing reports the dropped ticks. Fixed: alpha "
                      "bounds every tick.", self.fake.posted[-1]["body"])

    def fixed_answer(self, number: int, move, quote: str, mend=None) -> dict:
        """The review of a delta read that answers the first read's blocker `fixed` with this quote, after the push
        `move`; mend rewrites the blocker the first read's task stored, as an older record or another anchor."""
        self.pad()
        first = pr_review.submit(self.board, "demo", number, self.gh)
        self.answer(first["task_id"], [blocker()])
        self.first_task = first["task_id"]
        if mend:
            path = self.board.dir / f"{first['task_id']}.json"
            task = json.loads(path.read_text(encoding="utf-8"))
            task["result"]["blockers"] = [mend(b) for b in task["result"]["blockers"]]
            path.write_text(json.dumps(task), encoding="utf-8")
        self.assertEqual(pr_review.review(self.board, "demo", number, self.gh)["review"]["event"], REQUEST_CHANGES)
        move()
        rec = pr_review.submit(self.board, "demo", number, self.gh)
        self.assertEqual((rec["read"], rec["delta_from"]), ("delta", self.head))
        self.answer(rec["task_id"], [{"earlier": 0, "verdict": "fixed", "file": "core/a.cpp", "quote": quote,
                                      "reason": "the count is reported at 10."}])
        return pr_review.review(self.board, "demo", number, self.gh)

    def test_a_fixed_label_drops_a_blocker_whose_quote_is_gone_and_the_fix_lies_in_the_delta(self):
        line = "void tick() { if (count < 10) count++; else report(); }"
        out = self.fixed_answer(5, lambda: self.edit(NEW_LINE, line), line)
        self.assertEqual((out["review"]["event"], out["standing"]), (APPROVE, []))
        self.assertEqual(out["review"]["review_rules"], "r24")
        mark = self.board.peek(self.first_task)["result"]["blockers"][0]["anchor"]
        self.assertEqual((mark["file"], mark["side"], mark["head"]), ("core/a.cpp", "new", self.head))

    def test_a_fixed_label_leaves_a_blocker_whose_anchored_region_the_fix_is_outside(self):
        line = "void tick() { if (count < 10) count++; else report(); }"
        out = self.fixed_answer(5, lambda: self.edit(NEW_LINE, line), line, lambda f: {
            **f, "anchor": {**f["anchor"], "hunk": [40, 1, 40, 1]}})
        self.assertEqual((out["review"]["event"], [f["quote"] for f in out["standing"]]),
                         (REQUEST_CHANGES, [NEW_LINE]))

    def test_a_fixed_label_leaves_a_blocker_from_a_record_with_no_anchor(self):
        line = "void tick() { if (count < 10) count++; else report(); }"
        out = self.fixed_answer(5, lambda: self.edit(NEW_LINE, line), line,
                                lambda f: {k: v for k, v in f.items() if k != "anchor"})
        self.assertEqual((out["review"]["event"], [f["quote"] for f in out["standing"]]),
                         (REQUEST_CHANGES, [NEW_LINE]))

    def test_a_fixed_label_leaves_a_blocker_whose_quote_is_still_in_the_file(self):
        out = self.fixed_answer(5, lambda: self.push("int alpha = 1;\n"), "int alpha = 1;")
        self.assertEqual((out["review"]["event"], [f["quote"] for f in out["standing"]]),
                         (REQUEST_CHANGES, [NEW_LINE]))

    def test_a_fixed_label_leaves_a_blocker_whose_fix_is_outside_the_delta(self):
        line = "void tick() { if (count < 10) count++; else report(); }"
        out = self.fixed_answer(5, lambda: self.edit(NEW_LINE, line), "int count = 0;")
        self.assertEqual((out["review"]["event"], [f["quote"] for f in out["standing"]]),
                         (REQUEST_CHANGES, [NEW_LINE]))

    def test_a_concern_still_drops_on_either_label_and_a_full_read_takes_no_delta_test(self):
        proj = load_project("demo", self.projects)
        finding = {"severity": "blocker", "file": "core/a.cpp", "quote": NEW_LINE, "claim": "c"}
        answer = {"verdict": "fixed", "file": "core/a.cpp", "quote": NEW_LINE, "reason": "r"}
        self.assertTrue(pr_rules.fix_in_delta(proj, {"read": "full", "head": self.head}, finding, answer))
        for verdict in ("fixed", "refuted"):
            record = {"read": "delta", "head": self.head, "delta_from": self.base,
                      "earlier_findings": [{**finding, "severity": "concern"}]}
            result = {"earlier": {verdict: [{**answer, "earlier": 0, "verdict": verdict}]}}
            self.assertEqual([len(x) for x in pr_rules._earlier(record, result, proj)], [0, 1])

    def test_a_concern_quoting_code_unchanged_since_the_first_full_read_is_a_follow_up(self):
        root = self.tmp / "proj"
        cases = [("full", "full"), ("full", "part")]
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
                _git(root, "commit", "-q", "--allow-empty", "-m", "an empty push")
                self.fake.pull["head"]["sha"] = _git(root, "rev-parse", "HEAD")
                rec = pr_review.submit(self.board, "demo", number, self.gh)
                self.assertEqual((rec["round"], rec["read"], rec["frozen_from"]),
                                 (3, later, self.head))
                alpha = f"int alpha{number} = 1;"
                self.answer(rec["task_id"], [
                    blocker(finding=0), blocker(finding=1, severity="concern"),
                    blocker(finding=2, severity="concern", quote=alpha, claim="alpha is unused.")])
                held = pr_review.review(self.board, "demo", number, self.gh)
                self.assertEqual(held["review"]["event"], REQUEST_CHANGES)
                self.assertEqual([(f["quote"], f["why"]) for f in held["review"]["followups"]],
                                 [(NEW_LINE, pr_rules.NO_HOLD), (alpha, pr_rules.NO_HOLD)])
                self.assertEqual({f["quote"] for f in held["standing"]}, {NEW_LINE})
    def test_every_concern_is_a_follow_up_and_a_read_without_a_blocker_approves(self):
        concern = blocker(severity="concern", claim="tick() drops a tick at 10.")
        other = blocker(severity="concern", claim="tick() never reports the count.")
        edited = blocker(severity="concern", quote="ALPHA", claim="alpha is unused.")
        cases = [("a first review's concern", [], "full", [concern], None, APPROVE, [pr_rules.NO_HOLD], 0),
                 ("a first safety review's concern", ["safety"], "full", [concern], None, APPROVE,
                  [pr_rules.NO_HOLD], 0),
                 ("a later head's new concern", [], "part", [], [other], APPROVE,
                  [pr_rules.NO_HOLD], 0),
                 ("a later head's repeated concern", [], "part", [concern], [concern], APPROVE,
                  [pr_rules.NO_HOLD], 0),
                 ("a later safety head with no blocker", ["safety"], "full", [concern], [edited],
                  APPROVE, [pr_rules.NO_HOLD], 0)]
        root = self.tmp / "proj"
        for number, (name, labels, mark, first, later, event, why, standing) in enumerate(
                cases, start=5):
            with self.subTest(name):
                self.fake.pull["head"]["sha"] = self.head
                self.fake.pull["labels"] = [{"name": n} for n in labels]
                rec = pr_review.submit(self.board, "demo", number, self.gh)
                self.answer(rec["task_id"], first, note=f"Read core/a.cpp ({mark}).")
                out = pr_review.review(self.board, "demo", number, self.gh)
                if later is None:
                    self.assertEqual((out["review"]["event"], [f["why"] for f in out["review"]["followups"]],
                                      len(out["standing"]), "for_owner" in out["review"]),
                                     (event, why, standing, False))
                    continue
                self.assertEqual(out["review"]["event"], APPROVE)
                self.push(f"int alpha{number} = 1;\n")
                self.answer(pr_review.submit(self.board, "demo", number, self.gh)["task_id"], [])
                pr_review.review(self.board, "demo", number, self.gh)
                _git(root, "commit", "-q", "--allow-empty", "-m", "an empty push")
                self.fake.pull["head"]["sha"] = _git(root, "rev-parse", "HEAD")
                rec = pr_review.submit(self.board, "demo", number, self.gh)
                self.assertEqual(rec["read"], "full")
                later = [{**c, "quote": c["quote"].replace("ALPHA", f"int alpha{number} = 1;")} for c in later]
                self.answer(rec["task_id"], later, note=f"Read core/a.cpp ({mark}).")
                out = pr_review.review(self.board, "demo", number, self.gh)
                self.assertEqual((out["review"]["event"], [f["why"] for f in out["review"]["followups"]],
                                  len(out["standing"]), "for_owner" in out["review"]),
                                 (event, why, standing, False))

    def test_a_later_head_s_demoted_blocker_is_a_follow_up_and_a_safety_pull_request_approves(self):
        self.fake.pull["labels"] = [{"name": "safety"}]
        both = "Read core/a.cpp (full), README.md (full)."
        first = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(first["task_id"], [], note=both)
        self.assertEqual(pr_review.review(self.board, "demo", 5, self.gh)["review"]["event"], APPROVE)
        self.fake.pull["head"]["sha"] = self.commit_on(self.head, "README.md", "push\n")
        read = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(read["task_id"], [blocker()], note=both)
        self.configure(hand_check_blockers=True)
        waiting = pr_review.review(self.board, "demo", 5, self.gh, hand_gate=True)
        self.assertEqual(len(waiting["hand_waiting"]), 1)
        pr_hand_check.check_blocker(self.board, load_project("demo", self.projects), 5,
                                    read["head"], 0, pr_hand_check.REFUTED, "count stops at ten",
                                    NEW_LINE)
        out = pr_review.review(self.board, "demo", 5, self.gh)
        self.assertEqual(out["review"]["event"], APPROVE)
        self.assertEqual([(f["quote"], f["why"]) for f in out["review"]["followups"]],
                         [(NEW_LINE, pr_rules.NO_HOLD)])
        self.assertNotIn("Concerns:", self.fake.posted[-1]["body"])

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
        def read(head, kind, reviewed=True, state=DONE, rules=pr_rules.REVIEW_RULES):
            review = {"posted_utc": "2026-12-04T12:00:00Z", "review_rules": rules}
            return {"task_id": head, "head": head, "round": int(head[1:]), "read": kind,
                    "standing": [], "review": review if reviewed else None, "state": state}

        cases = [("a fourth read of small pushes", 400, 1000, "delta",
                  [read("h1", "full"), read("h2", "delta"), read("h3", "delta")]),
                 ("past 400 lines", 401, 10_000, "full", [read("h1", "full")]),
                 ("past half the pull request", 101, 200, "full", [read("h1", "full")]),
                 ("half the pull request", 100, 200, "delta", [read("h1", "full")]),
                 ("a last read under older review rules", 1, 1000, "full",
                  [read("h1", "full"), read("h2", "delta", rules="r18")]),
                 ("a last read naming no review rules", 1, 1000, "full",
                  [read("h1", "full"), read("h2", "delta", rules=None)]),
                 ("no reviewed full read", 1, 1000, "full",
                  [read("h1", "full", reviewed=False), read("h2", "delta")]),
                 ("past 400 lines since a done full read with a failed one after it", 401,
                  10_000, "full", [read("h1", "full"), read("h2", "full", state=FAILED)])]
        for name, lines, pr_lines, want, records in cases:
            with self.subTest(name):
                diffs = {("h1", "new"): lines}
                proj = SimpleNamespace(git=lambda *a: a[1] if a[0] == "merge-base" else "",
                                       diff=lambda a, b: ("text", [], diffs.get((a, b), 1), 1))  # noqa: B023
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
        review = {"posted_utc": "2026-12-04T12:00:00Z", "review_rules": pr_rules.REVIEW_RULES}
        records = [{"task_id": "t1", "head": self.head, "round": 1, "review": review,
                    "standing": []},
                   {"task_id": "t2", "head": alpha, "round": 2, "review": review, "standing": []}]
        got = pr_rules.plan(load_project("demo", self.projects), records,
                            _git(root, "rev-parse", "HEAD"), lambda r: DONE)
        self.assertEqual((got["round"], got["read"]), (3, "full"))


class FullReadCarryTests(PullTestCase):
    """A later full read keeps the last read's standing blockers until a read shows each fixed (ADR-0181)."""

    push = DeltaTests.push
    BOTH = "Read core/a.cpp (full), README.md (full)."

    def merged(self) -> str:
        root = self.tmp / "proj"
        side = self.commit_on(self.head, "README.md", "a side note\n")
        self.commit_on(self.head, "core/a.cpp", "int alpha = 1;\n")
        _git(root, "merge", "-q", "--no-ff", "-m", "merge the side note", side)
        return _git(root, "rev-parse", "HEAD")

    def amended(self) -> str:
        root = self.tmp / "proj"
        _git(root, "checkout", "-q", "-B", "fix", self.head)
        target = root / "core" / "a.cpp"
        target.write_text(target.read_text(encoding="utf-8") + "int alpha = 1;\n", encoding="utf-8")
        _git(root, "commit", "-q", "-a", "--amend", "-m", "the fix, amended")
        return _git(root, "rev-parse", "HEAD")

    def blocked(self, number: int, labels=()) -> None:
        self.fake.pull["head"]["sha"] = self.head
        self.fake.pull["labels"] = [{"name": n} for n in labels]
        first = pr_review.submit(self.board, "demo", number, self.gh)
        self.answer(first["task_id"], [blocker()])
        self.assertEqual(pr_review.review(self.board, "demo", number, self.gh)["review"]["event"],
                         REQUEST_CHANGES)

    def test_each_full_read_path_keeps_an_earlier_blocker_a_reader_finding_nothing_does_not_fix(self):
        cases = [("a merge commit", self.merged, (), pr_rules.FULL_LINES),
                 ("a head that does not descend from the last read", self.amended, (), pr_rules.FULL_LINES),
                 ("a push past the size line", lambda: self.push("int alpha = 1;\n"), (), 0),
                 ("a safety pull request's full read", lambda: self.push("int alpha = 1;\n"), ("safety",),
                  pr_rules.FULL_LINES)]
        for number, (name, move, labels, size) in enumerate(cases, start=5):
            with self.subTest(name):
                self.blocked(number, labels)
                self.fake.pull["head"]["sha"] = move()
                with mock.patch.object(pr_rules, "FULL_LINES", size):
                    rec = pr_review.submit(self.board, "demo", number, self.gh)
                self.assertEqual((rec["read"], [f["quote"] for f in rec.get("earlier_findings") or []]),
                                 ("full", [NEW_LINE]))
                self.answer(rec["task_id"], [], note=self.BOTH)
                out = pr_review.review(self.board, "demo", number, self.gh)
                self.assertEqual((out["review"]["event"], [f["quote"] for f in out["standing"]]),
                                 (REQUEST_CHANGES, [NEW_LINE]))

    def test_a_full_read_that_shows_the_blocker_fixed_drops_it(self):
        self.blocked(5)
        self.push("int alpha = 1;\n")
        with mock.patch.object(pr_rules, "FULL_LINES", 0):
            rec = pr_review.submit(self.board, "demo", 5, self.gh)
        self.answer(rec["task_id"], [{"earlier": 0, "verdict": "fixed", "file": "core/a.cpp",
                                      "quote": "int alpha = 1;", "reason": "alpha bounds every tick."}])
        out = pr_review.review(self.board, "demo", 5, self.gh)
        self.assertEqual((out["review"]["event"], out["standing"]), (APPROVE, []))

    def test_a_standing_list_that_cannot_be_read_posts_no_later_read(self):
        self.blocked(5)
        path = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        record = json.loads(path.read_text(encoding="utf-8"))
        for broken in ({"severity": "blocker", "file": "core/a.cpp"}, "a line", None):
            with self.subTest(repr(broken)):
                record["standing"] = [broken] if broken else "not a list"
                path.write_text(json.dumps(record), encoding="utf-8")
                self.push("int alpha = 1;\n")
                posted = len(self.fake.posted)
                with self.assertRaisesRegex(TaskError, "standing of the read at .* no later read is posted"):
                    pr_review.submit(self.board, "demo", 5, self.gh)
                self.assertEqual(len(self.fake.posted), posted)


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
