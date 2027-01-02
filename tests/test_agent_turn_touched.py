"""agent_tools turn's turn.queues.<q>.touched: a plain job's --changed turn narrowed to its targets and cases, a safety job's plan kept."""

import clean_env  # noqa: F401  # isort: skip
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import ninja_state, turn, turn_host, turn_touched  # noqa: E402
from tests.test_agent_lanes import LANES, ProjectCase, call, git  # noqa: E402

MARK = "import sys; open(sys.argv[1], 'a', encoding='utf-8').write(sys.argv[2] + ':' + ' '.join(sys.argv[3:]) + '\\n')"
NINJA = """build CMakeFiles/EcuIo.dir/core/src/frames.cpp.obj: CXX_COMPILER__EcuIo ../core/src/frames.cpp
build CMakeFiles/cli.dir/cli/main.cpp.obj: CXX_COMPILER__cli ../cli/main.cpp
build CMakeFiles/test_core.dir/tests/frames_test.cpp.obj: CXX_COMPILER__test_core ../tests/frames_test.cpp
build test_core.exe: CXX_EXECUTABLE_LINKER__test_core CMakeFiles/test_core.dir/tests/frames_test.cpp.obj EcuIo.lib
"""
TOUCHED = {"test": ["-R", "{ctest}"], "build": ["--target", "{target}"]}
TARGETS = turn_touched.Config(("-R", "{ctest}"), ("--target", "{target}"))
CITED = "// Testing: FramesTest\nint frames() { return 2; }\n"


class Base(ProjectCase):
    def setUp(self):
        super().setUp()
        self.state = self.dir / "state-dir"
        self.marks = self.dir / "marks"
        files = {".gitignore": "build/\n", "core/src/frames.cpp": "int frames() { return 1; }\n",
                 "cli/main.cpp": "int main() {}\n", "tests/frames_test.cpp": "TEST(FramesTest, parses) {}\n",
                 "core/include/frames.h": "// Testing: FramesTest\n", "build/build.ninja": NINJA,
                 "build/CTestTestfile.cmake": 'add_test(FramesTest.parses "test_core.exe")\n'}
        for path, text in files.items():
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text(text, encoding="utf-8")
        self.track()
        git(self.root, "branch", "-m", "main")
        git(self.root, "checkout", "-qb", "feat/x")


class CommandTests(Base):
    def lanes(self, touched):
        queue = {"build": [sys.executable, "-c", MARK, str(self.marks), "b"],
                 "test": [sys.executable, "-c", MARK, str(self.marks), "t"], "touched": touched}
        self.write_lanes(LANES | {"turn": {"queues": {"verify": queue}}, "status": {"verify_dir": str(self.state)}})

    def turn(self, job, *args, routed):
        environ = {turn_touched.JOB_ENV: job} if job else {}
        with mock.patch.dict(os.environ, environ), mock.patch.object(turn_host, "serve", return_value=None) as host:
            if not job:
                os.environ.pop(turn_touched.JOB_ENV, None)
            status, _, err = call("turn", "--repo", str(self.root), *args)
        self.assertEqual(host.called, routed)
        return status, self.marks.read_text(encoding="utf-8") if self.marks.exists() else "", err

    def test_a_plain_jobs_one_file_change_builds_and_runs_only_its_targets_and_cases_and_names_the_rest(self):
        cases = [("touched.build: its targets", TOUCHED, None,
                  "b:--target EcuIo --target test_core\nt:-R ^FramesTest\\.\n", "targets EcuIo, test_core",
                  "; every other target", 2),
                 ("no touched.build: the script's own --changed build", {"test": TOUCHED["test"]}, None,
                  "b:--changed\nt:-R ^FramesTest\\.\n", "the queue's build", "", 2),
                 ("a batch pass: nothing run, no plan line", TOUCHED, {"text": "a batch passed"}, "",
                  "targets EcuIo, test_core", "; every other target", 0)]
        for label, touched, found, expected, built, rest, lines in cases:
            with self.subTest(label):
                self.marks.unlink(missing_ok=True)
                self.lanes(touched)
                (self.root / "core/src/frames.cpp").write_text(CITED, encoding="utf-8")
                with mock.patch.object(turn, "batch_skip", return_value=(lambda got=found: got) if found else None):
                    status, ran, err = self.turn(turn_touched.PLAIN, "--", "--changed", routed=False)
                self.assertEqual((status, ran), (0, expected))
                plan = f"turn: a non-safety job's run narrowed to its 1 changed file: build {built}, ctest -R '^FramesTest\\.'"
                self.assertEqual(err.count(plan), lines // 2)
                left = f"turn: left to the pull request's CI: the suite outside '^FramesTest\\.'{rest}"
                self.assertEqual(err.count(left), lines)

    def test_a_safety_job_a_run_outside_the_dispatcher_and_other_arguments_keep_the_plan(self):
        cases = [("a safety job", turn_touched.SAFETY, ["--changed"], True),
                 ("outside the dispatcher", "", ["--changed"], False),
                 ("a plain job naming its own cases", turn_touched.PLAIN, ["-R", "^X$"], False)]
        for label, job, extra, said in cases:
            with self.subTest(label):
                self.marks.unlink(missing_ok=True)
                self.lanes(TOUCHED)
                (self.root / "core/src/frames.cpp").write_text(CITED, encoding="utf-8")
                status, ran, err = self.turn(job, "--", *extra, routed=True)
                words = " ".join(extra)
                self.assertEqual((status, ran), (0, f"b:{words}\nt:{words}\n"))
                self.assertEqual("a safety job keeps its plan" in err, said)
                self.assertNotIn("left to the pull request's CI", err)

    def test_a_touched_value_that_cannot_be_used_is_refused_with_the_fix(self):
        cases = [("not an object", ["-R"], "is an object"),
                 ("no test words", {"build": ["--target", "{target}"]}, ".test is a non-empty list"),
                 ("a test without the regex", {"test": ["-R", "x"]}, "naming {ctest}"),
                 ("a build without the target", {"test": ["-R", "{ctest}"], "build": ["--all"]}, ".build is a non-empty"),
                 ("another placeholder", {"test": ["-R", "{ctest}", "{tree}"]}, "no other placeholder"),
                 ("an empty build_dir", {"test": ["-R", "{ctest}"], "build_dir": ""}, ".build_dir is the Ninja")]
        for label, value, want in cases:
            with self.subTest(label):
                self.lanes(value)
                status, _, err = call("turn", "--repo", str(self.root))
                self.assertEqual(status, 2)
                self.assertIn(f"turn.queues.verify.touched{want}" if want.startswith(".") else want, err)


class NarrowTests(Base):
    def narrow(self, files, cfg=TARGETS, mode="split",
               extra=("--changed",), job=turn_touched.PLAIN, globs=("**/*.cpp", "**/*.h", "**/CMakeLists.txt"), tree=None):
        said = []
        got = turn_touched.narrow(cfg, mode, list(extra), str(self.root), {turn_touched.JOB_ENV: job} if job else {},
                                  globs, paths=lambda top, base: files,
                                  load=lambda d: tree or ninja_state.load(d), say=said.append)
        return got, said

    def test_what_each_diff_narrows_to_or_why_it_keeps_the_plan(self):
        (self.root / "core/src/frames.cpp").write_text(CITED, encoding="utf-8")
        (self.root / "cli/main.cpp").write_text("// Testing: GhostTest\nint main() {}\n", encoding="utf-8")
        whole = turn_touched.Config(("-R", "{ctest}"))
        cases = [("no config", {"files": ["core/src/frames.cpp"], "cfg": None}, None, []),
                 ("the whole mode", {"files": ["core/src/frames.cpp"], "mode": "whole"}, None, []),
                 ("another job kind", {"files": ["core/src/frames.cpp"], "job": "report"}, None, []),
                 ("a diff git cannot give", {"files": None}, None, ["no changed file git can name"]),
                 ("a suite no TEST macro registers", {"files": ["cli/main.cpp"]}, None,
                  ["no registered ctest case cites the changed files"]),
                 ("a build input no target compiles", {"files": ["core/src/frames.cpp", "CMakeLists.txt"]}, None,
                  ["no target of build compiles CMakeLists.txt"]),
                 ("a file outside the build inputs needs no target", {"files": ["core/src/frames.cpp", "docs/a.md"]},
                  (["--target", "EcuIo", "--target", "test_core"], "the tests of docs/a.md, which no test cites"), []),
                 ("the queue's own build", {"files": ["core/src/frames.cpp", "CMakeLists.txt"], "cfg": whole},
                  ([], "the tests of CMakeLists.txt, which no test cites"), []),
                 ("a test file runs its own suite", {"files": ["tests/frames_test.cpp"], "cfg": whole},
                  ([], "the suite outside '^FramesTest\\.'"), [])]
        for label, kwargs, want, said in cases:
            with self.subTest(label):
                got, lines = self.narrow(**kwargs)
                self.assertEqual(len(lines), len(said))
                for line, part in zip(lines, said):
                    self.assertIn(f"turn: the plan stays verify.sh's --changed one: {part}", line)
                if want is None:
                    self.assertIsNone(got)
                    continue
                self.assertEqual((got.build, got.test), (want[0], ["-R", "^FramesTest\\."]))
                self.assertIn(want[1], got.left)
                self.assertEqual("every other target" in got.left, bool(want[0]))

    def test_a_header_is_owned_by_the_targets_whose_objects_include_it(self):
        tree = ninja_state.load(self.root / "build")
        obj = next(k for k in tree.edges if "ecuio.dir" in k.lower())
        tree.deps[obj] = [tree.path(str(self.root / "core/include/frames.h"))]
        got, _ = self.narrow(["core/include/frames.h"], tree=tree)
        self.assertEqual(got.build, ["--target", "EcuIo", "--target", "test_core"])
        self.assertEqual(turn_touched.owners(ninja_state.load(self.root / "build"), str(self.root), "core/include/frames.h"), [])


if __name__ == "__main__":
    unittest.main()
