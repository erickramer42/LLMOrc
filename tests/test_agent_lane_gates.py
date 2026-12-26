"""The start and clear gates' checks on real git repositories: work another lane holds, unannounced folds, unpushed or uncommitted work at a clear."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import sys
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import cli_lanes, lane_gates  # noqa: E402
from tests.test_agent_prune import Case, git  # noqa: E402

HEAD = ["## Sessions", "", "| Session | Task |", "|---|---|"]


class GateCase(Case):

    def rows(self, *rows):
        self.write_board(HEAD + [f"| {lane} | {task} |" for lane, task in rows])

    def start(self, lane, text):
        return lane_gates.start_problem(self.proj, lane, text)


class StartTests(GateCase):

    def test_a_start_naming_a_branch_or_worktree_another_running_lane_holds_is_refused_naming_it(self):
        self.branch("feat/a")
        self.rows(("lane2", "feat/a: reading"), ("lane3", "cleared"))
        found = self.start("lane3", "You are lane3. Fix feat/a first.")
        self.assertIn("branch feat/a is held by lane2", found)
        self.assertIn("worktree feat-a is held by lane2", self.start("lane3", "You are lane3. Work in feat-a."))
        self.assertIsNone(self.start("lane3", "You are lane3. Work on feat/other."))

    def test_the_lane_itself_a_cleared_lane_and_the_trunk_hold_nothing_against_a_start(self):
        self.branch("feat/a")
        self.branch("feat/b")
        self.rows(("lane2", "feat/a: reading"), ("lane3", "feat/b: cleared"), ("lane4", "cleared"))
        self.assertIsNone(self.start("lane2", "You are lane2. Continue feat/a."))
        self.assertIsNone(self.start("lane4", "You are lane4. Take feat/b from origin/main."))
        self.assertIsNone(self.start("lane4", "You are lane4. Branch off origin/main."))

    def test_more_than_one_pull_request_or_branch_needs_a_fold_line(self):
        self.branch("task-one")
        self.branch("task-two")
        self.rows(("lane3", "cleared"))
        for text in ("You are lane3. Land #12 and #13.", "You are lane3. Merge task-one into task-two."):
            with self.subTest(text):
                self.assertIn("no Fold: line", self.start("lane3", text))
                self.assertIsNone(self.start("lane3", text + "\nFold: one change, two parts."))
        self.assertIsNone(self.start("lane3", "You are lane3. Land #12, which is #12 again; branch task-one."))

    def test_the_refusal_names_the_pull_requests_and_branches_counted(self):
        self.branch("task-one")
        self.branch("task-two")
        self.rows(("lane3", "cleared"))
        found = self.start("lane3", "You are lane3. #4 #5 task-one task-two")
        self.assertIn("2 pull requests (#4, #5) and 2 branches (task-one, task-two)", found)


class ClearTests(GateCase):

    def test_a_lane_clears_only_when_its_worktree_has_nothing_unpushed_or_uncommitted(self):
        folder, _ = self.branch("feat/a")
        self.rows(("lane2", "feat/a: reading"), ("lane3", "feat/none: idle"))
        self.assertIsNone(lane_gates.clear_problem(self.proj, "lane2"))
        (folder / "scratch.txt").write_text("x", encoding="utf-8")
        self.assertIn("1 uncommitted file", lane_gates.clear_problem(self.proj, "lane2"))
        git(folder, "add", "-A")
        git(folder, "commit", "-qm", "more")
        self.assertIn("1 unpushed commit", lane_gates.clear_problem(self.proj, "lane2"))
        self.assertNotIn("uncommitted", lane_gates.clear_problem(self.proj, "lane2"))
        git(folder, "push", "-q", "origin", "feat/a:feat/a")
        self.assertIsNone(lane_gates.clear_problem(self.proj, "lane2"))
        self.assertIsNone(lane_gates.clear_problem(self.proj, "lane3"))

    def test_a_local_only_branch_counts_its_commits_unpushed(self):
        self.branch("feat/a", push=False)
        self.rows(("lane2", "feat/a: reading"))
        self.assertIn("1 unpushed commit", lane_gates.clear_problem(self.proj, "lane2"))


class SetRowTests(GateCase):

    @property
    def board(self):
        return self.root / "state" / "coordination.md"

    def set_row(self, lane, text):
        err = io.StringIO()
        args = Namespace(board_command="set-row", project="havne", key=lane, text=text, field=None, apply=True,
                         dry_run=False, json=False)
        with mock.patch.object(cli_lanes, "_lane_project", return_value=self.proj), contextlib.redirect_stderr(err):
            code = cli_lanes.board_command(args)
        return code, err.getvalue()

    def test_board_set_row_refuses_a_clear_while_the_lane_holds_unpushed_work_with_the_hooks_message(self):
        folder, _ = self.branch("feat/a")
        self.rows(("lane2", "feat/a: reading"), ("lane3", "feat/none: idle"))
        (folder / "scratch.txt").write_text("x", encoding="utf-8")
        before = self.board.read_text(encoding="utf-8")
        code, err = self.set_row("lane2", "cleared")
        self.assertEqual(code, 2)
        self.assertEqual(err.strip(), lane_gates.clear_problem(self.proj, "lane2"))
        self.assertEqual(self.board.read_text(encoding="utf-8"), before)
        self.assertEqual(self.set_row("lane2", "feat/a: still reading")[0], 0)
        self.assertEqual(self.set_row("lane3", "cleared")[0], 0)

    def test_board_set_row_clears_a_lane_with_nothing_left_and_leaves_a_cleared_row_alone(self):
        self.branch("feat/a")
        self.rows(("lane2", "feat/a: reading"))
        self.assertEqual(self.set_row("lane2", "cleared"), (0, ""))
        self.assertIn("| lane2 | cleared |", self.board.read_text(encoding="utf-8"))


class CommandTests(GateCase):

    def run_gate(self, gate, lane, text=""):
        err = io.StringIO()
        args = Namespace(gate=gate, lane=lane, project="havne", projects_file=None)
        with mock.patch("sys.stdin", io.StringIO(text)), contextlib.redirect_stderr(err):
            code = lane_gates.main(args, load=lambda name, path: self.proj)
        return code, err.getvalue()

    def test_exit_codes_pass_refuse_and_unreadable(self):
        self.branch("feat/a")
        self.rows(("lane2", "feat/a: reading"), ("lane3", "cleared"))
        self.assertEqual(self.run_gate("start", "lane3", "You are lane3. Take feat/other.")[0], 0)
        code, err = self.run_gate("start", "lane3", "You are lane3. Take feat/a.")
        self.assertEqual((code, "held by lane2" in err), (2, True))
        self.assertEqual(self.run_gate("clear", "lane2")[0], 0)
        (self.profile / "lanes.json").unlink()
        self.assertEqual(self.run_gate("clear", "lane2")[0], 3)


if __name__ == "__main__":
    unittest.main()
