"""agent_tools turn's turn.build_paths: a diff that changes no file needing a build skips the build and its slot."""

import clean_env  # noqa: F401  # isort: skip
import json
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
