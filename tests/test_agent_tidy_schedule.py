"""The scheduled tidy pass on real git repositories and a fake gh: what goes, each guard that keeps a tree, and what never runs."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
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
from agent_tools import tidy_schedule  # noqa: E402
from tasks import stop_writes  # noqa: E402
from test_agent_prune import git, pull  # noqa: E402
from test_agent_tidy import LATER, TidyCase  # noqa: E402

NONE = tidy_schedule.Holds([], [], [])


class ScheduleCase(TidyCase):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(tidy_schedule, "scratch_roots", return_value=[])
        patch.start()
        self.addCleanup(patch.stop)

    def run_pass(self, apply=False, holds=NONE):
        return tidy_schedule.run_pass(self.proj, apply, True, self.gh, LATER, self.client, holds, self.pulls)

    def verdicts(self, holds=NONE):
        lines, _ = self.run_pass(holds=holds)
        return {line.split(": ", 1)[0].split(" ")[2]: line for line in lines[1:] if line.startswith(("remove", "keep"))}

    def origin_has(self, name):
        return bool(git(self.origin, "for-each-ref", f"refs/heads/{name}"))

    def local_has(self, name):
        return bool(git(self.root, "for-each-ref", f"refs/heads/{name}"))

    def log_text(self):
        return (self.records / "prune" / "havne.log").read_text(encoding="utf-8")


class RemovalTests(ScheduleCase):
    def test_a_merged_or_closed_pull_request_removes_tree_local_branch_and_origin_branch_with_the_reason_logged(self):
        merged, mhead = self.branch("feat/merged")
        closed, chead = self.branch("feat/closed")
        self.pulls = [pull(1, "feat/merged", "MERGED", mhead), pull(2, "feat/closed", "CLOSED", chead)]
        lines, failed = self.run_pass(apply=True)
        self.assertEqual(failed, 0)
        for folder, name in ((merged, "feat/merged"), (closed, "feat/closed")):
            self.assertEqual((folder.exists(), self.local_has(name), self.origin_has(name)), (False, False, False))
        self.assertIn("scheduled remove worktree feat/merged", self.log_text())
        self.assertIn("pull request #2 is closed", self.log_text())
        self.assertIn("scheduled deleted origin/feat/closed", self.log_text())

    def test_a_tree_whose_tip_the_trunk_holds_goes_and_a_detached_one_goes_with_no_branch(self):
        folder, head = self.branch("feat/held")
        git(self.root, "merge", "-q", "--no-edit", "feat/held")
        git(self.root, "push", "-q", "origin", "main")
        spare = self.dir / "dispatch-area.done"
        git(self.root, "worktree", "add", "-q", "--detach", str(spare), "main")
        self.pulls = []
        verdicts = self.verdicts()
        self.assertTrue(verdicts["feat/held"].startswith("remove"), verdicts)
        self.assertTrue(verdicts["dispatch-area.done"].startswith("remove"), verdicts)
        lines, failed = self.run_pass(apply=True)
        self.assertEqual((failed, folder.exists(), spare.exists(), self.origin_has("feat/held")), (0, False, False, False))

    def test_a_detached_tree_off_the_trunk_stays(self):
        folder, head = self.branch("feat/off")
        spare = self.dir / "dispatch-area.off"
        git(self.root, "worktree", "add", "-q", "--detach", str(spare), head)
        self.pulls = []
        self.assertTrue(self.verdicts()["dispatch-area.off"].startswith("keep"))

    def test_a_detached_tree_on_the_trunk_with_uncommitted_lines_stays(self):
        spare = self.dir / "dispatch-area.core"
        git(self.root, "worktree", "add", "-q", "--detach", str(spare), "main")
        (spare / "wip.txt").write_text("x\n" * 691, encoding="utf-8")
        self.pulls = []
        line = self.verdicts()["dispatch-area.core"]
        self.assertTrue(line.startswith("keep"), line)
        self.assertIn("uncommitted", line)


class ThrowawayTests(ScheduleCase):
    def spare(self, name, ref="main", dirty=True):
        folder = self.dir / name
        git(self.root, "worktree", "add", "-q", "--detach", str(folder), ref)
        if dirty:
            (folder / "tests_wip.py").write_text("x\n", encoding="utf-8")
        self.pulls = []
        return folder

    def test_an_idle_dirty_detached_tree_on_the_trunk_goes_when_named_as_a_parent_check_or_under_a_temp_folder(self):
        for name in ("fix158-parent", "r2-parent-x", "plain-tree"):
            self.spare(name)
        verdicts = self.verdicts()
        self.assertIn("named like a parent-tree check", verdicts["fix158-parent"])
        self.assertTrue(verdicts["r2-parent-x"].startswith("remove"), verdicts)
        self.assertTrue(verdicts["plain-tree"].startswith("keep"), verdicts)
        with mock.patch.object(tidy_schedule, "scratch_roots", return_value=[str(self.dir)]):
            self.assertIn("under a temp folder", self.verdicts()["plain-tree"])
        lines, failed = self.run_pass(apply=True)
        self.assertEqual((failed, (self.dir / "fix158-parent").exists(), (self.dir / "r2-parent-x").exists(),
                          (self.dir / "plain-tree").exists()), (0, False, False, True))

    def test_a_throwaway_with_a_commit_the_trunk_lacks_or_not_idle_or_a_runtime_snapshot_stays(self):
        folder, head = self.branch("feat/off")
        off = self.spare("off-parent", head)
        git(off, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "x", "--allow-empty")
        fresh = self.spare("fresh-parent")
        state = self.dir / "state"
        snap = state / "runtime" / "abc-parent"
        snap.parent.mkdir(parents=True)
        git(self.root, "worktree", "add", "-q", "--detach", str(snap), "main")
        cfg = mock.Mock(area_trees=False, warm_pool=False, state_dir=state)
        holds = tidy_schedule.Holds([], [], [], cfg)
        verdicts = self.verdicts(holds)
        self.assertTrue(verdicts["off-parent"].startswith("keep"), verdicts)
        self.assertTrue(verdicts["abc-parent"].startswith("keep"), verdicts)
        lines, _ = tidy_schedule.run_pass(self.proj, False, True, self.gh, time.time() + 3600, self.client, holds, self.pulls)
        self.assertTrue(any(row.startswith("keep worktree fresh-parent") for row in lines), lines)
        self.assertTrue(fresh.exists())


class GuardTests(ScheduleCase):
    def merged(self, name="feat/g", **kwargs):
        folder, head = self.branch(name, **kwargs)
        self.pulls = [pull(1, name, "MERGED", head)]
        return folder, head

    def keeps(self, name, text, holds=NONE):
        line = self.verdicts(holds)[name]
        self.assertTrue(line.startswith("keep"), line)
        self.assertIn(text, line)

    def test_uncommitted_work_keeps_the_tree(self):
        folder, _ = self.merged()
        (folder / "wip.txt").write_text("x", encoding="utf-8")
        self.keeps("feat/g", "1 uncommitted path")

    def test_an_unpushed_commit_keeps_the_tree_and_no_tag_is_made(self):
        self.merged(extra=True)
        self.keeps("feat/g", "1 unpushed commit: never removed")
        self.run_pass(apply=True)
        self.assertEqual(git(self.root, "tag", "--list"), "")
        self.assertTrue(self.local_has("feat/g"))

    def test_a_stash_keeps_the_tree(self):
        folder, _ = self.merged()
        (folder / "wip.txt").write_text("x", encoding="utf-8")
        git(folder, "stash", "push", "-u", "-q", "-m", "saved")
        self.keeps("feat/g", "a stash holds work for it", None)

    def test_a_running_dispatch_job_keeps_the_tree_by_branch_or_path_and_a_finished_one_does_not(self):
        folder, _ = self.merged()
        for state in ("running", "unfinished", "blocked", "stopped"):
            for rec in ({"item": "A", "branch": "feat/g", "state": state},
                        {"item": "B", "worktree": str(folder).upper(), "state": state}):
                with self.subTest(state + rec["item"]):
                    self.keeps("feat/g", "the dispatch job", tidy_schedule.Holds([rec], [], []))
        done = tidy_schedule.Holds([{"item": "A", "branch": "feat/g", "state": "merged"}], [], [])
        self.assertTrue(self.verdicts(done)["feat/g"].startswith("remove"))
        later = tidy_schedule.Holds([{"item": "A", "round": 1, "branch": "feat/g", "state": "merged"},
                                     {"item": "A", "round": 0, "branch": "feat/g", "state": "blocked"}], [], [])
        self.assertTrue(self.verdicts(later)["feat/g"].startswith("remove"))

    def test_a_dispatcher_kept_area_tree_and_a_pool_slot_stay_and_another_detached_tree_goes(self):
        cfg = mock.Mock(area_trees=True, warm_pool=True, lane_name="dispatch", worktree_root=self.dir, state_dir=self.dir / "state")
        for name in ("dispatch-area.core", "dispatch-pool.2", "dispatch-other.x"):
            git(self.root, "worktree", "add", "-q", "--detach", str(self.dir / name), "main")
        self.pulls = []
        verdicts = self.verdicts(tidy_schedule.Holds([], [], [], cfg))
        self.assertIn("a dispatcher keeps this tree", verdicts["dispatch-area.core"])
        self.assertIn("a dispatcher keeps this tree", verdicts["dispatch-pool.2"])
        self.assertTrue(verdicts["dispatch-other.x"].startswith("remove"), verdicts)

    def test_tidy_keep_globs_hold_a_branch_or_folder_name_and_show_without_verbose_and_a_bad_value_removes_nothing(self):
        folder, head = self.branch("feat/v010-p0")
        spare = self.dir / "release-092"
        git(self.root, "worktree", "add", "-q", "--detach", str(spare), "main")
        other, ohead = self.branch("feat/other")
        self.pulls = [pull(1, "feat/v010-p0", "MERGED", head), pull(2, "feat/other", "MERGED", ohead)]
        self.write_lanes(tidy={"keep": ["feat/v010-*", "release*"]})
        lines, _ = tidy_schedule.run_pass(self.proj, False, False, self.gh, LATER, self.client, NONE, self.pulls)
        text = "\n".join(lines)
        self.assertIn("kept: tidy.keep feat/v010-*", text)
        self.assertIn("kept: tidy.keep release*", text)
        self.assertIn("remove worktree feat/other", text)
        tidy_schedule.run_pass(self.proj, True, False, self.gh, LATER, self.client, NONE, self.pulls)
        self.assertEqual((folder.exists(), spare.exists(), other.exists(), self.origin_has("feat/v010-p0")), (True, True, False, True))
        self.write_lanes(tidy={"keep": "release*"})
        with self.assertRaises(tidy_schedule.ScheduleError):
            tidy_schedule.run_pass(self.proj, True, False, self.gh, LATER, self.client, NONE, self.pulls)

    def test_a_build_lock_naming_the_tree_keeps_it(self):
        folder, _ = self.merged()
        self.keeps("feat/g", "a build lock holds it", tidy_schedule.Holds([], [f"{folder.as_posix()}build"], []))

    def test_a_live_session_keeps_the_tree(self):
        folder, _ = self.merged()
        with mock.patch("agent_tools.tidy.live_session", return_value="a session wrote a transcript here in the last day"):
            self.keeps("feat/g", "a session wrote a transcript")

    def test_an_open_pull_request_keeps_the_tree_and_main_and_dev_are_never_touched(self):
        folder, head = self.branch("feat/open")
        dev, dhead = self.branch("dev")
        self.pulls = [pull(1, "feat/open", "OPEN", head), pull(2, "feat/open", "CLOSED", head),
                      pull(3, "dev", "MERGED", dhead)]
        verdicts = self.verdicts()
        self.assertIn("pull request #1 is open", verdicts["feat/open"])
        self.assertIn("never touched", verdicts["dev"])
        self.run_pass(apply=True)
        self.assertTrue(folder.exists() and dev.exists() and self.local_has("dev") and self.origin_has("dev"))

    def test_apply_reads_each_guard_again_and_removes_nothing_that_changed(self):
        folder, _ = self.merged()
        answer = tidy_schedule.plan(self.proj, self.gh, LATER, self.pulls, self.client, NONE)
        started = tidy_schedule.Holds([{"item": "A", "branch": "feat/g", "state": "running"}], [], [])
        done, failed = tidy_schedule.apply(self.proj, answer, self.gh, LATER, self.client, started, self.pulls)
        self.assertEqual((folder.exists(), self.local_has("feat/g")), (True, True))
        self.assertIn("skipped worktree feat/g", done[0])

    def test_a_guard_input_that_cannot_be_read_removes_nothing(self):
        folder, _ = self.merged()
        with mock.patch("agent_tools.tidy_schedule.read_jobs", side_effect=tidy_schedule.ScheduleError("no records")):
            with self.assertRaises(tidy_schedule.ScheduleError):
                tidy_schedule.run_pass(self.proj, True, False, self.gh, LATER, self.client, None, self.pulls)
        self.assertTrue(folder.exists())

    def test_no_git_call_carries_force_and_stop_writes_refuses(self):
        self.merged()
        seen = []

        def spy(args, **kwargs):
            seen.append(list(args))
            return self.gh(args, **kwargs)

        tidy_schedule.run_pass(self.proj, True, False, spy, LATER, self.client, NONE, self.pulls)
        self.assertTrue(seen)
        self.assertFalse([a for a in seen if "--force" in a or "-f" in a])
        self.assertTrue(any(a[-1] == "refs/heads/feat/g" for a in seen), "the origin branch is deleted by its full ref")
        (self.records / "STOP_WRITES").write_text("paused", encoding="utf-8")
        folder, head = self.branch("feat/h")
        self.pulls = [pull(2, "feat/h", "MERGED", head)]
        with mock.patch("tasks.stop_writes._append"), self.assertRaises(stop_writes.WritesStopped):
            tidy_schedule.run_pass(self.proj, True, False, self.gh, LATER, self.client, NONE, self.pulls)
        self.assertTrue(folder.exists())


class ReaderTests(ScheduleCase):
    def test_read_locks_returns_the_tree_of_a_lock_a_live_process_holds_and_not_a_dead_one(self):
        verify = self.dir / "verify"
        for name, pid in (("live.lock", os.getpid()), ("dead.lock", 2 ** 22 + 12345)):
            (verify / name).mkdir(parents=True)
            (verify / name / "pid").write_text(str(pid), encoding="utf-8")
            (verify / name / "tree").write_text(f"/x/{name}", encoding="utf-8")
        self.write_lanes(status={"verify_dir": str(verify)})
        self.assertEqual(tidy_schedule.read_locks(self.proj), ["/x/live.lock"])

    def test_read_jobs_reads_the_dispatch_state_folder_of_a_dispatch_project_only(self):
        self.assertEqual(tidy_schedule.read_jobs(self.proj), [])
        state = self.dir / "dstate"
        (state / "jobs").mkdir(parents=True)
        rec = {"item": "A", "round": 0, "state": "running", "branch": "dispatch/A"}
        (state / "jobs" / "A-0.json").write_text(json.dumps(rec), encoding="utf-8")
        entry = {"root": str(self.root), "github": "o/p", "profile": str(self.profile),
                 "dispatch": {"state_dir": str(state)}}
        projects = self.dir / "projects.json"
        projects.write_text(json.dumps({"projects": {"havne": entry}}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(projects)}), \
                mock.patch("agent_tools.tidy_schedule.dispatch_config.load", return_value=mock.Mock(state_dir=state)):
            self.assertEqual([r["item"] for r in tidy_schedule.read_jobs(self.proj)], ["A"])


class CommandTests(ScheduleCase):
    def setUp(self):
        super().setUp()
        projects = self.dir / "projects.json"
        projects.write_text(json.dumps({"projects": {"havne": {
            "root": str(self.root), "github": "o/p", "profile": str(self.profile)}}}), encoding="utf-8")
        for patch in (mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(projects)}),
                      mock.patch("subprocess.run", self.gh),
                      mock.patch("agent_tools.tidy.live_session", return_value=None)):
            patch.start()
            self.addCleanup(patch.stop)

    def call(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.main(["tidy", "--project", "havne", *argv])
        return status, out.getvalue(), err.getvalue()

    def test_the_dry_run_lists_what_apply_does_and_apply_does_exactly_that(self):
        folder, head = self.branch("feat/m")
        self.pulls = [pull(1, "feat/m", "MERGED", head)]
        status, out, _ = self.call("--scheduled")
        self.assertIn("remove worktree feat/m", out)
        self.assertIn("1 to remove", out.splitlines()[0])
        self.assertTrue(folder.exists())
        status, out, _ = self.call("--scheduled", "--apply")
        self.assertEqual((status, folder.exists(), self.origin_has("feat/m")), (0, False, False))

    def test_reap_is_refused_and_never_read_in_the_scheduled_pass(self):
        with mock.patch("agent_tools.reap.read_table", side_effect=AssertionError("reap ran")):
            self.assertEqual(self.call("--scheduled")[0], 0)
            status, _, err = self.call("--scheduled", "--apply", "--reap")
        self.assertEqual(status, 2)
        self.assertIn("never reaps", err)

    def test_install_prints_the_scheduled_task_and_registers_nothing(self):
        status, out, _ = self.call("--install", "--os", "windows")
        self.assertEqual(status, 0)
        self.assertIn('schtasks /Create /F /TN "llmorch prune havne"', out)
        self.assertIn("tidy --scheduled --project havne --apply", out)
        self.assertNotIn("--reap", out)

    def test_an_unreadable_guard_input_is_2_and_logged(self):
        with mock.patch("agent_tools.tidy_schedule.read_jobs", side_effect=tidy_schedule.ScheduleError("no records")):
            status, _, err = self.call("--scheduled", "--apply")
        self.assertEqual(status, 2)
        self.assertIn("cannot run the scheduled tidy: no records", err)
        self.assertIn("scheduled tidy: cannot run", self.log_text())


if __name__ == "__main__":
    unittest.main()
