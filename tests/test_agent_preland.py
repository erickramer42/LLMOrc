"""agent_tools pre-land on real git repositories: the branch's last merge of the trunk, its conflicted files' targets built and their cases run through a fake step."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import precheck, preland  # noqa: E402
from agent_tools.precheck import Result  # noqa: E402

CORE = "// Testing: FooTest\nint foo();\n"


IDENTITY = ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false")


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *IDENTITY, *args], capture_output=True, check=True
                          ).stdout.decode().strip()


class Step:
    """A fake build and test step: each call's argv and env, answering from a table by the argv's first word."""

    def __init__(self, codes=None):
        self.calls, self.codes = [], codes or {}

    def __call__(self, argv, cwd, env, timeout):
        self.calls.append((argv, env))
        return self.codes.get(argv[0], (0, "ok"))


class RepoCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "repo"
        self.root.mkdir()
        git(self.root, "init", "-q", "-b", "main")
        self.write({"src/foo.cpp": "#include \"foo.h\"\nint foo() { return 1; }\n", "src/foo.h": CORE,
                    "docs/a.md": "a\n", "src/bar.cpp": "int bar() { return 0; }\n"})
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "base")
        git(self.root, "checkout", "-qb", "feat/x")

    def write(self, files: dict):
        for rel, text in files.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def commit(self, files: dict, message: str):
        self.write(files)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", message)

    def diverge(self, files_main: dict, files_branch: dict):
        self.commit(files_branch, "branch")
        git(self.root, "checkout", "-q", "main")
        self.commit(files_main, "main")
        git(self.root, "checkout", "-q", "feat/x")
        done = subprocess.run(["git", "-C", str(self.root), *IDENTITY, "merge", "-q", "--no-edit", "main"],
                              capture_output=True)
        if done.returncode:
            git(self.root, "checkout", "--theirs", "--", ".")
            git(self.root, "add", "-A")
            git(self.root, "-c", "core.editor=true", "commit", "-q", "--no-edit")
        git(self.root, "update-ref", "refs/remotes/origin/main", "main")

    def heads(self):
        return (git(self.root, "rev-parse", "origin/main"), git(self.root, "rev-parse", "HEAD"))


class MergeTests(RepoCase):
    def test_the_last_merge_of_the_trunk_and_its_conflicted_files(self):
        self.diverge({"src/foo.h": CORE + "int a();\n", "docs/a.md": "m\n"},
                     {"src/foo.h": CORE + "int b();\n", "docs/a.md": "b\n", "src/bar.cpp": "int bar();\n"})
        base, head = self.heads()
        merge, ours, theirs = preland.find_merge(precheck.run_process, str(self.root), base, head)
        self.assertEqual((merge, theirs), (head, base))
        self.assertEqual(preland.conflicted(precheck.run_process, str(self.root), ours, theirs),
                         ["docs/a.md", "src/foo.h"])

    def test_no_merge_or_a_merge_of_another_branch_is_no_merge_of_the_trunk(self):
        self.commit({"src/bar.cpp": "int bar();\n"}, "plain")
        git(self.root, "update-ref", "refs/remotes/origin/main", "main")
        base, head = self.heads()
        self.assertIsNone(preland.find_merge(precheck.run_process, str(self.root), base, head))
        git(self.root, "checkout", "-qb", "side", "main")
        self.commit({"side.txt": "s\n"}, "side")
        git(self.root, "checkout", "-q", "feat/x")
        git(self.root, "merge", "-q", "--no-edit", "side")
        self.assertIsNone(preland.find_merge(precheck.run_process, str(self.root), base, self.heads()[1]))
        git(self.root, "checkout", "-q", "main")
        self.commit({"m.txt": "m\n"}, "main moves")
        git(self.root, "update-ref", "refs/remotes/origin/main", "main")
        git(self.root, "checkout", "-q", "side")
        git(self.root, "merge", "-q", "--no-edit", "main")
        git(self.root, "checkout", "-q", "feat/x")
        git(self.root, "merge", "-q", "--no-edit", "side")
        base, head = self.heads()
        self.assertIsNone(preland.find_merge(precheck.run_process, str(self.root), base, head))

    def test_a_clean_merge_rebuilds_nothing(self):
        self.diverge({"docs/a.md": "m\n"}, {"src/bar.cpp": "int bar();\n"})
        cfg = preland.config({"build": ["b"]})
        step = Step()
        results = preland.merge_check(str(self.root), *self.heads(), cfg, "", step=step)
        self.assertEqual(results[0].status, "skipped")
        self.assertIn("had no conflicted file", results[0].detail[0])
        self.assertEqual(step.calls, [])


class BuildTests(RepoCase):
    def conflict(self, files=("src/foo.h",)):
        main = {f: (CORE if f.endswith(".h") else "x\n") + "int a();\n" for f in files}
        branch = {f: (CORE if f.endswith(".h") else "x\n") + "int b();\n" for f in files}
        self.diverge(main, branch)

    def run_check(self, section, compile_db="", step=None):
        step = step or Step()
        with mock.patch.object(preland.precheck, "_main_worktree", return_value="/main"):
            results = preland.merge_check(str(self.root), *self.heads(), preland.config(section), compile_db,
                                          step=step)
        return results, step

    def test_the_rebuild_alone_takes_the_machine_build_slot_and_passes_its_marker_on(self):
        self.conflict()
        events = []

        class Slot:
            @contextlib.contextmanager
            def held(self, priority, command, say=print):
                events.append(("take", command))
                yield self
                events.append(("drop", command))

            def child_env(self, env):
                return {**env, "MARK": "1"}

        class Marked(Step):
            def __call__(self, argv, cwd, env, timeout):
                events.append(("step", argv[0], env.get("MARK")))
                return super().__call__(argv, cwd, env, timeout)

        with mock.patch.object(preland.precheck, "_main_worktree", return_value="/main"):
            preland.merge_check(str(self.root), *self.heads(), preland.config({"build": ["b"], "test": ["t"]}), "",
                                step=Marked(), build=Slot())
        self.assertEqual(events, [("take", "b"), ("step", "b", "1"), ("drop", "b"), ("step", "t", None)])

    def test_the_build_then_the_named_cases_with_placeholders_and_env(self):
        self.conflict()
        results, step = self.run_check({"build": ["{main}/build.sh", "{tree}"], "test": ["t", "-R", "'{ctest}'"],
                                         "env": {"SRC": "$HOME/src/{tree}"}})
        self.assertEqual([(r.name, r.status) for r in results], [("merge", "note"), ("build", "pass"),
                                                                  ("affected", "pass")])
        self.assertEqual([c[0] for c in step.calls], [["/main/build.sh", "repo"], ["t", "-R", "'^FooTest\\.'"]])
        self.assertEqual(step.calls[0][1], {"SRC": "$HOME/src/repo"})

    def test_target_args_name_each_conflicted_files_target_from_the_compile_database(self):
        self.conflict(("src/foo.h", "src/bar.cpp"))
        db = Path(self.root.parent / "cc.json")
        db.write_text(json.dumps([
            {"file": str(self.root / "src" / "foo.cpp"), "output": "CMakeFiles/core.dir/src/foo.cpp.o"},
            {"file": str(self.root / "src" / "bar.cpp"), "command": "c++ -o CMakeFiles/app.dir/src/bar.cpp.o -c x"}]),
            encoding="utf-8")
        results, step = self.run_check({"build": ["b"], "target_args": ["--target", "{target}"]}, str(db))
        self.assertEqual(step.calls[0][0], ["b", "--target", "app", "--target", "core"])
        self.assertEqual(results[1].detail, ["targets app, core"])

    def test_a_file_no_target_builds_falls_back_to_the_whole_build(self):
        self.conflict(("src/foo.h", "CMakeLists.txt"))
        db = Path(self.root.parent / "cc.json")
        db.write_text(json.dumps([{"file": str(self.root / "src" / "foo.cpp"),
                                   "output": "CMakeFiles/core.dir/src/foo.cpp.o"}]), encoding="utf-8")
        results, step = self.run_check({"build": ["b"], "target_args": ["--target", "{target}"]}, str(db))
        self.assertEqual(step.calls[0][0], ["b"])
        self.assertTrue(results[1].detail[0].startswith("whole build: no compile database target for"))

    def test_a_failed_build_fails_with_its_tail_and_runs_no_case(self):
        self.conflict()
        results, step = self.run_check({"build": ["b"], "test": ["t"]}, step=Step({"b": (2, "one\nerror: two\n")}))
        self.assertEqual([(r.name, r.status) for r in results][1:], [("build", "fail"), ("affected", "skipped")])
        self.assertEqual(results[1].detail, ["exit 2", "one", "error: two"])
        self.assertEqual(len(step.calls), 1)
        hidden = {"build": ["b"], "test": ["t"], "fail_patterns": ["^FAILED: "]}
        results, step = self.run_check(hidden, step=Step({"b": (0, "FAILED: a.o\nstopped\n")}))
        self.assertEqual([(r.name, r.status) for r in results][1:], [("build", "fail"), ("affected", "skipped")])
        self.assertEqual(len(step.calls), 1)

    def test_a_zero_exit_whose_output_shows_a_failure_fails_by_the_profiles_patterns(self):
        cfg = preland.read_config(REPO_ROOT / "profiles" / "havne")
        cases = [("ninja's failed target", "[3/9] x\nFAILED: core/CMakeFiles/a.o\nninja: build stopped\n", 1),
                 ("a compiler error", "src/a.cpp:3:5: error: no member named 'x'\n", 1),
                 ("failed tests", "90% tests passed, 2 tests failed out of 20\n", 1),
                 ("no test matched", "No tests were found!!!\n", 1),
                 ("ninja stopped, the error above the tail", "ninja: build stopped: subcommand failed.\n", 1),
                 ("a host lock notice", "linux: waiting for skynet's lock to apply the sync\n", 0),
                 ("a tail of only the FAILED list and ctest's last line",
                  "\t130 - QmlTest.a (Failed)\n\t131 - QmlTest.b (Timeout)\nErrors while running CTest\n", 1),
                 ("one listed case, a crash", "\t7 - CoreTest.x (SEGFAULT)\n", 1),
                 ("one listed case not run", "\t8 - CoreTest.y (Not Run)\n", 1),
                 ("a passing case's line", "1/2 Test #1: CoreTest.x ....   Passed    0.01 sec\n", 0),
                 ("a clean build", "[9/9] Linking CXX executable havne\n", 0),
                 ("passing tests", "100% tests passed, 0 tests failed out of 12\n", 0)]
        for name, out, want in cases:
            with self.subTest(name):
                code, why = preland.judge(0, out, cfg)
                self.assertEqual(code, want)
                self.assertEqual(bool(why), bool(want))
        self.assertEqual(preland.judge(3, "x\n", cfg), (3, ["exit 3", "x"]))
        self.assertEqual(preland.judge(0, "FAILED: a\n", preland.config({"build": ["b"]})), (0, []))

    def test_a_failed_case_fails_the_pre_land(self):
        self.conflict()
        results, _ = self.run_check({"build": ["b"], "test": ["t", "{ctest}"]}, step=Step({"t": (8, "FAILED\n")}))
        self.assertEqual((results[2].status, results[2].detail[-2:]), ("fail", ["exit 8", "FAILED"]))
        hidden = {"build": ["b"], "test": ["t"], "fail_patterns": ["tests failed out of"]}
        results, _ = self.run_check(hidden, step=Step({"t": (0, "1 tests failed out of 2\n")}))
        self.assertEqual(results[2].status, "fail")
        self.assertTrue(results[2].detail[1].startswith("exit 0, but the output matches a fail pattern: 1 tests"))
        self.assertTrue(precheck.failed(results))

    def test_only_skipped_files_conflicting_build_nothing_and_no_config_fails_with_the_fix(self):
        self.conflict(("docs/a.md",))
        results, step = self.run_check({"build": ["b"]})
        self.assertEqual((results[1].status, step.calls), ("skipped", []))
        self.setUp()
        self.conflict()
        results = preland.merge_check(str(self.root), *self.heads(), None, "", step=Step())
        self.assertEqual(results[1].status, "fail")
        self.assertIn("no preland section", results[1].detail[0])


class CheckTests(unittest.TestCase):
    def test_a_failed_precheck_skips_the_merge(self):
        failing = [Result("docs_lint lint", "fail", ["x"])]
        with mock.patch.object(preland.precheck, "check", return_value=failing) as called:
            results = preland.check("/r", "origin/main", None, run=lambda *a: (0, ""), step=Step())
        self.assertEqual(called.call_args.args[1], "origin/main..HEAD")
        self.assertEqual(results[-1], Result("merge", "skipped", ["the precheck failed: fix it first"]))

    def test_the_generated_section_reaches_the_precheck(self):
        section = {"files": []}
        with mock.patch.object(preland.precheck, "check", return_value=[Result("x", "fail", [])]) as called:
            preland.check("/r", "origin/main", None, run=lambda *a: (0, ""), step=Step(), generated=section)
        self.assertIs(called.call_args.kwargs["generated"], section)

    def test_each_bad_config_is_refused_with_the_fix(self):
        for section, says in (({}, "preland.build is a non-empty list"),
                              ({"build": ["b"], "test": []}, "preland.test is a non-empty list"),
                              ({"build": ["b"], "env": {"A": 1}}, "preland.env is an object"),
                              ({"build": ["b"], "timeout_s": 0}, "timeout_s is a whole number"),
                              ({"build": ["b"], "fail_patterns": ["("]}, "fail_patterns has a bad regex"),
                              ({"build": ["b"], "fail_patterns": "x"}, "fail_patterns is a list"),
                              ({"build": ["{lane}"]}, r"names \{lane\}")):
            with self.subTest(says), self.assertRaisesRegex(precheck.PrecheckError, says):
                preland.config(section)
        self.assertIsNone(preland.config(None))

    def test_havnes_lanes_json_preland_section_loads(self):
        cfg = preland.read_config(REPO_ROOT / "profiles" / "havne")
        self.assertEqual(cfg.build[-2:], ["build", "app"])
        self.assertIn("'{ctest}'", cfg.test)


if __name__ == "__main__":
    unittest.main()
