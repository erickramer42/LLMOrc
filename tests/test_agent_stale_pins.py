"""stale_pins on Havne #274's diff and its test_socketcan_clock.cpp at the base (docs/fixtures/agent_stale_pins), and on small diffs."""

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

from agent_tools import stale_pins  # noqa: E402

FIXTURES = REPO_ROOT / "docs" / "fixtures" / "agent_stale_pins"
MESSAGE = "a time in ms from 0 to 1000"
CLOCK = "tests/test_socketcan_clock.cpp"


def read(name: str) -> str:
    return (FIXTURES / name).read_bytes().decode("utf-8")


def patch(path: str, old: str, new: str) -> str:
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-{old}\n+{new}\n"


class TempRepo:
    def __init__(self, files: Dict[str, str], diff: str):
        self.dir = tempfile.TemporaryDirectory()
        self.root, self.diff = self.dir.name, diff
        for rel, text in files.items():
            target = Path(self.root, rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text.encode("utf-8"))
        self.run(["init", "-q"])
        self.run(["add", "-A"])
        self.run(["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "c"])
        self.head = self.run(["rev-parse", "HEAD"])[1].strip()

    def run(self, args: List[str]) -> Tuple[int, str]:
        done = subprocess.run(["git", "-C", self.root, *args], capture_output=True, check=False)
        return done.returncode, done.stdout.decode("utf-8", "replace")

    def git(self, args: List[str]) -> Tuple[int, str]:
        return (0, self.diff) if args[0] == "diff" else self.run(args)

    def find(self) -> stale_pins.Stale:
        return stale_pins.find(self.git, "b" * 40, self.head)

    def close(self):
        self.dir.cleanup()


def found(files: Dict[str, str], diff: str) -> stale_pins.Stale:
    repo = TempRepo(files, diff)
    try:
        return repo.find()
    finally:
        repo.close()


class Havne274(unittest.TestCase):
    def test_the_message_test_the_gap_test_and_no_common_number_are_reported(self):
        stale = found({CLOCK: read("test_socketcan_clock.cpp"),
                       "tests/test_other.cpp": "".join(f'x({i}, "1000 km/h");\n' for i in range(8))},
                      read("havne_274.diff"))
        self.assertIn((CLOCK, 159, MESSAGE), [(h.path, h.line, h.literal) for h in stale.hits])
        self.assertIn((CLOCK, 157, "1001"), [(h.path, h.line, h.literal) for h in stale.hits])
        self.assertTrue(all(h.literal != "1000" for h in stale.hits))
        self.assertGreater(stale.common["1000"], 8)
        self.assertIn(f'{CLOCK}:159: old {MESSAGE!r} is still here: '
                      'EXPECT_NE(c.detail.find("a time in ms from 0 to 1000"), std::string::npos)',
                      stale_pins.describe(stale))

    def test_the_diff_names_the_old_message_and_not_the_new_one(self):
        old = stale_pins.removed_literals(read("havne_274.diff"))
        self.assertIn(MESSAGE, old)
        self.assertNotIn("a time in ms from 0 to 60000", old)
        self.assertNotIn("ECUIO_REQUEST_GAP_MAX_MS", old)


class Cases(unittest.TestCase):
    def test_table(self):
        pin = 'check(r, "a frame count from 1 to 15");\n'
        cases = [
            ("a test pins the old message", {"tests/test_a.cpp": pin},
             patch("src/p.h", 'w = "a frame count from 1 to 15";', 'w = "a frame count from 1 to 99";'),
             [("tests/test_a.cpp", 1)]),
            ("no test pins the old message", {"tests/test_a.cpp": 'check(r, "something else here");\n'},
             patch("src/p.h", 'w = "a frame count from 1 to 15";', 'w = "a frame count from 1 to 99";'), []),
            ("a test pins the new value", {"tests/test_a.cpp": 'check(r, "a frame count from 1 to 99");\n'},
             patch("src/p.h", 'w = "a frame count from 1 to 15";', 'w = "a frame count from 1 to 99";'), []),
            ("a Linux-only test, a Python test and a golden file are all read",
             {"tests/linux/test_vcan.cpp": pin, "python/tests/test_cli.py": f"assert '{pin[10:-3]}'\n",
              "tests/golden/out.txt": "a frame count from 1 to 15\n", "docs/usage.md": "a frame count from 1 to 15\n"},
             patch("src/p.h", 'w = "a frame count from 1 to 15";', 'w = "a frame count from 1 to 99";'),
             [("python/tests/test_cli.py", 1), ("tests/golden/out.txt", 1), ("tests/linux/test_vcan.cpp", 1)]),
            ("the old text in a source file is not a test", {"src/other.cpp": pin},
             patch("src/p.h", 'w = "a frame count from 1 to 15";', 'w = "a frame count from 1 to 99";'), []),
            ("a literal moved within the diff is not old",
             {"tests/test_a.cpp": pin},
             patch("src/p.h", 'w = "a frame count from 1 to 15";', 'u = "a frame count from 1 to 15";'), []),
            ("a removed constant name", {"tests/test_a.cpp": "use(ECUIO_ERR_OLD_CODE);\n"},
             patch("src/p.h", "ECUIO_ERR_OLD_CODE = 7,", "ECUIO_ERR_NEW_CODE = 7,"), [("tests/test_a.cpp", 1)]),
            ("a number as a whole word", {"tests/test_a.cpp": "a(gap=1001);\nb(11001);\n"},
             patch("src/p.h", "max = 1001;", "max = 60000;"), [("tests/test_a.cpp", 1)]),
            ("a docs-only change", {"tests/test_a.cpp": pin},
             patch("docs/p.md", "a frame count from 1 to 15", "a frame count from 1 to 99"), []),
            ("a name a test pins and a source still defines is live",
             {"tests/test_a.cpp": "use(ECUIO_DIAG_ANSWERED);\n", "src/q.h": "enum { ECUIO_DIAG_ANSWERED = 3 };\n"},
             patch("src/p.h", "ECUIO_DIAG_ANSWERED = 3,", "ECUIO_DIAG_FINISHED = 3,"), []),
            ("a text a test pins and a source still holds is live",
             {"tests/test_a.cpp": pin, "src/q.h": 'v = "a frame count from 1 to 15";\n'},
             patch("src/p.h", 'w = "a frame count from 1 to 15";', 'w = "a frame count from 1 to 99";'), []),
            ("a doc or another test holding the name does not make it live",
             {"tests/test_a.cpp": pin, "tests/helper.cpp": pin, "docs/usage.md": pin, "NOTES.md": pin},
             patch("src/p.h", 'w = "a frame count from 1 to 15";', 'w = "a frame count from 1 to 99";'),
             [("tests/helper.cpp", 1), ("tests/test_a.cpp", 1)]),
        ]
        for name, files, diff, expected in cases:
            with self.subTest(name):
                stale = found(files, diff)
                self.assertEqual(sorted((h.path, h.line) for h in stale.hits), expected)

    def test_more_than_five_lines_of_one_text_are_counted(self):
        text = "".join('check(r, "a frame count from 1 to 15");\n' for _ in range(8))
        stale = found({"tests/test_a.cpp": text},
                      patch("src/p.h", 'w = "a frame count from 1 to 15";', 'w = "a frame count from 1 to 99";'))
        self.assertEqual((len(stale.hits), stale.more), (5, {"a frame count from 1 to 15": 3}))

    def test_a_diff_git_cannot_make_names_nothing(self):
        text = 'check(r, "a frame count from 1 to 15");\n'
        repo = TempRepo({"tests/test_a.cpp": text},
                        patch("src/p.h", 'w = "a frame count from 1 to 15";', 'w = "a frame count from 1 to 99";'))
        try:
            self.assertEqual(len(repo.find().hits), 1)
            got = stale_pins.find(lambda args: (128, repo.diff) if args[0] == "diff" else repo.run(args), "b" * 40, repo.head)
        finally:
            repo.close()
        self.assertEqual(got.hits, [])

    def test_a_diff_git_cannot_read_is_marked_unread(self):
        got = stale_pins.find(lambda args: (128, ""), "b" * 40, "a" * 40)
        self.assertTrue(got.unread)
        self.assertFalse(stale_pins.NONE.unread)


class Renames(unittest.TestCase):
    def test_table(self):
        old, new = "a frame count from 1 to 15", "a frame count from 1 to 99"
        cases = [
            ("one string swapped on a same-shaped line", patch("src/p.h", f'w = "{old}";', f'w = "{new}";'), {old: new}),
            ("the line shape changed", patch("src/p.h", f'w = "{old}";', f'w = make("{new}");'), {}),
            ("a second string changed too", patch("src/p.h", f'w("{old}", "x");', f'w("{new}", "y");'), {}),
            ("a docs file", patch("docs/p.md", f'w = "{old}";', f'w = "{new}";'), {}),
            ("a short text", patch("src/p.h", 'w = "unlocked";', 'w = "open";'), {}),
            ("two new forms for one old", patch("src/p.h", f'w = "{old}";', f'w = "{new}";')
             + patch("src/q.h", f'v = "{old}";', 'v = "a frame count from 1 to 7";'), {}),
            ("an indexed identifier moved up one", patch("src/p.h", 'row = "connectRow_1";', 'row = "connectRow_2";'), {}),
            ("an indexed identifier inside a message", patch("src/p.h", 'w = "no answer on row_1 yet";', 'w = "no answer on row_2 yet";'), {}),
        ]
        for name, diff, expected in cases:
            with self.subTest(name):
                self.assertEqual(stale_pins.renamed_literals(diff), expected)

    def test_find_carries_only_the_renames_a_test_still_pins(self):
        old, new = "a frame count from 1 to 15", "a frame count from 1 to 99"
        diff = patch("src/p.h", f'w = "{old}";', f'w = "{new}";') + patch("src/q.h", 'v = "a gap of five frames";', 'v = "a gap of six frames";')
        stale = found({"tests/test_a.cpp": f'check(r, "{old}");' + chr(10)}, diff)
        self.assertEqual(stale.renames, {old: new})

    def test_an_indexed_name_is_still_flagged_when_gone_but_never_carried_as_a_rename(self):
        stale = found({"tests/test_a.cpp": 'click("connectRow_1");\n'}, patch("src/p.h", 'row = "connectRow_1";', 'row = "connectRow_2";'))
        self.assertEqual(([(h.path, h.literal) for h in stale.hits], stale.renames), ([("tests/test_a.cpp", "connectRow_1")], {}))

    def test_a_name_the_tree_still_defines_is_not_flagged_or_carried(self):
        stale = found({"tests/test_a.cpp": 'check("ECUIO_SUR_LOG_FRAMES");\n', "src/q.h": '#define ECUIO_SUR_LOG_FRAMES 4\n'},
                      patch("src/p.h", 'w = "ECUIO_SUR_LOG_FRAMES";', 'w = "ECUIO_SUR_LOG_ROWS";'))
        self.assertEqual(stale, stale_pins.NONE)

    def test_a_gone_string_is_flagged_and_carried(self):
        stale = found({"tests/test_a.cpp": 'check("a frame count from 1 to 15");\n', "src/q.h": "int x;\n"},
                      patch("src/p.h", 'w = "a frame count from 1 to 15";', 'w = "a frame count from 1 to 99";'))
        self.assertEqual(stale.renames, {"a frame count from 1 to 15": "a frame count from 1 to 99"})

    def test_a_string_with_unlisted_test_lines_is_flagged_but_not_carried(self):
        text = "".join('check(r, "a frame count from 1 to 15");\n' for _ in range(8))
        stale = found({"tests/test_a.cpp": text}, patch("src/p.h", 'w = "a frame count from 1 to 15";', 'w = "a frame count from 1 to 99";'))
        self.assertEqual((len(stale.hits), stale.renames), (5, {}))

    def test_a_short_or_common_word_names_no_pin(self):
        text = "".join('check(r, "unlocked");' + chr(10) for _ in range(8)) + 'a("1 condition");' + chr(10)
        diff = patch("src/p.h", 'w = "unlocked";', 'w = "open";') + patch("src/q.h", 'v = "1 condition";', 'v = "none";')
        self.assertEqual(found({"tests/test_a.cpp": text}, diff), stale_pins.NONE)


if __name__ == "__main__":
    unittest.main()
