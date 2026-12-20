"""The diff class of a change (ADR-0112): the rules from config, the moves share, and the route every pr-review record carries."""

import clean_env  # noqa: F401  # isort: skip
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import kinds, pr_moves, pr_review, pr_route, route_rules  # noqa: E402
from tasks.projects import Project, ProjectError, load_project  # noqa: E402
from test_pr_review import PullTestCase  # noqa: E402
from test_worker_pool import LIGHT, POOL, STRONG  # noqa: E402

_spec = importlib.util.spec_from_file_location("route_backfill", TESTS.parent / "scripts" / "route_backfill.py")
route_backfill = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(route_backfill)
F = route_rules.Facts


def facts(paths=("core/a.cpp",), lines=30, files=1, share=0.0, labels=()):
    return F(tuple(paths), lines, files, share, tuple(labels))


class ClassTests(unittest.TestCase):

    def test_each_default_class_takes_the_change_its_rule_names(self):
        rule = route_rules.default()
        cases = [
            ("labeled", facts(labels=["safety"])),
            ("labeled", facts(labels=["abi", "x"], lines=3000, share=0.9)),
            ("moved", facts(lines=900, files=6, share=0.5)),
            ("moved", facts(lines=100, share=0.8)),
            ("docs", facts(paths=["README.md", "docs/a.rst"], lines=2000)),
            ("large", facts(lines=800)),
            ("large", facts(paths=["core/a.cpp", "README.md"], lines=2000, share=0.49)),
            ("small", facts(lines=60)),
            ("small", facts(paths=["CMakeLists.txt"], lines=1, share=None)),
            ("standard", facts(lines=61)),
            ("standard", facts(lines=799, files=12)),
            ("standard", facts(paths=["README.md", "core/a.cpp"], lines=400, share=None)),
            ("standard", facts(lines=99, share=0.9)),
        ]
        for want, got in cases:
            with self.subTest(want=want, got=got):
                self.assertEqual(route_rules.classify(rule, got), want)

    def test_a_language_is_the_first_whose_ending_matches_the_path_in_any_case(self):
        rule = route_rules.default()
        got = {p: route_rules.language_of(rule, p) for p in (
            "CMakeLists.txt", "docs/NOTES.TXT", "requirements.txt", "core/a.CPP", "core/a.h",
            "tools/x.py", "app/Main.qml", "app/a.json", "LICENSE")}
        self.assertEqual(got, {"CMakeLists.txt": "build", "docs/NOTES.TXT": "docs",
                               "requirements.txt": "build", "core/a.CPP": "native",
                               "core/a.h": "native", "tools/x.py": "script",
                               "app/Main.qml": "ui", "app/a.json": "data", "LICENSE": "other"})

    def test_a_project_rule_replaces_the_sections_it_names_and_keeps_the_rest(self):
        rule = route_rules.merged({
            "areas": {"core": ["core/", "bridge/"], "app": ["app/"]},
            "classes": [
                {"name": "core-native", "areas": ["core"], "languages": ["native"],
                 "min_lines": 10},
                {"name": "ui-only", "only_languages": ["ui"], "areas": ["app"]},
                {"name": "quiet", "max_moves_share": 0.1, "min_files": 2},
                {"name": "rest"}]})
        cases = [
            ("core-native", facts(paths=["bridge/x.cpp"], lines=10)),
            ("rest", facts(paths=["bridge/x.cpp"], lines=9)),
            ("rest", facts(paths=["app/a.cpp"], lines=500)),
            ("ui-only", facts(paths=["app/Main.qml", "app/b.qml"], lines=500)),
            ("rest", facts(paths=["app/Main.qml", "core/x.py"], lines=500)),
            ("quiet", facts(paths=["lib/a.py", "lib/b.py"], files=2, share=0.1)),
            ("rest", facts(paths=["lib/a.py", "lib/b.py"], files=2, share=None)),
            ("rest", facts(paths=["lib/a.py"], files=1, share=0.0)),
        ]
        for want, got in cases:
            with self.subTest(want=want, got=got):
                self.assertEqual(route_rules.classify(rule, got), want)
        self.assertEqual(rule.languages, route_rules.default().languages)

    def test_a_rule_that_cannot_classify_every_change_is_refused(self):
        languages = {"x": [".x"]}
        for name, value, why in (
                ("no classes", {"classes": []}, "non-empty"),
                ("last class has a condition", {"classes": [{"name": "a", "min_lines": 1}]},
                 "takes every change"),
                ("duplicate", {"classes": [{"name": "a", "min_lines": 1}, {"name": "a"}]},
                 "appears once"),
                ("unknown key", {"classes": [{"name": "a", "colour": 1}, {"name": "b"}]},
                 "not colour"),
                ("unknown language", {"classes": [{"name": "a", "languages": ["go"]}, {"name": "b"}],
                                      "languages": languages}, "names go"),
                ("unknown area", {"classes": [{"name": "a", "areas": ["core"]}, {"name": "b"}]},
                 "names core"),
                ("bad count", {"classes": [{"name": "a", "min_lines": -1}, {"name": "b"}]},
                 "whole number"),
                ("bool count", {"classes": [{"name": "a", "max_files": True}, {"name": "b"}]},
                 "whole number"),
                ("bad share", {"classes": [{"name": "a", "min_moves_share": 1.5}, {"name": "b"}]},
                 "0 to 1"),
                ("bad section", {"colours": {}}, "route takes"),
                ("bad list", {"areas": {"core": "core/"}}, "list of non-empty strings")):
            with self.subTest(name), self.assertRaisesRegex(ValueError, why):
                route_rules.merged(value)

    def test_a_project_entry_is_checked_when_the_project_loads(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "projects.json"
            for route, why in ((None, None), ({"areas": {"core": ["core/"]}}, None),
                               ({"classes": [{"name": "a", "min_lines": 1}]}, "project 'p': route")):
                entry = {"root": tmp, **({"route": route} if route else {})}
                path.write_text(json.dumps({"projects": {"p": entry}}), encoding="utf-8")
                if why:
                    with self.assertRaisesRegex(ProjectError, why):
                        load_project("p", path)
                else:
                    got = load_project("p", path).route
                    self.assertEqual(got is None, route is None)


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c",
                           "user.email=t@example.invalid", "-c", "core.autocrlf=false", *args],
                          capture_output=True, check=True).stdout.decode().strip()


def rows(name: str, n: int):
    return [f"int {name}{i}() {{ return {i} * 31 + 7; }}" for i in range(n)]


class ShareTests(unittest.TestCase):

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        git(self.root, "init", "-q", "-b", "main")
        self.proj = Project(name="t", root=self.root)

    def commit(self, files):
        for path, lines in files.items():
            (self.root / path).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "c")
        return git(self.root, "rev-parse", "HEAD")

    def share(self, base, head):
        return pr_moves.share(self.proj, self.proj.diff(base, head)[0])

    def test_the_share_is_the_added_lines_that_equal_a_removed_run_elsewhere(self):
        moved, fresh = rows("moved", 20), rows("fresh", 20)
        base = self.commit({"a.cpp": moved + ["int tail;"], "b.cpp": ["int head;"]})
        cases = [("a whole move", {"a.cpp": ["int tail;"], "b.cpp": ["int head;"] + moved}, 1.0),
                 ("half moved", {"a.cpp": ["int tail;"], "b.cpp": ["int head;"] + moved[:10] + fresh[:10]},
                  0.5),
                 ("nothing moved", {"a.cpp": moved + ["int tail;"], "b.cpp": ["int head;"] + fresh}, 0.0)]
        for name, files, want in cases:
            with self.subTest(name):
                git(self.root, "checkout", "-q", base)
                self.assertEqual(self.share(base, self.commit(files)), want)

    def test_a_diff_with_no_added_line_of_substance_has_no_share(self):
        base = self.commit({"a.cpp": rows("a", 5)})
        self.assertIsNone(self.share(base, self.commit({"a.cpp": []})))
        self.assertIsNone(pr_moves.share(self.proj, ""))


class RecordTests(PullTestCase):

    def route(self, **kw):
        return pr_review.submit(self.board, "demo", 5, self.gh, **kw)["route"]

    def test_a_record_carries_the_class_and_the_fixed_choice_of_reader_and_model(self):
        self.assertEqual(self.route(), {"class": "small", "reader": "any", "model": None})

    def test_a_pool_names_its_prefix_and_the_model_choose_model_picks(self):
        self.configure(pool=POOL)
        self.assertEqual(self.route(), {"class": "small", "reader": "havne-sub-pool-*",
                                        "model": STRONG})

    def test_a_pair_names_both_sides_and_side_a_takes_the_pool_choice(self):
        self.configure(pool={**POOL, "strong_paths": []},
                       pair={"sides": [["havne-sub-*"], ["stdio"]], "first_read": True})
        self.assertEqual(self.route(), {"class": "small", "reader": "havne-sub-*+stdio",
                                        "model": LIGHT})

    def test_a_label_makes_the_class_and_the_pool_takes_the_strong_model(self):
        self.configure(pool={**POOL, "strong_paths": []})
        self.fake.pull["labels"] = [{"name": "safety"}]
        self.assertEqual(self.route(), {"class": "labeled", "reader": "havne-sub-pool-*",
                                        "model": STRONG})

    def test_a_change_over_the_cap_posts_no_read_and_names_none(self):
        self.configure(pool=POOL)
        with mock.patch.object(kinds, "MAX_DIFF_LINES", 1):
            got = self.route()
        self.assertEqual(got, {"class": "small", "reader": pr_route.NO_READER, "model": None})

    def test_a_head_git_cannot_show_is_unclassified_and_still_names_its_reader(self):
        got = pr_route.of_head(self.board, load_project("demo", self.projects), "0" * 40,
                               "1" * 40, [])
        self.assertEqual(got, {"class": pr_route.UNCLASSIFIED, "reader": "any", "model": None})


class BackfillTests(PullTestCase):

    def test_a_dry_run_counts_and_apply_adds_the_route_to_records_that_lack_one(self):
        self.configure(pool=POOL)
        rec = pr_review.submit(self.board, "demo", 5, self.gh)
        path = pr_review.record_path(self.board, "owner/demo", 5, self.head)
        stored = json.loads(path.read_text(encoding="utf-8"))
        del stored["route"]
        path.write_text(json.dumps(stored), encoding="utf-8")
        proj = load_project("demo", self.projects)
        dry = route_backfill.backfill(self.board, proj)
        self.assertEqual((dict(dry["class"]), dict(dry["reader"]), dict(dry["model"])),
                         ({"small": 1}, {"havne-sub-pool-*": 1}, {STRONG: 1}))
        self.assertNotIn("route", json.loads(path.read_text(encoding="utf-8")))
        route_backfill.backfill(self.board, proj, apply=True)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {**stored, "route": rec["route"]})
        again = route_backfill.backfill(self.board, proj, apply=True)
        self.assertEqual(dict(again["skipped"]), {"has a route": 1})
        stored.pop("base")
        path.write_text(json.dumps(stored), encoding="utf-8")
        self.assertEqual(dict(route_backfill.backfill(self.board, proj)["skipped"]),
                         {"no base recorded": 1})
        self.assertEqual(route_backfill.report(dry, False)[0], "would write 1 routes")


if __name__ == "__main__":
    unittest.main()
