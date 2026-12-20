"""Tests of the pull request scorecard's figures over a small synthetic records folder (ADR-0068)."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import pool_budget, pr_scorecard  # noqa: E402
from tasks.__main__ import main  # noqa: E402
from tasks.board import Board, TaskError  # noqa: E402

POOL = {"command": ["model-cli", "--model", "{model}"], "strong_model": "m1",
        "light_model": "m2", "workers": "demo-pool-", "daily_usd": 10, "light_overflow_usd": 5}
H1, H2, H3, H4 = ("a" * 12 + "0" * 28, "b" * 12 + "0" * 28, "c" * 12 + "0" * 28,
                  "d" * 12 + "0" * 28)
SINCE = date(2026, 12, 1)


def at(day, hhmm):
    return f"2026-{day}T{hhmm}:00Z"


def item(severity, file, quote, finding=0):
    return {"finding": finding, "severity": severity, "file": file, "quote": quote,
            "claim": "c"}


def task(name, caller, head, created, worker=None, claimed=None, state="done", result=None,
         reason=None):
    out = {"task_id": name, "project": "demo", "caller": caller, "commit": head,
           "state": state, "created_utc": created, "result": result or {},
           "claim": {"worker": worker, "claimed_utc": claimed} if worker else None}
    if reason:
        out["withdrawn"] = {"withdrawn_utc": created, "reason": reason}
    return out


def review(event, rid, posted, **more):
    return {"event": event, "id": rid, "posted_utc": posted, **more}


def record(pr, head, task_id, rv, **more):
    return {"repo": "o/demo", "pr": pr, "head": head, "task_id": task_id, "review": rv, **more}


TASKS = [
    task("t1", "pr-1", H1, at("12-05", "10:00"), "demo-pool-aa", at("12-05", "10:05"),
         result={"blockers": [item("blocker", "f.cpp", "q0")],
                 "concerns": [item("concern", "g.cpp", "q1", 1)]}),
    task("t2", "pr-1", H2, at("12-05", "11:00"), "stdio-x", at("12-05", "11:30"),
         result={"concerns": [item("concern", "h.cpp", "q5", 5)]}),
    task("t3", "pr-2", H3, at("12-05", "12:00"), state="open"),
    task("t4", "pr-2", H3, at("12-05", "12:10"), state="withdrawn",
         reason="pull request #2 moved on to abc"),
    task("t7", "pr-1", H2, at("12-05", "11:10"), "demo-pool-bb", at("12-05", "11:45"),
         state="withdrawn", reason="the owner withdrew it"),
    task("t5", "shadow-pr-1", H1, at("12-05", "10:00"), "tribunal-aa", at("12-05", "10:02")),
    task("t6", "pr-3", H4, at("11-20", "09:00"), "demo-sub-1", at("11-20", "09:10")),
]
RECORDS = [
    record(1, H1, "t1", review("REQUEST_CHANGES", 1, at("12-05", "10:30")), round=1, read="full",
           earlier=[review("COMMENT", 0, at("12-05", "10:20"))],
           standing=[item("blocker", "f.cpp", "q0"), item("concern", "g.cpp", "q1", 1)]),
    record(1, H2, "t2",
           review("APPROVE", 2, at("12-05", "11:40"),
                  refuted=[{"finding": 5, "how": "x"},
                           {"finding": 9, "how": "y", "item": item("blocker", "z.cpp", "qz", 9)},
                           {"finding": 77, "how": "z"}]),
           round=1, read="delta", standing=[item("concern", "g.cpp", "q1", 1)],
           earlier_findings=[item("blocker", "f.cpp", "q0"), item("concern", "g.cpp", "q1", 1)],
           earlier=[review("REQUEST_CHANGES", 1, at("12-05", "10:30")),
                    review("COMMENT", 3, at("12-05", "11:20")),
                    review("COMMENT", 5, at("12-05", "11:30"))]),
    record(2, H3, "t3", None, standing=[item("concern", "n.cpp", "qn")]),
    record(3, H4, "t6", review("APPROVE", 4, at("11-20", "09:30")), round=1, read="full",
           standing=[item("blocker", "old.cpp", "qold")]),
]
LEDGER = [{"day": "2026-12-05", "pr": 1, "model": "m1", "outcome": "done", "cost_usd": 3.0},
          {"day": "2026-12-05", "pr": 1, "model": "m1", "outcome": "error", "cost_usd": 1.0},
          {"day": "2026-12-05", "pr": 2, "model": "m2", "outcome": "done", "cost_usd": 2.0},
          {"day": "2026-11-20", "pr": 3, "model": "m2", "outcome": "done", "cost_usd": 50.0}]
SKIPPED = [{"project": "demo", "pr": 2, "head": H3, "seen_utc": at("12-05", "09:00")},
           {"project": "demo", "pr": 3, "head": H4, "seen_utc": at("11-20", "09:00")},
           {"project": "other", "pr": 3, "head": H4, "seen_utc": at("12-05", "09:00")}]


class ScorecardTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "tasks").mkdir()
        (self.root / "pr_reviews").mkdir()
        self.projects = self.root / "projects.json"
        self.projects.write_text(json.dumps({"projects": {
            "demo": {"root": str(self.root), "github": "o/demo", "pool": POOL},
            "bare": {"root": str(self.root)}}}), encoding="utf-8")
        self.board = Board(self.root / "tasks", self.projects)
        for t in TASKS:
            (self.board.dir / f"task_{t['task_id']}.json").write_text(json.dumps(t), encoding="utf-8")
        for r in RECORDS:
            name = f"o__demo_pr{r['pr']}_{r['head'][:12]}.json"
            (self.root / "pr_reviews" / name).write_text(json.dumps(r), encoding="utf-8")
        hand = {"head": H2, "blockers": ["a", "b"]}
        (self.root / "pr_reviews" / f"o__demo_pr1_{H2[:12]}.hand_check.json").write_text(
            json.dumps(hand), encoding="utf-8")
        pool_budget.append(pool_budget.ledger_path(self.board, "demo"), LEDGER)
        (self.root / "pr_skipped.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in SKIPPED), encoding="utf-8")

    def card(self, since=SINCE, project="demo"):
        return pr_scorecard.scorecard(self.board, project, since)

    def test_reader_by_worker_name(self):
        for worker, prefix, want in [
                ("tribunal-ab", "demo-pool-", "tribunal"), ("stdio-9f", "demo-pool-", "lumo (stdio)"),
                ("stdio", "demo-pool-", "lumo (stdio)"), ("demo-pool-3c", "demo-pool-", "pool"),
                ("demo-sub-1", "demo-pool-", "other"), (None, "demo-pool-", "other"),
                ("demo-pool-3c", None, "other")]:
            with self.subTest(worker=worker, prefix=prefix):
                self.assertEqual(pr_scorecard.reader(worker, prefix), want)

    def test_reads_and_prs_since_a_date_split_by_reader(self):
        card = self.card()
        self.assertEqual((card["prs_read"], card["reads_done"]), (2, 3))
        self.assertEqual(card["reads_done_by_reader"],
                         {"pool": 1, "lumo (stdio)": 1, "tribunal": 1, "other": 0})
        card = self.card(None)
        self.assertEqual((card["prs_read"], card["reads_done"]), (3, 4))
        self.assertEqual(card["reads_done_by_reader"]["other"], 1)

    def test_posted_reviews_count_each_review_once_by_kind(self):
        self.assertEqual(self.card(None)["posted_reviews"],
                         {"total": 6, "APPROVE": 2, "REQUEST_CHANGES": 1, "COMMENT": 3})
        self.assertEqual(self.card()["posted_reviews"],
                         {"total": 5, "APPROVE": 1, "REQUEST_CHANGES": 1, "COMMENT": 3})

    def test_items_by_how_they_ended(self):
        got = self.card()["items"]
        self.assertEqual(got["blocker"], {"stored": 2, "refuted_by_hand": 1,
                                          "dropped_at_later_head": 1, "still_open": 0})
        self.assertEqual(got["concern"], {"stored": 2, "refuted_by_hand": 1,
                                          "dropped_at_later_head": 0, "still_open": 1})
        self.assertEqual(got["refuted_rows_without_an_item"], 1)
        every = self.card(None)["items"]
        self.assertEqual(every["blocker"]["stored"], 3)
        self.assertEqual(every["blocker"]["still_open"], 1)

    def test_a_full_read_that_does_not_keep_an_item_drops_it(self):
        later = record(1, H4, "t6", review("APPROVE", 7, at("12-06", "09:00")), round=1,
                       read="full", standing=[])
        later["head"] = H4
        name = f"o__demo_pr1_{H4[:12]}.json"
        (self.root / "pr_reviews" / name).write_text(json.dumps(later), encoding="utf-8")
        self.assertEqual(self.card()["items"]["concern"]["still_open"], 0)
        self.assertEqual(self.card()["items"]["concern"]["dropped_at_later_head"], 1)

    def test_an_item_a_hand_check_refuted_is_not_turned_into_a_drop(self):
        later = record(1, H4, "t6", review("APPROVE", 7, at("12-06", "09:00")), round=1,
                       read="delta", standing=[],
                       earlier_findings=[item("concern", "h.cpp", "q5", 5),
                                         item("concern", "g.cpp", "q1", 1)])
        name = f"o__demo_pr1_{H4[:12]}.json"
        (self.root / "pr_reviews" / name).write_text(json.dumps(later), encoding="utf-8")
        got = self.card()["items"]["concern"]
        self.assertEqual((got["refuted_by_hand"], got["dropped_at_later_head"],
                          got["still_open"]), (1, 1, 0))

    def test_time_to_first_claim_and_first_posted_review_per_head(self):
        wait = self.card()["wait"]
        self.assertEqual((wait["heads"], wait["heads_never_claimed"],
                          wait["heads_without_a_posted_review"]), (3, 1, 1))
        self.assertEqual(wait["to_first_claim"],
                         {"n": 2, "median_minutes": 17.5, "p90_minutes": 30.0})
        self.assertEqual(wait["to_first_posted_review"],
                         {"n": 2, "median_minutes": 20.0, "p90_minutes": 20.0})
        self.assertEqual(self.card(None)["wait"]["heads"], 4)

    def test_lapsed_reads_and_replaced_heads(self):
        self.assertEqual(self.card()["lapsed"],
                         {"task_states": {"done": 3, "open": 1, "withdrawn": 2},
                          "withdrawn_because_the_pr_moved_on": 1,
                          "heads_replaced_before_a_read": 1})
        self.assertEqual(self.card(None)["lapsed"]["heads_replaced_before_a_read"], 2)

    def test_cost_per_read_and_per_pr_from_the_ledger(self):
        cost = self.card()["cost"]
        self.assertEqual((cost["pool_reads"], cost["not_done"], cost["spent_usd"],
                          cost["usd_per_read"]), (3, 1, 6.0, 2.0))
        self.assertEqual((cost["prs_with_cost"], cost["usd_per_pr_mean"],
                          cost["usd_per_pr_median"]), (2, 3.0, 3.0))
        self.assertEqual(cost["by_model"], {"m1": {"reads": 2, "usd": 4.0, "usd_per_read": 2.0},
                                            "m2": {"reads": 1, "usd": 2.0, "usd_per_read": 2.0}})
        self.assertEqual(self.card(None)["cost"]["spent_usd"], 56.0)

    def test_replay_and_unknown_routes_leave_the_live_figures_and_real_routes_stay(self):
        rows = [{"day": "2026-12-06", "pr": 1, "model": "m1", "outcome": "done", "cost_usd": 4.0,
                 "route": "m60"},
                {"day": "2026-12-06", "pr": 4, "model": "m1", "outcome": "done", "cost_usd": 1.5,
                 "route": "m60"},
                {"day": "2026-12-06", "pr": 5, "model": "m3", "outcome": "done", "cost_usd": 0.5,
                 "route": "uncopied"},
                {"day": "2026-12-06", "pr": 6, "model": "m3", "outcome": "done", "cost_usd": 0.25,
                 "route": "merge_review"},
                {"day": "2026-12-06", "pr": 2, "model": "m4", "outcome": "done", "cost_usd": 0.75,
                 "route": "mystery"}]
        pool_budget.append(pool_budget.ledger_path(self.board, "demo"), rows)
        cost = self.card()["cost"]
        self.assertEqual((cost["pool_reads"], cost["spent_usd"], cost["prs_with_cost"]), (5, 6.75, 4))
        self.assertEqual(sorted(cost["by_model"]), ["m1", "m2", "m3"])
        self.assertEqual(cost["live_routes"], {"merge_review": {"reads": 1, "usd": 0.25},
                                               "uncopied": {"reads": 1, "usd": 0.5}})
        self.assertEqual(cost["routed"], {
            "reads": 3, "spent_usd": 6.25, "unknown_routes": ["mystery"],
            "by_route": {"m60": {"reads": 2, "usd": 5.5}, "mystery": {"reads": 1, "usd": 0.75}}})
        text = " | ".join(pr_scorecard.show(self.card()))
        self.assertIn("of which by route: merge_review 1 ($0.25), uncopied 1 ($0.50)", text)
        self.assertIn("not in the live figures above: 3 reads, $6.25: m60 2 ($5.50), mystery 1 ($0.75)",
                      text)
        self.assertIn("routes this scorecard does not know: mystery", text)

    def test_hand_checks_are_counted_not_matched_to_items(self):
        self.assertEqual(self.card()["hand_checks"], {"records": 1, "blockers_listed": 2})

    def test_the_screen_names_its_sources_and_what_it_cannot_derive(self):
        text = "\n".join(pr_scorecard.show(self.card()))
        for source in ("[board]", "[records]", "[pool ledger]", "[board, pr_skipped]"):
            self.assertIn(source, text)
        self.assertEqual(text.count("not derivable,"), len(pr_scorecard.NOT_DERIVABLE))
        self.assertIn("bugs escaped review", text)
        self.assertLessEqual(len(text.splitlines()), 24)

    def test_a_ref_that_could_not_be_fetched_is_named_on_the_screen(self):
        refresh = mock.patch.object(pr_scorecard.pr_escapes, "refresh", return_value="no route")
        found = mock.patch.object(pr_scorecard.pr_escapes, "candidates", return_value={})
        with refresh, found:
            text = " | ".join(pr_scorecard.show(self.card()))
        self.assertIn("origin/main not refreshed, the window may be stale: no route", text)

    def test_escape_candidates_say_why_they_are_missing_and_wait_for_labels(self):
        got = self.card()["escape_candidates"]
        self.assertEqual(got["ref"], "origin/main")
        self.assertIn("git log", got["error"])
        text = "\n".join(pr_scorecard.show(self.card()))
        self.assertIn("escape candidates not computed on origin/main", text)
        with mock.patch.object(pr_scorecard.pr_escapes, "candidates", return_value={1: ["a" * 40]}):
            labels = self.root / "labels.json"
            labels.write_text(json.dumps({"escaped": [{"pr": 1, "fix": "aaaaaaa"}]}), encoding="utf-8")
            card = pr_scorecard.scorecard(self.board, "demo", SINCE, "main", labels)
            plain = pr_scorecard.scorecard(self.board, "demo", SINCE, "main")
        self.assertEqual(card["escape_candidates"]["labels"]["escaped_pairs"], 1)
        self.assertNotIn("bugs_escaped_review", card["not_derivable"])
        self.assertIn("bugs_escaped_review", plain["not_derivable"])
        self.assertIsNone(plain["escape_candidates"]["labels"])
        self.assertEqual(plain["escape_candidates"]["candidate_fixes"], 1)
        self.assertIn("hand-labeled escapes 1 PR-fix pairs in 1 PRs", "\n".join(pr_scorecard.show(card)))

    def test_refusals_name_the_fix(self):
        with self.assertRaisesRegex(TaskError, "names no github repository"):
            self.card(project="bare")
        with self.assertRaisesRegex(TaskError, "YYYY-MM-DD"):
            pr_scorecard.parse_since("12/05")
        with open(pool_budget.ledger_path(self.board, "demo"), "a", encoding="utf-8") as f:
            f.write('{"day": "2026-12-05"}\n')
        with self.assertRaisesRegex(TaskError, "is not a ledger entry"):
            self.card()

    def test_the_command_prints_json_for_a_project(self):
        env = {"LLMORCH_RECORDS_DIR": str(self.root), "LLMORCH_PROJECTS_FILE": str(self.projects)}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            code = main(["pr-scorecard", "--project", "demo", "--since", "2026-12-01", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["posted_reviews"]["total"], 5)
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            code = main(["pr-scorecard", "--project", "demo", "--since", "soon"])
        self.assertEqual((code, "YYYY-MM-DD" in out.getvalue()), (1, True))


if __name__ == "__main__":
    unittest.main()
