"""The agent tools' log digests and the Ninja stale check, on synthetic
logs and a synthetic build tree. No model, no network, no Ninja.
"""

import contextlib
import io
import os
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import build_log, ctest_log, findings, ninja_state  # noqa: E402
from agent_tools.logtext import clean_lines  # noqa: E402

CTEST_LOG = """\
Test project {build}
      Start  1: Suite.Passes
 1/6 Test  #1: Suite.Passes .......................   Passed    0.10 sec
      Start  2: CoreTest.AWaitEndsOnTime
 2/6 Test  #2: CoreTest.AWaitEndsOnTime ............***Failed    4.78 sec
Running main() from gtest_main.cc
[ RUN      ] CoreTest.AWaitEndsOnTime
\\tests\\test_clock.cpp(81): error: Value of: on_time(got)
  Actual: false
Expected: true

[  FAILED  ] CoreTest.AWaitEndsOnTime (4221 ms)
      Start  3: QmlTest.undo
 3/6 Test  #3: QmlTest.undo ........................***Timeout 180.94 sec
PASS   : app::Undo::initTestCase()
PASS   : app::Undo::test_steps(move the page)
      Start  4: CrashTest.Null
 4/6 Test  #4: CrashTest.Null ......................***Exception: Exit code 0xc0000005
  0.05 sec
[ RUN      ] CrashTest.Null
      Start  5: QmlTest.edit
 5/6 Test  #5: QmlTest.edit ........................***Failed    1.00 sec
FAIL!  : app::Edit::test_title() 'ok' returned FALSE. (the title)
   Loc: [E:\\src\\tests\\qml\\tst_edit.qml(42)]
      Start  6: PythonTest.vcan
 6/6 Test  #6: PythonTest.vcan .....................***Skipped   0.74 sec

67% tests passed, 4 tests failed out of 6

Total Test time (real) =  190.20 sec

The following tests did not run:
\t  6 - PythonTest.vcan (Skipped)

The following tests FAILED:
\t  2 - CoreTest.AWaitEndsOnTime (Failed)
\t  3 - QmlTest.undo (Timeout)
\t  4 - CrashTest.Null (Exception)
\t  5 - QmlTest.edit (Failed)
Errors while running CTest
"""

BUILD_LOG = """\
[1/9] Building CXX object core\\a.cpp.obj
FAILED: core/CMakeFiles/core.dir/a.cpp.obj
cl.exe /nologo ... /c E:\\src\\core\\a.cpp
E:\\src\\core\\include\\x.h(12): error C2065: 'n': undeclared identifier
E:\\src\\core\\include\\x.h(13): error C2059: syntax error: ';'
FAILED: core/CMakeFiles/core.dir/b.cpp.obj
cl.exe /nologo ... /c E:\\src\\core\\b.cpp
E:\\src\\core\\include\\x.h(12): error C2065: 'n': undeclared identifier
E:\\src\\core\\b.cpp(5): warning C4100: 'p': unreferenced formal parameter
FAILED: tests/Release/test_core.exe
test_core.cpp.obj : error LNK2019: unresolved external symbol "int f(void)" referenced in function main
tests\\Release\\test_core.exe : fatal error LNK1120: 1 unresolved externals
FAILED: tests/Release/test_cli.exe
LINK : fatal error LNK1104: cannot open file 'tests\\Release\\test_cli.exe'
ninja: build stopped: subcommand failed.
"""


def _write_deps(path: Path, records) -> None:
    """A version-4 .ninja_deps: path records with their id checksums, then deps records."""
    data, ids = bytearray(b"# ninjadeps\n" + struct.pack("<i", 4)), {}

    def pid(p):
        if p not in ids:
            raw = p.encode("utf-8")
            body = raw + b"\0" * (-len(raw) % 4) + struct.pack("<I", ~len(ids) & 0xFFFFFFFF)
            data.extend(struct.pack("<I", len(body)) + body)
            ids[p] = len(ids)
        return ids[p]

    for out, deps in records:
        o, ds = pid(out), [pid(d) for d in deps]
        body = struct.pack("<iII", o, 0, 0) + struct.pack(f"<{len(ds)}i", *ds)
        data.extend(struct.pack("<I", len(body) | 0x80000000) + body)
    path.write_bytes(bytes(data))


class BuildTreeCase(unittest.TestCase):
    """A Ninja tree: two objects in a static library, a test binary linking it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.src, self.build = root / "src", root / "build"
        (self.src / "core").mkdir(parents=True)
        (self.build / "CMakeFiles").mkdir(parents=True)
        (self.build / "Release").mkdir()
        for name in ("core/a.cpp", "core/b.cpp", "core/x.h", "t.cpp"):
            (self.src / name).write_text("//\n", encoding="utf-8")
        src = str(self.src).replace(":", "$:")
        (self.build / "build.ninja").write_text(
            "include CMakeFiles/impl.ninja\n", encoding="utf-8")
        (self.build / "CMakeFiles" / "impl.ninja").write_text(
            f"build a.obj: CXX_COMPILER__core_Release {src}/core/a.cpp || order\n"
            f"build b.obj: CXX_COMPILER__core_Release {src}/core/b.cpp\n"
            f"build t.obj: CXX_COMPILER__t_Release {src}/t.cpp\n"
            "build core.lib: CXX_STATIC_LIBRARY_LINKER__core_Release a.obj $\n    b.obj\n"
            "build Release/test_core.exe t_tests.cmake | ${cmake_ninja_workdir}t_tests.cmake: "
            "CXX_EXECUTABLE_LINKER__t_Release t.obj | core.lib || order\n"
            "build order: phony\n", encoding="utf-8")
        _write_deps(self.build / ".ninja_deps", [
            ("a.obj", [str(self.src / "core" / "x.h")]),
            ("b.obj", ["../src/core/x.h"])])
        exe = (self.build / "Release" / "test_core.exe").as_posix()
        (self.build / "t_tests.cmake").write_text(
            f"add_test([=[CoreTest.One]=]  {exe} [==[--gtest_filter=CoreTest.One]==])\n"
            f'add_test([=[ScriptTest.Py]=] "C:/Python/python.exe" "x.py")\n', encoding="utf-8")
        old = time.time() - 3600
        for name in ("core/a.cpp", "core/b.cpp", "core/x.h", "t.cpp"):
            os.utime(self.src / name, (old, old))
        for i, name in enumerate(("a.obj", "b.obj", "t.obj", "core.lib", "Release/test_core.exe")):
            (self.build / name).write_text("bin", encoding="utf-8")
            os.utime(self.build / name, (old + 60 * (i + 1),) * 2)

    def tearDown(self):
        self.tmp.cleanup()

    def tree(self):
        return ninja_state.load(self.build)

    def exe(self, tree):
        return ninja_state.test_binary(tree, "CoreTest.One", "Release")


class NinjaStateTest(BuildTreeCase):
    def test_graph_deps_and_tests_are_read(self):
        tree = self.tree()
        self.assertEqual(tree.edges[tree.path("core.lib")].inputs,
                         [tree.path("a.obj"), tree.path("b.obj")])
        self.assertEqual(tree.deps[tree.path("b.obj")], [tree.path(str(self.src / "core/x.h"))])
        self.assertTrue(self.exe(tree).endswith(os.path.normcase("test_core.exe")))

    def test_an_up_to_date_tree_is_reported_so(self):
        tree = self.tree()
        report = ninja_state.check(tree, self.exe(tree))
        self.assertEqual((report.stale, report.missing), ([], []))
        self.assertEqual((report.objects, report.links), (3, 2))

    def test_a_header_newer_than_its_objects_makes_them_stale(self):
        os.utime(self.src / "core" / "x.h")
        tree = self.tree()
        report = ninja_state.check(tree, self.exe(tree))
        self.assertEqual(sorted(Path(s[0]).name for s in report.stale), ["a.obj", "b.obj"])
        text = "\n".join(ninja_state.describe(tree, report))
        self.assertIn("STALE", text)
        self.assertIn("is older than", text)

    def test_a_deleted_object_is_not_built(self):
        (self.build / "b.obj").unlink()
        tree = self.tree()
        report = ninja_state.check(tree, self.exe(tree))
        self.assertEqual([Path(m).name for m in report.missing], ["b.obj"])

    def test_a_renamed_test_falls_back_to_its_suite(self):
        tree = self.tree()
        self.assertEqual(ninja_state.test_binary(tree, "CoreTest.Gone", None), self.exe(tree))
        self.assertIsNone(ninja_state.test_binary(tree, "Other.Gone", None))

    def test_a_script_test_is_not_a_build_output(self):
        tree = self.tree()
        exe = ninja_state.test_binary(tree, "ScriptTest.Py", None)
        self.assertTrue(ninja_state.check(tree, exe).not_built_here)


class CtestLogTest(unittest.TestCase):
    def setUp(self):
        self.run_ = ctest_log.parse(clean_lines(CTEST_LOG.format(build="B")))

    def test_totals_and_lists(self):
        self.assertEqual((self.run_.project, self.run_.total, self.run_.real_secs),
                         ("B", 6, 190.2))
        self.assertEqual([r.num for r in self.run_.failures()], [2, 3, 4, 5])
        self.assertEqual(self.run_.not_run, [(6, "PythonTest.vcan", "Skipped")])

    def test_gtest_failure_gives_its_location_and_detail(self):
        text = ctest_log.describe(self.run_.failures()[0])
        self.assertEqual(text[0], "Failed #2 CoreTest.AWaitEndsOnTime, 4.78 s")
        self.assertEqual(text[1], "  tests/test_clock.cpp:81: Value of: on_time(got)")
        self.assertIn("    Actual: false", text)

    def test_a_timeout_names_the_last_case_started(self):
        text = ctest_log.describe(self.run_.failures()[1])
        self.assertEqual(text[-1], "  last case started: app::Undo::test_steps(move the page)")
        self.assertEqual(len(text), 2)

    def test_a_crash_keeps_its_exit_code_and_time_on_the_next_line(self):
        crash = self.run_.failures()[2]
        self.assertEqual((crash.status, crash.secs), ("Exception: Exit code 0xc0000005", 0.05))
        self.assertIn("  last case started: CrashTest.Null", ctest_log.describe(crash))

    def test_qttest_failure_gives_its_loc(self):
        text = ctest_log.describe(self.run_.failures()[3])
        self.assertTrue(text[1].startswith("  E:/src/tests/qml/tst_edit.qml:42: app::Edit"))

    def test_python_traceback_gives_its_last_frame(self):
        lines = ["FAIL: test_x (m.T)", "Traceback (most recent call last):",
                 '  File "/w/tests/test_m.py", line 9, in test_x',
                 "    self.assertEqual(1, 2)", "AssertionError: 1 != 2"]
        self.assertEqual(ctest_log.first_error(lines),
                         ["/w/tests/test_m.py:9: AssertionError: 1 != 2"])

    def test_github_prefixes_are_stripped(self):
        lines = clean_lines("build\tRun ctest\t2026-11-30T12:00:00.1234567Z  1/1 Test #1: A.b "
                            "....***Failed  0.10 sec\nbuild\tRun ctest\t2026-11-30T12:00:01Z x")
        self.assertEqual([r.name for r in ctest_log.parse(lines).failures()], ["A.b"])

    def test_tabs_in_a_plain_log_are_kept(self):
        self.assertEqual(clean_lines("a\tb\tc\n\t 2 - X (Failed)"), ["a\tb\tc", "\t 2 - X (Failed)"])


class BuildLogTest(unittest.TestCase):
    def setUp(self):
        self.run_ = build_log.parse(clean_lines(BUILD_LOG))
        self.text = build_log.describe(self.run_)

    def test_steps_errors_and_warnings_are_counted(self):
        self.assertEqual(len(self.run_.steps), 4)
        self.assertEqual(self.run_.warnings, 1)
        self.assertEqual(self.run_.stopped, "ninja: build stopped: subcommand failed.")

    def test_a_shared_first_error_is_shown_once_with_a_count(self):
        self.assertEqual(self.text[:4], [
            "FAILED core/CMakeFiles/core.dir/a.cpp.obj",
            "  E:/src/core/include/x.h:12: C2065: 'n': undeclared identifier",
            "  +1 more errors in this step",
            "  same first error in 1 other failed steps"])
        self.assertNotIn("FAILED core/CMakeFiles/core.dir/b.cpp.obj", self.text)

    def test_link_errors_name_the_object_and_a_locked_binary(self):
        self.assertIn('  test_core.cpp.obj: LNK2019: unresolved external symbol "int f(void)" '
                      "referenced in function main", self.text)
        self.assertIn("  " + build_log._LOCKED_HINT, self.text)

    def test_gnu_errors_without_ninja_steps_fall_back_to_error_lines(self):
        run = build_log.parse(["/w/core/a.cpp:12:3: error: 'n' was not declared",
                               "/usr/bin/ld: a.o: in function `main':",
                               "a.cpp:(.text+0x5): undefined reference to `f()'",
                               "collect2: error: ld returned 1 exit status"])
        text = build_log.describe(run)
        self.assertEqual(text[0], "/w/core/a.cpp:12: 'n' was not declared")
        self.assertIn("a.cpp: undefined reference to `f()'", text)


CLOSING = """\
const char* closing_skip(const Op& o, Engine* e)
{
    if (sweeps(c)) {
        return nullptr;
    }
    if (module_held(o, e)) {
        return "skipped: held";
    }
    return closing_stopped ? "stopped" : nullptr;
}
"""

FINDINGS = """\
1. core/closing.h:3 (`if (sweeps(c)) return nullptr;`), medium. A sweep skips `closing_skip`'s \
`closing_stopped` check and `module_held`; `helper_elsewhere` keeps it.
2. core/closing.h:40 (`return closing_maybe_fails(c);`), low. This might drop `no_such_gate`.
3. core/missing.h:1 (`x`), low. A file the commit lacks.
- No cite at all, just prose about `closing_skip`.
"""


class FindingsTest(unittest.TestCase):
    """The pre-check of a reviewer's findings against a commit."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "core").mkdir()
        (root / "core" / "closing.h").write_text(CLOSING, encoding="utf-8")
        (root / "core" / "other.h").write_text("void helper_elsewhere();\n", encoding="utf-8")
        git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        for args in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "base"]):
            subprocess.run(git + args, check=True, capture_output=True)
        self.root = root
        self.repo = findings.Repo(str(root), "HEAD")

    def tearDown(self):
        self.tmp.cleanup()

    def facts(self):
        return [findings.check(f, self.repo) for f in findings.parse(FINDINGS)]

    def test_text_findings_are_split_and_cited(self):
        parsed = findings.parse(FINDINGS)
        self.assertEqual([(f.file, f.line) for f in parsed],
                         [("core/closing.h", 3), ("core/closing.h", 40), ("core/missing.h", 1),
                          (None, None)])
        self.assertEqual(parsed[0].quote, "if (sweeps(c)) return nullptr;")
        self.assertEqual(parsed[0].names,
                         ["closing_skip", "closing_stopped", "module_held", "helper_elsewhere"])

    def test_a_block_written_on_one_line_matches_ignoring_braces(self):
        line, ok = self.facts()[0]
        self.assertTrue(ok, line)
        self.assertIn("quote at 3, ignoring braces", line)
        self.assertIn("names: 3 of 4 in the file; helper_elsewhere in core/other.h", line)

    def test_an_invented_quote_name_and_hedge_are_reported(self):
        line, ok = self.facts()[1]
        self.assertFalse(ok)
        self.assertEqual(line, "2 core/closing.h:40: quote NOT in file; names: 0 of 1 in the "
                               "file; no_such_gate NOWHERE; hedged ('might')")

    def test_a_missing_file_and_a_missing_cite_fail(self):
        facts = self.facts()
        self.assertEqual(facts[2], ("3 core/missing.h:1: FILE NOT at this commit", False))
        self.assertEqual(facts[3], ("4 no file:line cite", False))

    def test_an_exact_quote_far_from_its_line_fails(self):
        exact = findings.Finding(1, "", "core/closing.h", 40, "return nullptr;")
        self.assertEqual(findings.check(exact, self.repo), (
            "1 core/closing.h:40: quote at 4 (FAR from cited 40)", False))
        near = findings.Finding(1, "", "core/closing.h", 5, "return nullptr;")
        self.assertEqual(findings.check(near, self.repo), (
            "1 core/closing.h:5: quote at 4 (near cited 5)", True))

    def test_json_findings_and_the_cli(self):
        source = self.root / "f.json"
        source.write_text('[{"claim": "`closing_skip` returns early", "file": "core/closing.h",'
                          ' "line": 6, "quote": "if (module_held(o, e)) {"}]', encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = cli.main(["findings", str(source), "--repo", str(self.root)])
        self.assertEqual(status, 0)
        self.assertEqual(out.getvalue().splitlines()[1],
                         "1 core/closing.h:6: quote at 6; names: 1 of 1 in the file")


class CliTest(BuildTreeCase):
    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = cli.main(list(argv))
        return status, out.getvalue()

    def test_ctest_reads_the_build_dir_from_the_log_and_flags_a_stale_binary(self):
        os.utime(self.src / "t.cpp")
        log = Path(self.tmp.name) / "ctest.log"
        log.write_text(CTEST_LOG.format(build=self.build.as_posix()).replace(
            "CoreTest.AWaitEndsOnTime", "CoreTest.One"), encoding="utf-8")
        status, out = self.run_cli("ctest", str(log))
        self.assertEqual(status, 1)
        self.assertIn("4 failed, 1 not run, 190.2 s", out.splitlines()[0])
        self.assertIn("binary Release/test_core.exe: STALE", out)
        self.assertIn("rebuild before reading these failures", out)

    def test_a_clean_log_exits_zero(self):
        log = Path(self.tmp.name) / "ok.log"
        log.write_text(" 1/1 Test #1: A.b ....   Passed    0.10 sec\n\n"
                       "100% tests passed, 0 tests failed out of 1\n", encoding="utf-8")
        self.assertEqual(self.run_cli("ctest", str(log), "--no-stale"),
                         (0, "ctest ok.log (0 KB): 1 tests, 0 failed\n"))

    def test_stale_lists_only_stale_binaries(self):
        self.assertEqual(self.run_cli("stale", "--build-dir", str(self.build))[0], 0)
        os.utime(self.src / "core" / "x.h")
        status, out = self.run_cli("stale", "--build-dir", str(self.build))
        self.assertEqual(status, 1)
        self.assertEqual(out.splitlines()[1].split(":")[0], "Release/test_core.exe")

    def test_build_digest_exit_status(self):
        log = Path(self.tmp.name) / "build.log"
        log.write_text(BUILD_LOG, encoding="utf-8")
        status, out = self.run_cli("build", str(log))
        self.assertEqual(status, 1)
        self.assertTrue(out.startswith("build build.log (1 KB): 4 failed steps, 1 warning lines"))

    def test_a_missing_log_is_a_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.run_cli("ctest", "no/such.log")[0], 2)

    def test_runs_as_a_folder_from_another_directory(self):
        done = subprocess.run([sys.executable, str(REPO_ROOT / "agent_tools"), "stale",
                               "--build-dir", str(self.build)], cwd=self.tmp.name,
                              capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("1 binaries checked, 0 stale", done.stdout)


if __name__ == "__main__":
    unittest.main()
