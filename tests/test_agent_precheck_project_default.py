"""precheck with no --project takes the project whose root holds the checkout, and refuses in one line when none does."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import cli_precheck, lane_config  # noqa: E402


def init(root: Path):
    root.mkdir(parents=True)
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True, capture_output=True)


class ProjectDefault(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.first, self.second, self.other = base / "first", base / "second", base / "other"
        for root in (self.first, self.second, self.other):
            init(root)
        projects = base / "projects.json"
        projects.write_text(json.dumps({"projects": {
            "first": {"root": str(self.first), "github": "o/first"},
            "second": {"root": str(self.second), "github": "o/second"}}}), encoding="utf-8")
        patch = mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(projects)})
        patch.start()
        self.addCleanup(patch.stop)

    @staticmethod
    def args(repo):
        return SimpleNamespace(project=None, repo=str(repo), install_hook=False, pre_push=False)

    def test_the_project_whose_root_holds_the_repo_is_the_default(self):
        self.assertEqual(cli_precheck._precheck_project(self.args(self.second)).name, "second")

    def test_a_repo_in_no_project_is_refused_in_one_line_naming_project(self):
        with self.assertRaises(lane_config.LaneConfigError) as caught:
            cli_precheck._precheck_project(self.args(self.other))
        message = str(caught.exception)
        self.assertEqual((message.count("\n"), "--project" in message), (0, True))

    def test_the_parity_report_of_a_repo_in_no_project_is_a_refusal_not_a_crash(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            status = cli.main(["precheck", "--repo", str(self.other), "--parity-report"])
        self.assertEqual(status, 2)
        self.assertIn("pass --project", err.getvalue())


if __name__ == "__main__":
    unittest.main()
