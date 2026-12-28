"""Tests of the agent tools' usage log: what one call writes, what it never writes, its caller, and the usage count."""

import clean_env  # noqa: F401  # isort: skip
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
        os.environ.pop(usage_log.CALLER_ENV, None)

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
        self.assertEqual(set(row), {"utc", "caller", "command", "in_bytes", "out_bytes",
                                    "err_bytes", "exit", "secs", "version"})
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
        self.assertNotIn(SECRET, json.dumps(second))

    def test_a_misuse_logs_its_first_error_line_and_no_other_exit_does(self):
        missing = self.dir / "missing.log"
        status, _, _ = self.call(["build"])
        self.assertEqual(status, 2)
        self.call(["build", str(missing)])
        parse, tool = self.rows()
        self.assertTrue(parse["error"].endswith("error: the following arguments are required: log"))
        self.assertEqual((tool["exit"], tool["error"]), (2, f"no such log: {missing}"))
        failed = usage_log.entry("build", 0, 0, 9, 1, 0.0, VERSION, err="boom\n")
        self.assertNotIn("error", failed)

    def in_dir(self, folder: Path):
        here = Path.cwd()
        os.chdir(folder)
        self.addCleanup(os.chdir, here)

    def linked_worktree(self) -> Path:
        common = self.dir / "main" / ".git"
        (common / "worktrees" / "lane").mkdir(parents=True)
        lane = self.dir / "lane-checkout"
        (lane / "src").mkdir(parents=True)
        (lane / ".git").write_text(f"gitdir: {common / 'worktrees' / 'lane'}\n", encoding="utf-8")
        return lane / "src"

    def test_the_caller_is_the_flag_else_the_env_else_the_repo_name_else_unknown(self):
        lane = self.linked_worktree()
        cases = [(["--caller", "lane-a"], "lane-b", lane, "lane-a"),
                 (["--caller=lane-a"], "", lane, "lane-a"),
                 ([], "lane-b", lane, "lane-b"),
                 ([], " ", lane, "main"),
                 ([], "", self.dir, "unknown")]
        for flag, env, cwd, _ in cases:
            with mock.patch.dict(os.environ, {usage_log.CALLER_ENV: env}):
                self.in_dir(cwd)
                self.call(["stale", "--build-dir", str(self.dir), *flag])
        self.assertEqual([row["caller"] for row in self.rows()], [c[-1] for c in cases])

    def test_every_subcommand_but_usage_logs_its_own_name(self):
        _, names = cli.build_parser()
        logged = [name for name in names if name != "usage"]
        with mock.patch.object(cli, "dispatch", return_value=0):
            for name in logged:
                self.call([name])
        self.assertEqual([row["command"] for row in self.rows()], logged)

    def test_a_failed_parse_still_names_its_flagged_caller(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            cli.run(["nosuch", "--caller", "lane-a"])
        self.assertEqual(self.rows()[0]["caller"], "lane-a")

    def test_a_plain_checkout_reads_as_its_folder_name_not_its_path(self):
        (self.dir / "proj" / ".git").mkdir(parents=True)
        (self.dir / "proj" / "a" / "b").mkdir(parents=True)
        self.assertEqual(usage_log.caller(cwd=self.dir / "proj" / "a" / "b"), "proj")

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
            "exit 2 (a refused call): 1 of 3 calls (33.3%), by command:",
            "  unknown: 1 of 1 (100.0%)",
            "caller unknown: 3 calls",
            "  where: 2 calls (exit 0: 1, 1: 1), output median 2.5 KB, max 4.0 KB, "
            "input 0 KB, median 0.30 s",
            "  unknown: 1 calls (exit 2: 1), output median 0.0 KB, max 0.0 KB, "
            "input 0 KB, median 0.00 s"])
        status, out, _ = self.call(["usage", "--json"])
        self.assertEqual(json.loads(out)["callers"]["unknown"]["ctest"]["in_bytes"], 9000)
        self.assertEqual(json.loads(out)["misuse"], {"calls": 4, "exit_2": 1, "share": 0.25, "commands": {
            "unknown": {"calls": 1, "exit_2": 1, "share": 1.0}}})
        self.assertEqual(len(self.log.read_text(encoding="utf-8").splitlines()), 5)

    def test_usage_reports_each_commands_exit_2_share_over_every_caller(self):
        lines = ([usage_log.entry("board", 0, 0, 0, 0, 0.1, VERSION, who="a")] * 3
                 + [usage_log.entry("board", 0, 0, 9, 2, 0.1, VERSION, who="b"),
                    usage_log.entry("tests", 0, 0, 9, 2, 0.1, VERSION, who="a"),
                    usage_log.entry("tests", 0, 0, 9, 2, 0.1, VERSION, who="b"),
                    usage_log.entry("where", 0, 0, 0, 1, 0.1, VERSION, who="a")])
        self.log.write_text("".join(json.dumps(r) + "\n" for r in lines), encoding="utf-8")
        _, out, _ = self.call(["usage"])
        self.assertEqual(out.splitlines()[1:4], ["exit 2 (a refused call): 3 of 7 calls (42.9%), by command:",
                                                 "  tests: 2 of 2 (100.0%)", "  board: 1 of 4 (25.0%)"])

    def test_usage_groups_by_caller_reads_old_lines_as_unknown_and_filters_one(self):
        old = usage_log.entry("where", 0, 0, 0, 0, 0.1, VERSION)
        del old["caller"]
        lines = [old, usage_log.entry("ci", 0, 0, 0, 0, 0.1, VERSION, who="havne1"),
                 usage_log.entry("ci", 0, 0, 0, 1, 0.1, VERSION, who="havne1")]
        self.log.write_text("".join(json.dumps(r) + "\n" for r in lines), encoding="utf-8")
        _, out, _ = self.call(["usage"])
        self.assertEqual([line for line in out.splitlines() if line.startswith("caller")],
                         ["caller havne1: 2 calls", "caller unknown: 1 calls"])
        _, out, _ = self.call(["usage", "--caller", "unknown", "--json"])
        self.assertEqual(json.loads(out)["callers"], {"unknown": mock.ANY})
        self.assertEqual(list(json.loads(out)["callers"]["unknown"]), ["where"])


if __name__ == "__main__":
    unittest.main()
