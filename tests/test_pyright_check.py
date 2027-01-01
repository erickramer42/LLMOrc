"""Tests of scripts/pyright_check.py's files, new errors and verdict, and agent_tools/precheck_types.py's reading of it."""
import clean_env  # noqa: F401  # isort: skip
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

from agent_tools import precheck, precheck_types

ROOT = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("pyright_check", ROOT / "scripts" / "pyright_check.py")
pyright_check = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(pyright_check)
Diag = pyright_check.Diag


def z(*words):
    return "\0".join(words) + "\0"


class ChangedFiles(unittest.TestCase):
    def test_each_status_maps_a_checked_head_path_to_its_base_path(self):
        include = ["agent_tools", "orchestrator.py"]
        for name, status, want in (
                ("modified", z("M", "agent_tools/a.py"), {"agent_tools/a.py": "agent_tools/a.py"}),
                ("added", z("A", "agent_tools/new.py"), {"agent_tools/new.py": None}),
                ("renamed", z("R090", "agent_tools/old.py", "agent_tools/new.py"), {"agent_tools/new.py": "agent_tools/old.py"}),
                ("copied", z("C075", "agent_tools/a.py", "agent_tools/b.py"), {"agent_tools/b.py": None}),
                ("a top-level file named by include", z("M", "orchestrator.py"), {"orchestrator.py": "orchestrator.py"}),
                ("deleted", z("D", "agent_tools/gone.py"), {}),
                ("outside include", z("M", "docs/x.py"), {}),
                ("a folder named like an include entry", z("M", "agent_tools_old/a.py"), {}),
                ("not Python", z("M", "agent_tools/a.md"), {}),
                ("several", z("M", "agent_tools/a.py", "R100", "agent_tools/b.py", "docs/b.py"),
                 {"agent_tools/a.py": "agent_tools/a.py"})):
            with self.subTest(name):
                self.assertEqual(pyright_check.changed(status, include), want)

    def test_no_include_checks_every_python_file(self):
        self.assertEqual(pyright_check.changed(z("M", "any/where.py"), []), {"any/where.py": "any/where.py"})


class NewErrors(unittest.TestCase):
    def test_errors_match_by_file_rule_and_message_not_line(self):
        moved = Diag("a.py", 40, "reportCallIssue", "Expected 1 argument")
        base = [Diag("a.py", 10, "reportCallIssue", "Expected 1 argument"),
                Diag("a.py", 12, "reportIndexIssue", "fixed since")]
        twice = Diag("a.py", 50, "reportCallIssue", "Expected 1 argument")
        other = Diag("a.py", 60, "reportOptionalMemberAccess", "\"x\" is not a known attribute of \"None\"")
        new, gone = pyright_check.new_errors(base, [moved, twice, other], {"a.py": "a.py"})
        self.assertEqual(new, [twice, other], "one base error covers one head error of the same key, not two")
        self.assertEqual(gone, [Diag("a.py", 12, "reportIndexIssue", "fixed since")])

    def test_a_renamed_files_base_errors_count_under_its_new_name(self):
        base = [Diag("old.py", 3, "reportCallIssue", "m")]
        new, gone = pyright_check.new_errors(base, [Diag("new.py", 3, "reportCallIssue", "m")], {"new.py": "old.py"})
        self.assertEqual((new, gone), ([], []))

    def test_parse_keeps_errors_with_the_first_message_line_and_a_relative_one_based_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp)
            report = {"generalDiagnostics": [
                {"file": str(tree / "pkg" / "a.py"), "severity": "error", "rule": "reportCallIssue",
                 "message": "Expected 1 argument\n  more detail", "range": {"start": {"line": 4, "character": 0}}},
                {"file": str(tree / "pkg" / "a.py"), "severity": "warning", "rule": "reportUnusedImport",
                 "message": "unused", "range": {"start": {"line": 1, "character": 0}}},
                {"file": str(tree / "b.py"), "severity": "error", "message": "Syntax",
                 "range": {"start": {"line": 0, "character": 0}}}]}
            self.assertEqual(pyright_check.parse(report, tree),
                             [Diag("pkg/a.py", 5, "reportCallIssue", "Expected 1 argument"), Diag("b.py", 1, "error", "Syntax")])


class Verdicts(unittest.TestCase):
    def test_no_rule_refuses_so_new_errors_warn(self):
        self.assertEqual(pyright_check.REFUSE, frozenset())
        found = pyright_check.verdict([Diag("a.py", 1, "reportCallIssue", "m")])
        self.assertEqual(found.status, "warn")
        self.assertEqual(found.lines[1], "a.py:1: reportCallIssue: m")

    def test_a_refusing_rule_fails_and_lists_its_errors_first_under_the_cap(self):
        warned = [Diag("a.py", n, "reportOptionalMemberAccess", "m") for n in range(1, 15)]
        refused = Diag("b.py", 9, "reportUndefinedVariable", "\"x\" is not defined")
        found = pyright_check.verdict(warned + [refused], refuse=frozenset({"reportUndefinedVariable"}))
        self.assertEqual(found.status, "fail")
        self.assertEqual(found.lines[0], "1 new errors under a refusing rule, 14 under another")
        self.assertEqual(found.lines[1], refused.show())
        self.assertEqual(found.lines[-1], f"... {15 - pyright_check.SHOWN} more")
        self.assertEqual(pyright_check.verdict([]), pyright_check.Verdict("pass", []))

    def test_the_pin_is_read_from_the_dev_extra(self):
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertRegex(pyright_check.pinned(text) or "", r"^\d+\.\d+\.\d+$")
        self.assertIn("include", pyright_check.settings(text))


class PrecheckReading(unittest.TestCase):
    def test_the_scripts_json_line_maps_to_a_precheck_status(self):
        line = lambda status, lines=(): json.dumps({"pyright_check": status, "lines": list(lines)})  # noqa: E731
        for name, code, out, want in (
                ("pass", 0, line("pass"), ("pass", [])),
                ("warn after other output", 0, "npm notice\n" + line("warn", ["1 new errors", "a.py:1: r: m"]),
                 ("warn", ["1 new errors", "a.py:1: r: m"])),
                ("fail", 1, line("fail", ["x"]), ("fail", ["x"])),
                ("pyright missing", 0, line("skipped", ["pyright is not installed"]), ("skipped", ["pyright is not installed"])),
                ("a tool error never refuses", 1, line("error", ["pyright exited 3"]), ("skipped", ["pyright exited 3"])),
                ("an unknown status", 0, line("odd"), ("skipped", ["scripts/pyright_check.py said 'odd'"])),
                ("no JSON", 1, "\nTraceback (most recent call last):\n",
                 ("skipped", ["scripts/pyright_check.py gave no verdict (exit 1): Traceback (most recent call last):"]))):
            with self.subTest(name):
                self.assertEqual(precheck_types.verdict(code, out), want)

    def test_precheck_runs_the_checkouts_script_and_skips_a_checkout_without_one(self):
        calls = []

        def run(argv, cwd, env):
            calls.append((argv, cwd))
            return 0, json.dumps({"pyright_check": "pass", "lines": []})

        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(precheck_types.check(tmp, "b", "h", run, precheck.Result))
            self.assertEqual(calls, [])
            (Path(tmp) / "scripts").mkdir()
            (Path(tmp) / precheck_types.SCRIPT).write_text("", encoding="utf-8")
            got = precheck_types.check(tmp, "b", "h", run, precheck.Result)
        self.assertEqual(got, precheck.Result("pyright", "pass", []))
        self.assertEqual(calls, [([sys.executable, precheck_types.SCRIPT, "check", "b", "h", "--json"], tmp)])


if __name__ == "__main__":
    unittest.main()
