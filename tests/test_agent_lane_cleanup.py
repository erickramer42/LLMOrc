"""agent_tools lanes --cleanup on real git repositories and a fake gh: each worktree's classes, and unpushed work never removed."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import lane_cleanup, prune  # noqa: E402
from tests.test_agent_prune import NOW, Case, git, pull  # noqa: E402


class CleanupTests(Case):
    maxDiff = None

    def rows(self):
        answer, rows = lane_cleanup.plan(self.proj, run=self.gh, now=NOW)
        return answer, {r.item.name: r for r in rows}

    def test_each_worktree_is_classed_and_unpushed_work_is_kept_where_prune_would_tag_and_remove(self):
        _, merged = self.branch("feat/merged")
        self.branch("feat/extra", extra=True)
        dirty_dir, dirty = self.branch("feat/dirty")
        (dirty_dir / "scratch.txt").write_text("x", encoding="utf-8")
        _, row = self.branch("feat/row")
        _, opened = self.branch("feat/open", push=False)
        self.pulls = [pull(1, "feat/merged", "MERGED", merged), pull(2, "feat/extra", "MERGED", "0" * 40),
                      pull(3, "feat/dirty", "MERGED", dirty), pull(4, "feat/row", "MERGED", row),
                      pull(5, "feat/open", "OPEN", opened)]
        answer, rows = self.rows()
        got = {n: (r.remove, r.merge, r.unpushed, r.uncommitted, r.row, r.reason) for n, r in rows.items()}
        self.assertEqual(got, {
            "feat/merged": (True, "#1 merged", 0, 0, "none", "pull request #1 is merged"),
            "feat/extra": (False, "#2 merged", 1, 0, "none",
                           "1 unpushed commit: push it, or tag it, before removal"),
            "feat/dirty": (False, "#3 merged", 0, 1, "none", "1 uncommitted path"),
            "feat/row": (False, "#4 merged", 0, 0, "havne2", "the Sessions row havne2 holds it"),
            "feat/open": (False, "#5 open", 0, 0, "none", "pull request #5 is open")})
        self.assertTrue(prune.plan(self.proj, run=self.gh, now=NOW, pulls=self.pulls).items)
        self.assertEqual(lane_cleanup.line(rows["feat/extra"]).split(": merge")[0],
                         f"keep feat/extra ({rows['feat/extra'].item.path})")

    def test_a_pushed_branch_with_no_pull_request_counts_nothing_unpushed_and_a_local_one_counts_its_commits(self):
        self.branch("feat/pushed")
        self.branch("feat/local", push=False, extra=True)
        _, rows = self.rows()
        self.assertEqual((rows["feat/pushed"].merge, rows["feat/pushed"].unpushed), ("no pull request", 0))
        self.assertEqual(rows["feat/local"].unpushed, 2)

    def test_apply_removes_only_the_rows_marked_remove_and_never_tags(self):
        folder, merged = self.branch("feat/merged")
        extra_dir, _ = self.branch("feat/extra", extra=True)
        self.pulls = [pull(1, "feat/merged", "MERGED", merged), pull(2, "feat/extra", "MERGED", "0" * 40)]
        answer, rows = lane_cleanup.plan(self.proj, run=self.gh, now=NOW)
        for row in rows:
            row.item = replace(row.item, tag="x" if row.remove else "y")
        done, failed = lane_cleanup.apply(answer, rows, run=self.gh)
        self.assertEqual(failed, 0)
        self.assertFalse(folder.exists())
        self.assertTrue(extra_dir.exists())
        self.assertEqual(git(self.root, "tag", "--list"), "")
        self.assertTrue(any(d.startswith("removed worktree") for d in done))

    def test_the_command_is_a_dry_run_and_apply_needs_cleanup(self):
        folder, merged = self.branch("feat/merged")
        self.pulls = [pull(1, "feat/merged", "MERGED", merged)]
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(lane_cleanup.review, "project", return_value=self.proj), \
                mock.patch.object(lane_cleanup.subprocess, "run", side_effect=self.gh), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.main(["lanes", "--cleanup", "--json"])
            refused = cli.main(["lanes", "--apply"])
        self.assertEqual((status, refused), (0, 2))
        answer = json.loads(out.getvalue())
        self.assertEqual([(w["name"], w["remove"]) for w in answer["worktrees"]], [("feat/merged", True)])
        self.assertTrue(answer["lines"][0].endswith("(dry run, --apply removes)"))
        self.assertTrue(folder.exists())
        self.assertIn("--apply goes with --cleanup", err.getvalue())


if __name__ == "__main__":
    unittest.main()
