"""Tests of the symbol pass and agent_tools where on a small C++, QML and Python repository."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from llmorch import index_symbols  # noqa: E402

HEADER = """\
#define COUNTER_MAX 10
typedef struct counter counter_t;
class Base;
class Counter : public Base {
public:
    explicit Counter(int start = 0);
    int tick();
    static constexpr int Limit = 3;
    enum Mode { Up, Down = 2 };
};
"""

SOURCE = """\
#include "counter.h"
// tick() in a comment
Counter::Counter(int start) : m_count(start) {}
int Counter::tick()
{
    const char* s = "tick()";
    return ++m_count;
}
static int helper() { Counter c; return c.tick(); }
"""

QML = """\
Item {
    id: gauge
    property int tick: 0
    signal ticked
    function bump(n) { return n + 1 }
    onTickChanged: gauge.bump(tick)
}
"""

TEST_CPP = """\
TEST(CounterTest, Ticks) {
    Counter c;
    EXPECT_EQ(c.tick(), 1);
}
"""

STATS = '''\
"""Stats."""
LIMIT = 3


class Stats:
    def mean(self, xs):
        return sum(xs) / len(xs)


def summary(xs):
    # mean in a comment
    return Stats().mean(xs)
'''

TEST_PY = """\
from py.stats import Stats


def test_mean():
    assert Stats().mean([1, 2]) == 1.5
"""

FILES = {"lib/counter.h": HEADER, "lib/counter.cpp": SOURCE, "app/Gauge.qml": QML,
         "tests/test_counter.cpp": TEST_CPP, "py/stats.py": STATS,
         "tests/test_stats.py": TEST_PY, "py/broken.py": "def mean(:\n"}


class SitesTest(unittest.TestCase):

    def test_each_language_finds_its_definitions_outside_comments_and_strings(self):
        cases = [
            ("lib/counter.h", HEADER, "tick", [("declaration", 7, "Counter")]),
            ("lib/counter.cpp", SOURCE, "tick", [("function", 4, "Counter"), ("use", 9, "helper")]),
            ("lib/counter.h", HEADER, "Counter",
             [("class", 4, None), ("declaration", 6, "Counter")]),
            ("lib/counter.cpp", SOURCE, "Counter",
             [("function", 3, "Counter"), ("use", 4, None), ("use", 9, "helper")]),
            ("lib/counter.h", HEADER, "Base", [("forward", 3, None), ("use", 4, None)]),
            ("lib/counter.h", HEADER, "COUNTER_MAX", [("macro", 1, None)]),
            ("lib/counter.h", HEADER, "counter_t", [("alias", 2, None)]),
            ("lib/counter.h", HEADER, "Limit", [("variable", 8, "Counter")]),
            ("lib/counter.h", HEADER, "Down", [("enumerator", 9, "Counter")]),
            ("app/Gauge.qml", QML, "Gauge", [("component", 1, None)]),
            ("app/Gauge.qml", QML, "bump", [("function", 5, None), ("use", 6, "onTickChanged")]),
            ("app/Gauge.qml", QML, "tick", [("property", 3, None), ("use", 6, "onTickChanged")]),
            ("tests/test_counter.cpp", TEST_CPP, "tick", [("use", 3, "TEST(CounterTest, Ticks)")]),
            ("py/stats.py", STATS, "mean", [("method", 6, "Stats"), ("use", 12, "summary")]),
            ("py/stats.py", STATS, "LIMIT", [("variable", 2, None)]),
            ("py/stats.py", STATS, "xs", [("use", 6, "Stats.mean"), ("use", 7, "Stats.mean"),
                                          ("use", 10, "summary"), ("use", 12, "summary")]),
        ]
        for path, text, name, want in cases:
            with self.subTest(path=path, name=name):
                got = [tuple(s) for s in index_symbols.sites(text, path, name)]
                self.assertEqual(got, want)
        self.assertIsNone(index_symbols.sites("def mean(:\n", "py/broken.py", "mean"))

    def test_test_files_are_known_by_folder_or_name(self):
        for path, want in [("tests/a.cpp", True), ("python/tests/conftest.py", True),
                           ("core/tst_clock.cpp", True), ("lib/clock_test.py", True),
                           ("lib/attest.py", False), ("app/qml/FrameTest.qml", False)]:
            with self.subTest(path=path):
                self.assertEqual(index_symbols.is_test(path), want)


class WhereTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        for rel, text in FILES.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8")
        self.git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        for args in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "base"]):
            subprocess.run(self.git + args, check=True, capture_output=True)
        self.root = root

    def tearDown(self):
        self.tmp.cleanup()

    def where(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.main(["where", *args, "--repo", str(self.root)])
        return status, out.getvalue().splitlines(), err.getvalue()

    def test_a_symbol_gets_its_definitions_callers_and_tests_at_the_commit(self):
        (self.root / "lib" / "counter.cpp").write_text("int tick() { return 0; }\n",
                                                       encoding="utf-8")
        status, lines, _ = self.where("Counter::tick")
        self.assertEqual(status, 0)
        self.assertRegex(lines[0], r"^where Counter::tick at [0-9a-f]{12}: 2 definitions, "
                                   r"1 callers in 1 files, 1 in tests in 1 files$")
        self.assertEqual(lines[1:], [
            "definitions",
            "  lib/counter.cpp:4 function: int Counter::tick()",
            "  lib/counter.h:7 declaration: int tick();",
            "callers",
            "  lib/counter.cpp:9 in helper: static int helper() { Counter c; return c.tick(); }",
            "tests",
            "  tests/test_counter.cpp:3 in TEST(CounterTest, Ticks): EXPECT_EQ(c.tick(), 1);",
            "left out: 1 definitions in other scopes; 1 uses of a bare tick"])
        _, lines, _ = self.where("Stats.mean")
        self.assertEqual(lines[-1], "left out: 1 files that do not parse: py/broken.py")
        self.assertIn("  tests/test_stats.py:5 in test_mean: assert Stats().mean([1, 2]) == 1.5",
                      lines)

    def test_no_definition_unknown_symbol_or_commit_never_exit_0(self):
        status, lines, _ = self.where("sum")
        self.assertEqual(status, 1)
        self.assertRegex(lines[1], r"^no definition of sum in the code files at [0-9a-f]{12}$")
        self.assertEqual(self.where("nothing_named_this")[0::2],
                         (1, f"no nothing_named_this in the code files at "
                             f"{self.head()[:12]}\n"))
        for args, why in [(["tick", "--commit", "nope"], "no commit 'nope'"),
                          (["a-b"], "not a symbol")]:
            with self.subTest(args=args):
                status, lines, err = self.where(*args)
                self.assertEqual((status, lines), (2, []))
                self.assertIn(why, err)

    def head(self):
        return subprocess.run(self.git + ["rev-parse", "HEAD"], check=True, capture_output=True,
                              text=True).stdout.strip()


if __name__ == "__main__":
    unittest.main()
