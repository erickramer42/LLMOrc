"""Tests of the cost view's figures (ADR-0015) over a ledger, task records and the measured savings file."""

import clean_env  # noqa: F401  # isort: skip
import json
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import cost_view, pool_budget  # noqa: E402
from tasks.board import Board, TaskError  # noqa: E402

ADR_SECTIONS = TESTS.parent / "docs" / "decisions"
POOL = {"command": ["model-cli", "--model", "{model}"], "strong_model": "strong-1",
        "light_model": "light-1", "workers": "demo-pool-", "daily_usd": 10,
        "light_overflow_usd": 5}
NOW = datetime(2026, 12, 4, 18, 0, tzinfo=timezone.utc)


def read(day, cost, model="strong-1", side=None, outcome="done"):
    return {"day": day, "task_id": "t", "pr": 1, "worker": "demo-pool-abc123", "model": model,
            "side": side, "outcome": outcome, "cost_usd": cost}


def stamp(minutes_before_now):
    return (NOW - timedelta(minutes=minutes_before_now)).strftime(cost_view.STAMP)


def task(name, created, claim=None, state="done", expired=(), project="demo", finished=None):
    return name, {"task_id": name, "project": project, "state": state, "created_utc": stamp(created),
                  "attempts": [], **({"finished_utc": stamp(finished)} if finished else {}),
                  "claim": claim and {"worker": claim[0], "claimed_utc": stamp(claim[1])},
                  "claims": [{"worker": w, "claimed_utc": stamp(at), "expired_utc": stamp(at - 60)}
                             for w, at in expired]}


class CostViewTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "tasks").mkdir()
        projects = root / "projects.json"
        projects.write_text(json.dumps({"projects": {"demo": {"pool": POOL}}}), encoding="utf-8")
        self.board = Board(root / "tasks", projects)

    def ledger(self, *rows):
        pool_budget.append(pool_budget.ledger_path(self.board, "demo"), list(rows))

    def test_spend_per_day_splits_pair_sides_against_the_cap(self):
        self.ledger(read("2026-12-03", 9.0), read("2026-12-04", 6.0, side="A"),
                    read("2026-12-04", 5.5, model="light-1", side="B"),
                    read("2026-12-04", 1.0, model="light-1", side="B", outcome="error"),
                    read("2026-11-20", 99.0))
        view = cost_view.pool(self.board, "demo", NOW.astimezone().date(), 2)
        self.assertEqual(view["cap"], {"daily_usd": 10.0, "light_overflow_usd": 5.0,
                                       "pr_daily_usd": None})
        self.assertEqual([(d["day"], d["spent_usd"], d["reads"], d["by_side"], d["stage"])
                          for d in view["days"]],
                         [("2026-12-03", 9.0, 1, {"single": 9.0}, pool_budget.WARNING),
                          ("2026-12-04", 12.5, 3, {"A": 6.0, "B": 6.5}, pool_budget.LIGHT_ONLY)])
        self.assertEqual([(m["model"], m["side"], m["reads"], m["not_done"], m["usd_per_read"])
                          for m in view["by_model"]],
                         [("strong-1", "single", 1, 0, 9.0), ("light-1", "B", 2, 1, 3.25),
                          ("strong-1", "A", 1, 0, 6.0)])
        self.assertEqual((view["spent_usd"], view["reads"]), (21.5, 4))

    def test_the_side_routes_spend_shows_in_the_day_but_not_against_the_pools_cap(self):
        self.ledger(read("2026-12-04", 4.0), {**read("2026-12-04", 9.0, model="side-1"),
                                              "route": pool_budget.ROUTE})
        day = cost_view.pool(self.board, "demo", NOW.astimezone().date(), 1)["days"][0]
        self.assertEqual((day["spent_usd"], day["stage"]), (13.0, pool_budget.OPEN))
        self.assertNotIn("route_usd", day)

    def test_a_damaged_ledger_line_is_named_not_skipped(self):
        path = pool_budget.ledger_path(self.board, "demo")
        self.ledger(read("2026-12-04", 1.0))
        with open(path, "a", encoding="utf-8") as f:
            f.write('{"day": "2026-12-04"}\n')
        with self.assertRaisesRegex(TaskError, "line 2 is not a ledger entry"):
            cost_view.pool(self.board, "demo", NOW.astimezone().date(), 1)

    def test_time_to_first_claim_and_reads_by_worker_family(self):
        rows = [task("a", 30, ("demo-pool-aaaaaa", 20)),
                task("b", 100, ("stdio-2c60d0fd785d401f", 10), expired=[("demo-pool-bbbbbb", 90)]),
                task("c", 50, ("demo-sub-12", 46), state="withdrawn"),
                task("d", 40, None, state="open"),
                task("e", 20, ("stdio", 10), project="other"),
                task("f", 60 * 24 * 3, ("stdio", 10))]
        for name, record in rows:
            (self.board.dir / f"task_{name}.json").write_text(json.dumps(record), encoding="utf-8")
        view = cost_view.board_view(self.board, "demo", NOW - timedelta(days=1), NOW)
        self.assertEqual(view["reads_by_worker"],
                         [{"worker": "demo-pool", "done": 1, "failed": 0, "withdrawn": 0, "other": 0},
                          {"worker": "stdio", "done": 1, "failed": 0, "withdrawn": 0, "other": 0},
                          {"worker": "demo-sub", "done": 0, "failed": 0, "withdrawn": 1, "other": 0}])
        claim = view["time_to_claim"]
        self.assertEqual(claim["by_worker"]["demo-pool"], {"n": 2, "median_minutes": 10.0,
                                                          "p90_minutes": 10.0})
        self.assertEqual(claim["all"]["n"], 3)
        self.assertEqual(claim["open_now"], {"n": 1, "median_minutes": 40.0, "p90_minutes": 40.0})

    def write(self, *rows):
        for name, record in rows:
            (self.board.dir / f"task_{name}.json").write_text(json.dumps(record), encoding="utf-8")

    def test_free_reads_per_day_are_priced_at_the_pool_median_and_labeled_an_estimate(self):
        today = pool_budget.day_of(NOW)
        self.ledger(read(today, 2.0), read(today, 4.0), read(today, 10.0, outcome="error"))
        self.write(task("a", 300, ("demo-pool-aaaaaa", 200), finished=10),
                   task("b", 300, ("stdio-2c60d0fd785d401f", 200), finished=20),
                   task("c", 2000, ("stdio-0123456789abcdef", 1900), finished=1200),
                   task("d", 300, ("tribunal-1a2b3c4d5e6f7a8b", 200), finished=30),
                   task("e", 300, ("stdio", 200), state="failed", finished=40))
        got = cost_view.view(self.board, "demo", 2, NOW)

        def local(minutes):
            return (NOW - timedelta(minutes=minutes)).astimezone().date().isoformat()
        free = {}
        for minutes in (20, 1200, 30):
            free[local(minutes)] = free.get(local(minutes), 0) + 1
        saved = got["saved"]
        self.assertTrue(saved["estimate"])
        self.assertEqual(saved["basis"]["median_usd_per_done_pool_read"], 3.0)
        self.assertEqual(saved["basis"]["pool_reads_priced"], 2)
        self.assertIn("estimate", saved["basis"]["text"])
        self.assertEqual({r["day"]: r["free_reads"] for r in saved["per_day"] if r["free_reads"]}, free)
        self.assertEqual((saved["free_reads"], saved["total_usd"]), (3, 9.0))
        by_day = {r["day"]: r["by_family"] for r in got["board"]["reads_per_day"]}
        self.assertEqual(by_day[local(10)]["demo-pool"], 1)
        self.assertEqual(sum(n for fam in by_day.values() for f, n in fam.items() if f == "stdio"), 2)
        self.assertEqual(sum(n for fam in by_day.values() for f, n in fam.items() if f == "tribunal"), 1)
        self.assertEqual(len(got["board"]["reads_per_day"]), 2)

    def test_projects_name_the_first_pooled_one_as_the_default_and_a_missing_file_is_named(self):
        self.assertEqual(cost_view.projects(self.board),
                         {"projects": [{"name": "demo", "pool": True}], "default": "demo"})
        self.board.projects_file.write_text(json.dumps({"projects": {"b": {}, "a": {}}}), encoding="utf-8")
        self.assertEqual(cost_view.projects(self.board)["default"], "a")
        self.board.projects_file.write_text(json.dumps({"projects": {}}), encoding="utf-8")
        self.assertEqual(cost_view.projects(self.board), {"projects": [], "default": None})
        self.board.projects_file.unlink()
        with self.assertRaisesRegex(TaskError, "not a projects file"):
            cost_view.projects(self.board)

    def test_with_no_pool_read_in_the_window_nothing_is_priced(self):
        self.write(task("b", 300, ("stdio-2c60d0fd785d401f", 200), finished=20))
        saved = cost_view.view(self.board, "demo", 2, NOW)["saved"]
        self.assertEqual((saved["free_reads"], saved["total_usd"], saved["basis"]["pool_reads_priced"]),
                         (1, None, 0))
        self.assertTrue(all(r["saved_usd"] is None for r in saved["per_day"]))

    def test_worker_names_lose_their_per_read_and_per_session_suffix(self):
        for name, family in (("demo-pool-abc123", "demo-pool"), ("demo-sub-12", "demo-sub"),
                             ("stdio-2c60d0fd785d401f", "stdio"), ("stdio", "stdio"),
                             ("tribunal-1a2b3c4d5e6f7a8b", "tribunal"), ("lumo-stdio", "lumo-stdio")):
            with self.subTest(name=name):
                self.assertEqual(cost_view.worker_family(name), family)

    def test_sessions_read_the_folder_and_each_project_folder_under_it_and_no_deeper(self):
        def call(msg_id):
            return json.dumps({"type": "assistant", "timestamp": "2026-12-04T15:00:00Z",
                               "message": {"id": msg_id, "model": "m-1", "content": [],
                                           "usage": {"output_tokens": 1_000_000}}}) + "\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "proj" / "s2" / "nested").mkdir(parents=True)
            (root / "s1.jsonl").write_text(call("a"), encoding="utf-8")
            (root / "proj" / "s2.jsonl").write_text(call("b"), encoding="utf-8")
            (root / "proj" / "s2" / "nested" / "deeper.jsonl").write_text(call("c"), encoding="utf-8")
            (root / "prices.json").write_text(json.dumps({"prices": {"m-": {
                "input": 1.0, "output": 2.0, "cache_read": 0.1}}}), encoding="utf-8")
            view = cost_view.Sessions(root, root / "prices.json").view(2, NOW)
        self.assertEqual(view["transcripts"], 2)
        self.assertEqual(sorted((r["session"], r["project"], r["estimate_usd"])
                                for r in view["top_sessions"]),
                         [("s1", "", 2.0), ("s2", "proj", 2.0)])

    def test_each_measured_figure_is_in_its_adr_0002_section(self):
        text = "".join(p.read_text(encoding="utf-8") for p in sorted(ADR_SECTIONS.glob("measurements*.md")))
        for row in cost_view.savings():
            heading = f"## {row['measurement']}\n"
            self.assertIn(heading, text, row["measurement"])
            section = text.split(heading, 1)[1].split("\n## ", 1)[0]
            for value in (row["value"], row["against"]):
                if value is not None:
                    shown = f"{value:,}" if isinstance(value, int) else f"{value:g}"
                    self.assertRegex(section, rf"(?<![\d.,]){re.escape(shown)}(?![\d])",
                                     (row["measure"], value))


if __name__ == "__main__":
    unittest.main()
