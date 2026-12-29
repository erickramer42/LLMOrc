"""The stop-writes switch reaching running jobs, their push guard, `dispatch stop --all`, `on --disarm` with a fake gh, `off` and the dry run (ADR-0103)."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import (  # noqa: E402
    dispatch,
    dispatch_budget,
    dispatch_env,
    dispatch_job,
    dispatch_push_guard,
    dispatch_retry,
    dispatch_run,
    dispatch_state,
    dispatch_stop,
    stop_reach,
    stop_writes,
)
from tasks.dispatch_config import DispatchError, NoDispatch  # noqa: E402
from tasks.dispatch_env import Files  # noqa: E402
from tests.dispatch_fakes import FakeClient, FakeHub, assistant, completed, make_config  # noqa: E402

SH = shutil.which("sh") or "sh"
WHY = "STOP_WRITES is set: drill"


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.records = self.root / "records"
        self.records.mkdir()
        env = mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(self.records)})
        env.start()
        self.addCleanup(env.stop)
        stop_writes._said.clear()
        self.cfg = make_config(self.root)
        self.out = []

    def put(self, item="x", state="running", **kw):
        rec = dispatch_state.new_record(item, kw.pop("kind", "task"), "do it", "sonnet", "high", False, None)
        rec.update(state=state, runner_pid=4242, **kw)
        dispatch_state.write(self.cfg.state_dir, rec)
        return rec


class RunnerEndsAtTheSwitch(Case):
    def run_client(self, proc, switch):
        files = Files(self.root / "s.json", None, self.root / "d.json")
        return dispatch_job.run_client(self.cfg, {"model": "m", "effort": "low", "branch": "dispatch/x"}, "dispatch1",
                                       self.root, "go", self.root / "log" / "x.log", files, popen=lambda *a, **k: proc,
                                       poll_s=0.01, kill=lambda p: setattr(p, "killed", True), switch=switch)

    def test_the_client_is_ended_at_its_poll_as_a_persons_stop_with_the_switchs_reason(self):
        proc = FakeClient([assistant("m1"), assistant("m2"), assistant("m3")], code=1)
        out = self.run_client(proc, lambda: WHY)
        self.assertEqual((out.stop.kind, proc.killed), (dispatch_stop.STOP, True))
        self.assertEqual(out.stop.text, dispatch_budget.SWITCH_NOTE + WHY)

    def test_an_off_switch_ends_nothing(self):
        proc = FakeClient([assistant("m1")])
        out = self.run_client(proc, lambda: None)
        self.assertEqual((out.stop, proc.killed), (None, False))

    def test_the_record_is_stopped_with_the_reason_and_spends_no_retry_or_continued_round(self):
        rec = self.put(kind="fix", pr=7, worktree=str(self.root))
        changes = dispatch_run._stopped(FakeHub(), rec, dispatch_budget.switch_trip(WHY))
        rec.update(changes)
        dispatch_state.write(self.cfg.state_dir, rec)
        self.assertEqual((rec["state"], rec["stop"], rec["stopped_by"], rec["stopped_why"]),
                         ("stopped", dispatch_stop.STOP, dispatch_budget.SWITCH_BY, WHY))
        records = dispatch_state.read_all(self.cfg.state_dir)
        self.assertEqual((dispatch_retry.faulted(records), dispatch_retry.paused(records)), ([], []))

    def test_a_switch_stop_over_work_left_in_a_run_in_clone_stays_blocked_and_off_names_it(self):
        rec = self.put(kind="fix", worktree=str(self.root))
        iso = SimpleNamespace(left=lambda pushed: "the clone at C holds 2 commits")
        with mock.patch.object(dispatch_run, "_pushed", return_value=None), mock.patch.object(dispatch_job, "keep_worktree"):
            changes = dispatch_run._left(self.cfg, FakeHub(), rec, iso, SimpleNamespace(stop=dispatch_budget.switch_trip(WHY)),
                                         self.root, completed)
        rec.update(changes)
        dispatch_state.write(self.cfg.state_dir, rec)
        self.assertEqual((rec["state"], rec["stop"], rec["stopped_by"], rec["stopped_why"]),
                         ("blocked", dispatch_stop.STOP, dispatch_budget.SWITCH_BY, WHY))
        stop_reach.off("demo", self.out.append, run=lambda *a, **k: completed(""), cfgs=[self.cfg])
        self.assertTrue(any(line.startswith(f"demo: x fix0 stopped by the switch ({WHY}); blocked: ") and
                            "the clone at C holds 2 commits" in line and "resume: python -m tasks dispatch resume x" in line
                            for line in self.out), self.out)

    def test_a_switch_stop_keeps_its_worktree_locked_when_clean(self):
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            return completed("")

        rec = self.put(kind="fix", pr=7, worktree=str(self.root))
        changes = {"state": "stopped", "stop": dispatch_stop.STOP, "stopped_by": dispatch_budget.SWITCH_BY, "pr": 7}
        with mock.patch.object(dispatch_run.dispatch_strand, "push", return_value={}):
            dispatch_run._kept(self.cfg, FakeHub(), rec, changes, self.root, run)
        self.assertTrue(any(a[3:5] == ["worktree", "lock"] for a in calls), calls)

    def test_the_job_reads_its_projects_switch(self):
        seen = {}

        def client(*a, **kw):
            seen["switch"] = kw["switch"]
            raise dispatch_job.JobError("stop here")

        with mock.patch.object(dispatch_run.dispatch_env, "build"), mock.patch.object(dispatch_run.dispatch_env, "guard"), \
                mock.patch.object(dispatch_job, "make_worktree", return_value=self.root), \
                mock.patch.object(dispatch_job, "free_gb", return_value=None), \
                mock.patch.object(dispatch_run.dispatch_leave, "rebase", return_value=""), \
                mock.patch.object(dispatch_run.dispatch_prepare, "prepare"), \
                mock.patch.object(dispatch_run.dispatch_quick, "with_mode"), \
                mock.patch.object(dispatch_job, "footer", return_value=""), mock.patch.object(dispatch_job, "prompt", return_value=""), \
                mock.patch.object(dispatch_run, "job_notes", return_value=""), \
                mock.patch.object(dispatch_job, "run_client", side_effect=client), \
                mock.patch.object(dispatch_run, "_ending", side_effect=lambda cfg, hub, rec, changes, *a: changes), \
                mock.patch.object(dispatch_run, "_close", side_effect=lambda cfg, rec, changes, *a, **k: changes):
            dispatch_run.run_job(self.cfg, SimpleNamespace(), self.put(), FakeHub(), lambda k, t: "")
        self.assertIsNone(seen["switch"]())
        (self.records / "STOP_WRITES.demo").write_text("drill", encoding="utf-8")
        self.assertEqual(seen["switch"](), "STOP_WRITES.demo is set: drill")


class PushGuard(Case):
    def push(self, files):
        for name in list(self.records.iterdir()):
            name.unlink()
        for name in files:
            (self.records / name).write_text("", encoding="utf-8")
        hook = self.root / "pre-push"
        hook.write_text(dispatch_push_guard.guard_text("dispatch/x", self.root / "none", switch=(self.records, "demo")),
                        encoding="utf-8", newline="\n")
        line = f"HEAD {'a' * 40} refs/heads/dispatch/x {'0' * 40}\n"
        return subprocess.run([SH, str(hook), "origin", "url"], input=line, capture_output=True, text=True)

    def test_a_push_is_refused_while_the_global_or_the_projects_switch_is_on(self):
        for files, code in (([], 0), (["STOP_WRITES"], 1), (["STOP_WRITES.demo"], 1), (["STOP_WRITES.other"], 0),
                            (["stop_writes.log"], 0)):
            with self.subTest(files=files):
                out = self.push(files)
                self.assertEqual(out.returncode, code, out.stderr)
                if code:
                    self.assertIn("writes are stopped (stop-writes)", out.stderr)

    def test_a_missing_records_folder_has_no_switch_and_the_guard_file_carries_the_read(self):
        shutil.rmtree(self.records)
        hook = self.root / "pre-push"
        hook.write_text(dispatch_push_guard.guard_text("dispatch/x", self.root / "none", switch=(self.records, "demo")),
                        encoding="utf-8", newline="\n")
        out = subprocess.run([SH, str(hook)], input=f"HEAD {'a' * 40} refs/heads/dispatch/x {'0' * 40}\n",
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        folder = dispatch_push_guard.write(self.root / "guard", "dispatch/x", self.root / "none", (self.records, "demo"))
        self.assertIn("STOP_WRITES.demo", (folder / "pre-push").read_text(encoding="utf-8"))

    def test_a_relative_records_folder_reaches_the_guard_absolute(self):
        seen = {}
        files = Files(self.root / "s.json", None, self.root / "d.json", self.root / "hooks")
        with mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": "records"}), \
                mock.patch.object(dispatch_env, "check", return_value=files), \
                mock.patch.object(dispatch_env, "resolve", return_value=self.root), \
                mock.patch.object(dispatch_env.dispatch_deny, "write"), \
                mock.patch.object(dispatch_env.dispatch_push_guard, "own_hooks", return_value=None), \
                mock.patch.object(dispatch_env.dispatch_push_guard, "write", side_effect=lambda *a, **kw: seen.update(switch=a[3])), \
                mock.patch.object(dispatch_env.dispatch_rerun, "write", return_value=""), \
                mock.patch.object(dispatch_env.dispatch_state_table, "write", return_value=""):
            dispatch_env.build(self.cfg, dispatch_state.new_record("x", "task", "t", "m", "e", False, None))
        self.assertTrue(seen["switch"][0].is_absolute(), seen)
        self.assertEqual(seen["switch"], (Path("records").resolve(), "demo"))


class StopAll(Case):
    def test_every_running_job_of_each_project_is_stopped_and_a_failure_is_named(self):
        other = make_config(self.root / "b", project="other")
        self.put("x")
        self.put("y")
        self.put("z", state="draft")
        dispatch_state.write(other.state_dir, {**dispatch_state.new_record("w", "task", "t", "m", "e", False, None),
                                               "state": "running"})
        stopped = []

        def one(cfg, item, why, say):
            if item == "w":
                raise DispatchError("w: runner pid 1 did not answer")
            stopped.append((cfg.project, item, why))
            say(f"{item} stopped")

        cfgs = {"demo": self.cfg, "other": other}
        code = dispatch_stop.stop_all(["demo", "other", "gone"], lambda n: cfgs[n] if n in cfgs else
                                      (_ for _ in ()).throw(DispatchError("no project 'gone'")), "drill", self.out.append, one=one)
        self.assertEqual((code, stopped), (1, [("demo", "x", "drill"), ("demo", "y", "drill")]))
        self.assertIn("demo: x stopped", self.out)
        self.assertIn("other: not stopped: w: runner pid 1 did not answer", self.out)
        self.assertIn("gone: not read: no project 'gone'", self.out)

    def test_the_dry_run_names_each_job_and_ends_none(self):
        self.put("x")
        code = dispatch_stop.stop_all(["demo"], lambda n: self.cfg, "drill", self.out.append, dry=True,
                                      one=lambda *a: self.fail("ended a job"))
        self.assertEqual(code, 0)
        self.assertEqual(self.out, ["demo: would stop x task0 (runner pid 4242)", "dry run: no job ended"])
        with self.assertRaises(DispatchError):
            dispatch_stop.stop_all(["demo"], lambda n: self.cfg, " ", self.out.append)

    def test_the_command_line_runs_every_project_without_project_and_needs_it_elsewhere(self):
        seen = []
        with mock.patch("tasks.services_install.dispatch_projects", return_value=["demo", "other"]), \
                mock.patch.object(dispatch_stop, "stop_all", side_effect=lambda names, *a: seen.append(names) or 0):
            args = SimpleNamespace(action="stop", all=True, project=None, why="drill", dry_run=True)
            self.assertEqual(dispatch.command(args, self.out.append), 0)
            args.project = "demo"
            self.assertEqual(dispatch.command(args, self.out.append), 0)
        self.assertEqual(seen, [["demo", "other"], ["demo"]])
        with mock.patch("sys.stderr"):
            self.assertEqual(dispatch.command(SimpleNamespace(action="plan", project=None), self.out.append), 2)


class FakeGh:
    """gh answering the open pull request list from `armed` (one answer per list call) and recording each disarm."""

    def __init__(self, lists, refuse=()):
        self.lists, self.refuse, self.calls = list(lists), set(refuse), []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        if argv[1:3] == ["pr", "list"]:
            answer = self.lists.pop(0)
            if answer is None:
                return completed("", 1, "gh: could not resolve host")
            return completed(json.dumps([{"number": n, "autoMergeRequest": {"enabledAt": "t"} if on else None}
                                         for n, on in answer]))
        if argv[1:3] == ["pr", "merge"]:
            return completed("", 1, "GraphQL: not allowed") if int(argv[3]) in self.refuse else completed("")
        raise AssertionError(argv)

    def disarmed(self):
        return [int(a[3]) for a in self.calls if a[1:3] == ["pr", "merge"]]


class Disarm(Case):
    def test_on_sets_the_switch_turns_auto_merge_off_with_the_switch_on_and_names_what_stays_armed(self):
        gh = FakeGh([[(3, True), (4, False), (5, True)], [(4, False), (5, True)]], refuse={5})
        self.put("x")
        code = stop_reach.on("demo", "drill", True, self.out.append, run=gh, cfgs=[self.cfg], targets=[("demo", "o/demo")])
        self.assertEqual(code, 1)
        self.assertEqual((self.records / "STOP_WRITES.demo").read_text(encoding="utf-8"), "drill")
        self.assertEqual(gh.disarmed(), [3, 5])
        self.assertIn("demo: ends x task0 (runner pid 4242) at its runner's next poll", self.out)
        self.assertIn("o/demo: auto-merge off on #3", self.out)
        self.assertIn("not disarmed: o/demo #5: still armed, gh said: GraphQL: not allowed", self.out)
        self.assertIn("stop-writes disarm (let through): STOP_WRITES.demo is set: drill",
                      (self.records / stop_writes.LOG_NAME).read_text(encoding="utf-8"))

    def test_a_list_or_read_back_gh_cannot_answer_is_named(self):
        for lists, said in (([None], "could not be listed"), ([[(3, True)], None], "read-back failed"),
                            ([[(4, False)], None], "(none armed at the first list): the read-back failed")):
            with self.subTest(said=said):
                self.out = []
                code = stop_reach.on("demo", "drill", True, self.out.append, run=FakeGh(lists), cfgs=[], targets=[("demo", "o/demo")])
                self.assertEqual(code, 1)
                self.assertTrue(any(said in line for line in self.out), self.out)

    def test_no_repository_found_is_named_and_exits_1(self):
        code = stop_reach.on("demo", "drill", True, self.out.append, run=FakeGh([]), cfgs=[], targets=[])
        self.assertEqual(code, 1)
        self.assertIn("not disarmed: demo: no repository found (projects file unreadable or no github key)", self.out)
        self.assertTrue((self.records / "STOP_WRITES.demo").exists())

    def test_the_switch_is_set_before_any_config_is_read_and_one_that_fails_is_named(self):
        def load(name):
            self.assertTrue((self.records / "STOP_WRITES").exists(), "configs read before the switch was set")
            if name == "none":
                raise NoDispatch("no block")
            if name == "bad":
                raise DispatchError("projects.json: bad json")
            return self.cfg

        broken = SimpleNamespace(project="broken", state_dir=self.root / "x")
        real = stop_reach.configs
        with mock.patch.object(stop_reach, "configs",
                               side_effect=lambda p, say=None: real(p, load, lambda: ["none", "bad", "demo"], say) + [broken]), \
                mock.patch.object(stop_reach.dispatch_stop, "running",
                                  side_effect=lambda cfg: (_ for _ in ()).throw(OSError("denied")) if cfg is broken else []):
            code = stop_reach.on(None, "drill", True, self.out.append, run=FakeGh([[], []]), targets=[("demo", "o/demo")])
        self.assertEqual(code, 0)
        self.assertIn("bad: dispatch config not read, its jobs not listed: projects.json: bad json", self.out)
        self.assertIn("broken: job records not read, its running jobs not listed: denied", self.out)
        self.assertIn("demo: no running job", self.out)
        self.assertFalse(any(line.startswith("none:") for line in self.out), self.out)
        self.assertIn("o/demo: auto-merge off on nothing (none had it on)", self.out)

    def test_the_dry_run_names_what_would_end_and_disarm_and_changes_nothing(self):
        gh = FakeGh([[(3, True), (4, False)]])
        self.put("x")
        code = stop_reach.on(None, "drill", True, self.out.append, dry=True, run=gh, cfgs=[self.cfg], targets=[("demo", "o/demo")])
        self.assertEqual((code, gh.disarmed(), list(self.records.iterdir())), (0, [], []))
        self.assertEqual(self.out, ["demo: would end x task0 (runner pid 4242) at its runner's next poll",
                                    "o/demo: would turn auto-merge off on #3",
                                    "dry run: no switch set, no job ended, nothing disarmed"])

    def test_the_let_through_is_the_disarm_alone(self):
        (self.records / "STOP_WRITES").write_text("", encoding="utf-8")
        stop_writes.check("site", repo="o/demo", disarm=True)
        with self.assertRaises(stop_writes.WritesStopped):
            stop_writes.check("site", repo="o/demo")


class Off(Case):
    def test_off_clears_the_switch_and_names_each_stopped_job_with_its_resume_and_resumes_none(self):
        stop_writes.set_switch(True, "demo", "drill")
        self.put("x", state="stopped", stop="person", stopped_by=dispatch_budget.SWITCH_BY, stopped_why=WHY, pr=7)
        self.put("y", state="stopped", stop="person", stopped_why="by hand")
        self.put("z", state="unfinished", stop="person", stopped_by=dispatch_budget.SWITCH_BY, stopped_why=WHY)
        self.put("q", state="stopped", stop="person", stopped_by=dispatch_budget.SWITCH_BY, stopped_why=WHY)
        before = dispatch_state.read_all(self.cfg.state_dir)
        self.assertEqual(stop_reach.off("demo", self.out.append, run=lambda *a, **k: completed("0"), cfgs=[self.cfg]), 0)
        self.assertFalse((self.records / "STOP_WRITES.demo").exists())
        text = "\n".join(self.out)
        self.assertIn(f"demo: x task0 stopped by the switch ({WHY}); resume: python -m tasks dispatch fix 7 --project demo", text)
        self.assertIn("resume: python -m tasks dispatch resume z --project demo", text)
        self.assertIn("dispatch drop q --why <reason> --project demo, then python -m tasks dispatch requeue q", text)
        self.assertNotIn("y task0", text)
        self.assertIn("nothing resumes by itself", text)
        self.assertEqual(dispatch_state.read_all(self.cfg.state_dir), before)

    def test_off_says_when_no_job_was_stopped_and_when_another_switch_still_holds(self):
        stop_writes.set_switch(True, None, "global")
        stop_reach.off("demo", self.out.append, cfgs=[self.cfg])
        self.assertIn("no job was stopped by the switch", self.out)
        self.assertIn("writes still stopped: STOP_WRITES is set: global", self.out)


if __name__ == "__main__":
    unittest.main()
