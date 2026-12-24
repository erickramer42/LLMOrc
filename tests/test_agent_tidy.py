"""agent_tools tidy on real git repositories and a fake gh: root clutter, idle worktrees, expired out files, and the refusals."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import reap_table, tidy  # noqa: E402
from tasks import stop_writes  # noqa: E402
from test_agent_prune import Case, git, pull  # noqa: E402

DAY = 86400
LATER = time.time() + 30 * DAY


def age(path: Path, days: float, now: float = LATER) -> Path:
    stamp = now - days * DAY
    os.utime(path, (stamp, stamp))
    return path


def put(path: Path, days: float, now: float = LATER) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x", encoding="utf-8")
    return age(path, days, now)


class TidyCase(Case):
    def setUp(self):
        super().setUp()
        self.records = self.dir / "records"
        self.records.mkdir()
        patch = mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(self.records)})
        patch.start()
        self.addCleanup(patch.stop)
        self.client = self.dir / "client-projects"
        self.client.mkdir()
        self.out = self.dir / "out"
        self.out.mkdir()
        self.write_lanes(tidy={"out_dirs": [str(self.out)]})

    def write_lanes(self, **extra):
        super().write_lanes()
        path = self.profile / "lanes.json"
        data = json.loads(path.read_text(encoding="utf-8")) | extra
        path.write_text(json.dumps(data), encoding="utf-8")

    def file(self, name: str, days: float = 30, text: str = "x") -> Path:
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return age(path, days)

    def plan(self, now: float = LATER, **kwargs):
        return tidy.plan(self.proj, run=self.gh, now=now, client_dir=self.client, pulls=self.pulls, **kwargs)

    def acts(self, answer):
        return {i.name: i.reason for i in answer.items if i.act}

    def kept(self, answer):
        return {i.name: i.reason for i in answer.items if not i.act}


class RootTests(TidyCase):
    def test_an_old_untracked_file_goes_and_each_guard_keeps_its_own(self):
        self.file("vt-old.txt", 30)
        self.file("vt-new.txt", 1)
        self.file("keep.py", 30)
        git(self.root, "add", "keep.py")
        self.file("ignored.log", 30)
        self.file("NOTES.local.md", 30)
        self.file(".hidden", 30)
        self.file("havne2-notes.txt", 30)
        put(self.root / "tmp_dir" / "a.py", 30)
        age(self.root / "tmp_dir", 30)
        put(self.root / "src_new" / "a.py", 30)
        self.write_board(["## Sessions", "", "| Session | Task |", "|---|---|", "| havne2 | feat/row: reading havne2-notes.txt |"])
        answer = self.plan()
        self.assertEqual(sorted(self.acts(answer)), ["tmp_dir", "vt-old.txt"])
        kept = self.kept(answer)
        self.assertRegex(kept["vt-new.txt"], r"changed 1\.0 days ago, under 7")
        self.assertEqual(kept["NOTES.local.md"], "a dotfile or an all-caps project file stays")
        self.assertEqual(kept[".hidden"], "a dotfile or an all-caps project file stays")
        self.assertEqual(kept["havne2-notes.txt"], "the Sessions row havne2 names it")
        self.assertEqual(kept["src_new"], "an untracked folder not named tmp, temp or scratch")
        for tracked_or_ignored in ("keep.py", "ignored.log", ".gitignore", "state"):
            self.assertNotIn(tracked_or_ignored, {**kept, **self.acts(answer)})

    def test_a_folder_is_as_old_as_its_newest_file_and_days_moves_the_line(self):
        put(self.root / "scratch" / "a.txt", 2)
        age(self.root / "scratch", 30)
        self.assertIn("scratch", self.kept(self.plan()))
        self.assertIn("scratch", self.acts(self.plan(days=1)))

    def test_apply_removes_the_marked_and_not_a_file_that_became_tracked_after_the_plan(self):
        self.file("old.txt", 30)
        later = self.file("later.txt", 30)
        put(self.root / "tmp_dir" / "a.py", 30)
        age(self.root / "tmp_dir", 30)
        answer = self.plan()
        git(self.root, "add", "later.txt")
        done, failed = tidy.apply_root(answer, self.gh)
        self.assertEqual(failed, 0)
        self.assertEqual(sorted(p.name for p in self.root.iterdir() if p.name not in (".git", ".gitignore", "state")), ["later.txt"])
        self.assertTrue(later.exists())
        self.assertIn("skipped file later.txt: no longer untracked and not ignored", done)
        self.assertIn("removed folder tmp_dir", done)


class OutTests(TidyCase):
    def test_expired_files_go_the_fresh_stay_and_emptied_folders_are_removed(self):
        old = put(self.out / "tree_a" / "log" / "old.txt", 40)
        fresh = put(self.out / "tree_a" / "log" / "fresh.log", 1)
        gone = self.out / "tree_b" / "scratch"
        put(gone / "a.txt", 40)
        answer = self.plan()
        self.assertEqual(sorted(self.acts(answer)), ["tree_a", "tree_b"])
        done, failed = tidy.apply_out(answer, LATER)
        self.assertEqual(failed, 0)
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())
        self.assertFalse(gone.exists())
        self.assertEqual(len(done), 2)

    def test_the_folders_come_from_status_log_dir_when_tidy_names_none_and_an_out_folder_holding_the_repo_is_refused(self):
        self.write_lanes(status={"log_dir": "{tmp}/havne-logs/{tree}"})
        folders = tidy.out_folders(self.proj, tmp=str(self.dir))
        self.assertEqual(folders, [self.dir / "havne-logs"])
        self.write_lanes(tidy={"out_dirs": [str(self.dir)]})
        with self.assertRaisesRegex(tidy.TidyError, "holds the repository"):
            self.plan()


class WorktreeTests(TidyCase):
    def test_an_idle_branch_without_a_pull_request_goes_but_its_branch_stays(self):
        folder, _ = self.branch("feat/idle")
        self.pulls = []
        answer = self.plan()
        self.assertIn("no pull request on this branch, no commit for 30 days and no lane holds it; the branch stays",
                      self.acts(answer)["feat/idle"])
        done, failed = tidy.apply_worktrees(answer, self.gh, LATER, self.client)
        self.assertEqual(failed, 0)
        self.assertFalse(folder.exists())
        self.assertIn("feat/idle", git(self.root, "branch", "--format=%(refname:short)"))
        self.assertIn("ran git worktree prune", done)

    def test_a_recent_commit_a_lane_file_a_live_session_or_an_open_pull_request_keeps_it(self):
        self.branch("feat/recent")
        lane_dir, _ = self.branch("feat/lane")
        lane_file = Path(git(lane_dir, "rev-parse", "--absolute-git-dir")) / "agent_tools-lane"
        lane_file.write_text("havne3", encoding="utf-8")
        age(lane_file, 1)
        live_dir, _ = self.branch("feat/live")
        put(self.client / re.sub(r"[^A-Za-z0-9]", "-", live_dir.as_posix()) / "s.jsonl", 0.5)
        _, opened = self.branch("feat/open")
        self.pulls = [pull(1, "feat/open", "OPEN", opened)]
        kept = self.kept(self.plan())
        self.assertEqual(kept["feat/lane"], "its lane file names havne3")
        self.assertEqual(kept["feat/live"], "a session wrote a transcript here in the last day")
        self.assertEqual(kept["feat/open"], "pull request #1 is open")
        self.assertEqual(self.acts(self.plan()), {"feat/recent": "no pull request on this branch, no commit for 30 days "
                                                                  "and no lane holds it; the branch stays"})
        self.assertRegex(self.kept(self.plan(now=time.time()))["feat/recent"], r"a commit 0\.0 days ago, under 7")

    def test_a_lane_file_older_than_days_no_longer_holds_a_merged_worktree(self):
        lane_dir, head = self.branch("feat/old")
        lane_file = Path(git(lane_dir, "rev-parse", "--absolute-git-dir")) / "agent_tools-lane"
        lane_file.write_text("havne3\n", encoding="utf-8")
        age(lane_file, 20)
        self.pulls = [pull(1, "feat/old", "MERGED", head)]
        self.assertEqual(self.acts(self.plan()), {"feat/old": "pull request #1 is merged"})
        age(lane_file, 1)
        self.assertEqual(self.kept(self.plan())["feat/old"], "its lane file names havne3")

    def test_the_client_folder_is_found_whatever_the_case_of_the_path_on_windows_only(self):
        folder = self.dir / "Mixed-Case"
        put(self.client / re.sub(r"[^A-Za-z0-9]", "-", folder.as_posix()).swapcase() / "s.jsonl", 0.5)
        with mock.patch.object(tidy, "CASE_BLIND", True):
            self.assertIsNotNone(tidy.live_session(str(folder), LATER, self.client))
        with mock.patch.object(tidy, "CASE_BLIND", False):
            self.assertIsNone(tidy.live_session(str(folder), LATER, self.client))

    def test_a_dirty_tree_stays_unless_force_and_a_live_session_is_read_again_at_apply(self):
        dirty_dir, _ = self.branch("feat/dirty")
        (dirty_dir / "wip.txt").write_text("x", encoding="utf-8")
        self.pulls = []
        self.assertIn("1 uncommitted path: --force removes it", self.kept(self.plan())["feat/dirty"])
        answer = self.plan(force=True)
        self.assertIn("feat/dirty", self.acts(answer))
        live = self.client / re.sub(r"[^A-Za-z0-9]", "-", dirty_dir.as_posix())
        put(live / "s.jsonl", 0.5)
        done, failed = tidy.apply_worktrees(answer, self.gh, LATER, self.client)
        self.assertEqual((failed, dirty_dir.exists()), (1, True))
        self.assertIn("skipped worktree feat/dirty: a session wrote a transcript here in the last day", done)
        (live / "s.jsonl").unlink()
        done, failed = tidy.apply_worktrees(answer, self.gh, LATER, self.client)
        self.assertEqual((failed, dirty_dir.exists()), (0, False))

    def test_a_merged_dirty_worktree_goes_only_with_force_and_keeps_its_branch(self):
        folder, head = self.branch("feat/merged")
        (folder / "wip.txt").write_text("x", encoding="utf-8")
        self.pulls = [pull(1, "feat/merged", "MERGED", head)]
        self.assertEqual(self.acts(self.plan()), {})
        answer = self.plan(force=True)
        self.assertIn("1 uncommitted path, removed with --force; the branch stays", self.acts(answer)["feat/merged"])
        done, failed = tidy.apply_worktrees(answer, self.gh, LATER, self.client)
        self.assertEqual((failed, folder.exists()), (0, False))
        self.assertIn("feat/merged", git(self.root, "branch", "--format=%(refname:short)"))

    def test_a_merged_worktree_goes_through_prune_with_its_branch(self):
        folder, head = self.branch("feat/merged")
        self.pulls = [pull(1, "feat/merged", "MERGED", head)]
        done, failed = tidy.apply_worktrees(self.plan(), self.gh, LATER, self.client)
        self.assertEqual(failed, 0)
        self.assertFalse(folder.exists())
        self.assertNotIn("feat/merged", git(self.root, "branch", "--format=%(refname:short)"))


class OrphanTests(TidyCase):
    def link(self, where: Path, target: Path) -> Path:
        target.mkdir(parents=True, exist_ok=True)
        try:
            os.symlink(target, where, target_is_directory=True)
        except OSError:
            if os.name != "nt":
                raise
            subprocess.run(["cmd", "/c", "mklink", "/J", str(where), str(target)], check=True, capture_output=True)
        return where

    def orphan(self, name: str, days: float = 30) -> tuple[Path, Path]:
        folder = self.root / ".claude" / "worktrees" / name
        folder.mkdir(parents=True)
        build = self.dir / "builds" / name
        put(build / "obj.o", days)
        self.link(folder / "build", build)
        age(folder, days)
        return folder, build

    def test_an_old_orphan_goes_with_its_build_tree_and_a_link_is_never_followed(self):
        folder, build = self.orphan("vt-gone")
        answer = self.plan()
        self.assertIn("with 1 build tree", self.acts(answer)["vt-gone"])
        self.assertTrue(folder.exists())
        done, failed = tidy.tidy_orphans.apply(answer, self.gh)
        self.assertEqual(failed, 0)
        self.assertFalse(folder.exists())
        self.assertFalse(build.exists())
        self.assertIn("removed orphan vt-gone and 1 build tree", done)

    def test_a_listed_worktree_a_young_orphan_and_a_folder_with_real_files_stay(self):
        listed = self.root / ".claude" / "worktrees" / "vt-listed"
        git(self.root, "worktree", "add", "-q", "-b", "feat/listed", str(listed), "main")
        young, young_build = self.orphan("vt-young", 1)
        real, real_build = self.orphan("vt-real")
        (real / "src").mkdir()
        answer = self.plan()
        kept = self.kept(answer)
        self.assertNotIn("vt-listed", self.acts(answer))
        self.assertIn("under 7", kept["vt-young"])
        self.assertIn("holds the real folder src", kept["vt-real"])
        tidy.tidy_orphans.apply(answer, self.gh)
        self.assertTrue(listed.exists() and young.exists() and real.exists())
        self.assertTrue(young_build.exists() and real_build.exists())

    def test_a_loose_file_follows_the_same_age_rule_and_apply_names_both_counts(self):
        old = put(self.root / ".claude" / "worktrees" / "vt-old.log", 30)
        new = put(self.root / ".claude" / "worktrees" / "vt-new.log", 1)
        answer = self.plan()
        self.assertEqual(set(self.acts(answer)), {"vt-old.log"})
        self.assertIn("1 loose worktree files", tidy.describe(answer)[0])
        tidy.tidy_orphans.apply(answer, self.gh)
        self.assertEqual((old.exists(), new.exists()), (False, True))

    def test_the_dry_run_prints_removals_only_and_verbose_adds_the_kept_rows(self):
        put(self.root / ".claude" / "worktrees" / "vt-old.log", 30)
        put(self.root / ".claude" / "worktrees" / "vt-new.log", 1)
        answer = self.plan()
        self.assertFalse([x for x in tidy.describe(answer) if x.startswith("keep ")])
        self.assertTrue([x for x in tidy.describe(answer, verbose=True) if x.startswith("keep ")])

    def test_apply_reads_the_worktree_list_again_and_stop_writes_refuses(self):
        folder, build = self.orphan("vt-late")
        answer = self.plan()
        with mock.patch("agent_tools.tidy_orphans.registered", return_value=[str(folder)]):
            done, _ = tidy.tidy_orphans.apply(answer, self.gh)
        self.assertIn("git lists it as a worktree now", done[0])
        self.assertTrue(folder.exists() and build.exists())
        (self.records / "STOP_WRITES").write_text("", encoding="utf-8")
        with mock.patch("tasks.stop_writes._append"), self.assertRaises(stop_writes.WritesStopped):
            tidy.tidy_orphans.apply(answer, self.gh)


class StopWritesTests(TidyCase):
    def test_each_write_refuses_while_the_switch_is_on_and_removes_nothing(self):
        old = self.file("old.txt", 30)
        expired = put(self.out / "tree_a" / "a.log", 40)
        folder, _ = self.branch("feat/idle")
        self.pulls = []
        answer = self.plan()
        (self.records / "STOP_WRITES").write_text("paused", encoding="utf-8")
        for call in (lambda: tidy.apply_root(answer, self.gh), lambda: tidy.apply_out(answer, LATER),
                     lambda: tidy.apply_worktrees(answer, self.gh, LATER, self.client)):
            with mock.patch("tasks.stop_writes._append"), self.assertRaises(stop_writes.WritesStopped):
                call()
        self.assertTrue(old.exists() and expired.exists() and folder.exists())


class CommandTests(TidyCase):
    def setUp(self):
        super().setUp()
        (self.dir / "projects.json").write_text(json.dumps({"projects": {"havne": {
            "root": str(self.root), "github": "o/p", "profile": str(self.profile)}}}), encoding="utf-8")
        patch = mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.dir / "projects.json")})
        patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch("subprocess.run", self.gh)
        patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch("agent_tools.tidy.live_session", return_value=None)
        patch.start()
        self.addCleanup(patch.stop)
        self.table = []
        self.stopped = []
        for patch in (mock.patch("agent_tools.reap.read_table", lambda: self.table),
                      mock.patch("agent_tools.reap.read_msys", return_value={}),
                      mock.patch("agent_tools.reap.stop_pid", self.stopped.append)):
            patch.start()
            self.addCleanup(patch.stop)

    def orphan(self):
        stamp = int((time.time() - 3000) * 1000)
        self.table = [{"ProcessId": 30, "ParentProcessId": 9999, "Name": "bash.exe", "CommandLine": "bash -c x",
                       "CreationDate": f"/Date({stamp})/", "WorkingSetSize": 0}]

    def test_the_reap_section_is_listed_and_stops_only_with_apply_and_reap(self):
        self.orphan()
        for argv, stopped in [((), []), (("--apply",), []), (("--apply", "--reap"), [30])]:
            with self.subTest(argv):
                self.stopped.clear()
                status, out, _ = self.call(*argv)
                self.assertEqual((status, self.stopped), (0, stopped))
                self.assertIn("reap: 1 orphaned trees (1 processes, 0 MB)", out)
                self.assertIn("reap 30 bash.exe 0 MB 50 min", out)

    def test_a_process_table_that_cannot_be_read_is_one_line_and_tidy_goes_on(self):
        with mock.patch("agent_tools.reap.read_table", side_effect=reap_table.ReapError("the process table is empty")):
            status, out, _ = self.call()
        self.assertEqual(status, 0)
        self.assertIn("reap: skipped, the process table is empty", out)

    def call(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.main(["tidy", "--project", "havne", *argv])
        return status, out.getvalue(), err.getvalue()

    def test_a_dry_run_lists_and_changes_nothing_and_apply_removes(self):
        old = self.file("old.txt", 400)
        status, out, _ = self.call()
        self.assertEqual(status, 0)
        self.assertIn("1 to remove (1 files, 0 folders, 0 worktrees, 0 out folders", out.splitlines()[0])
        self.assertIn("dry run, --apply acts", out.splitlines()[0])
        self.assertIn("remove file old.txt", out)
        self.assertTrue(old.exists())
        status, out, _ = self.call("--apply")
        self.assertEqual(status, 0)
        self.assertFalse(old.exists())
        self.assertIn("removed file old.txt", out)

    def test_apply_while_writes_are_stopped_is_2_and_leaves_the_file(self):
        old = self.file("old.txt", 400)
        (self.records / "STOP_WRITES").write_text("", encoding="utf-8")
        with mock.patch("tasks.stop_writes._append"):
            status, out, err = self.call("--apply")
        self.assertEqual((status, old.exists()), (2, True))
        self.assertIn("cannot tidy: tidy apply root refused", err)

    def test_gh_failing_is_2(self):
        self.pulls = None
        status, out, err = self.call()
        self.assertEqual((status, out), (2, ""))
        self.assertIn("cannot tidy: gh pr list failed", err)


if __name__ == "__main__":
    unittest.main()
