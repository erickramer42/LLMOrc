import clean_env  # noqa: F401  # isort: skip
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tasks import projects


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


class ProjectsPathWorktreeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name).resolve()
        self.main = base / "main"
        self.main.mkdir()
        _git(self.main, "init", "-q")
        _git(self.main, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x")
        self.lane = base / "lane"
        _git(self.main, "worktree", "add", "-q", str(self.lane), "-b", "lane")
        env = {k: v for k, v in os.environ.items() if k != "LLMORCH_PROJECTS_FILE"}
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_linked_worktree_falls_back_to_main_copy(self):
        (self.main / "projects.json").write_text("{}", encoding="utf-8")
        with mock.patch.object(projects, "REPO_ROOT", self.lane):
            self.assertEqual(projects.projects_path(), self.main / "projects.json")

    def test_own_copy_wins_and_missing_everywhere_keeps_local_path(self):
        with mock.patch.object(projects, "REPO_ROOT", self.lane):
            self.assertEqual(projects.projects_path(), self.lane / "projects.json")
            (self.lane / "projects.json").write_text("{}", encoding="utf-8")
            (self.main / "projects.json").write_text("{}", encoding="utf-8")
            self.assertEqual(projects.projects_path(), self.lane / "projects.json")


if __name__ == "__main__":
    unittest.main()
