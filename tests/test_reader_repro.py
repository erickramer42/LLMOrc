"""A hosted reader's own repro test (tasks/reader_repro.py): its shape, its finding, its reading and its run at the head."""

import clean_env  # noqa: F401  # isort: skip
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import dispatch_hand_read, projects, reader_repro, repro_runner  # noqa: E402
from tasks.projects import ReproRule  # noqa: E402

GOOD = {"path": "tests/test_probe.py", "text": "x = 1\n", "command": "python -m unittest tests.test_probe"}
UNIT_FAIL = "F\n======\nFAIL: test_x (tests.test_probe.T)\nTraceback:\nAssertionError: 2 != 3\nRan 1 test\nFAILED (failures=1)\n"
UNIT_IMPORT = "E\n======\nERROR: test_probe (unittest.loader._FailedTest)\nImportError: Failed to import test module\n"
PYTEST_FAIL = "F\nFAILED tests/test_probe.py::test_x - assert 2 == 3\n1 failed in 0.02s\n"
PYTEST_TYPE = "F\nFAILED tests/test_probe.py::test_x - TypeError: bad operand\n1 failed in 0.02s\n"


def finding(n: int, **extra) -> dict:
    return {"file": "src/a.py", "line": n, "claim": f"claim {n}", "fix": "fix it", "severity": "serious", **extra}


class Shape(unittest.TestCase):
    def test_only_a_new_file_s_path_its_text_and_one_command_are_a_test(self):
        self.assertEqual(reader_repro.normalize({**GOOD, "path": " tests/test_probe.py ", "command": " python x.py "}),
                         {**GOOD, "command": "python x.py"})
        bad = {"not a dict": "tests/t.py", "no path": {**GOOD, "path": None}, "no text": {**GOOD, "text": "  \n"},
               "no command": {**GOOD, "command": ""}, "two lines": {**GOOD, "command": "python a.py\npython b.py"},
               "absolute": {**GOOD, "path": "/etc/t.py"}, "up": {**GOOD, "path": "tests/../../t.py"},
               "backslash": {**GOOD, "path": "tests\\t.py"}, "drive": {**GOOD, "path": "C:t.py"},
               "git folder": {**GOOD, "path": ".git/hooks/pre-commit"}, "long path": {**GOOD, "path": "a" * 201},
               "long text": {**GOOD, "text": "x" * (reader_repro.MAX_TEXT + 1)}, "nul": {**GOOD, "text": "a\x00"},
               "long command": {**GOOD, "command": "python " + "x" * reader_repro.MAX_COMMAND}}
        for name, value in bad.items():
            with self.subTest(name):
                self.assertIsNone(reader_repro.normalize(value))

    def test_each_test_is_numbered_among_the_kept_findings_and_at_most_three_run(self):
        raw = [finding(1), {"claim": "malformed, dropped", "repro": GOOD}, finding(2, repro=GOOD), finding(3, repro={"path": 1}),
               finding(4, repro=GOOD), "junk", finding(5, repro=GOOD), finding(6, repro=GOOD)]
        got = reader_repro.tests(raw, dispatch_hand_read.finding, 20)
        self.assertEqual([t["finding"] for t in got], [2, 4, 5])
        self.assertEqual(set(got[0]), {"finding", "path", "text", "command"})
        self.assertEqual([t["finding"] for t in reader_repro.tests(raw, dispatch_hand_read.finding, 4)], [2, 4])
        self.assertEqual(reader_repro.tests("not a list", dispatch_hand_read.finding, 20), [])

    def test_only_a_failed_assertion_supports_its_finding(self):
        cases = [("unittest assertion", repro_runner.FAILS, UNIT_FAIL, reader_repro.SUPPORTS),
                 ("pytest assertion", repro_runner.FAILS, PYTEST_FAIL, reader_repro.SUPPORTS),
                 ("gtest assertion", repro_runner.FAILS, "[  FAILED  ] Suite.Case\n", reader_repro.SUPPORTS),
                 ("import error", repro_runner.FAILS, UNIT_IMPORT, reader_repro.BROKEN),
                 ("assertion beside an error", repro_runner.FAILS, UNIT_FAIL + UNIT_IMPORT, reader_repro.BROKEN),
                 ("syntax error", repro_runner.FAILS, "  File \"t.py\", line 2\nSyntaxError: invalid syntax\n", reader_repro.BROKEN),
                 ("ran nothing", repro_runner.FAILS, "Ran 0 tests in 0.000s\nNO TESTS RAN\n", reader_repro.BROKEN),
                 ("pytest ran nothing", repro_runner.FAILS, "===== no tests ran in 0.01s =====\n", reader_repro.BROKEN),
                 ("another exception", repro_runner.FAILS, PYTEST_TYPE, reader_repro.UNREAD),
                 ("an exit with no log", repro_runner.FAILS, "", reader_repro.UNREAD),
                 ("passes", repro_runner.PASSES, UNIT_FAIL, repro_runner.PASSES),
                 ("timeout", repro_runner.TIMEOUT, UNIT_FAIL, repro_runner.TIMEOUT),
                 ("refused", repro_runner.REFUSED, "", repro_runner.REFUSED),
                 ("error", repro_runner.ERROR, UNIT_FAIL, repro_runner.ERROR)]
        for name, status, log, want in cases:
            with self.subTest(name):
                self.assertEqual(reader_repro.reading({"status": status, "log_tail": log}), want)


class FakeRunner:
    def __init__(self, result):
        self.result, self.calls = result, []

    def __call__(self, proj, rule, head, command, **kw):
        self.calls.append((head, command, kw))
        return dict(self.result)


class Proj:
    def __init__(self, rule):
        self.repro = rule


class Runs(unittest.TestCase):
    ITEMS = [{"finding": n, "path": f"tests/test_p{n}.py", "text": "x\n", "command": "python -m unittest"} for n in (1, 2, 3)]

    def test_each_test_is_a_new_file_at_the_head_under_the_rule_s_per_head_and_a_row_in_order(self):
        runner = FakeRunner({"status": repro_runner.FAILS, "exit": 1, "log_tail": "x" * 5000 + UNIT_FAIL, "wall_s": 0.5,
                             "network": "env"})
        got = reader_repro.run(Proj(ReproRule(allow=(("python",),), per_head=2)), "h" * 40, self.ITEMS, runner)
        self.assertEqual([r["finding"] for r in got], [1, 2])
        self.assertEqual(runner.calls[0][:2], ("h" * 40, "python -m unittest"))
        self.assertEqual((runner.calls[0][2]["files"], runner.calls[0][2]["fresh"]), ({"tests/test_p1.py": "x\n"}, True))
        row = got[0]
        self.assertEqual((row["status"], row["exit"], row["reading"], row["supports"], row["network"]),
                         (repro_runner.FAILS, 1, reader_repro.SUPPORTS, True, "env"))
        self.assertEqual(len(row["log_tail"]), reader_repro.LOG_CHARS)

    def test_no_rule_refuses_each_and_the_pass_time_stops_the_rest(self):
        runner = FakeRunner({"status": repro_runner.PASSES, "exit": 0, "log_tail": "OK"})
        got = reader_repro.run(None, "h" * 40, self.ITEMS, runner)
        self.assertEqual(([r["status"] for r in got], runner.calls), ([repro_runner.REFUSED] * 3, []))
        self.assertFalse(any(r["supports"] for r in got))
        ticks = iter([0.0, 0.0, 61.0, 61.0, 61.0])
        got = reader_repro.run(Proj(ReproRule(allow=(("python",),), pass_s=60)), "h" * 40, self.ITEMS, runner,
                               clock=lambda: next(ticks))
        self.assertEqual([r["status"] for r in got], [repro_runner.PASSES, repro_runner.REFUSED, repro_runner.REFUSED])
        self.assertIn("60 seconds", got[1]["reason"])


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.autocrlf=false",
                           *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class AtTheHead(unittest.TestCase):
    """The reader's test run for real: a head whose `add` is wrong, a test of it, and the head's own files left alone."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        root = self.tmp / "proj"
        (root / "tests").mkdir(parents=True)
        (root / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
        (root / "tests" / "__init__.py").write_text("", encoding="utf-8")
        (root / "tests" / "test_calc.py").write_text("HEAD'S OWN\n", encoding="utf-8")
        git(self.tmp, "init", "-q", "-b", "main", str(root))
        git(root, "add", ".")
        git(root, "commit", "-q", "-m", "base")
        self.head, self.root = git(root, "rev-parse", "HEAD"), root
        (self.tmp / "projects.json").write_text(json.dumps({"projects": {"demo": {
            "root": str(root), "worktrees": "../wts",
            "repro": {"allow": ["python -m unittest"], "timeout_s": 60}}}}), encoding="utf-8")
        self.proj = projects.load_project("demo", self.tmp / "projects.json")

    def item(self, n, path, text):
        return {"finding": n, "path": path, "text": text, "command": f"python -m unittest {path[:-3].replace('/', '.')}"}

    def test_a_failing_assertion_supports_and_an_import_error_a_passing_test_or_a_head_file_do_not(self):
        body = "import unittest\nimport calc\n\nclass T(unittest.TestCase):\n    def test_add(self):\n        {}\n"
        items = [self.item(1, "tests/test_probe_a.py", body.format("self.assertEqual(calc.add(2, 3), 5)")),
                 self.item(2, "tests/test_probe_b.py", "import no_such_module\n"),
                 self.item(3, "tests/test_calc.py", body.format("self.assertEqual(calc.add(2, 3), 5)"))]
        got = reader_repro.run(self.proj, self.head, items)
        self.assertEqual([(r["finding"], r["reading"], r["supports"]) for r in got],
                         [(1, reader_repro.SUPPORTS, True), (2, reader_repro.BROKEN, False), (3, repro_runner.ERROR, False)])
        self.assertIn("in the tree at the head", got[2]["reason"])
        passing = reader_repro.run(self.proj, self.head, [self.item(1, "tests/test_probe_c.py",
                                                                   body.format("self.assertEqual(calc.add(2, 3), -1)"))])
        self.assertEqual((passing[0]["reading"], passing[0]["supports"]), (repro_runner.PASSES, False))
        self.assertEqual((self.root / "tests" / "test_calc.py").read_text(encoding="utf-8"), "HEAD'S OWN\n")
        self.assertEqual(git(self.root, "status", "--porcelain"), "")


if __name__ == "__main__":
    unittest.main()
