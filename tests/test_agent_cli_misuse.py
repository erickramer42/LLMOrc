"""agent_tools' answers to its commonest wrong calls: -h, an unknown command and no --project with two github projects."""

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

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import cli_parser, review, usage_log  # noqa: E402


def call(*argv: str):
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ, {usage_log.ENV: "off"}), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            status = cli.run(list(argv))
        except SystemExit as exc:
            status = exc.code
    return status, out.getvalue(), err.getvalue()


class HelpTest(unittest.TestCase):
    def test_top_level_help_lists_the_names_in_a_few_lines_and_points_at_a_commands_help(self):
        status, out, _ = call("-h")
        _, names = cli_parser.build_parser()
        self.assertEqual(status, 0)
        self.assertLess(len(out.encode("utf-8")), 2048)
        self.assertLess(len(out.splitlines()), 15)
        self.assertTrue(all(name in out for name in names))
        self.assertEqual(out.count(cli_parser.HELP_POINTER), 1)

    def test_a_commands_own_help_and_the_reference_keep_their_full_text(self):
        status, out, _ = call("flake-history", "-h")
        self.assertEqual(status, 0)
        self.assertIn("--kind", out)
        parser, _ = cli_parser.build_parser()
        self.assertIn("A ctest case's or CI job's pass or fail", parser.full_help())

    def test_a_bare_call_prints_one_short_usage_line(self):
        status, out, err = call()
        self.assertEqual((status, out), (2, ""))
        self.assertLess(len(err.encode("utf-8")), 300)
        self.assertIn("usage: python -m agent_tools <command> [args]", err)

    def test_a_commands_usage_and_error_name_the_command_not_the_short_usage(self):
        status, out, _ = call("tests", "-h")
        self.assertEqual(status, 0)
        self.assertTrue(out.startswith("usage: python -m agent_tools tests"), out[:80])
        status, _, err = call("tests", "--bogus")
        self.assertEqual(status, 2)
        self.assertNotIn("<command> [args]", err)
        self.assertIn("python -m agent_tools tests: error:", err)


class UnknownChoiceTest(unittest.TestCase):
    def test_an_unknown_command_names_the_nearest_and_one_help_pointer_not_the_list(self):
        status, out, err = call("flake-histroy", "x")
        self.assertEqual((status, out), (2, ""))
        self.assertIn("unknown command 'flake-histroy'; nearest: flake-history", err)
        self.assertIn("python -m agent_tools -h lists them all", err)
        self.assertNotIn("choose from", err)
        self.assertLess(len(err.encode("utf-8")), 400)

    def test_a_name_close_to_none_says_so(self):
        _, _, err = call("zzqx")
        self.assertIn("unknown command 'zzqx'; nothing close", err)

    def test_a_short_choice_list_is_still_listed_whole(self):
        status, _, err = call("roadmap", "list", "--state", "shut")
        self.assertEqual(status, 2)
        self.assertIn("invalid choice: 'shut' (choose from", err)

    def test_the_misuse_line_logged_is_the_short_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "usage.jsonl"
            with mock.patch.dict(os.environ, {usage_log.ENV: str(log)}), \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                cli.run(["dispach"])
            row = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((row["command"], row["exit"]), (None, 2))
        self.assertIn("unknown command 'dispach'", row["error"])


class ProjectFromFolderTest(unittest.TestCase):
    """Two projects with github: the working directory under one's root or worktree folder picks it, git or not."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        for folder in ("one", "one/inner", "two/.trees/lane-a/src", "jobs/job-1", "elsewhere"):
            (self.base / folder).mkdir(parents=True, exist_ok=True)
        projects = self.base / "projects.json"
        projects.write_text(json.dumps({"projects": {
            "one": {"root": "one", "github": "o/one"},
            "inner": {"root": "one/inner", "github": "o/inner"},
            "two": {"root": "two", "github": "o/two", "worktrees": ".trees",
                    "dispatch": {"worktree_root": "jobs"}},
            "local": {"root": "elsewhere"}}}), encoding="utf-8")
        patch = mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(projects)})
        patch.start()
        self.addCleanup(patch.stop)
        here = os.getcwd()
        self.addCleanup(os.chdir, here)

    def picked(self, folder: str) -> str:
        os.chdir(self.base / folder)
        return review.project(None).name

    def test_a_folder_under_a_root_or_a_worktree_folder_names_its_project(self):
        cases = {"one": "one", "two/.trees/lane-a/src": "two", "jobs/job-1": "two", "one/inner": "inner"}
        for folder, name in cases.items():
            with self.subTest(folder=folder):
                self.assertEqual(self.picked(folder), name)

    def test_a_folder_in_no_project_still_asks_for_project(self):
        with self.assertRaises(review.ReviewError) as caught:
            self.picked("elsewhere")
        self.assertIn("pass --project", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
