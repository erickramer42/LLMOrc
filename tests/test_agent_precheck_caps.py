"""The pre-push size caps: a file, doc page or function a range adds or grows past its cap fails, one already over and not grown passes, and the project's caps setting turns the failure into a warning; on real git repos."""

import clean_env  # noqa: F401  # isort: skip
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import lane_config, precheck, precheck_caps  # noqa: E402

DOCS_SIZE = "LINES = 300\nEXEMPT = ()\n\n\ndef cap(path):\n    return 400 if path.startswith('docs/guides/') else LINES\n"


def py_function(name, body_lines):
    return f"def {name}():\n" + "".join(f"    x{i} = {i}\n" for i in range(body_lines - 1))


def cpp_function(name, body_lines):
    return f"int {name}(int a) {{\n" + "".join(f"    a += {i};\n" for i in range(body_lines - 3)) + "    return a;\n}\n"


def lines(count):
    return "".join(f"# {i}\n" for i in range(count))


def md(count):
    return "".join(f"line {i}\n" for i in range(count))


class Caps(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.repo = Path(self.dir.name)
        self.git("init", "-q", "-b", "main")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files, message):
        for name, text in files.items():
            target = self.repo / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def judged(self, before, after, opts=None):
        base = self.commit({"scripts/docs_size.py": DOCS_SIZE, **before}, "base")
        head = self.commit(after, "head")
        return precheck.caps_check(str(self.repo), base, head, precheck.run_process, opts)

    def test_what_the_range_adds_or_grows_past_a_cap(self):
        cases = {
            "a file grown past 1000 lines": ({"a.py": lines(990)}, {"a.py": lines(1010)}, "a.py: 1010 lines, over the file cap of 1000 and grown from 990"),
            "a new file past 1000 lines": ({}, {"b.py": lines(1001)}, "b.py: 1001 lines, over the file cap of 1000 and grown from 0"),
            "a new Python function past 80": ({}, {"c.py": py_function("big", 81)}, "c.py: big is 81 lines, over the function cap of 80"),
            "a Python function grown past 80": ({"d.py": py_function("big", 85)}, {"d.py": py_function("big", 90)}, "d.py: big is 90 lines, over the function cap of 80 and grown from 85"),
            "a new C++ function past 80": ({}, {"e.cpp": cpp_function("Big", 90)}, "e.cpp: Big is 90 lines, over the function cap of 80"),
            "a doc page past its path's cap": ({}, {"docs/x.md": md(350)}, "docs/x.md: 350 lines, over the doc page cap of 300"),
            "a guide past the guide cap": ({}, {"docs/guides/y.md": md(401)}, "docs/guides/y.md: 401 lines, over the doc page cap of 400"),
        }
        for name, (before, after, expect) in cases.items():
            with self.subTest(name):
                self.setUp()
                result = self.judged(before, after)
                self.assertEqual(result.status, "fail")
                self.assertTrue(result.detail[0].startswith(expect), result.detail)
                self.assertIn("split by purpose in a moves-only commit", result.detail[0])

    def test_what_is_already_over_and_not_grown_passes(self):
        cases = {
            "an untouched long file": ({"a.py": lines(1200)}, {"other.py": "x = 1\n"}),
            "a long file that shrank": ({"a.py": lines(1200)}, {"a.py": lines(1100)}),
            "a long file kept the same length": ({"a.py": lines(1200)}, {"a.py": lines(1199) + "# changed\n"}),
            "a long Python function that did not grow": ({"d.py": py_function("big", 90)}, {"d.py": py_function("big", 90) + "y = 1\n"}),
            "a long C++ function that shrank": ({"e.cpp": cpp_function("Big", 90)}, {"e.cpp": cpp_function("Big", 85)}),
            "a doc page within its path's cap": ({}, {"docs/guides/z.md": md(399)}),
            "a long doc page that did not grow": ({"docs/x.md": md(350)}, {"docs/x.md": md(349) + "edited\n"}),
            "a file at the cap": ({}, {"f.py": lines(1000)}),
            "a function at the cap": ({}, {"g.py": py_function("ok", 80)}),
        }
        for name, (before, after) in cases.items():
            with self.subTest(name):
                self.setUp()
                self.assertIsNone(self.judged(before, after))

    def test_the_setting_makes_it_a_warning(self):
        for setting, status in (("fail", "fail"), ("warn", "warn")):
            with self.subTest(setting):
                self.setUp()
                self.assertEqual(self.judged({}, {"a.py": lines(1001)}, {"mode": setting}).status, status)

    def test_a_failed_size_result_fails_the_precheck(self):
        self.assertTrue(precheck.failed([precheck.Result("size-caps", "fail", ["x"])]))
        self.assertFalse(precheck.failed([precheck.Result("size-caps", "warn", ["x"])]))

    def test_the_setting_is_read_from_the_precheck_section(self):
        cases = {"fail": "", "warn": "", "off": "caps is one of fail, warn"}
        for value, bad in cases.items():
            with self.subTest(value):
                self.assertEqual(precheck_caps.problem({"caps": value}), bad)
        self.assertIn("inside the checkout", precheck_caps.problem({"caps_files": "../x.py"}))
        replay = {"commits": 200, "hits": 0, "false_hits": 0}
        self.assertEqual(precheck_caps.options({"caps_files": "s.py", "checks_off": ["script-modes"], "false_docs": replay}),
                         {"mode": "fail", "files": "s.py", "functions": "", "off": ("script-modes",), "false_docs": replay})

    def test_what_the_project_exempts_or_baselines_passes(self):
        script = "LIMIT = 500\nBASELINE = 'scripts/base.txt'\n\n\ndef exempt(path):\n    return path.startswith('gen/')\n"
        files = {"scripts/lencheck.py": script, "scripts/base.txt": "# rows\nlisted.py\t700\n",
                 "scripts/fn.txt": "# rows\nh.cpp\tBig\t95\t-\n"}
        opts = {"mode": "fail", "files": "scripts/lencheck.py", "functions": "scripts/fn.txt"}
        cases = {
            "an exempt file grown past the cap": ({"gen/a.py": lines(600)}, {"gen/a.py": lines(900)}, True),
            "a baselined file grown within its number": ({"listed.py": lines(600)}, {"listed.py": lines(700)}, True),
            "a baselined file grown past its number": ({"listed.py": lines(600)}, {"listed.py": lines(701)}, False),
            "an unlisted file past the project's own limit": ({"n.py": lines(400)}, {"n.py": lines(501)}, False),
            "a listed function grown within its number": ({"h.cpp": cpp_function("Big", 85)}, {"h.cpp": cpp_function("Big", 95)}, True),
            "a listed function grown past its number": ({"h.cpp": cpp_function("Big", 85)}, {"h.cpp": cpp_function("Big", 96)}, False),
        }
        for name, (before, after, passes) in cases.items():
            with self.subTest(name):
                self.setUp()
                result = self.judged({**files, **before}, after, opts)
                self.assertEqual(result is None, passes, result)

    def test_lanes_json_takes_caps(self):
        for value, ok in (("warn", True), ("loud", False)):
            with self.subTest(value), tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / "lanes.json").write_text('{"precheck": {"caps": "%s"}}' % value, encoding="utf-8")
                proj = SimpleNamespace(profile=Path(tmp))
                if ok:
                    self.assertEqual(lane_config.precheck(proj), {"caps": "warn"})
                else:
                    with self.assertRaises(lane_config.LaneConfigError):
                        lane_config.precheck(proj)

    def test_a_clang_tidy_project_judges_its_tidy_folders_against_its_baseline(self):
        baseline = ("# Functions allowed past clang-tidy's size thresholds\n"
                    "app/bridge/bridge_diagnostics_text.cpp\tchannelDiagnosticsText\t106\t-\n"
                    "app/bridge/bridge_sessioninfo.cpp\tsessionInfoText\t125\t41\n")
        tidy = "find . | tr '\\\\' '/' | grep -E '/(core|surrogate|cli|app)/|/third_party/wamr_port\\.c$' | grep -E x\n"
        files = {"scripts/tidy.sh": tidy, "scripts/tidy-size-baseline.txt": baseline}
        opts = {"mode": "fail", "files": "", "functions": "scripts/tidy-size-baseline.txt"}
        listed, other = "app/bridge/bridge_diagnostics_text.cpp", "app/bridge/new_text.cpp"
        cases = {
            "a listed function grown to its number": (listed, "channelDiagnosticsText", 100, 106, True),
            "a listed function grown past its number": (listed, "channelDiagnosticsText", 100, 107, False),
            "an unlisted function grown past 80": (other, "newText", 70, 90, False),
            "a function outside the tidy folders": ("tests/core/x_test.cpp", "TEST", 70, 120, True),
            "a Python function in a tidy project": ("scripts/tool.py", "tool", 70, 120, True),
        }
        for name, (path, function, small, big, passes) in cases.items():
            with self.subTest(name):
                self.setUp()
                make = py_function if path.endswith(".py") else cpp_function
                result = self.judged({**files, path: make(function, small)}, {path: make(function, big)}, opts)
                self.assertEqual(result is None, passes, result)


if __name__ == "__main__":
    unittest.main()
