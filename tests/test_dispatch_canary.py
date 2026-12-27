"""The prepare canary: fills hold on its failure, its key moves with the block, the prepare files and the runtime snapshot, and its pass restarts prepare-blocked jobs."""

import clean_env  # noqa: F401  # isort: skip
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import tree_links  # noqa: E402
from tasks import dispatch, dispatch_canary, dispatch_config, dispatch_reprepare, dispatch_retry, dispatch_state  # noqa: E402
from tasks.dispatch_config import DispatchError, Prepare  # noqa: E402
from tests.dispatch_fakes import FakeHub, completed, make_config, raw_pull  # noqa: E402


class Git:
    """git and the prepare command as the canary and the fill read them: the trunk's head and files, the orchestrator's HEAD,
    whether a worktree can be made and the command's exit code."""

    def __init__(self):
        self.trunk = "a" * 40
        self.blobs = {"scripts/seed.sh": "1" * 40, "scripts/env.sh": "2" * 40}
        self.orch = "c" * 40
        self.code = 0
        self.add_code = 0
        self.calls = []

    def __call__(self, args, **kw):
        self.calls.append(list(args))
        if args[0] != "git":
            return completed("", self.code, "Configuring incomplete" if self.code else "")
        if "rev-parse" in args and args[-1] == "HEAD":
            return completed(self.orch + "\n") if self.orch else completed("", 1)
        if "rev-parse" in args and args[-1] == "origin/main":
            return completed(self.trunk + "\n")
        if "rev-parse" in args and args[-1].startswith("origin/main:"):
            blob = self.blobs.get(args[-1].split(":", 1)[1])
            return completed(blob + "\n") if blob else completed("", 1)
        if "cat-file" in args:
            return completed("", 0 if args[-1].split(":", 1)[1] in self.blobs else 128)
        if "ls-tree" in args:
            return completed(f"100755 blob x\t{args[-1]}\n")
        if "worktree" in args and "add" in args:
            return completed("", self.add_code, "fatal: no room" if self.add_code else "")
        if "rev-list" in args:
            return completed("0\n")
        return completed("")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root, prepare=Prepare(("bash", "{tree}/scripts/seed.sh"), (), 5, ("scripts/env.sh",)))
        self.git = Git()
        self.said = []
        self.alive = {"pid": False}
        for name, kw in (("tasks.stop_writes.reason", {"return_value": None}), ("tasks.dispatch_end.held_items", {"return_value": []}),
                         ("tasks.dispatch.lines_of", {"return_value": []}), ("tasks.dispatch.load_project", {}),
                         ("tasks.dispatch_prepare.shutil.which", {"return_value": "/bin/bash"}),
                         ("tasks.dispatch_canary.lane_status.start_time", {"return_value": 7}),
                         ("tasks.dispatch_canary.dispatch_runtime.pin", {"return_value": self.root / "snapshot"}),
                         ("tasks.dispatch_canary.dispatch_state.alive_pid", {"side_effect": lambda pid: self.alive["pid"]})):
            patcher = mock.patch(name, **kw)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.popen = mock.Mock(return_value=mock.Mock(pid=101))

    def spawned(self, what):
        return [c for c in self.popen.call_args_list if what in c.args[0]]

    def gate(self):
        return dispatch_canary.gate(self.cfg, self.git, self.popen)

    def canary(self):
        return dispatch_canary.run_canary(self.cfg, None, self.git)


class Key(Base):
    def test_the_key_moves_with_the_block_a_prepare_file_or_the_runtime_snapshot_and_not_with_a_trunk_move(self):
        first = dispatch_canary.key(self.cfg, self.git)
        self.git.trunk = "b" * 40
        self.assertEqual(dispatch_canary.key(self.cfg, self.git), first)
        for change in (lambda: self.git.blobs.update({"scripts/seed.sh": "3" * 40}), lambda: self.git.blobs.update({"scripts/env.sh": "4" * 40}),
                       lambda: setattr(self.git, "orch", "d" * 40),
                       lambda: setattr(self, "cfg", self.cfg._replace(prepare=self.cfg.prepare._replace(timeout_min=9)))):
            before = dispatch_canary.key(self.cfg, self.git)
            change()
            self.assertNotEqual(dispatch_canary.key(self.cfg, self.git), before)

    def test_an_unreadable_key_holds_and_starts_nothing(self):
        self.git.orch = None
        self.assertIn("key cannot be read", self.gate())
        self.assertEqual(self.popen.call_count, 0)

    def test_watch_takes_trunk_paths_and_refuses_others(self):
        proj = mock.Mock(github="o/p", coordination=None)
        proj.name = "p"
        ok = {"client": "c", "settings_flag": "--s", "worktree_root": "w"}
        cfg = dispatch_config.parse({**ok, "prepare": {"command": ["C:/Git/bin/bash.exe", "s.sh"], "watch": ["scripts"]}}, proj, Path("."), Path("rec"))
        self.assertEqual(cfg.prepare.watch, ("scripts",))
        for bad in (["/abs"], ["../up"], "scripts", [""]):
            with self.subTest(bad), self.assertRaises(DispatchError):
                dispatch_config.parse({**ok, "prepare": {"command": ["C:/Git/bin/bash.exe"], "watch": bad}}, proj, Path("."), Path("rec"))


class Gate(Base):
    def test_no_pass_on_record_starts_one_canary_and_holds_until_it_passes(self):
        held = self.gate()
        self.assertIn("the prepare canary starts on a fresh tree of origin/main", held)
        self.assertEqual(len(self.spawned("canary")), 1)
        self.alive["pid"] = True
        self.assertIn("the prepare canary runs since", self.gate())
        self.assertEqual(len(self.spawned("canary")), 1)
        self.alive["pid"] = False
        self.assertEqual(self.canary()["state"], "passed")
        self.assertIsNone(self.gate())
        self.assertEqual(len(self.spawned("canary")), 1)

    def test_a_rerun_after_a_pass_holds_no_fills_and_a_rerun_after_a_failure_holds_until_it_passes(self):
        self.gate()
        self.assertEqual(self.canary()["state"], "passed")
        opened = True
        for step, outcome in enumerate(("failed", "passed", "lost", "failed")):
            with self.subTest(step=step, outcome=outcome):
                self.git.orch = f"{step}" * 40
                self.git.code = int(outcome == "failed")
                self.git.add_code = 128 if outcome == "lost" else 0
                self.assertEqual(self.gate() is None, opened)
                self.alive["pid"] = True
                self.assertEqual(self.gate() is None, opened)
                self.alive["pid"] = False
                self.assertEqual(self.canary()["state"], outcome)
                opened = {"failed": False, "passed": True}.get(outcome, opened)
                self.assertEqual(self.gate() is None, opened)

    def test_any_nonzero_exit_fails_it_and_holds_until_the_key_changes(self):
        self.gate()
        self.git.code = 1
        state = self.canary()
        self.assertEqual(state["state"], "failed")
        self.assertIn("exited 1", state["error"])
        for _ in range(2):
            held = self.gate()
            self.assertIn("the prepare canary failed on a fresh tree of origin/main", held)
            self.assertIn("Configuring incomplete", held)
        self.git.trunk = "b" * 40
        self.assertIn("the prepare canary failed", self.gate())
        self.assertEqual(len(self.spawned("canary")), 1)
        self.git.orch = "d" * 40
        self.assertIn("starts", self.gate())
        self.assertEqual(len(self.spawned("canary")), 2)

    def test_a_failure_under_the_same_key_runs_again_once_canary_retry_min_has_passed_and_holds_meanwhile(self):
        self.cfg = self.cfg._replace(prepare=self.cfg.prepare._replace(canary_retry_min=30))
        self.gate()
        self.git.code = 1
        self.canary()
        state = dispatch_canary.read(self.cfg)
        for age, starts in ((29, False), (31, True)):
            with self.subTest(age=age):
                ended = datetime.now().astimezone() - timedelta(minutes=age)
                dispatch_canary._write(self.cfg, {**state, "ended": ended.isoformat(timespec="seconds")})
                count = len(self.spawned("canary"))
                held = self.gate()
                self.assertEqual(len(self.spawned("canary")), count + starts)
                if starts:
                    self.assertIn("the prepare canary starts", held)
                    self.assertIn("its last run was failed", held)
                else:
                    self.assertIn(f"runs again at the first fill after {(ended + timedelta(minutes=30)).isoformat(timespec='minutes')}", held)

    def test_canary_retry_min_takes_whole_minutes_of_at_least_5(self):
        proj = mock.Mock(github="o/p", coordination=None)
        proj.name = "p"
        ok = {"client": "c", "settings_flag": "--s", "worktree_root": "w"}
        block = {"command": ["C:/Git/bin/bash.exe"]}
        self.assertEqual(dispatch_config.parse({**ok, "prepare": block}, proj, Path("."), Path("rec")).prepare.canary_retry_min, 30)
        self.assertEqual(dispatch_config.parse({**ok, "prepare": {**block, "canary_retry_min": 5}}, proj, Path("."), Path("rec")).prepare.canary_retry_min, 5)
        for bad in (4, 0, True, 7.5, "30"):
            with self.subTest(bad), self.assertRaises(DispatchError):
                dispatch_config.parse({**ok, "prepare": {**block, "canary_retry_min": bad}}, proj, Path("."), Path("rec"))

    def test_a_canary_that_could_not_make_its_tree_or_died_runs_again_and_never_passes(self):
        self.gate()
        self.git.add_code = 128
        self.assertEqual(self.canary()["state"], "lost")
        self.assertIn("its last run was lost", self.gate())
        self.assertEqual(len(self.spawned("canary")), 2)
        self.assertIn("starts", self.gate())
        self.assertEqual(len(self.spawned("canary")), 3)

    def test_the_canary_runs_the_command_in_a_fresh_tree_of_the_trunk_head_and_removes_it(self):
        self.gate()
        self.canary()
        tree = str(self.cfg.worktree_root / "dispatch-prepare-canary")
        add = next(c for c in self.git.calls if "add" in c and "worktree" in c)
        self.assertEqual(add[-3:], ["--detach", tree, "a" * 40])
        ran = next(c for c in self.git.calls if c[0] == "bash")
        self.assertEqual(ran[1], (self.cfg.worktree_root / "dispatch-prepare-canary").as_posix() + "/scripts/seed.sh")
        removed = [i for i, c in enumerate(self.git.calls) if "remove" in c and c[-1] == tree]
        self.assertGreater(removed[-1], self.git.calls.index(ran))


class Leftover(Base):
    """What git leaves of the canary's folder when it forgets the tree: the build links, or a real file."""

    def setUp(self):
        super().setUp()
        self.tree = self.cfg.worktree_root / "dispatch-prepare-canary"
        self.build = self.root / "build-home"
        self.build.mkdir()
        (self.build / "cache.txt").write_text("keep", encoding="utf-8")

    def links(self):
        self.tree.mkdir(parents=True)
        for name in ("build", "build-win32"):
            tree_links.make_link(self.tree / name, self.build)

    def test_a_folder_of_only_build_links_is_cleared_before_the_canary_starts_and_its_targets_are_kept(self):
        self.links()
        self.gate()
        self.assertEqual(self.canary()["state"], "passed")
        self.assertFalse(os.path.lexists(self.tree))
        self.assertEqual((self.build / "cache.txt").read_text(encoding="utf-8"), "keep")

    def test_a_folder_with_a_real_file_is_kept_and_reported(self):
        self.links()
        (self.tree / "notes.txt").write_text("mine", encoding="utf-8")
        self.gate()
        self.git.add_code = 128
        state = self.canary()
        self.assertEqual(state["state"], "lost")
        self.assertIn("notes.txt", state["error"])
        self.assertIn("notes.txt", state["left"])
        self.assertIn("left behind", dispatch_canary.line(self.cfg))
        self.assertEqual((self.tree / "notes.txt").read_text(encoding="utf-8"), "mine")
        self.assertTrue(os.path.lexists(self.tree / "build"))
        self.assertEqual((self.build / "cache.txt").read_text(encoding="utf-8"), "keep")

    def test_a_registered_worktrees_git_file_keeps_its_folder(self):
        self.links()
        (self.tree / ".git").write_text("gitdir: x", encoding="utf-8")
        self.assertIn(".git", dispatch_canary._sweep(self.tree))
        self.assertTrue((self.tree / ".git").exists())

    def test_the_folder_a_pass_leaves_with_only_build_links_is_gone_after_it(self):
        def linking(args, **kw):
            if args[0] != "git" and not self.tree.exists():
                self.links()
            return self.git(args, **kw)

        self.gate()
        state = dispatch_canary.run_canary(self.cfg, None, linking)
        self.assertEqual(state["state"], "passed")
        self.assertEqual(state["left"], "")
        self.assertFalse(os.path.lexists(self.tree))
        self.assertTrue((self.build / "cache.txt").exists())


class Restart(Base):
    def block(self, item, **kw):
        rec = dispatch_state.new_record(item, "task", f"do {item}", "sonnet", "high", False, None)
        rec.update(state="blocked", note="the job could not run: dispatch.prepare (bash) exited 1: msvc_env: no vcvars64.bat",
                   prepare_failed=True, prepare_trunk="a" * 40, **kw)
        dispatch_state.write(self.cfg.state_dir, rec)
        return rec

    def fill(self):
        self.said.clear()
        dispatch.fill(self.cfg, self.said.append, popen=self.popen, run=self.git, free=lambda: 64.0)
        return len(self.spawned("job"))

    def latest(self, item):
        return dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), item)

    def test_a_pass_restarts_every_job_blocked_on_prepare_once_and_a_trunk_move_restarts_none(self):
        self.block("x")
        self.block("y", prepare_retry="b" * 40)
        self.assertEqual(self.fill(), 0)
        self.git.code = 1
        self.canary()
        self.git.trunk = "b" * 40
        self.assertEqual(self.fill(), 0)
        self.assertTrue(any(s.startswith("2 job(s) blocked on dispatch.prepare wait: the prepare canary failed") for s in self.said))
        self.git.code = 0
        self.git.blobs["scripts/env.sh"] = "5" * 40
        self.assertEqual(self.fill(), 0)
        self.canary()
        self.assertEqual(self.fill(), 2)
        passed = dispatch_canary.passed(self.cfg)
        for item in ("x", "y"):
            again = self.latest(item)
            self.assertEqual((again["round"], again["retry"], again["prepare_canary"]), (1, "fresh", passed))
            again.update(state="blocked", prepare_failed=True, prepare_trunk="b" * 40)
            dispatch_state.write(self.cfg.state_dir, again)
        self.assertTrue(any(s.startswith("x restarted as dispatch") and "the prepare canary passed at" in s for s in self.said))
        self.git.trunk = "c" * 40
        self.assertEqual(self.fill(), 2)
        self.git.orch = "e" * 40
        self.assertEqual(self.fill(), 2)
        self.canary()
        self.assertEqual(self.fill(), 4)

    def starve(self, item, **kw):
        rec = dispatch_state.new_record(item, "task", f"do {item}", "sonnet", "high", False, None)
        rec.update(state="blocked", note="the job could not run: dispatch.prepare waited for memory in the build slot and gave up",
                   prepare_memory=True, memory_need=10.0, memory_holder="ollama qwen3 (14 GB)", **kw)
        dispatch_state.write(self.cfg.state_dir, rec)
        return rec

    def test_a_memory_block_restarts_when_memory_frees_within_the_budget_and_never_as_the_one_retry(self):
        self.gate()
        self.canary()
        self.starve("x")
        for room, starts in ((7.1, 0), (None, 0), (64.0, 1)):
            with self.subTest(room=room):
                self.said.clear()
                dispatch.fill(self.cfg, self.said.append, popen=self.popen, run=self.git, free=lambda room=room: room)
                self.assertEqual(len(self.spawned("job")), starts)
                if not starts:
                    self.assertTrue(any(s.startswith("x: its prepare restart waits for memory") for s in self.said))
        again = self.latest("x")
        self.assertEqual((again["round"], again["retry"], again["memory_restart"]), (1, "fresh", True))
        self.assertIn("ollama qwen3 (14 GB)", again["note"])
        self.assertFalse(dispatch_retry.retried([again], again))
        told = []
        for jobs in (2, 2):
            again.update(state="blocked", prepare_memory=True, memory_need=10.0, memory_holder="h")
            dispatch_state.write(self.cfg.state_dir, again)
            self.said.clear()
            dispatch.fill(self.cfg, self.said.append, popen=self.popen, run=self.git, free=lambda: 64.0,
                          notify=lambda key, text: told.append((key, text)) or text)
            self.assertEqual(len(self.spawned("job")), jobs)
            again = self.latest("x")
        self.assertEqual(again["state"], "blocked")
        self.assertTrue(any("blocked on memory 3 times" in s for s in self.said))
        self.assertEqual(told, [("dispatch:x:memory-spent", "x: blocked on memory 3 times, past 2 restarts: drop it or retry by hand")])

    def test_a_memory_block_waits_while_a_failing_prepare_holds_fills(self):
        self.gate()
        self.git.code = 1
        self.canary()
        self.starve("x")
        dispatch.fill(self.cfg, self.said.append, popen=self.popen, run=self.git, free=lambda: 64.0)
        self.assertEqual(len(self.spawned("job")), 0)

    def test_status_names_the_canary_state(self):
        self.gate()
        self.git.code = 1
        self.canary()
        lines = []
        dispatch.status(self.cfg, lines.append)
        self.assertTrue(any(s.startswith("prepare canary: failed at") and "exited 1" in s for s in lines))

    def test_a_kept_fix_round_started_in_a_fill_is_not_started_again_by_the_prepare_restart(self):
        self.gate()
        self.canary()
        first = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None)
        first.update(state="held", pr=7, head="a" * 40, ended=dispatch_state.stamp(), lane="dispatch1", client_started=True)
        dispatch_state.write(self.cfg.state_dir, first)
        fix = dispatch_state.new_record("x", "fix", "do x", "sonnet", "high", False, None, 1)
        fix.update(state="blocked", pr=7, head="a" * 40, ended=dispatch_state.stamp(), lane="dispatch1", client_started=False,
                   note="the job could not run: dispatch.prepare (bash) exited 1", prepare_failed=True, prepare_trunk="a" * 40,
                   fix_due="red", fix_due_asked=True)
        dispatch_state.write(self.cfg.state_dir, fix)
        hub = FakeHub(raw_pull(number=7, head="a" * 40, branch="dispatch/x"))
        def run(args, **kw):
            return completed("3\n") if args[0] == "git" and "rev-list" in args else self.git(args, **kw)

        dispatch.fill(self.cfg, self.said.append, popen=self.popen, run=run, free=lambda: 64.0, hub=hub, notify=lambda key, text: "")
        recs = [r for r in dispatch_state.read_all(self.cfg.state_dir) if r["item"] == "x"]
        self.assertEqual(len(self.spawned("job")), 1)
        self.assertEqual([(r["round"], r["kind"], r.get("retry"), r.get("fix_asked")) for r in recs][-1], (2, "fix", None, True))

    def test_a_prepare_restart_never_writes_over_a_round_already_on_disk(self):
        rec = self.block("x")
        later = dispatch_state.new_record("x", "fix", "do x", "sonnet", "high", False, None, 1)
        later.update(state="running", note="kept")
        dispatch_state.write(self.cfg.state_dir, later)
        said = dispatch_reprepare._again(self.cfg, FakeHub(), rec, [rec], "k@2026-12-25T01:00:00", self.popen, self.git)
        self.assertIn("has started already", said)
        self.assertEqual((len(self.spawned("job")), self.latest("x")["note"]), (0, "kept"))

    def test_a_canary_lost_three_times_in_a_row_under_one_key_holds_fills_and_waits_before_its_next_start(self):
        self.gate()
        self.canary()
        self.git.orch, self.git.add_code = "e" * 40, 1
        held = []
        for _ in range(dispatch_canary.LOST_RUNS + 2):
            held.append(self.gate())
            if dispatch_canary.read(self.cfg).get("state") == "running":
                self.canary()
        self.assertEqual([h is None for h in held], [True, True, True, False, False])
        self.assertIn("was lost 3 times in a row", held[-1])
        self.assertEqual((len(self.spawned("canary")), dispatch_canary.read(self.cfg)["open"]), (1 + dispatch_canary.LOST_RUNS, None))


if __name__ == "__main__":
    unittest.main()
