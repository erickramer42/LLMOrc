"""The reader router (ADR-0128): its config, the pick rule, the table from stored records and git, the shadow note on a record and the command."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from argparse import Namespace
from datetime import date
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_pr_escapes  # noqa: E402
from agent_tools import router as router_cmd  # noqa: E402
from tasks import pr_review, pr_scorecard, router, router_data  # noqa: E402
from tasks.board import Board  # noqa: E402
from tasks.projects import ProjectError, load_project  # noqa: E402
from test_pr_review import PullTestCase  # noqa: E402
from test_worker_pool import POOL as WORKER_POOL  # noqa: E402
from test_worker_pool import STRONG  # noqa: E402

RULE = router.Rule(mode="shadow", min_reads=10, min_approvals=5)
OPUS, SONNET = "pool:opus", "pool:sonnet"


def cell(cls, reader, reads=20, approvals=10, blockers=0.3, escapes=0.2, usd=2.0):
    return {"class": cls, "reader": reader, "reads": reads, "approvals": approvals,
            "rates": {"valid_blockers_per_read": blockers, "escapes_per_approval": escapes,
                      "usd_per_read": usd}}


def table(*cells, grades=()):
    return {"cells": list(cells), "area_grades": list(grades)}


class RuleTests(unittest.TestCase):

    def test_the_default_rule_is_off_and_a_project_object_replaces_the_keys_it_names(self):
        self.assertEqual(router.merged(None), router.Rule())
        self.assertEqual(router.Rule().mode, "off")
        got = router.merged({"mode": "shadow", "min_reads": 5, "min_area_grade": "B"})
        self.assertEqual((got.mode, got.min_reads, got.min_approvals, got.min_area_grade),
                         ("shadow", 5, 10, "B"))

    def test_a_rule_that_cannot_decide_is_refused_with_why(self):
        cases = [("on", {"mode": "on"}, "waits on a registered measurement"),
                 ("mode", {"mode": "auto"}, "mode takes off or shadow"),
                 ("key", {"colour": 1}, "only"), ("shape", [], "takes an object"),
                 ("zero", {"min_reads": 0}, "whole number from 1"),
                 ("bool", {"min_approvals": True}, "whole number from 1"),
                 ("negative", {"escape_slack": -1}, "number from 0"),
                 ("text", {"min_saving_usd": "1"}, "number from 0"),
                 ("grade", {"min_area_grade": "E"}, "one of A, B, C, D")]
        for name, value, why in cases:
            with self.subTest(name), self.assertRaisesRegex(ValueError, why):
                router.merged(value)

    def test_a_project_entry_is_checked_when_the_project_loads(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "projects.json"
            for value, why in ((None, None), ({"mode": "shadow"}, None), ({"mode": "on"}, "project 'p': router")):
                entry = {"root": tmp, **({"router": value} if value else {})}
                path.write_text(json.dumps({"projects": {"p": entry}}), encoding="utf-8")
                if why:
                    with self.assertRaisesRegex(ProjectError, why):
                        load_project("p", path)
                else:
                    self.assertEqual(load_project("p", path).router is None, value is None)

    def test_a_reader_pattern_is_labeled_by_the_measured_kind_it_names(self):
        for pattern, pool, model, want in [
                ("demo-pool-*", "demo-pool-*", "m1", "pool:m1"), ("demo-pool-*", "demo-pool-*", None, None),
                ("stdio*", None, None, "lumo"), ("stdio", "demo-pool-*", None, "lumo"),
                ("tribunal-*", None, None, "tribunal"), ("any", None, None, None),
                ("none", "demo-pool-*", None, None), ("demo-sub-*+stdio", "demo-pool-*", "m1", None)]:
            with self.subTest(pattern=pattern):
                self.assertEqual(router.label_of(pattern, pool, model), want)


class PickTests(unittest.TestCase):

    def pick(self, tab, today=OPUS, cls="standard", paths=(), rule=RULE):
        return router.pick(tab, rule, cls, today, paths)

    def test_the_cheapest_cell_no_worse_than_todays_wins_and_says_what_it_saves(self):
        tab = table(cell("standard", OPUS, usd=3.0), cell("standard", SONNET, usd=1.0),
                    cell("standard", "lumo", usd=0.0))
        got = self.pick(tab)
        self.assertEqual((got["reader"], got["today"]), ("lumo", OPUS))
        self.assertIn("saves $3.00 a read in standard", got["why"])

    def test_each_reason_to_keep_todays_reader(self):
        good = cell("standard", SONNET, usd=1.0)
        cases = [
            ("no table", None, OPUS, "no table"),
            ("today unmeasured", table(good), None, "not a measured kind"),
            ("today's cell absent", table(good), OPUS, "too few reads"),
            ("today's reads short", table(cell("standard", OPUS, reads=9), good), OPUS, "too few reads"),
            ("today's approvals short", table(cell("standard", OPUS, approvals=4), good), OPUS, "too few reads"),
            ("candidate reads short", table(cell("standard", OPUS), cell("standard", SONNET, reads=9, usd=1.0)),
             OPUS, "no cheaper reader"),
            ("candidate approvals short",
             table(cell("standard", OPUS), cell("standard", SONNET, approvals=4, usd=1.0)), OPUS, "no cheaper reader"),
            ("saving short", table(cell("standard", OPUS), cell("standard", SONNET, usd=1.8)), OPUS,
             "no cheaper reader"),
            ("more escapes", table(cell("standard", OPUS), cell("standard", SONNET, escapes=0.23, usd=1.0)),
             OPUS, "no cheaper reader"),
            ("fewer blockers", table(cell("standard", OPUS), cell("standard", SONNET, blockers=0.24, usd=1.0)),
             OPUS, "no cheaper reader"),
            ("other class", table(cell("standard", OPUS), cell("small", SONNET, usd=1.0)), OPUS, "no cheaper reader")]
        for name, tab, today, why in cases:
            with self.subTest(name):
                got = self.pick(tab, today)
                self.assertEqual(got["reader"], today)
                self.assertIn(why, got["why"])

    def test_the_slack_edges_are_inclusive(self):
        tab = table(cell("standard", OPUS), cell("standard", SONNET, escapes=0.22, blockers=0.25, usd=1.75))
        self.assertEqual(self.pick(tab)["reader"], SONNET)

    def test_ties_go_to_more_blockers_then_fewer_escapes_then_the_name(self):
        base = cell("standard", OPUS, usd=3.0)
        a, b = cell("standard", "pool:a", usd=1.0), cell("standard", "pool:b", usd=1.0)
        self.assertEqual(self.pick(table(base, a, {**b, "rates": {**b["rates"], "valid_blockers_per_read": 0.4}}))["reader"], "pool:b")
        self.assertEqual(self.pick(table(base, a, {**b, "rates": {**b["rates"], "escapes_per_approval": 0.1}}))["reader"], "pool:b")
        self.assertEqual(self.pick(table(base, b, a))["reader"], "pool:a")

    def test_a_touched_area_graded_worse_than_the_floor_keeps_todays_reader(self):
        grades = [{"area": "core", "grade": "D", "prefixes": ["core/"]},
                  {"area": "docs", "grade": "C", "prefixes": ["docs/"]},
                  {"area": "(root)", "grade": "D", "prefixes": ["(root)"]}]
        tab = table(cell("standard", OPUS), cell("standard", SONNET, usd=1.0), grades=grades)
        for paths, want in [(["core/a.cpp", "app/b.qml"], OPUS), (["docs/x.md"], SONNET), (["app/b.qml"], SONNET),
                            (["README.md"], OPUS)]:
            with self.subTest(paths=paths):
                self.assertEqual(self.pick(tab, paths=paths)["reader"], want)
        self.assertIn("area core is graded D", self.pick(tab, paths=["core/a.cpp"])["why"])

    def test_a_shadow_note_carries_the_mode_beside_the_pick(self):
        got = router.shadow(None, RULE, "standard", OPUS, [])
        self.assertEqual(got, {"mode": "shadow", "reader": OPUS, "today": OPUS, "why": "no table"})

    def test_a_table_file_is_read_only_when_it_is_a_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = router.table_path(Path(tmp), "demo")
            self.assertIsNone(router.load_table(path))
            path.parent.mkdir()
            for text, ok in (("not json", False), ("[]", False), ('{"cells": 1}', False), ('{"cells": []}', True)):
                path.write_text(text, encoding="utf-8")
                self.assertEqual(router.load_table(path) is not None, ok, text)


POOL = {**WORKER_POOL, "workers": "demo-pool-"}
H1, H2, H3, H4 = ("a" * 12 + "0" * 28, "b" * 12 + "0" * 28, "c" * 12 + "0" * 28, "d" * 12 + "0" * 28)
BLOCKER = {"finding": 0, "severity": "blocker", "file": "core/a.txt", "quote": "q0", "claim": "c"}


def task(name, pr, head, worker):
    return {"task_id": name, "project": "demo", "caller": f"pr-{pr}", "commit": head, "state": "done",
            "created_utc": "2026-12-02T10:00:00Z", "result": {"blockers": [BLOCKER]},
            "claim": {"worker": worker, "claimed_utc": "2026-12-02T10:05:00Z"}}


def record(pr, head, name, event, posted, cls="standard", read="full", **more):
    return {"repo": "o/demo", "pr": pr, "head": head, "task_id": name, "round": 1, "read": read,
            "review": {"event": event, "id": f"{name}-{event}", "posted_utc": posted},
            "route": {"class": cls, "reader": "demo-pool-*", "model": "m1"}, "standing": [], **more}


class DataTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.work = self.root / "repo"
        self.work.mkdir()
        self.repo = test_pr_escapes.Repo(self.work)
        self.repo.commit("chore: seed", **{"seed.txt": "s\n"})
        (self.work / "core").mkdir()
        self.repo.commit("feat(core): add core (#1)", **{"core/a.txt": "a1\na2\na3\n"})
        self.repo.commit("fix(core): repair a2", **{"core/a.txt": "a1\nA2\na3\n"})
        self.repo.commit("feat(core): add b (#2)", **{"core/b.txt": "b1\n"})
        (self.root / "tasks").mkdir()
        (self.root / "pr_reviews").mkdir()
        (self.root / "worker_pool").mkdir()
        self.projects = self.root / "projects.json"
        self.projects.write_text(json.dumps({"projects": {"demo": {
            "root": str(self.work), "github": "o/demo", "pool": POOL}}}), encoding="utf-8")
        self.board = Board(self.root / "tasks", self.projects)
        tasks = [task("t1", 1, H1, "demo-pool-aa"), task("t2", 1, H2, "demo-pool-bb"),
                 task("t3", 2, H3, "stdio-x"), task("t4", 3, H4, "demo-sub-1")]
        recs = [record(1, H1, "t1", "REQUEST_CHANGES", "2026-12-02T10:30:00Z", standing=[BLOCKER]),
                record(1, H2, "t2", "APPROVE", "2026-12-03T10:30:00Z", read="delta", earlier_findings=[BLOCKER]),
                record(2, H3, "t3", "APPROVE", "2026-12-03T11:30:00Z", cls="small"),
                record(3, H4, "t4", "APPROVE", "2026-12-03T12:30:00Z")]
        for t in tasks:
            (self.board.dir / f"task_{t['task_id']}.json").write_text(json.dumps(t), encoding="utf-8")
        for r in recs:
            self.write(r)
        ledger = [{"day": "2026-12-02", "task_id": "t1", "model": "m1", "outcome": "done", "cost_usd": 3.0},
                  {"day": "2026-12-03", "task_id": "t2", "model": "m1", "outcome": "done", "cost_usd": 1.0},
                  {"day": "2026-12-03", "task_id": "t2", "model": "m1", "outcome": "error", "cost_usd": 0.5},
                  {"day": "2026-12-03", "task_id": "t1", "model": "m2", "outcome": "error", "cost_usd": 0.0},
                  {"day": "2026-12-03", "task_id": "t4", "model": "m1", "outcome": "done", "cost_usd": 9.0}]
        pool_budget_path = self.root / "worker_pool" / "demo.costs.jsonl"
        pool_budget_path.write_text("".join(json.dumps(r) + "\n" for r in ledger), encoding="utf-8")

    def write(self, rec):
        (self.root / "pr_reviews" / f"o__demo_pr{rec['pr']}_{rec['head'][:12]}.json").write_text(
            json.dumps(rec), encoding="utf-8")

    def collect(self, since=None):
        return router_data.collect(self.board, "demo", since, "main", fetch=False)

    def cells(self, report):
        return {(c["class"], c["reader"]): c for c in report["cells"]}

    def test_each_read_lands_in_the_cell_of_its_class_and_reader(self):
        cells = self.cells(self.collect())
        self.assertEqual(set(cells), {("standard", "pool:m1"), ("small", "lumo")})
        pool = cells[("standard", "pool:m1")]
        self.assertEqual((pool["reads"], pool["usd"], pool["approvals"], pool["escape_candidates"]),
                         (2, 4.5, 1, 1))
        self.assertEqual(pool["blockers"], {"stored": 1, "refuted_by_hand": 0, "valid": 1})
        self.assertEqual(pool["rates"], {"valid_blockers_per_read": 0.5, "escapes_per_approval": 1.0,
                                         "usd_per_read": 2.25})
        lumo = cells[("small", "lumo")]
        self.assertEqual((lumo["reads"], lumo["usd"], lumo["approvals"], lumo["escape_candidates"]), (1, 0.0, 1, 0))
        self.assertEqual(pool["trace"]["escapes"][0]["paths"], ["core/a.txt"])
        self.assertEqual(pool["trace"]["blockers"][0]["record"], "o__demo_pr1_aaaaaaaaaaaa.json")

    def test_a_blocker_counts_for_the_read_that_first_listed_it_not_the_one_that_dropped_it(self):
        cells = self.cells(self.collect())
        self.assertEqual(cells[("standard", "pool:m1")]["blockers"]["stored"], 1)
        rows, _ = pr_scorecard.walked([json.loads(p.read_text(encoding="utf-8"))
                                       for p in sorted((self.root / "pr_reviews").glob("o__demo_pr1_*"))],
                                      pr_scorecard.board_tasks(self.board, "demo"))
        self.assertEqual((rows[0]["found_by"], rows[0]["task_id"], rows[0]["state"], rows[0]["quote"]),
                         ("t1", "t2", "dropped_at_later_head", "q0"))

    def test_a_blocker_first_seen_in_a_refutation_is_credited_to_that_read(self):
        rec = record(4, H4, "t9", "APPROVE", "2026-12-03T13:30:00Z")
        rec["review"]["refuted"] = [{"finding": 0, "how": "x", "item": BLOCKER}]
        rows, _ = pr_scorecard.walked([rec], [])
        self.assertEqual((rows[0]["found_by"], rows[0]["state"]), ("t9", "refuted_by_hand"))

    def test_a_blocker_refuted_by_hand_is_stored_but_not_valid(self):
        rec = json.loads((self.root / "pr_reviews" / f"o__demo_pr1_{H2[:12]}.json").read_text(encoding="utf-8"))
        rec["review"]["refuted"] = [{"finding": 0, "how": "x", "item": BLOCKER}]
        self.write(rec)
        got = self.cells(self.collect())[("standard", "pool:m1")]
        self.assertEqual(got["blockers"], {"stored": 1, "refuted_by_hand": 1, "valid": 0})

    def test_what_is_not_a_read_by_a_measured_reader_is_left_out(self):
        carry = record(2, H3, "t3", "APPROVE", "2026-12-03T11:30:00Z", cls="small")
        del carry["read"]
        self.write(carry)
        cells = self.cells(self.collect())
        self.assertNotIn(("small", "lumo"), cells)
        self.assertEqual(cells[("standard", "pool:m1")]["reads"], 2)
        (self.root / "worker_pool" / "demo.costs.jsonl").write_text("", encoding="utf-8")
        self.assertEqual(self.collect()["cells"], [])

    def test_the_window_leaves_out_reads_posted_before_it(self):
        self.assertEqual(self.cells(self.collect(date(2026, 12, 3))).get(("standard", "pool:m1"), {}).get("reads"), 1)
        self.assertEqual(self.collect(date(2026, 12, 10))["cells"], [])

    def test_the_written_table_drops_the_trace_and_a_pick_reads_it(self):
        report = self.collect()
        report["area_grades"] = []
        path = router_data.write(report, router.table_path(self.root, "demo"))
        stored = router.load_table(path)
        self.assertTrue(all("trace" not in c for c in stored["cells"]))
        self.assertEqual(router.pick(stored, RULE, "standard", "pool:m1", [])["why"],
                         "today's reader has too few reads or approvals in this class")

    def test_area_grades_carry_the_prefixes_of_each_graded_area(self):
        path = self.root / "grades.json"
        rows = [{"area": "core", "grade": "D"}, {"area": "(root)", "grade": "C"}, {"area": "docs", "grade": "n/a"},
                {"area": "other", "grade": "B"}]
        path.write_text(json.dumps({"areas": rows}), encoding="utf-8")
        self.assertEqual(router_data.area_grades(path, ()),
                         [{"area": "core", "grade": "D", "prefixes": ["core/"]},
                          {"area": "(root)", "grade": "C", "prefixes": ["(root)"]},
                          {"area": "other", "grade": "B", "prefixes": ["other/"]}])
        self.assertEqual(router_data.area_grades(path, (("core", ("core/", "lib/")),)),
                         [{"area": "core", "grade": "D", "prefixes": ["core/", "lib/"]}])
        self.assertEqual(router_data.area_grades(self.root / "none.json", ()), [])

    def test_the_command_prints_the_table_picks_and_explanations_and_writes_the_file(self):
        env = {"LLMORCH_PROJECTS_FILE": str(self.projects), "LLMORCH_RECORDS_DIR": str(self.root)}
        args = dict(project="demo", since=None, ref="main", grades=str(self.root / "g.json"), explain=None,
                    write=None, no_fetch=True, json=False)

        def run(**more):
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = router_cmd.main(Namespace(**{**args, **more}))
            return code, out.getvalue(), err.getvalue()

        code, out, _ = run()
        self.assertEqual(code, 0)
        self.assertIn("standard  pool:m1", out)
        self.assertIn("-> pool:m1", out)
        code, out, _ = run(explain="standard")
        self.assertIn("reads (2): o__demo_pr1_aaaaaaaaaaaa.json", out)
        self.assertIn("#1  ", out)
        self.assertEqual(run(explain="huge")[0], 2)
        code, out, err = run(write="", json=True)
        self.assertEqual(code, 0)
        self.assertIn("wrote", err)
        self.assertTrue(router.table_path(self.root, "demo").is_file())
        self.assertEqual(json.loads(out)["project"], "demo")
        self.assertEqual(run(project="nope")[0], 2)


class ShadowRecordTests(PullTestCase):

    def route(self):
        route = pr_review.submit(self.board, "demo", 5, self.gh)["route"]
        pr_review.record_path(self.board, "owner/demo", 5, self.head).unlink()
        return route

    def table(self, text):
        path = router.table_path(self.board.dir.parent, "demo")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_a_project_with_no_router_or_one_off_carries_no_note(self):
        self.configure(pool=WORKER_POOL)
        self.assertNotIn("router", self.route())
        self.configure(pool=WORKER_POOL, router={"mode": "off"})
        self.assertNotIn("router", self.route())

    def test_shadow_records_the_pick_beside_an_unchanged_choice(self):
        self.configure(pool=WORKER_POOL)
        fixed = self.route()
        self.configure(pool=WORKER_POOL, router={"mode": "shadow", "min_reads": 1, "min_approvals": 1,
                                                 "min_saving_usd": 0})
        self.assertEqual(self.route()["router"], {"mode": "shadow", "reader": f"pool:{STRONG}",
                                                  "today": f"pool:{STRONG}", "why": "no table"})
        self.table(json.dumps({"cells": [cell("small", f"pool:{STRONG}", reads=1, approvals=1, usd=2.0),
                                         cell("small", "lumo", reads=1, approvals=1, usd=0.0)],
                               "area_grades": []}))
        got = self.route()
        self.assertEqual({k: v for k, v in got.items() if k != "router"}, fixed)
        self.assertEqual((got["router"]["reader"], got["router"]["today"]), ("lumo", f"pool:{STRONG}"))

    def test_a_table_that_cannot_be_read_gives_a_note_and_never_stops_the_record(self):
        self.configure(pool=WORKER_POOL, router={"mode": "shadow"})
        self.table(json.dumps({"cells": [{"class": "small", "reader": f"pool:{STRONG}"}]}))
        self.assertEqual(self.route()["router"]["why"], "table unreadable")


if __name__ == "__main__":
    unittest.main()
