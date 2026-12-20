"""agent_tools grades: the thresholds, the per-area figures from records and git, and the written rows (ADR-0126)."""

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
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import test_pr_escapes  # noqa: E402
from agent_tools import grades, grades_data  # noqa: E402
from tasks.board import Board  # noqa: E402
from tasks.projects import load_project  # noqa: E402

POOL = {"command": ["model-cli", "--model", "{model}"], "strong_model": "m1", "light_model": "m2",
        "workers": "demo-pool-", "daily_usd": 10, "light_overflow_usd": 5}
BOUNDS = {"valid_blockers_per_100_commits": [2, 5, 10], "escapes_per_100_commits": [1, 3, 6],
          "reverts_per_100_commits": [1, 3, 6], "churn_lines": [100, 200, 300]}
CONFIG = {"window_days": 30, "min_commits": 2, "metrics": BOUNDS, "areas": {}}
SINCE = date(2026, 11, 30)
H1, H2 = "a" * 40, "b" * 40


def item(file, quote, finding=0):
    return {"finding": finding, "severity": "blocker", "file": file, "quote": quote, "claim": "c"}


def task(name, head, result=None):
    return {"task_id": name, "project": "demo", "caller": "pr-1", "commit": H1 if name == "t1" else H2,
            "state": "done", "created_utc": "2026-12-02T10:00:00Z", "result": result or {},
            "claim": {"worker": "demo-pool-aa", "claimed_utc": "2026-12-02T10:05:00Z"}}


def record(head, task_id, event, posted, rid, **more):
    return {"repo": "o/demo", "pr": 1, "head": head, "task_id": task_id, "round": 1, "read": "full",
            "review": {"event": event, "id": rid, "posted_utc": posted}, **more}


def facts(commits=(), blockers=None, escapes=None):
    return {"commits": list(commits), "blockers": blockers or {}, "escapes": escapes or {}}


def commit(lines, revert=False):
    return {"sha": "f" * 40, "subject": "s", "lines": lines, "revert": revert}


def cfg():
    return grades.Config(30, 2, {k: tuple(v) for k, v in BOUNDS.items()}, ())


class ConfigTests(unittest.TestCase):

    def load(self, **changes):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "g.json"
            path.write_text(json.dumps({**CONFIG, **changes}), encoding="utf-8")
            return grades.load_config(path)

    def test_the_shipped_config_loads(self):
        config = grades.load_config()
        self.assertEqual(set(config.bounds), set(grades.METRICS))

    def test_a_config_that_cannot_grade_is_refused_with_why(self):
        bad = [({"window_days": 0}, "window_days"), ({"min_commits": True}, "min_commits"),
               ({"metrics": {"churn_lines": [1, 2, 3]}}, "exactly"),
               ({"metrics": {**BOUNDS, "churn_lines": [3, 2, 1]}}, "smallest first"),
               ({"metrics": {**BOUNDS, "churn_lines": [1, 2]}}, "3 numbers"),
               ({"areas": {"core": "core/"}}, "list of path prefixes"), ({"extra": 1}, "takes")]
        for changes, word in bad:
            with self.subTest(changes=changes), self.assertRaises(grades.GradesError) as ctx:
                self.load(**changes)
            self.assertIn(word, str(ctx.exception))

    def test_areas_come_from_the_config_as_ordered_prefixes(self):
        self.assertEqual(self.load(areas={"core": ["core/"], "ui": ["app/", "web/"]}).areas,
                         (("core", ("core/",)), ("ui", ("app/", "web/"))))


class GradeTests(unittest.TestCase):

    def test_a_letter_is_the_best_whose_bound_the_value_does_not_pass(self):
        for value, want in [(0, "A"), (2, "A"), (2.01, "B"), (5, "B"), (5.5, "C"), (10, "C"), (10.1, "D")]:
            with self.subTest(value=value):
                self.assertEqual(grades.letter(value, (2, 5, 10)), want)

    def test_an_area_takes_its_worst_letter_and_each_rate_is_per_100_commits(self):
        log = [commit({"core": 10}), commit({"core": 20}), commit({"core": 20}, revert=True),
               commit({"core": 5})]
        blockers = {"core": [{"state": "dropped_at_later_head"}, {"state": "refuted_by_hand"},
                             {"state": "still_open"}]}
        got = grades.row("core", facts(log, blockers, {"core": [{"pr": 1}]}), cfg())
        self.assertEqual(got["commits"], 4)
        self.assertEqual(got["churn_lines"], 55)
        self.assertEqual(got["blockers"], {"stored": 3, "refuted_by_hand": 1, "dropped_at_later_head": 1,
                                           "still_open": 1, "valid": 2})
        self.assertEqual(got["rates"], {"valid_blockers_per_100_commits": 50.0, "escapes_per_100_commits": 25.0,
                                        "reverts_per_100_commits": 25.0})
        self.assertEqual(got["letters"], {"valid_blockers_per_100_commits": "D", "escapes_per_100_commits": "D",
                                          "reverts_per_100_commits": "D", "churn_lines": "A"})
        self.assertEqual(got["grade"], "D")

    def test_churn_alone_can_be_the_worst_letter(self):
        got = grades.row("core", facts([commit({"core": 150}), commit({"core": 100})]), cfg())
        self.assertEqual((got["letters"]["churn_lines"], got["grade"]), ("C", "C"))

    def test_an_area_under_min_commits_is_not_graded_and_says_why(self):
        got = grades.row("core", facts([commit({"core": 1})], {"core": [{"state": "still_open"}]}), cfg())
        self.assertEqual((got["grade"], got["letters"], got["blockers"]["valid"]), ("n/a", {}, 1))
        self.assertIn("1 commits, fewer than min_commits 2", got["why_not_graded"])

    def test_a_commit_counts_in_every_area_it_touches_and_only_those(self):
        log = [commit({"core": 3, "docs": 4}), commit({"docs": 1})]
        self.assertEqual([grades.row(a, facts(log), cfg())["commits"] for a in ("core", "docs", "app")], [1, 2, 0])

    def test_the_area_of_a_path_is_the_first_named_prefix_else_top_folder_or_root(self):
        named = (("ui", ("app/", "web/")), ("core", ("core/",)))
        for path, areas, want in [("web/x.js", named, "ui"), ("core/a/b.cpp", named, "core"),
                                  ("README.md", named, "other"), ("core/a/b.cpp", (), "core"),
                                  ("README.md", (), "(root)")]:
            with self.subTest(path=path, areas=bool(areas)):
                self.assertEqual(grades_data.area_of(path, areas), want)


class DataTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.work = self.root / "repo"
        self.work.mkdir()
        self.repo = test_pr_escapes.Repo(self.work)
        with mock.patch.dict(test_pr_escapes.IDENT, {"GIT_AUTHOR_DATE": "2026-11-01T00:00:00Z",
                                                     "GIT_COMMITTER_DATE": "2026-11-01T00:00:00Z"}):
            self.repo.commit("chore: seed", **{"seed.txt": "s\n"})
        (self.work / "core").mkdir()
        (self.work / "docs").mkdir()
        self.repo.commit("feat(core): add core (#1)", **{"core/a.txt": "a1\na2\na3\n", "docs/d.md": "d1\nd2\n"})
        self.fix = self.repo.commit("fix(core): repair a2", **{"core/a.txt": "a1\nA2\na3\n"})
        self.repo.commit("docs: restate d2", **{"docs/d.md": "d1\nD2\n"})
        self.repo.commit('Revert "docs: restate d2"', **{"docs/d.md": "d1\nd2\n"})
        (self.root / "tasks").mkdir()
        (self.root / "pr_reviews").mkdir()
        self.projects = self.root / "projects.json"
        self.projects.write_text(json.dumps({"projects": {"demo": {
            "root": str(self.work), "github": "o/demo", "pool": POOL}}}), encoding="utf-8")
        self.board = Board(self.root / "tasks", self.projects)
        blockers = [item("core/a.txt", "q0", 0), item("docs/d.md", "q1", 1)]
        for t in (task("t1", H1, {"blockers": blockers}), task("t2", H2)):
            (self.board.dir / f"task_{t['task_id']}.json").write_text(json.dumps(t), encoding="utf-8")
        recs = [record(H1, "t1", "REQUEST_CHANGES", "2026-12-02T10:30:00Z", 1, standing=blockers),
                record(H2, "t2", "APPROVE", "2026-12-03T10:30:00Z", 2, standing=[])]
        recs[1]["review"]["refuted"] = [{"finding": 1, "how": "x", "item": blockers[1]}]
        for r in recs:
            (self.root / "pr_reviews" / f"o__demo_pr1_{r['head'][:12]}.json").write_text(
                json.dumps(r), encoding="utf-8")
        self.config = grades.Config(30, 2, {k: tuple(v) for k, v in BOUNDS.items()}, ())

    def build(self, areas=()):
        config = self.config if not areas else grades.Config(30, 2, self.config.bounds, areas)
        return grades.build(self.board, load_project("demo", self.projects), SINCE, "main", config, fetch=False)

    def rows(self, report):
        return {r["area"]: r for r in report["areas"]}

    def test_each_figure_lands_in_its_area_and_the_window_leaves_older_commits_out(self):
        report = self.build()
        rows = self.rows(report)
        self.assertEqual(list(rows), ["core", "docs"])
        core, docs = rows["core"], rows["docs"]
        self.assertEqual((core["commits"], core["churn_lines"], core["reverts"], core["escape_candidates"]),
                         (2, 5, 0, 1))
        self.assertEqual(core["blockers"], {"stored": 1, "refuted_by_hand": 0, "dropped_at_later_head": 1,
                                            "still_open": 0, "valid": 1})
        self.assertEqual((docs["commits"], docs["churn_lines"], docs["reverts"], docs["escape_candidates"]),
                         (3, 6, 1, 0))
        self.assertEqual(docs["blockers"], {"stored": 1, "refuted_by_hand": 1, "dropped_at_later_head": 0,
                                            "still_open": 0, "valid": 0})
        self.assertEqual((core["grade"], docs["grade"]), ("D", "D"))

    def test_named_areas_replace_the_top_folders_and_leave_unmatched_paths_in_other(self):
        rows = self.rows(self.build((("engine", ("core/",)),)))
        self.assertEqual(list(rows), ["engine", "other"])
        self.assertEqual((rows["engine"]["commits"], rows["other"]["commits"]), (2, 3))

    def test_a_window_after_every_review_holds_no_blockers_and_no_candidates(self):
        report = grades.build(self.board, load_project("demo", self.projects), date(2026, 12, 10), "main",
                              self.config, fetch=False)
        self.assertEqual(sum(r["blockers"]["stored"] + r["escape_candidates"] for r in report["areas"]), 0)

    def test_explain_lists_the_record_the_fix_and_the_commits_behind_the_numbers(self):
        text = "\n".join(grades.explain(self.build(), "core"))
        self.assertIn("core: grade D", text)
        self.assertIn("o__demo_pr1_" + H2[:12] + ".json  #1  core/a.txt  dropped_at_later_head", text)
        self.assertIn(f"{self.fix[:12]}  #1  core/a.txt", text)
        self.assertIn("fix(core): repair a2", text)
        self.assertIn("valid_blockers_per_100_commits 50.0 -> D (bounds [2, 5, 10])", text)
        thin = grades.build(self.board, load_project("demo", self.projects), SINCE, "main",
                            grades.Config(30, 10, self.config.bounds, ()), fetch=False)
        self.assertEqual(grades.explain(thin, "core")[0], "core: grade n/a (2 commits, fewer than min_commits 10)")
        with self.assertRaises(grades.GradesError):
            grades.explain(self.build(), "nowhere")

    def test_the_written_rows_leave_out_the_trace_and_replace_the_file_whole(self):
        path = self.root / "out" / "demo.json"
        grades.write(self.build(), path)
        grades.write(self.build(), path)
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertNotIn("trace", saved)
        self.assertEqual([r["area"] for r in saved["areas"]], ["core", "docs"])
        self.assertEqual(saved["thresholds"]["churn_lines"], [100, 200, 300])
        self.assertEqual(os.listdir(path.parent), ["demo.json"])

    def test_the_command_exits_2_on_an_unknown_area_and_prints_json_rows_otherwise(self):
        args = dict(project="demo", config=None, since=SINCE.isoformat(), ref="main", explain=None,
                    write=None, json=True, no_fetch=True)
        env = {"LLMORCH_PROJECTS_FILE": str(self.projects), "LLMORCH_RECORDS_DIR": str(self.root)}
        with mock.patch.dict(os.environ, env):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(grades.main(SimpleNamespace(**args)), 0)
                self.assertEqual([r["area"] for r in json.loads(out.getvalue())["areas"]], ["core", "docs"])
                self.assertEqual(grades.main(SimpleNamespace(**{**args, "explain": "nowhere"})), 2)
            self.assertIn("no area 'nowhere'", err.getvalue())


if __name__ == "__main__":
    unittest.main()
