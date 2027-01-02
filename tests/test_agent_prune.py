"""agent_tools prune on real git repositories and a fake gh: each keep's reason, each removal, the tag and the refusals."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import git_template  # noqa: E402
from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import prune, prune_install, start_notes  # noqa: E402
from tasks import dispatch_state  # noqa: E402

REAL_RUN = subprocess.run
NOW = 1797300000.0
DAY = time.strftime("%Y%m%d", time.localtime(NOW))


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           *args], capture_output=True, check=True).stdout.decode().strip()


def pull(number, branch, state, head="", base="main", cross=False):
    return {"number": number, "headRefName": branch, "headRefOid": head, "baseRefName": base, "state": state,
            "isCrossRepository": cross}


BOARD_ROWS = ["## Sessions", "", "| Session | Task |", "|---|---|", "| havne2 | feat/row: reading |"]
TEMPLATE = {}


def board_text(lines):
    return "\n".join(lines) + "\n"


def build_case(folder):
    origin, root = folder / "origin.git", folder / "proj"
    git(folder, "init", "-q", "--bare", "-b", "main", str(origin))
    git(folder, "clone", "-q", str(origin), str(root))
    git(root, "checkout", "-q", "-b", "main")
    (root / ".gitignore").write_text("*.log\n", encoding="utf-8")
    (root / "state").mkdir()
    (root / "state" / "coordination.md").write_text(board_text(BOARD_ROWS), encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    git(root, "push", "-q", "origin", "main")
    git(root, "remote", "set-head", "origin", "main")


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name).resolve()
        self.origin, self.root = self.dir / "origin.git", self.dir / "proj"
        git_template.copy_into(git_template.build_once(TEMPLATE, "case", build_case)[0], self.dir)
        self.profile = self.dir / "profile"
        self.profile.mkdir()
        self.write_lanes()
        self.pulls = []
        self.proj = SimpleNamespace(name="havne", root=self.root, github="o/p", github_host="github.com", profile=self.profile)

    def write_board(self, lines):
        (self.root / "state" / "coordination.md").write_text(board_text(lines), encoding="utf-8")

    def write_lanes(self):
        (self.profile / "lanes.json").write_text(json.dumps({
            "template": ["{lane} {task}"],
            "board": {"file": "state/coordination.md", "section": "## Sessions", "max_lines": 40,
                      "max_line_chars": 400}}), encoding="utf-8")

    def branch(self, name, tree=True, push=True, extra=False):
        """A branch with one commit, in a worktree next to the clone when tree; pushed, or with a second local-only commit."""
        folder = self.dir / name.replace("/", "-")
        git(self.root, "worktree", "add", "-q", "-b", name, str(folder), "main")
        (folder / f"{name.replace('/', '-')}.txt").write_text(name, encoding="utf-8")
        git(folder, "add", "-A")
        git(folder, "commit", "-qm", name)
        head = git(folder, "rev-parse", "HEAD")
        if push:
            git(folder, "push", "-q", "origin", f"{name}:{name}")
        if extra:
            (folder / "more.txt").write_text("more", encoding="utf-8")
            git(folder, "add", "-A")
            git(folder, "commit", "-qm", "more")
        if not tree:
            git(self.root, "worktree", "remove", "--force", str(folder))
        return folder, head

    def gh(self, args, **kwargs):
        if args[0] != "gh":
            return REAL_RUN(args, **kwargs)
        if self.pulls is None:
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"HTTP 502")
        return SimpleNamespace(returncode=0, stdout=json.dumps(self.pulls).encode(), stderr=b"")

    def roadmap(self, items):
        (self.root / "roadmap.json").write_text(json.dumps({"version": 1, "items": items}), encoding="utf-8")
        (self.dir / "projects.json").write_text(json.dumps({"projects": {"havne": {
            "root": str(self.root), "github": "o/p", "profile": str(self.profile),
            "roadmap": {"file": "roadmap.json"}}}}), encoding="utf-8")
        patch = mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.dir / "projects.json")})
        patch.start()
        self.addCleanup(patch.stop)

    def land(self, *heads, merge=()):
        """Puts the commits on origin/main: each branch in merge is merged, each head cherry-picked."""
        for name in merge:
            git(self.root, "merge", "-q", "--no-edit", name)
        for head in heads:
            git(self.root, "cherry-pick", head)
        git(self.root, "push", "-q", "origin", "main")

    def origin_has(self, name):
        return bool(git(self.root, "ls-remote", "--heads", "origin", name))

    def plan(self, **kwargs):
        return prune.plan(self.proj, run=self.gh, now=NOW, **kwargs)

    def by_name(self, answer):
        return {i.name: i for i in answer.items}

    def worktrees(self):
        return git(self.root, "worktree", "list", "--porcelain").count("worktree ")


class PlanTests(Case):
    maxDiff = None

    def test_each_branch_is_judged_by_its_pull_request_and_each_guard_names_its_reason(self):
        _, merged = self.branch("feat/merged")
        _, closed = self.branch("feat/closed")
        _, extra = self.branch("feat/extra", extra=True)
        _, opened = self.branch("feat/open")
        self.branch("feat/nopr")
        self.branch("feat/fork")
        self.branch("feat/branchonly", tree=False, push=False)
        lock_dir, locked = self.branch("feat/locked")
        git(self.root, "worktree", "lock", str(lock_dir))
        self.branch("dev")
        dirty_dir, dirty = self.branch("feat/dirty")
        (dirty_dir / "scratch.txt").write_text("x", encoding="utf-8")
        ignored_dir, ignored = self.branch("feat/ignored")
        (ignored_dir / "build.log").write_text("x", encoding="utf-8")
        row_dir, row = self.branch("feat/row")
        lane_dir, _ = self.branch("feat/lane")
        (Path(git(lane_dir, "rev-parse", "--absolute-git-dir")) / "agent_tools-lane").write_text("havne2\n", encoding="utf-8")
        self.pulls = [
            pull(1, "feat/merged", "MERGED", merged), pull(2, "feat/closed", "CLOSED", closed),
            pull(3, "feat/extra", "MERGED", "0" * 40), pull(4, "feat/open", "OPEN", opened),
            pull(5, "feat/fork", "MERGED", "1" * 40, cross=True), pull(6, "feat/locked", "MERGED", locked),
            pull(7, "feat/dirty", "MERGED", dirty), pull(8, "feat/ignored", "MERGED", ignored),
            pull(9, "feat/row", "MERGED", row), pull(10, "feat/lane", "MERGED", "2" * 40),
            pull(11, "dev", "MERGED", "3" * 40), pull(12, "feat/branchonly", "CLOSED", "4" * 40),
            pull(13, "feat/x", "OPEN", "5" * 40, base="dev")]
        items = self.by_name(self.plan())
        got = {name: (item.act, item.reason, item.tag) for name, item in items.items()}
        self.assertEqual(got, {
            "feat/merged": (True, "pull request #1 is merged", ""),
            "feat/closed": (True, "pull request #2 is closed", ""),
            "feat/extra": (True, "pull request #3 is merged", f"prune/feat/extra-{DAY}"),
            "feat/open": (False, "pull request #4 is open", ""),
            "feat/nopr": (False, "no pull request on this branch", ""),
            "feat/fork": (False, "no pull request on this branch", ""),
            "feat/branchonly": (True, "pull request #12 is closed", f"prune/feat/branchonly-{DAY}"),
            "feat/locked": (False, "locked", ""),
            "dev": (False, "a branch that is the default, main or a pull request's base", ""),
            "feat/dirty": (False, "1 uncommitted path", ""),
            "feat/ignored": (True, "pull request #8 is merged", ""),
            "feat/row": (False, "the Sessions row havne2 holds it", ""),
            "feat/lane": (False, "its lane file names havne2", ""),
        })

    def test_a_branch_no_worktree_holds_is_kept_when_a_row_names_it_or_it_is_the_default(self):
        self.branch("feat/row", tree=False)
        self.branch("feat/free", tree=False)
        self.pulls = [pull(1, "feat/row", "MERGED", "0" * 40), pull(2, "feat/free", "MERGED", "0" * 40)]
        got = {n: (i.act, i.reason) for n, i in self.by_name(self.plan()).items()}
        self.assertEqual(got["feat/row"], (False, "the Sessions row havne2 names it"))
        self.assertEqual(got["feat/free"], (True, "pull request #2 is merged"))

    def test_a_detached_tree_goes_only_when_named_as_a_leftover_and_no_open_pull_request_is_at_its_head(self):
        head = git(self.root, "rev-parse", "HEAD")
        for name in ("board-claim-1", "agent-2", "scratch"):
            git(self.root, "worktree", "add", "-q", "--detach", str(self.dir / name), head)
        (self.dir / "agent-2" / "new.txt").write_text("edit", encoding="utf-8")
        self.pulls = []
        got = {n: (i.act, i.reason) for n, i in self.by_name(self.plan()).items()}
        self.assertEqual(got["board-claim-1"], (True, "a detached leftover with no open pull request"))
        self.assertEqual(got["agent-2"], (False, "1 uncommitted path"))
        self.assertEqual(got["scratch"], (False, "detached, not a board-claim-* or agent-* leftover"))
        self.pulls = [pull(5, "feat/y", "OPEN", head)]
        self.assertEqual(self.by_name(self.plan())["board-claim-1"].reason, "pull request #5 is open at its head")

    def test_a_detached_leftover_with_an_unpushed_commit_is_tagged_then_removed(self):
        head = git(self.root, "rev-parse", "HEAD")
        git(self.root, "worktree", "add", "-q", "--detach", str(self.dir / "board-claim-1"), head)
        lost = self.dir / "agent-3"
        git(self.root, "worktree", "add", "-q", "--detach", str(lost), head)
        (lost / "work.txt").write_text("work", encoding="utf-8")
        git(lost, "add", "-A")
        git(lost, "commit", "-qm", "work")
        tip = git(lost, "rev-parse", "HEAD")
        self.pulls = []
        items = self.by_name(self.plan())
        self.assertEqual((items["board-claim-1"].act, items["board-claim-1"].tag), (True, ""))
        self.assertEqual((items["agent-3"].act, items["agent-3"].tag), (True, f"prune/agent-3-{DAY}"))
        done, failed = prune.apply(self.plan(), self.gh)
        self.assertEqual(failed, 0)
        self.assertEqual(git(self.root, "rev-parse", f"prune/agent-3-{DAY}"), tip)
        self.assertEqual(self.worktrees(), 1)

    def test_the_main_checkout_and_the_branch_filter(self):
        self.branch("feat/a")
        self.branch("feat/b")
        self.pulls = [pull(1, "feat/a", "MERGED", "0" * 40), pull(2, "feat/b", "MERGED", "0" * 40)]
        self.assertEqual([i.name for i in self.plan(only="feat/a").items], ["feat/a"])
        self.assertNotIn(str(self.root), [i.path for i in self.plan().items])

    def test_a_table_that_cannot_be_read_refuses_and_a_project_without_lanes_json_has_no_rows(self):
        self.branch("feat/a")
        self.pulls = [pull(1, "feat/a", "MERGED", "0" * 40)]
        (self.root / "state" / "coordination.md").unlink()
        with self.assertRaisesRegex(prune.PruneError, "cannot read the coordination table"):
            self.plan()
        (self.profile / "lanes.json").unlink()
        self.assertTrue(self.by_name(self.plan())["feat/a"].act)

    def test_gh_failing_or_giving_text_refuses(self):
        self.pulls = None
        with self.assertRaisesRegex(prune.PruneError, "gh pr list failed: HTTP 502"):
            self.plan()
        self.pulls = []
        self.proj.github = None
        with self.assertRaisesRegex(prune.PruneError, "no github repository"):
            self.plan()


class LandedByPushTests(Case):
    maxDiff = None

    def setup_landed(self):
        if "landed" not in TEMPLATE:
            self.build_landed()
            git_template.snapshot(TEMPLATE, "landed", self.dir, self.pulls)
            return
        folder, self.pulls = TEMPLATE["landed"]
        git_template.copy_into(folder, self.dir)

    def build_landed(self):
        self.branch("feat/pushed")
        _, cherry = self.branch("feat/cherry", push=False)
        partial_dir, first = self.branch("feat/partial", push=False)
        (partial_dir / "second.txt").write_text("second", encoding="utf-8")
        git(partial_dir, "add", "-A")
        git(partial_dir, "commit", "-qm", "second")
        dirty_dir, dirty = self.branch("feat/dirty")
        (dirty_dir / "scratch.txt").write_text("x", encoding="utf-8")
        _, opened = self.branch("feat/open")
        self.branch("feat/free", tree=False)
        self.branch("feat/lane")
        self.branch("feat/unlanded")
        self.land(cherry, first, merge=("feat/pushed", "feat/dirty", "feat/open", "feat/free"))
        self.pulls = [pull(4, "feat/open", "OPEN", opened)]

    def test_a_branch_with_no_pull_request_goes_when_the_trunk_holds_its_tip_or_every_patch(self):
        self.setup_landed()
        got = {n: (i.act, i.reason, i.tag) for n, i in self.by_name(self.plan()).items() if n != "main"}
        held = "no pull request on this branch, "
        self.assertEqual(got, {
            "feat/pushed": (True, held + "its tip is on the trunk", ""),
            "feat/cherry": (True, held + "every patch is on the trunk", f"prune/feat/cherry-{DAY}"),
            "feat/partial": (False, "no pull request on this branch", ""),
            "feat/dirty": (False, "1 uncommitted path", ""),
            "feat/open": (False, "pull request #4 is open", ""),
            "feat/free": (True, held + "its tip is on the trunk", ""),
            "feat/lane": (False, "no pull request on this branch", ""),
            "feat/unlanded": (False, "no pull request on this branch", ""),
        })

    def later_plan(self):
        return prune.plan(self.proj, run=self.gh, now=time.time() + 10 * 86400, lane_days=1.0)

    def test_a_doing_roadmap_item_keeps_its_lane_and_the_branch_its_id_names(self):
        self.setup_landed()
        lane_dir = self.dir / "feat-lane"
        (Path(git(lane_dir, "rev-parse", "--absolute-git-dir")) / "agent_tools-lane").write_text("llmorc4\n", encoding="utf-8")
        self.land(merge=("feat/lane",))
        self.roadmap([{"id": "free", "state": "doing", "lane": "llmorc9"},
                      {"id": "other", "state": "doing", "lane": "llmorc4"},
                      {"id": "pushed", "state": "done", "lane": "llmorc6"}])
        items = self.by_name(self.later_plan())
        self.assertEqual(items["feat/lane"].reason, "its lane llmorc4 has a doing roadmap item")
        self.assertEqual(items["feat/free"].reason, "the roadmap item free is doing")
        self.assertTrue(items["feat/pushed"].act)
        self.roadmap([])
        items = self.by_name(self.later_plan())
        self.assertTrue(items["feat/lane"].act and items["feat/free"].act)

    def test_a_roadmap_that_cannot_be_read_refuses_and_a_project_without_one_keeps_nothing(self):
        self.setup_landed()
        self.assertTrue(self.by_name(self.plan())["feat/free"].act)
        self.roadmap([])
        (self.root / "roadmap.json").unlink()
        with self.assertRaisesRegex(prune.PruneError, "cannot read the roadmap"):
            self.plan()

    def test_remote_adds_the_origin_branch_only_where_its_tip_is_held_too_and_apply_deletes_it(self):
        self.setup_landed()
        quiet = self.by_name(self.plan())
        self.assertEqual({i.remote for i in quiet.values()}, {""})
        items = self.by_name(self.plan(remote=True))
        pushed = git(self.root, "rev-parse", "feat/pushed")
        self.assertEqual(items["feat/pushed"].remote, pushed)
        self.assertEqual(items["feat/cherry"].remote, "")
        self.assertIn(f"also delete origin/feat/pushed at {pushed[:8]}", prune.line(items["feat/pushed"]))
        done, failed = prune.apply(self.plan(remote=True), self.gh)
        self.assertEqual(failed, 0)
        self.assertIn(f"deleted origin/feat/pushed at {pushed[:8]}", done)
        self.assertFalse(self.origin_has("feat/pushed"))
        self.assertFalse(self.origin_has("feat/free"))
        self.assertTrue(self.origin_has("feat/unlanded"))
        self.assertNotIn("feat/pushed", git(self.root, "branch", "--format=%(refname:short)"))

    def test_without_remote_apply_leaves_the_origin_branch(self):
        self.setup_landed()
        done, failed = prune.apply(self.plan(), self.gh)
        self.assertEqual(failed, 0)
        self.assertTrue(self.origin_has("feat/pushed"))
        self.assertNotIn("feat/pushed", git(self.root, "branch", "--format=%(refname:short)"))

    def test_an_origin_tip_the_trunk_lacks_is_kept_and_a_push_that_loses_the_race_fails(self):
        folder, _ = self.branch("feat/a")
        self.branch("feat/b", tree=False)
        self.land(merge=("feat/a", "feat/b"))
        (folder / "more.txt").write_text("more", encoding="utf-8")
        git(folder, "add", "-A")
        git(folder, "commit", "-qm", "more")
        git(folder, "push", "-q", "origin", "feat/a")
        git(folder, "reset", "-q", "--hard", "HEAD~1")
        answer = self.plan(remote=True)
        items = self.by_name(answer)
        self.assertEqual((items["feat/a"].act, items["feat/a"].remote), (True, ""))
        self.assertIn("origin/feat/a kept, its tip is not on the trunk", items["feat/a"].reason)
        self.assertEqual(items["feat/b"].remote, git(self.root, "rev-parse", "feat/b"))
        git(self.root, "commit", "-q", "--allow-empty", "-m", "late")
        git(self.root, "push", "-q", "-f", "origin", "main:refs/heads/feat/b")
        done, failed = prune.apply(prune.Plan("havne", self.root, items=[items["feat/b"]]), self.gh)
        self.assertEqual(failed, 1)
        self.assertTrue(self.origin_has("feat/b"))
        self.assertTrue(any(line.startswith("failed branch feat/b: git push failed") for line in done))


class ApplyTests(Case):
    def test_dry_run_changes_nothing_and_apply_removes_tags_and_deletes(self):
        _, merged = self.branch("feat/merged")
        self.branch("feat/extra", extra=True)
        self.branch("feat/open")
        self.pulls = [pull(1, "feat/merged", "MERGED", merged), pull(2, "feat/extra", "MERGED", "0" * 40),
                      pull(3, "feat/open", "OPEN", "1" * 40)]
        records = self.dir / "records"
        with mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(records)}):
            before = git(self.root, "worktree", "list")
            answer = self.plan()
            self.assertEqual(git(self.root, "worktree", "list"), before)
            done, failed = prune.apply(answer, self.gh)
            prune.log("havne", done, NOW)
        self.assertEqual(failed, 0)
        self.assertEqual(self.worktrees(), 2)
        self.assertEqual(git(self.root, "branch", "--format=%(refname:short)").split(), ["feat/open", "main"])
        self.assertEqual(git(self.root, "tag", "--list").split(), [f"prune/feat/extra-{DAY}"])
        self.assertTrue(git(self.root, "rev-parse", f"prune/feat/extra-{DAY}"))
        self.assertTrue(any(line.startswith("tagged prune/feat/extra-") for line in done))
        text = (records / "prune" / "havne.log").read_text(encoding="utf-8")
        self.assertEqual(len(text.splitlines()), len(done))

    def test_a_tree_that_turns_dirty_after_the_plan_is_skipped_and_a_failure_does_not_stop_the_rest(self):
        a_dir, a = self.branch("feat/a")
        self.branch("feat/b")
        self.pulls = [pull(1, "feat/a", "MERGED", a), pull(2, "feat/b", "MERGED", "0" * 40)]
        answer = self.plan()
        (a_dir / "late.txt").write_text("x", encoding="utf-8")
        done, failed = prune.apply(answer, self.gh)
        self.assertEqual(failed, 1)
        self.assertIn("skipped worktree feat/a: 1 uncommitted path now", done)
        self.assertEqual(git(self.root, "branch", "--format=%(refname:short)").split(), ["feat/a", "main"])

    def test_git_refusing_a_removal_is_reported_and_keeps_the_branch(self):
        lock_dir, head = self.branch("feat/a")
        self.pulls = [pull(1, "feat/a", "MERGED", head)]
        answer = self.plan()
        git(self.root, "worktree", "lock", str(lock_dir))
        done, failed = prune.apply(answer, self.gh)
        self.assertEqual(failed, 1)
        self.assertTrue(done[0].startswith("failed worktree feat/a: git worktree failed"))
        self.assertIn("feat/a", git(self.root, "branch", "--format=%(refname:short)"))


class AutoTests(Case):
    maxDiff = None

    def auto(self, **kwargs):
        return prune.plan(self.proj, run=self.gh, now=kwargs.pop("now", time.time() + 8 * 3600), auto=True, **kwargs)

    def configure(self, **section):
        config = json.loads((self.profile / "lanes.json").read_text(encoding="utf-8"))
        config["prune"] = section
        (self.profile / "lanes.json").write_text(json.dumps(config), encoding="utf-8")

    def mark(self, folder, lane):
        (Path(git(folder, "rev-parse", "--absolute-git-dir")) / "agent_tools-lane").write_text(lane + "\n", encoding="utf-8")

    def test_a_lane_file_or_a_row_holding_a_tree_no_longer_keeps_it_but_an_open_pull_request_or_a_row_naming_the_branch_does(self):
        lane_dir, lane = self.branch("feat/lane")
        self.mark(lane_dir, "havne2")
        _, row = self.branch("feat/row")
        _, opened = self.branch("feat/open")
        self.pulls = [pull(1, "feat/lane", "MERGED", lane), pull(2, "feat/row", "MERGED", row), pull(3, "feat/open", "OPEN", opened)]
        old = {n: (i.act, i.reason) for n, i in self.by_name(self.plan()).items()}
        self.assertEqual(old["feat/lane"], (False, "its lane file names havne2"))
        got = {n: (i.act, i.reason) for n, i in self.by_name(self.auto()).items()}
        self.assertEqual(got, {"feat/lane": (True, "pull request #1 is merged"),
                               "feat/row": (False, "the Sessions row havne2 names it"),
                               "feat/open": (False, "pull request #3 is open")})

    def test_a_detached_board_pr_tree_goes_once_its_pull_request_is_merged_or_closed(self):
        head = git(self.root, "rev-parse", "HEAD")
        for name in ("board-pr7-aaa", "board-pr8-bbb", "board-pr9-ccc", "board-pr10-ddd"):
            git(self.root, "worktree", "add", "-q", "--detach", str(self.dir / name), head)
        self.pulls = [pull(7, "feat/a", "MERGED", "0" * 40), pull(8, "feat/b", "OPEN", "1" * 40),
                      pull(9, "feat/c", "CLOSED", "2" * 40)]
        got = {n: (i.act, i.reason) for n, i in self.by_name(self.auto()).items()}
        self.assertEqual(got, {"board-pr7-aaa": (True, "pull request #7 is merged"),
                               "board-pr8-bbb": (False, "pull request #8 is open"),
                               "board-pr9-ccc": (True, "pull request #9 is closed"),
                               "board-pr10-ddd": (False, "pull request #10 is not found")})
        self.assertEqual(self.by_name(self.plan())["board-pr7-aaa"].act, False)

    def test_a_dirty_tree_is_saved_then_removed_with_its_tip_kept_as_a_ref_and_no_tag(self):
        folder, tip = self.branch("feat/dirty")
        (folder / "feat-dirty.txt").write_text("edited", encoding="utf-8")
        (folder / "new.txt").write_text("fresh", encoding="utf-8")
        self.pulls = [pull(1, "feat/dirty", "MERGED", tip)]
        saves = self.dir / "saves"
        self.configure(archive_dir=str(saves))
        item = self.by_name(self.auto())["feat/dirty"]
        self.assertEqual((item.act, item.archive, item.ref), (True, "2 uncommitted paths", "refs/archive/feat/dirty"))
        done, failed = prune.apply(self.auto(), self.gh)
        self.assertEqual(failed, 0)
        self.assertEqual(git(self.root, "rev-parse", "refs/archive/feat/dirty"), tip)
        self.assertEqual(git(self.root, "tag", "--list"), "")
        self.assertEqual(self.worktrees(), 1)
        self.assertNotIn("feat/dirty", git(self.root, "branch", "--format=%(refname:short)"))
        with tarfile.open(next(saves.glob("feat-dirty-*.tar.gz"))) as bundle:
            self.assertEqual(sorted(bundle.getnames()), ["changes.diff", "untracked/new.txt"])
            self.assertIn(b"+edited", bundle.extractfile("changes.diff").read())
            self.assertEqual(bundle.extractfile("untracked/new.txt").read(), b"fresh")

    def test_a_dirty_tree_stays_when_its_changes_cannot_be_saved_and_the_default_folder_is_under_the_records(self):
        folder, tip = self.branch("feat/dirty")
        (folder / "new.txt").write_text("fresh", encoding="utf-8")
        self.pulls = [pull(1, "feat/dirty", "MERGED", tip)]
        blocker = self.dir / "blocker"
        blocker.write_text("a file", encoding="utf-8")
        self.configure(archive_dir=str(blocker / "inside"))
        done, failed = prune.apply(self.auto(), self.gh)
        self.assertEqual(failed, 1)
        self.assertTrue(done[0].startswith("failed worktree feat/dirty: cannot save the changes") and done[0].endswith("; kept"))
        self.assertEqual((self.worktrees(), (folder / "new.txt").read_text(encoding="utf-8")), (2, "fresh"))
        self.assertEqual(git(self.root, "for-each-ref", "refs/archive"), "")
        self.configure()
        with mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(self.dir / "records")}):
            self.assertEqual(self.auto().archive_dir, self.dir / "records" / "prune" / "archive" / "havne")

    def test_a_branch_with_no_pull_request_is_aged_and_goes_to_refs_archive_past_the_limit_unless_a_row_names_it(self):
        _, old = self.branch("feat/old", tree=False)
        self.branch("feat/row", tree=False)
        wt_dir, wt = self.branch("feat/wt")
        later = time.time() + 20 * 86400
        items = self.by_name(self.auto(now=later))
        self.assertEqual((items["feat/old"].act, items["feat/old"].reason, items["feat/old"].ref),
                         (True, "no pull request on this branch, 20 days old", "refs/archive/feat/old"))
        self.assertEqual((items["feat/row"].act, items["feat/row"].reason), (False, "the Sessions row havne2 names it"))
        self.assertTrue(items["feat/wt"].act and items["feat/wt"].path)
        young = self.by_name(self.auto())
        self.assertEqual((young["feat/old"].act, young["feat/old"].reason), (False, "no pull request on this branch, 0 days old"))
        self.assertEqual(self.by_name(self.auto(now=later))["feat/wt"].reason, "no pull request on this branch, 20 days old")
        self.configure(branch_days=30)
        self.assertFalse(self.by_name(self.auto(now=later))["feat/old"].act)
        self.configure(branch_days=14)
        done, failed = prune.apply(self.auto(now=later), self.gh)
        self.assertEqual(failed, 0)
        self.assertEqual(git(self.root, "rev-parse", "refs/archive/feat/old"), old)
        self.assertEqual(git(self.root, "rev-parse", "refs/archive/feat/wt"), wt)
        self.assertEqual(git(self.root, "branch", "--format=%(refname:short)").split(), ["feat/row", "main"])
        self.assertEqual((self.worktrees(), git(self.root, "tag", "--list")), (1, ""))

    def test_a_tree_changed_within_the_active_hours_is_kept_clean_or_dirty_and_never_saved_or_reset(self):
        dirty_dir, dirty = self.branch("feat/dirty")
        (dirty_dir / "new.txt").write_text("fresh", encoding="utf-8")
        _, clean = self.branch("feat/clean")
        self.pulls = [pull(1, "feat/dirty", "MERGED", dirty), pull(2, "feat/clean", "MERGED", clean)]
        saves = self.dir / "saves"
        self.configure(archive_dir=str(saves))
        now = time.time() + 2 * 3600
        got = {n: (i.act, i.reason) for n, i in self.by_name(self.auto(now=now)).items()}
        self.assertEqual(got, {"feat/dirty": (False, "active 2 h ago"), "feat/clean": (False, "active 2 h ago")})
        done, failed = prune.apply(self.auto(now=now), self.gh)
        self.assertEqual((done, failed, self.worktrees(), (dirty_dir / "new.txt").is_file(), saves.exists()), ([], 0, 3, True, False))
        self.configure(archive_dir=str(saves), active_hours=1)
        self.assertEqual(self.by_name(self.auto(now=now))["feat/dirty"].act, True)

    def test_a_refused_run_is_logged_when_it_applies(self):
        (self.dir / "projects.json").write_text(json.dumps({"projects": {"havne": {
            "root": str(self.root), "github": "o/p", "profile": str(self.profile)}}}), encoding="utf-8")
        self.branch("feat/a")
        self.pulls = None
        env = {"LLMORCH_PROJECTS_FILE": str(self.dir / "projects.json"), "LLMORCH_RECORDS_DIR": str(self.dir / "records")}
        with mock.patch.dict(os.environ, env), mock.patch.object(subprocess, "run", self.gh), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["prune", "--project", "havne", "--apply"]), 2)
        self.assertIn("cannot prune: gh pr list failed", (self.dir / "records" / "prune" / "havne.log").read_text(encoding="utf-8"))


class CommandTests(Case):
    maxDiff = None

    def setUp(self):
        super().setUp()
        config = json.loads((self.profile / "lanes.json").read_text(encoding="utf-8"))
        config["prune"] = {"active_hours": 1e-9}
        (self.profile / "lanes.json").write_text(json.dumps(config), encoding="utf-8")
        (self.dir / "projects.json").write_text(json.dumps({"projects": {"havne": {
            "root": str(self.root), "github": "o/p", "profile": str(self.profile)}}}), encoding="utf-8")
        for name, value in (("LLMORCH_PROJECTS_FILE", str(self.dir / "projects.json")),
                            ("LLMORCH_RECORDS_DIR", str(self.dir / "records"))):
            patch = mock.patch.dict(os.environ, {name: value})
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(subprocess, "run", self.gh)
        patch.start()
        self.addCleanup(patch.stop)

    def call(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.main(["prune", "--project", "havne", *argv])
        return status, out.getvalue(), err.getvalue()

    def test_a_dry_run_lists_and_apply_acts(self):
        _, head = self.branch("feat/a")
        self.pulls = [pull(1, "feat/a", "MERGED", head)]
        status, out, _ = self.call()
        self.assertEqual(status, 0)
        self.assertIn("1 to remove, 0 kept (dry run, --apply acts)", out.splitlines()[0])
        self.assertIn("remove worktree feat/a", out)
        self.assertEqual(self.worktrees(), 2)
        status, out, _ = self.call("--apply")
        self.assertEqual((status, self.worktrees()), (0, 1))
        self.assertIn("deleted branch feat/a at", out)

    def test_remote_is_a_dry_run_until_apply(self):
        self.branch("feat/a")
        self.land(merge=("feat/a",))
        status, out, _ = self.call("--remote")
        self.assertEqual(status, 0)
        self.assertIn("also delete origin/feat/a at", out)
        self.assertTrue(self.origin_has("feat/a"))
        status, out, _ = self.call("--remote", "--apply")
        self.assertEqual((status, self.origin_has("feat/a")), (0, False))

    def test_a_dispatch_branch_landed_through_its_items_merged_pull_request_is_bundled_then_removed(self):
        state = self.dir / "dispatch-state"
        (self.dir / "projects.json").write_text(json.dumps({"projects": {"havne": {
            "root": str(self.root), "github": "o/p", "profile": str(self.profile), "roadmap": {"file": "roadmap.json"},
            "dispatch": {"client": "agent", "settings_flag": "--settings", "worktree_root": str(self.dir / "jobs"),
                         "state_dir": str(state)}}}}), encoding="utf-8")
        trunk = git(self.root, "rev-parse", "main")
        (self.root / "roadmap.json").write_text(json.dumps({"version": 1, "items": [
            {"id": "a", "state": "done", "sha": "0" * 40}, {"id": "b", "state": "open"},
            {"id": "d", "state": "done", "sha": trunk}, {"id": "h", "state": "done", "sha": "0" * 40}]}), encoding="utf-8")
        records = {"a": ("dispatch/a", "stale", 5), "a2": ("dispatch/a-2", "merged", 5), "w": ("dispatch/w", "batched", 6),
                   "b": ("dispatch/b", "merged", 7), "c": ("dispatch/c", "running", 8), "d": ("dispatch/d", "done", None),
                   "e": ("dispatch/e", "merged", 5), "f": ("dispatch/f", "merged", 5), "g": ("dispatch/g", "merged", 5),
                   "h": ("dispatch/h", "closed", 9)}
        for key, (branch, status, number) in records.items():
            item = "a" if key == "a2" else key
            dispatch_state.write(state, {**dispatch_state.new_record(item, "task", item, "m", "low", False, None),
                                         "round": int(key == "a2"), "branch": branch, "state": status, "pr": number})
        (dispatch_state.jobs_dir(state) / "g-1.json").write_text("{", encoding="utf-8")
        self.pulls = [pull(5, "dispatch/batch", "MERGED", "0" * 40), pull(6, "dispatch/batch", "MERGED", "0" * 40),
                      pull(7, "dispatch/b-2", "MERGED"), pull(8, "dispatch/c-2", "MERGED"), pull(9, "dispatch/h-2", "CLOSED")]
        tips = {name: self.branch(name, tree=name in ("dispatch/w", "dispatch/f"))[1]
                for name in ("dispatch/a", "dispatch/w", "dispatch/b", "dispatch/c", "dispatch/d", "dispatch/e-3",
                             "dispatch/f", "dispatch/g", "dispatch/h")}
        (self.dir / "dispatch-f" / "scratch.txt").write_text("x", encoding="utf-8")
        status, out, _ = self.call("--remote")
        self.assertEqual(status, 0)
        lines = {row.split()[2].rstrip(":"): row.partition(": ")[2] for row in out.splitlines()[1:]}
        through = "; its tip's own patches are not proven on the trunk, so its commits are bundled first"
        self.assertEqual(lines, {
            "dispatch/a": "landed through #5, the merged pull request of the dispatch item a" + through
                          + f"; also delete origin/dispatch/a at {tips['dispatch/a'][:8]}",
            "dispatch/w": "landed through #6, the merged pull request of the dispatch item w" + through
                          + f"; also delete origin/dispatch/w at {tips['dispatch/w'][:8]}",
            "dispatch/d": "landed through the dispatch item d, done at " + trunk[:12] + " on the trunk" + through
                          + f"; also delete origin/dispatch/d at {tips['dispatch/d'][:8]}",
            "dispatch/b": "no pull request on this branch; the roadmap item b is open",
            "dispatch/c": "no pull request on this branch; the dispatch item c has a running job",
            "dispatch/e-3": "no pull request on this branch, 0 days old",
            "dispatch/f": "1 uncommitted path",
            "dispatch/g": "no pull request on this branch; a dispatch record of the item g cannot be read",
            "dispatch/h": "no pull request on this branch, 0 days old"})
        status, out, _ = self.call("--remote", "--apply")
        self.assertEqual(status, 0, out)
        gone = {"dispatch/a", "dispatch/w", "dispatch/d"}
        left = set(git(self.root, "branch", "--format=%(refname:short)").split())
        self.assertEqual(left, set(tips) - gone | {"main"})
        self.assertEqual({n for n in tips if self.origin_has(n)}, set(tips) - gone)
        bundles = sorted((self.dir / "records" / "prune" / "archive" / "havne" / "bundles").glob("*.bundle"))
        heads = {git(self.root, "bundle", "list-heads", str(b)) for b in bundles}
        self.assertEqual(heads, {f"{tips[n]} refs/heads/{n}" for n in gone})
        self.assertEqual(self.worktrees(), 2)
        named = {s.claim for s in start_notes.unnamed("nothing here", self.root, "refs/remotes/origin/main") if s.kind == "branch"}
        self.assertEqual(named, set(tips) - gone)

    def test_gh_failing_is_2_and_removes_nothing(self):
        self.branch("feat/a")
        self.pulls = None
        status, out, err = self.call("--apply")
        self.assertEqual((status, out, self.worktrees()), (2, "", 2))
        self.assertIn("cannot prune: gh pr list failed", err)

    def test_install_prints_the_task_and_the_hook_and_registers_nothing(self):
        status, out, _ = self.call("--install", "--os", "windows")
        self.assertEqual(status, 0)
        self.assertIn("schtasks /Create /F /TN \"llmorch prune havne\"", out)
        self.assertIn("conhost.exe", out)
        self.assertIn("--headless", out)
        self.assertIn("tidy --scheduled --project havne --apply", out)
        self.assertIn('prune --project havne --branch "$branch" --apply', out)

    def test_the_task_xml_is_daily_and_hidden(self):
        xml = prune_install.task_xml("havne", python="py", folder=Path("/x"))
        for text in ("<ScheduleByDay>", "<Hidden>true</Hidden>", "IgnoreNew", "PT1H"):
            self.assertIn(text, xml)


if __name__ == "__main__":
    unittest.main()
