"""agent_tools turn's turn.build_paths: a diff that changes no file needing a build skips the build and its slot."""

import clean_env  # noqa: F401  # isort: skip
import json
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import build_paths, doc_claims  # noqa: E402
from tests.test_agent_lanes import LANES, ProjectCase, call, git  # noqa: E402

MARK = "import sys; open(sys.argv[1], 'a', encoding='utf-8').write(sys.argv[2])"
CPP = ["**/*.cpp", "**/CMakeLists.txt"]


def origin(argv, cwd, env):
    return 0, "origin\n"


class SkipLineTests(unittest.TestCase):
    def test_the_build_is_skipped_only_when_every_input_says_no_path_needs_it(self):
        cases = [("docs only", CPP, ["docs/a.md", "README.md"], origin, True),
                 ("a cpp file", CPP, ["docs/a.md", "core/src/a.cpp"], origin, False),
                 ("a nested CMakeLists", CPP, ["tests/CMakeLists.txt"], origin, False),
                 ("no globs", None, ["docs/a.md"], origin, False),
                 ("an unreadable diff", CPP, None, origin, False),
                 ("no trunk", CPP, ["docs/a.md"], lambda argv, cwd, env: (1, ""), False)]
        for label, globs, files, run, skips in cases:
            with self.subTest(label):
                line = build_paths.skip_line("/w/a", globs, paths=lambda top, base, found=files: found, run=run)
                self.assertEqual(bool(line), skips)
        line = build_paths.skip_line("/w/a", CPP, paths=lambda top, base: ["docs/a.md", "b.md"], run=origin)
        self.assertEqual(line, "turn: build skipped: none of the 2 changed files since origin/main matches "
                               "turn.build_paths, so the build slot is not taken and the pull request's CI builds")

    def test_havnes_globs_build_its_cpp_cmake_and_app_and_skip_its_docs_scripts_and_python(self):
        config = json.loads((REPO_ROOT / "profiles" / "havne" / "lanes.json").read_text(encoding="utf-8"))
        globs = build_paths.parse(config["turn"]["build_paths"])
        builds = ["core/src/flash.cpp", "core/include/ecuio/ecuio.h", "app/qml/Main.qml", "app/layouts/phone/standard.json",
                  "CMakeLists.txt", "tests/bridge_processors.cmake", "core/include/ecuio/version.h.in",
                  "scripts/ecuio_exports.py", "third_party/wamr.cmake"]
        skips = ["docs/development.md", "README.md", "scripts/verify.sh", "scripts/dtc_titles.py",
                 ".github/workflows/ci.yml", "python/havne/consent.py", "tests/qml/tst_dash.qml"]
        self.assertEqual([p for p in builds if not doc_claims.matches(p, globs)], [])
        self.assertEqual([p for p in skips if doc_claims.matches(p, globs)], [])


class CommandTests(ProjectCase):
    def setUp(self):
        super().setUp()
        self.state = self.dir / "state-dir"
        self.marks = self.dir / "marks"

    def lanes(self, globs=None, **queue):
        section = {"queues": {"verify": {"build": [sys.executable, "-c", MARK, str(self.marks), "b"],
                                         "test": [sys.executable, "-c", MARK, str(self.marks), "t"], **queue}}}
        if globs is not None:
            section["build_paths"] = globs
        self.write_lanes(LANES | {"turn": section, "status": {"verify_dir": str(self.state)}})

    def branch(self, trunk="main", committed="docs/a.md", untracked=None):
        self.track()
        git(self.root, "branch", "-m", trunk)
        git(self.root, "checkout", "-qb", "feat/x")
        (self.root / committed).parent.mkdir(parents=True, exist_ok=True)
        (self.root / committed).write_text("x\n", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "change")
        if untracked:
            (self.root / untracked).parent.mkdir(parents=True, exist_ok=True)
            (self.root / untracked).write_text("x\n", encoding="utf-8")

    def turn(self, *args):
        result = self.dir / "verify-result"
        status, _, err = call("turn", "--repo", str(self.root), "--result", str(result), *args)
        ran = self.marks.read_text(encoding="utf-8") if self.marks.exists() else ""
        return status, ran, err, result.read_text(encoding="utf-8").splitlines()

    def test_a_docs_only_diff_runs_the_tests_alone_and_says_why(self):
        self.lanes(CPP)
        self.branch()
        status, ran, err, result = self.turn()
        self.assertEqual((status, ran), (0, "t"))
        self.assertIn("turn: build skipped: none of the 1 changed file since main matches turn.build_paths", err)
        self.assertIn(f"step={build_paths.STEP}", result)
        self.assertIn("mode=split", result)
        self.assertFalse(any(p.name.startswith("build") for p in self.state.iterdir()))

    def listing(self, total):
        """A `list` command that prints ctest -N's total (and the -R it was given) after marking that it ran."""
        code = MARK + "; print('Total Tests: ' + sys.argv[3]); sys.exit(int(sys.argv[4]))"
        return [sys.executable, "-c", code, str(self.marks), "l", str(total[0]), str(total[1])]

    def test_a_docs_only_diff_builds_first_when_the_tree_holds_no_case_for_the_tests(self):
        cases = [("a built tree holding the case", (1, 0), "lt", 0),
                 ("a tree with no build", (0, 1), "lbt", 0),
                 ("a build without the named case yet", (0, 0), "lbt", 0),
                 ("a case that exists nowhere", (0, 0), "lbt", 1)]
        for label, total, want, status in cases:
            with self.subTest(label):
                self.setUp()
                test = [sys.executable, "-c", MARK + "; sys.exit(int(sys.argv[3]))", str(self.marks), "t", str(status)]
                self.lanes(CPP, list=self.listing(total), test=test)
                self.branch()
                got, ran, err, result = self.turn("--", "-R", "^Case$")
                self.assertEqual((got, ran), (status, want))
                self.assertEqual("build runs after all" in err, "b" in want)
                self.assertEqual(f"step={build_paths.STEP}" in result, "b" not in want)

    def test_a_skipped_build_gives_a_listed_case_its_one_program_reused_at_the_same_sources(self):
        named = MARK + "; print('  Test  #1: ' + sys.argv[3]); print('Total Tests: 1')"
        made = MARK + "; import pathlib; p = pathlib.Path('out', sys.argv[3]); p.parent.mkdir(exist_ok=True); p.write_text(sys.argv[3])"
        seen = MARK[:-len("sys.argv[2])")] + "'t' if __import__('os').path.isfile('out/cli.exe') else 'T')"
        cases = [("a listed case: its target alone, then reused", "DocsRefTest.Pages", [], ["llpt", "llt"]),
                 ("an unlisted case builds nothing", "FramesTest.Pages", [], ["llT", "llT"]),
                 ("a new commit in a source folder builds again", "DocsRefTest.Pages", ["core/a.txt"], ["llpt", "llpt"]),
                 ("an uncommitted source is built and not kept", "DocsRefTest.Pages", ["cli/b.txt"], ["llpt", "llpt"])]
        for label, case, touch, want in cases:
            with self.subTest(label):
                self.setUp()
                for path in ("core/a.txt", "cli/b.txt"):
                    (self.root / path).parent.mkdir()
                    (self.root / path).write_text("a\n", encoding="utf-8")
                programs = {"build": [sys.executable, "-c", made, str(self.marks), "p", "{target}"],
                            "list": [{"tests": r"^DocsRefTest\.", "target": "cli.exe", "sources": ["core", "cli"],
                                      "files": ["out/*.exe"]}]}
                self.lanes(CPP, list=[sys.executable, "-c", named, str(self.marks), "l", case], programs=programs,
                           test=[sys.executable, "-c", seen, str(self.marks)])
                self.branch(committed="scripts/s.py")
                ran = []
                for step in want:
                    shutil.rmtree(self.root / "out", ignore_errors=True)
                    self.marks.unlink(missing_ok=True)
                    for path in touch:
                        (self.root / path).write_text(step + str(len(ran)), encoding="utf-8")
                        if path.startswith("core"):
                            git(self.root, "commit", "-qam", "source")
                    status, got, err, result = self.turn("--", "-R", "Pages")
                    ran.append(got)
                    self.assertEqual(status, 0, err)
                    self.assertIn(f"step={build_paths.STEP}", result)
                self.assertEqual(ran, want)
        self.assertIn("turn: program cli.exe built, not kept: core, cli not committed as is", err)

    def test_a_named_case_reaches_the_list_command_and_the_no_case_line_names_it(self):
        cases = [(["-R", "^A$", "--no-cross"], "-R ^A$"), ([], "holds no test")]
        for extra, want in cases:
            with self.subTest(extra=extra):
                run = mock.Mock(return_value=(0, "Total Tests: 0\n"))
                line = build_paths.holds("/w/a", ["ctest", "-N"], extra, run=run)
                self.assertEqual(run.call_args.args[0], ["ctest", "-N"] + extra[:2])
                self.assertIn(want.replace("-R ", ""), line)
        for out, code in (("Total Tests: 3\n", 1), ("no such dir\n", 0), ("", 0)):
            with self.subTest(out=out, code=code):
                run = mock.Mock(return_value=(code, out))
                self.assertTrue(build_paths.holds("/w/a", ["ctest", "-N"], [], run=run))

    def test_a_build_only_turn_on_a_docs_only_diff_runs_nothing_and_passes(self):
        self.lanes(CPP)
        self.branch()
        status, ran, _, result = self.turn("--build-only")
        self.assertEqual((status, ran), (0, ""))
        self.assertIn("mode=build", result)

    def test_each_diff_the_rule_cannot_clear_builds(self):
        cases = [("a cpp diff", CPP, {"committed": "core/a.cpp"}),
                 ("an untracked cpp file", CPP, {"untracked": "core/b.cpp"}),
                 ("the key absent", None, {}),
                 ("no trunk to diff against", CPP, {"trunk": "work"})]
        for label, globs, shape in cases:
            with self.subTest(label):
                self.setUp()
                self.lanes(globs)
                self.branch(**shape)
                status, ran, err, result = self.turn()
                self.assertEqual((status, ran), (0, "bt"))
                self.assertNotIn("build skipped", err)
                self.assertNotIn(f"step={build_paths.STEP}", result)

    def test_a_skipped_build_is_never_routed_to_another_slot(self):
        self.lanes(CPP)
        self.branch()
        with mock.patch("agent_tools.turn_route.serve") as serve:
            status, ran, _, _ = self.turn("--", "--changed")
        self.assertEqual((status, ran, serve.called), (0, "t", False))

    def test_a_build_paths_value_that_cannot_be_used_is_refused_with_the_fix(self):
        for bad in ("**/*.cpp", [], ["ok", ""], [3]):
            with self.subTest(bad=bad):
                self.lanes(bad)
                status, _, err = call("turn", "--repo", str(self.root))
                self.assertEqual(status, 2)
                self.assertIn("turn.build_paths is a non-empty list of path globs", err)


if __name__ == "__main__":
    unittest.main()
