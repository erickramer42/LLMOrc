"""weakened_tests on small real git histories: removed cases, fewer assertions, loosened lines, and the Tests-pruned trailer."""

import clean_env  # noqa: F401  # isort: skip
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Dict, List, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import precheck, weakened_tests  # noqa: E402

CLOCK = "tests/clock_test.cpp"
OTHER = "tests/other_test.cpp"
PY = "tests/test_clock.py"
TWO = ("TEST(Clock, Tick) {\n  EXPECT_EQ(1, 1);\n}\n\nTEST(Clock, Gap) {\n  EXPECT_EQ(2, 2);\n  EXPECT_TRUE(ok);\n}\n")
ONE = "TEST(Clock, Tick) {\n  EXPECT_EQ(1, 1);\n}\n"
PY_TWO = ("class T(unittest.TestCase):\n    def test_tick(self):\n        self.assertEqual(1, 1)\n\n"
          "    def test_gap(self):\n        self.assertEqual(2, 2)\n")
PY_ONE = "class T(unittest.TestCase):\n    def test_tick(self):\n        self.assertEqual(1, 1)\n"


class History:
    def __init__(self, before: Dict[str, str], after: Dict[str, str], messages: Tuple[str, ...] = ("change",)):
        self.dir = tempfile.TemporaryDirectory()
        self.root = self.dir.name
        self.run(["init", "-q"])
        self.put(before)
        self.commit("start")
        self.base = self.run(["rev-parse", "HEAD"])[1].strip()
        for gone in set(before) - set(after):
            Path(self.root, gone).unlink()
        for number, message in enumerate(messages):
            self.put(after if number == len(messages) - 1 else {})
            self.commit(message, allow_empty=True)
        self.head = self.run(["rev-parse", "HEAD"])[1].strip()

    def put(self, files: Dict[str, str]):
        for rel, text in files.items():
            target = Path(self.root, rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text.encode("utf-8"))

    def commit(self, message: str, allow_empty: bool = False):
        self.run(["add", "-A"])
        flags = ["--allow-empty"] if allow_empty else []
        self.run(["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", *flags, "-m", message])

    def run(self, args: List[str]) -> Tuple[int, str]:
        done = subprocess.run(["git", "-C", self.root, *args], capture_output=True, check=False)
        return done.returncode, done.stdout.decode("utf-8", "replace")

    def find(self, test_paths: Tuple[str, ...] = ()) -> List[Tuple[str, int, str]]:
        found = weakened_tests.find(self.run, self.base, self.head, test_paths)
        return [(w.path, w.line, w.what) for w in found]

    def close(self):
        self.dir.cleanup()


def seen(before: Dict[str, str], after: Dict[str, str], **kw) -> List[Tuple[str, int, str]]:
    history = History(before, after)
    try:
        return history.find(**kw)
    finally:
        history.close()


def starts(rows: List[Tuple[str, int, str]]) -> List[Tuple[str, int, str]]:
    return [(p, n, w.split(":")[0].split(" (")[0]) for p, n, w in rows]


class Removed(unittest.TestCase):
    def test_table(self):
        gap_gone = [(CLOCK, 5, "test case Clock.Gap was removed"),
                    (CLOCK, 6, "assertion lines: 2 removed, 0 added")]
        py_gap_gone = [(PY, 5, "test case test_gap was removed"), (PY, 6, "assertion lines: 1 removed, 0 added")]
        renamed = TWO.replace("Clock, Gap", "Clock, Interval")
        moved_into = {CLOCK: ONE, OTHER: "TEST(Clock, Gap) {\n  EXPECT_EQ(2, 2);\n  EXPECT_TRUE(ok);\n}\n"}
        for name, before, after, want in (
            ("a C++ case removed", {CLOCK: TWO}, {CLOCK: ONE}, gap_gone),
            ("a Python case removed", {PY: PY_TWO}, {PY: PY_ONE}, py_gap_gone),
            ("a whole test file deleted", {CLOCK: TWO}, {}, [(CLOCK, 1, "test case Clock.Tick was removed"),
                                                              (CLOCK, 5, "test case Clock.Gap was removed"),
                                                              (CLOCK, 2, "assertion lines: 3 removed, 0 added")]),
            ("a C++ case renamed", {CLOCK: TWO}, {CLOCK: renamed}, []),
            ("a Python case renamed", {PY: PY_TWO}, {PY: PY_TWO.replace("test_gap", "test_interval")}, []),
            ("a case moved to another file", {CLOCK: TWO}, moved_into, []),
            ("a case moved up the file", {CLOCK: TWO}, {CLOCK: TWO.split("\n\n")[1] + "\n" + TWO.split("\n\n")[0]
                                                        + "\n"}, []),
            ("a case disabled, not removed", {CLOCK: TWO}, {CLOCK: TWO.replace("Clock, Gap", "Clock, DISABLED_Gap")},
             [(CLOCK, 5, "a skip or DISABLED_ was added")]),
            ("a case re-enabled", {CLOCK: TWO.replace("Clock, Gap", "Clock, DISABLED_Gap")}, {CLOCK: TWO}, []),
            ("a case and its body replaced", {CLOCK: TWO}, {CLOCK: ONE + "\nTEST(Clock, Other) {\n  EXPECT_EQ(3, 3);\n"
                                                                "  EXPECT_TRUE(ok);\n}\n"},
             [(CLOCK, 5, "test case Clock.Gap was removed")]),
            ("an assertion added", {CLOCK: ONE}, {CLOCK: ONE.replace("}\n", "  EXPECT_EQ(2, 2);\n}\n")}, []),
            ("a source file's case", {"src/a.cpp": TWO}, {"src/a.cpp": ONE}, []),
        ):
            with self.subTest(name):
                got = seen(before, after)
                self.assertEqual(starts(got), starts(want), got)

    def test_each_case_reports_its_base_line(self):
        got = seen({CLOCK: TWO}, {CLOCK: ONE})
        self.assertEqual([(p, n) for p, n, w in got if "was removed" in w], [(CLOCK, 5)])


class Loosened(unittest.TestCase):
    CASE = "TEST(Clock, Gap) {\n  %s\n}\n"
    PYCASE = "class T(unittest.TestCase):\n%s    def test_gap(self):\n        %s\n"

    def cpp(self, old, new):
        return seen({CLOCK: self.CASE % old}, {CLOCK: self.CASE % new})

    def py(self, old, new, old_deco="", new_deco=""):
        return seen({PY: self.PYCASE % (old_deco, old)}, {PY: self.PYCASE % (new_deco, new)})

    def test_table(self):
        for name, got, want in (
            ("equality to inequality", self.cpp("EXPECT_EQ(a, 1);", "EXPECT_NE(a, 1);"), "an equality turned"),
            ("equality to a true assertion", self.cpp("EXPECT_EQ(a, 1);", "EXPECT_TRUE(true);"), "can't fail"),
            ("a check to a true assertion", self.cpp("EXPECT_TRUE(ok);", "EXPECT_TRUE(true);"), "can't fail"),
            ("Python equality to inequality", self.py("self.assertEqual(a, 1)", "self.assertNotEqual(a, 1)"),
             "an equality turned"),
            ("Python assert True", self.py("assert a == 1", "assert True"), "can't fail"),
            ("a tolerance raised", self.cpp("EXPECT_NEAR(a, 1.0, 0.01);", "EXPECT_NEAR(a, 1.0, 0.5);"),
             "a tolerance or timeout raised"),
            ("a timeout raised", self.py("self.assertTrue(done.wait(timeout=5))",
                                         "self.assertTrue(done.wait(timeout=60))"), "a tolerance or timeout raised"),
            ("a skip decorator added", self.py("self.assertEqual(a, 1)", "self.assertEqual(a, 1)",
                                               new_deco='    @unittest.skip("later")\n'), "a skip or DISABLED_"),
            ("pytest skip added", self.py("self.assertEqual(a, 1)", "pytest.skip('no')\n        "
                                                                   "self.assertEqual(a, 1)"), "a skip or DISABLED_"),
        ):
            with self.subTest(name):
                hits = [w for p, n, w in got if want in w]
                self.assertEqual(len(hits), 1, got)

    def test_negative_controls_report_nothing(self):
        for name, got in (
            ("a tolerance tightened", self.cpp("EXPECT_NEAR(a, 1.0, 0.5);", "EXPECT_NEAR(a, 1.0, 0.01);")),
            ("another expected value", self.cpp("EXPECT_EQ(a, 1);", "EXPECT_EQ(a, 2);")),
            ("an equality kept", self.cpp("EXPECT_EQ(a, 1);", "EXPECT_EQ(a, 1) << \"why\";")),
            ("a number that is no tolerance", self.cpp("EXPECT_EQ(a, 1);", "EXPECT_EQ(a, 10);")),
            ("an inequality tightened", self.cpp("EXPECT_NE(a, 1);", "EXPECT_EQ(a, 2);")),
            ("a skip already there, moved", seen({PY: "@unittest.skip('x')\ndef a(): pass\n\ndef b(): pass\n"},
                                                 {PY: "def a(): pass\n\n@unittest.skip('x')\ndef b(): pass\n"})),
            ("a skip in a comment", self.cpp("EXPECT_EQ(a, 1);", "EXPECT_EQ(a, 1);\n  // DISABLED_ once")),
        ):
            with self.subTest(name):
                self.assertEqual(got, [])

    def test_a_fewer_assertions_row_names_the_file_and_the_counts(self):
        got = seen({CLOCK: TWO}, {CLOCK: TWO.replace("  EXPECT_TRUE(ok);\n", "")})
        self.assertEqual(got, [(CLOCK, 7, "assertion lines: 1 removed, 0 added (line in the base)")])


class Paths(unittest.TestCase):
    def test_configured_globs_replace_the_default_test_paths(self):
        files = ({"spec/clock.cpp": TWO, "tests/clock_test.cpp": TWO}, {"spec/clock.cpp": ONE, "tests/clock_test.cpp": ONE})
        history = History(*files)
        self.addCleanup(history.close)
        default = {p for p, _, _ in history.find()}
        spec = {p for p, _, _ in history.find(("spec/**",))}
        self.assertEqual((default, spec), ({"tests/clock_test.cpp"}, {"spec/clock.cpp"}))


class Pruned(unittest.TestCase):
    def check(self, *messages, test_paths=()):
        history = History({CLOCK: TWO}, {CLOCK: ONE}, messages)
        self.addCleanup(history.close)
        return precheck.weakened_check(history.root, history.base, history.head, precheck.run_process, test_paths)

    def test_a_warning_without_a_trailer_names_the_fix(self):
        result = self.check("drop a case")
        self.assertEqual(result.status, "warn")
        self.assertTrue(all("restore it, or add a Tests-pruned trailer saying why" in ln for ln in result.detail))
        self.assertTrue(result.detail[0].startswith(f"{CLOCK}:5: test case Clock.Gap was removed"))

    def test_a_trailer_anywhere_in_the_range_makes_a_note_naming_the_reason(self):
        for name, messages in (("the last commit", ("a", "drop\n\nTests-pruned: Gap duplicates Tick")),
                               ("an earlier commit", ("drop\n\nTests-pruned: Gap duplicates Tick", "b"))):
            with self.subTest(name):
                result = self.check(*messages)
                self.assertEqual(result.status, "note")
                self.assertTrue(all("accepted, Tests-pruned: Gap duplicates Tick" in ln for ln in result.detail))
                self.assertNotIn("restore it", " ".join(result.detail))

    def test_a_trailer_with_no_reason_or_not_at_a_line_start_is_no_trailer(self):
        for message in ("drop\n\nTests-pruned:", "drop\n\nTests-pruned:   ", "drop, not Tests-pruned: why",
                        "drop\n\n  Tests-pruned: indented"):
            with self.subTest(message):
                self.assertEqual(self.check(message).status, "warn")

    def test_nothing_weakened_is_no_result(self):
        history = History({CLOCK: ONE}, {CLOCK: ONE + "\nTEST(Clock, New) {\n  EXPECT_EQ(2, 2);\n}\n"})
        self.addCleanup(history.close)
        self.assertIsNone(precheck.weakened_check(history.root, history.base, history.head, precheck.run_process))

    def test_a_diff_git_cannot_read_is_a_note_not_silence(self):
        for check in (lambda run: precheck.weakened_check("r", "b", "h", run),
                      lambda run: precheck.stale_check("r", "b", "h", run)):
            result = check(lambda argv, cwd, env: (128, ""))
            self.assertEqual((result.status, result.detail), ("note", ["not read: git diff failed"]))

    def test_the_run_stays_green_and_the_lines_print_under_the_name(self):
        for messages, status in (("drop",), "warn"), (("drop\n\nTests-pruned: why",), "note"):
            result = self.check(*messages)
            self.assertFalse(precheck.failed([result]))
            text = precheck.describe([result])
            self.assertEqual(result.status, status)
            self.assertTrue(text[0].startswith("weakened-tests: " if status == "note" else "weakened-tests: warn"))
            self.assertTrue(any(ln.startswith(f"  {CLOCK}:6:") for ln in text), text)


if __name__ == "__main__":
    unittest.main()
