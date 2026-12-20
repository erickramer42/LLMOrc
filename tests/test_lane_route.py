"""The lane inbox a branch's worktree names (ADR-0134): a worktree's lane mark and the file its session saved, with a real git worktree."""

import clean_env  # noqa: F401  # isort: skip
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from agent_tools import lane_status  # noqa: E402
from tasks import lane_route, pipe_inbox  # noqa: E402
from tasks.board import Board  # noqa: E402


def git(where: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=where, check=True, capture_output=True)


class LaneRouteTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo, self.home = self.tmp / "repo", self.tmp / "home"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "dev")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "x")
        self.tree = self.tmp / "tree"
        git(self.repo, "worktree", "add", "-q", "-b", "feat/x", str(self.tree))
        projects = self.tmp / "projects.json"
        projects.write_text('{"projects": {"demo": {"root": "repo"}}}', encoding="utf-8")
        self.find = lane_route.inbox_of(Board(self.tmp / "records" / "tasks", projects), "demo", self.home)

    def mark(self, name: str) -> None:
        (pipe_inbox.git_dir(self.tree) / pipe_inbox.LANE_FILE).write_text(name + "\n", encoding="utf-8")

    def test_the_lane_file_of_the_worktree_holding_the_branch_and_none_otherwise(self):
        self.assertIsNone(self.find("feat/x"))
        self.mark("havne4")
        self.assertEqual(self.find("feat/x"), self.home / ".claude" / "demo-inbox" / "havne4.json")
        self.assertIsNone(self.find("feat/other"))
        self.assertIsNone(lane_route.inbox_of(Board(self.tmp / "records" / "tasks", self.tmp / "none.json"), "demo", self.home)("feat/x"))

    def test_the_hook_and_the_lane_status_command_read_the_same_mark_file(self):
        self.assertEqual(pipe_inbox.LANE_FILE, lane_status.LANE_FILE)


if __name__ == "__main__":
    unittest.main()
