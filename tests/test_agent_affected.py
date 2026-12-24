"""agent_tools affected on temp git repositories whose files carry Havne-style Testing headers."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import affected  # noqa: E402

CMAKE = """add_executable(test_bridge test_bridge.cpp)
gtest_discover_tests(test_bridge)
add_test(NAME CheckTest.SelfTest
    COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/../scripts/check.py selftest)
foreach(_py IN LISTS _python_tests)
    add_test(NAME PythonTest.${_name}
        COMMAND ${Python3_EXECUTABLE} ${CMAKE_SOURCE_DIR}/python/tests/run.py ${_py})
endforeach()
add_test(NAME QmlTest.${_qml_name} COMMAND test_qml -input ${_qml_test})
"""

BASE = {
    "tests/CMakeLists.txt": CMAKE,
    "tests/test_bridge.cpp": "TEST_F(BridgeTest, Relays) {}\nTEST(RelayTest, Holds) {}\n",
    "app/relay.cpp": "// File/layer: app/relay.cpp\n"
                     "// Testing: UNIT: BridgeTest.Relay* (test_bridge); QML: QmlTest.settings,\n"
                     "//          QmlTest.phone* (test_qml); BENCH\n"
                     "// Testing is not the header's second line.\nint relay;\n",
    "app/btstream.cpp": "// Testing: CI android-build (compiles it); BENCH, Vehicle\nint s;\n",
    "app/ghost.cpp": "// Testing: UNIT: GhostTest (test_core)\nint g;\n",
    "app/gone.cpp": "// Testing: UNIT: RelayTest (test_bridge)\nint gone;\n",
    "python/havne/export.py": "# Testing: PythonTest.test_export, test_session, test_vcan\nX = 1\n",
    "python/havne/vcan.py": "# Testing: UNIT: SocketCanTest (test_vcan)\nY = 1\n",
    "python/tests/run.py": "R = 1\n",
    "python/tests/test_export.py": "def test_x():\n    pass\n",
    "python/tests/test_session.py": "def test_y():\n    pass\n",
    "python/tests/test_vcan.py": "def test_z():\n    pass\n",
    "scripts/check.py": "C = 1\n",
    "README.md": "# Readme\n",
}


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c",
                           "user.email=t@example.invalid", *args],
                          capture_output=True, text=True, check=True).stdout.strip()


def commit(root: Path, files: dict, gone=()) -> str:
    """A commit that writes the files and deletes the gone paths; its id."""
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8", newline="\n")
    for path in gone:
        (root / path).unlink()
    git(root, "add", "-A")
    git(root, "commit", "-qm", "c")
    return git(root, "rev-parse", "HEAD")


def touched(files: dict) -> dict:
    return {path: text + "\n" for path, text in files.items()}


def call(*argv: str) -> tuple:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = cli.main(list(argv))
    return status, out.getvalue(), err.getvalue()


class RepoCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        git(self.root, "init", "-q")
        self.base = commit(self.root, BASE)

    def affected(self, spec: str):
        return affected.find(str(self.root), spec)

    def by_path(self, answer) -> dict:
        return {f.path: f for f in answer.files}


class HeaderTest(unittest.TestCase):
    def test_the_header_and_its_continuation_lines(self):
        cases = [
            ("// File\n// Testing: UNIT: ATest (t);\n//          BTest (t)\n// prose\n",
             "UNIT: ATest (t); BTest (t)"),
            ("# Testing: UNIT, its self-test (ctest VTest.SelfTest); run by\n"
             "#          scripts/verify.sh\n#\n", "UNIT, its self-test (ctest VTest.SelfTest); "
                                                  "run by scripts/verify.sh"),
            (" * Testing: QML: QmlTest.alerts\n *   QmlTest.log\n", "QML: QmlTest.alerts QmlTest.log"),
            ("// Testing: ATest\n// BTest is not part of it\n", "ATest"),
            ("int x;\n// see Testing: below\n", None),
            ("\n" * affected.HEADER_LINES + "// Testing: ATest\n", None),
        ]
        for text, want in cases:
            with self.subTest(text=text[:30]):
                self.assertEqual(affected.header(text), want)

    def test_stated_names(self):
        stems = {"test_export": ["py/test_export.py"], "test_vcan": ["py/test_vcan.py"],
                 "session_test": ["py/session_test.py"]}
        cases = [
            ("UNIT: BridgeTest.Relay* (test_bridge); QmlTest.settings, QmlTest.phone*; BENCH",
             [("BridgeTest.Relay*", False), ("QmlTest.settings", False),
              ("QmlTest.phone*", False)]),
            ("PythonTest.test_export, session_test, test_vcan",
             [("py/test_export.py", True), ("py/session_test.py", True),
              ("py/test_vcan.py", True)]),
            ("UNIT: SocketCanTest (test_vcan); test_vcan's suites", [("SocketCanTest", False)]),
            ("PythonTest.test_export; SocketCanTest (test_vcan)",
             [("py/test_export.py", True), ("SocketCanTest", False)]),
            ("BridgeTest's keep-awake cases. CoreTest.", [("BridgeTest", False),
                                                         ("CoreTest", False)]),
            ("CI android-build compiles it; BENCH and Vehicle", []),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual([tuple(c) for c in affected.stated(text, stems)], want)

    def test_registrations_resolve_paths_and_read_a_computed_name_as_a_wildcard(self):
        self.assertEqual(affected.registrations("tests/CMakeLists.txt", CMAKE), [
            ("CheckTest.SelfTest", ["scripts/check.py"]),
            ("PythonTest.*", ["python/tests/run.py"]),
            ("QmlTest.*", [])])
        self.assertEqual(affected.registrations("CMakeLists.txt", "add_test(NAME)\nadd_test()\n"), [])

    def test_the_ctest_pattern(self):
        cases = [
            (["BridgeTest.Relay*", "BridgeTest", "QmlTest.settings", "QmlTest.phone*",
              "QmlTest.phone_x", "PythonTest.*"],
             r"^(BridgeTest\.|PythonTest\.|QmlTest\.phone|QmlTest\.settings$)"),
            (["CheckTest.SelfTest"], r"^CheckTest\.SelfTest$"),
            (["QmlTest.settings", "QmlTest.settings_*"], r"^(QmlTest\.settings$|QmlTest\.settings_)"),
            ([], ""),
        ]
        for names, want in cases:
            with self.subTest(names=names):
                self.assertEqual(affected.ctest_regex(names), want)


class AffectedTest(RepoCase):
    def test_each_changed_file_names_its_tests_or_none(self):
        head = commit(self.root, touched({p: BASE[p] for p in (
            "app/relay.cpp", "app/btstream.cpp", "app/ghost.cpp", "python/havne/export.py",
            "python/havne/vcan.py", "python/tests/run.py", "python/tests/test_vcan.py",
            "tests/test_bridge.cpp", "README.md")}) | {"scripts/check.py": "C = 2\n"},
            gone=["app/gone.cpp"])
        status, out, _ = call("affected", f"{self.base[:9]}..{head[:9]}", "--repo", str(self.root))
        self.assertEqual(status, 1)
        lines = out.splitlines()
        self.assertEqual(lines[0], f"affected {self.base[:12]}..{head[:12]}: 11 files changed, "
                                   "9 name tests, 2 name none")
        self.assertEqual(lines[1], r"ctest -R '^(BridgeTest\.|CheckTest\.SelfTest$|GhostTest\.|"
                                   r"PythonTest\.|QmlTest\.phone|QmlTest\.settings$|RelayTest\.|"
                                   r"SocketCanTest\.)'")
        self.assertEqual(lines[2], "pytest python/tests/test_export.py python/tests/test_session.py "
                                   "python/tests/test_vcan.py")
        self.assertEqual(lines[3], "named, but no TEST macro or add_test registers the suite: "
                                   "GhostTest (app/ghost.cpp), SocketCanTest (python/havne/vcan.py)")
        self.assertEqual(lines[4], "no test named for: README.md, app/btstream.cpp")
        self.assertEqual(lines[5], "  app/btstream.cpp: Testing: CI android-build (compiles it); "
                                   "BENCH, Vehicle")
        self.assertIn("  app/gone.cpp: RelayTest (Testing header)", lines)
        files = self.by_path(self.affected(f"{self.base}..{head}"))
        self.assertEqual({p: ([c.name for c in files[p].cites], files[p].how) for p in (
            "scripts/check.py", "tests/test_bridge.cpp", "python/tests/test_vcan.py")}, {
            "scripts/check.py": (["CheckTest.SelfTest"], ["add_test"]),
            "tests/test_bridge.cpp": (["BridgeTest", "RelayTest"], ["its TEST macros"]),
            "python/tests/test_vcan.py": (["python/tests/test_vcan.py"], ["a pytest file"])})

    def test_json_gives_each_file(self):
        head = commit(self.root, {"python/tests/conftest.py": "F = 1\n"},
                      gone=["python/tests/test_session.py"])
        status, out, _ = call("affected", f"{self.base}..{head}", "--repo", str(self.root),
                              "--json")
        answer = json.loads(out)
        self.assertEqual(status, 1)
        self.assertEqual(answer["pytest"], ["python/tests"])
        self.assertEqual({f["path"]: (f["status"], f["pytest"], f["how"]) for f in answer["files"]},
                         {"python/tests/conftest.py": ("A", ["python/tests"], ["a conftest"]),
                          "python/tests/test_session.py": ("D", [], [])})
        self.assertEqual(answer["version"], cli.VERSION)

    def test_an_old_literal_a_test_still_holds_is_listed_and_a_new_one_is_not(self):
        old, new = 'needs a count from 1 to 15', 'needs a count from 1 to 99'
        base = commit(self.root, {"src/msg.cpp": f'const char* m = "{old}";\n',
                                  "tests/test_msg.cpp": f'find("{old}");\n',
                                  "tests/linux/test_vcan.cpp": f'find("{old}");\n'})
        head = commit(self.root, {"src/msg.cpp": f'const char* m = "{new}";\n',
                                  "tests/test_msg.cpp": f'find("{new}");\n'})
        answer = self.affected(f"{base}..{head}")
        self.assertEqual([(h.path, h.line) for h in answer.stale.hits], [("tests/linux/test_vcan.cpp", 1)])
        lines, _ = affected.describe(answer)
        self.assertIn(f"old literal still in a test: tests/linux/test_vcan.cpp:1 '{old}'", lines)
        _, out, _ = call("affected", f"{base}..{head}", "--repo", str(self.root), "--json")
        self.assertEqual(json.loads(out)["stale_pins"][0]["path"], "tests/linux/test_vcan.cpp")
        quiet = commit(self.root, {"README.md": "# x\n"})
        self.assertEqual(self.affected(f"{head}..{quiet}").stale.hits, [])

    def test_a_range_the_pin_finder_cannot_read_says_not_read_not_none(self):
        head = commit(self.root, touched({"app/relay.cpp": BASE["app/relay.cpp"]}))
        with mock.patch.object(affected.stale_pins, "find", return_value=affected.stale_pins.UNREAD):
            lines, _ = affected.describe(self.affected(f"{head}~1..{head}"))
            _, out, _ = call("affected", f"{head}~1..{head}", "--repo", str(self.root), "--json")
        self.assertIn(affected.stale_pins.NOT_READ, lines)
        self.assertEqual((json.loads(out)["stale_pins"], json.loads(out)["stale_pins_unread"]), ([], True))

    def test_exit_0_when_every_file_names_a_test(self):
        head = commit(self.root, touched({"app/relay.cpp": BASE["app/relay.cpp"]}))
        status, out, _ = call("affected", f"{self.base}..{head}", "--repo", str(self.root))
        self.assertEqual(status, 0)
        self.assertNotIn("no test named", out)

    def test_three_dots_start_from_the_merge_base(self):
        git(self.root, "checkout", "-q", "-b", "side")
        side = commit(self.root, touched({"app/relay.cpp": BASE["app/relay.cpp"]}))
        git(self.root, "checkout", "-q", "-")
        main = commit(self.root, touched({"README.md": BASE["README.md"]}))
        self.assertEqual([f.path for f in self.affected(f"{side}..{main}").files],
                         ["README.md", "app/relay.cpp"])
        three = self.affected(f"{side}...{main}")
        self.assertEqual((three.base, [f.path for f in three.files]), (self.base, ["README.md"]))

    def test_a_long_answer_is_cut_to_about_a_kilobyte(self):
        many = {f"app/f{i:02}.cpp": f"// Testing: UNIT: BridgeTest.Case{i:02}\n" for i in range(40)}
        head = commit(self.root, many)
        status, out, _ = call("affected", f"{self.base}..{head}", "--repo", str(self.root))
        self.assertEqual(status, 0)
        self.assertLess(len(out.encode("utf-8")), 2000)
        self.assertRegex(out.splitlines()[-1], r"^\.\.\. \d+ more files \(--json lists each\)$")

    def test_no_change_and_unreadable_ranges(self):
        self.assertEqual(call("affected", f"{self.base}..{self.base}", "--repo", str(self.root))[:2],
                         (0, f"affected {self.base[:12]}..{self.base[:12]}: no files changed\n"))
        for spec in ("HEAD", f"{self.base}..nosuch", "a..b..c"):
            with self.subTest(spec=spec):
                status, out, err = call("affected", spec, "--repo", str(self.root))
                self.assertEqual((status, out), (2, ""))
                self.assertIn("cannot list affected tests", err)


if __name__ == "__main__":
    unittest.main()
