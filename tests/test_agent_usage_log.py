"""Tests of the agent tools' usage log: what one call writes, what it never writes, and the usage count."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import VERSION, usage_log  # noqa: E402
from agent_tools import __main__ as cli  # noqa: E402

SECRET = "Private_Name_42"


class UsageLogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.log = self.dir / "usage.jsonl"
        env = mock.patch.dict(os.environ, {usage_log.ENV: str(self.log)})
        env.start()
        self.addCleanup(env.stop)

    def call(self, argv, entry=cli.run, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(stdin)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                status = entry(argv)
            except SystemExit as exc:
                status = exc.code
        return status, out.getvalue(), err.getvalue()

    def rows(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def build_log(self):
        log = self.dir / f"{SECRET}.log"
        log.write_text(f"[1/2] Building CXX object {SECRET}.cpp.obj\n", encoding="utf-8")
        return log

    def test_one_line_holds_sizes_status_and_time_but_no_argument_or_text(self):
        log = self.build_log()
        status, out, err = self.call(["build", str(log)])
        [row] = self.rows()
        self.assertEqual(set(row), {"utc", "command", "in_bytes", "out_bytes", "err_bytes",
                                    "exit", "secs", "version"})
        self.assertEqual((row["command"], row["exit"], row["version"]), ("build", status, VERSION))
        self.assertEqual(row["in_bytes"], log.stat().st_size)
        self.assertEqual(row["out_bytes"], len(out.encode("utf-8")))
        self.assertEqual(row["err_bytes"], len(err.encode("utf-8")))
        self.assertIn(SECRET, out)
        self.assertNotIn(SECRET, self.log.read_text(encoding="utf-8"))

    def test_stdin_read_counts_as_input(self):
        findings = f"src/{SECRET}.cpp:3 `x`\n"
        status, _, _ = self.call(["findings", "-", "--repo", str(self.dir)], stdin=findings)
        [row] = self.rows()
        self.assertEqual((row["command"], row["exit"], row["in_bytes"]),
                         ("findings", status, len(findings)))

    def test_unwritable_or_off_log_leaves_output_and_status_unchanged(self):
        log = self.build_log()
        expected = self.call(["build", str(log)], entry=cli.main)
        for setting in (str(self.dir), "off"):
            with self.subTest(setting=setting), \
                    mock.patch.dict(os.environ, {usage_log.ENV: setting}):
                self.assertEqual(self.call(["build", str(log)]), expected)
        self.assertEqual(self.rows(), [])

    def test_usage_and_mutant_steps_are_not_logged(self):
        for argv in (["usage"], ["mutants", "plan.json", "--worktree", ".", "--step", "1"]):
            with self.subTest(argv=argv), mock.patch.object(cli, "main", return_value=0):
                self.call(argv)
        self.assertEqual(self.rows(), [])

    def test_a_failed_parse_or_a_raise_is_logged_then_passed_on(self):
        with self.assertRaises(SystemExit):
            with contextlib.redirect_stderr(io.StringIO()):
                cli.run([SECRET])
        with mock.patch.object(cli, "dispatch", side_effect=RuntimeError(SECRET)):
            with self.assertRaises(RuntimeError):
                cli.run(["stale", "--build-dir", str(self.dir)])
        first, second = self.rows()
        self.assertEqual((first["command"], first["exit"]), (None, 2))
        self.assertEqual((second["command"], second["exit"], second["raised"]),
                         ("stale", 1, "RuntimeError"))
        self.assertNotIn(SECRET, self.log.read_text(encoding="utf-8"))

    def test_usage_counts_each_command_since_a_date(self):
        lines = [usage_log.entry("where", 0, 4096, 0, 0, 0.4, VERSION),
                 usage_log.entry("where", 0, 1024, 0, 1, 0.2, VERSION),
                 usage_log.entry("ctest", 9000, 512, 0, 1, 1.0, VERSION),
                 usage_log.entry(None, 0, 0, 90, 2, 0.0, VERSION)]
        lines[2]["utc"] = "2026-01-01T00:00:00Z"
        self.log.write_text("".join(json.dumps(r) + "\n" for r in lines) + "{cut\n",
                            encoding="utf-8")
        status, out, _ = self.call(["usage", "--since", "2026-06-01"])
        self.assertEqual(status, 0)
        self.assertEqual(out.splitlines(), [
            f"usage {self.log}: 3 calls since 2026-06-01, 1 unreadable lines",
            "where: 2 calls (exit 0: 1, 1: 1), output median 2.5 KB, max 4.0 KB, "
            "input 0 KB, median 0.30 s",
            "unknown: 1 calls (exit 2: 1), output median 0.0 KB, max 0.0 KB, "
            "input 0 KB, median 0.00 s"])
        status, out, _ = self.call(["usage", "--json"])
        self.assertEqual(json.loads(out)["commands"]["ctest"]["in_bytes"], 9000)
        self.assertEqual(len(self.log.read_text(encoding="utf-8").splitlines()), 5)


if __name__ == "__main__":
    unittest.main()
