"""dispatch.prepare: a fresh worktree's build tree is made ready in the build slot before the client starts, and an existing tree is reused."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_config, dispatch_job, dispatch_prepare, dispatch_run, dispatch_state  # noqa: E402
from tasks.dispatch_config import DispatchError, Prepare  # noqa: E402
from tests.dispatch_fakes import FakeClient, FakeHub, assistant, completed, make_config  # noqa: E402

HEAD = "a" * 40


class Slot:
    def __init__(self, order):
        self.order = order

    @contextlib.contextmanager
    def held(self, priority, command, say=print):
        self.order.append(f"take {command}")
        try:
            yield self
        finally:
            self.order.append("drop")


class Prepare_(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.tree = self.root / "tree"
        self.tree.mkdir()
        self.order = []
        self.rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None)
        self.rec["branch"] = "dispatch/x"
        patcher = mock.patch("tasks.dispatch_prepare.turn.project_build_lock", return_value=Slot(self.order))
        patcher.start()
        self.addCleanup(patcher.stop)

    def cfg(self, **kw):
        return make_config(self.root, prepare=Prepare(("bash", "seed.sh", "{tree}", "{main}"), ("build",), 5), **kw)

    def go(self, cfg, code=0, **kw):
        calls = []

        def run(args, **k):
            calls.append((args, k))
            if args[0] == "git":
                return completed("")
            self.order.append("ran")
            if kw.get("raises"):
                raise kw["raises"]
            return completed("out", code, "boom text")
        return dispatch_prepare.prepare(cfg, mock.Mock(), self.rec, self.tree, run), [c for c in calls if c[0][0] != "git"]

    def test_the_command_runs_in_the_tree_inside_the_build_slot_with_its_places_filled(self):
        said, calls = self.go(self.cfg())
        self.assertIn("prepared the build tree", said)
        (args, kw), = calls
        self.assertEqual(args[:2], ["bash", "seed.sh"])
        self.assertEqual(args[2], self.tree.as_posix())
        self.assertEqual(args[3], (self.root / "repo").resolve().as_posix())
        self.assertEqual((kw["cwd"], kw["timeout"]), (str(self.tree), 300))
        self.assertEqual(self.order, ["take dispatch prepare x", "ran", "drop"])

    def test_nothing_runs_when_none_is_configured_or_the_tree_holds_a_named_path(self):
        (self.tree / "build").mkdir()
        for what, cfg in (("not configured", make_config(self.root)), ("a build tree is there", self.cfg())):
            with self.subTest(what):
                said, calls = self.go(cfg)
                self.assertEqual((said, calls, self.order), (None, [], []))

    def test_a_failing_timed_out_or_missing_command_is_a_job_error_and_the_slot_is_dropped(self):
        for what, code, raises, want in (("exit", 3, None, "exited 3 in"), ("text", 3, None, "boom text"),
                                         ("timeout", 0, subprocess.TimeoutExpired("c", 1), "ran over 5 min"),
                                         ("missing", 0, FileNotFoundError("no bash"), "could not start bash")):
            with self.subTest(what):
                self.order.clear()
                with self.assertRaises(dispatch_job.JobError) as ctx:
                    self.go(self.cfg(), code, raises=raises)
                self.assertIn(want, str(ctx.exception))
                self.assertEqual(self.order[-1], "drop")

    def test_the_block_names_its_fix_and_defaults(self):
        proj = mock.Mock(github="o/p", coordination=None)
        proj.name = "p"
        ok = {"client": "c", "settings_flag": "--s", "worktree_root": "w"}
        for bad in ({"command": []}, {"command": "bash x"}, {"command": ["a"], "skip_if": ["/abs"]},
                    {"command": ["a"], "skip_if": ["../up"]}, {"command": ["a"], "timeout_min": 0}, {"command": ["a"], "more": 1}, "bash"):
            with self.subTest(bad), self.assertRaises(DispatchError) as ctx:
                dispatch_config.parse({**ok, "prepare": bad}, proj, Path("."), Path("rec"))
            self.assertIn("dispatch.prepare takes", str(ctx.exception))
        cfg = dispatch_config.parse({**ok, "prepare": {"command": ["a", "{tree}"]}}, proj, Path("."), Path("rec"))
        self.assertEqual(cfg.prepare, Prepare(("a", "{tree}"), (), 90))
        self.assertIsNone(dispatch_config.parse(ok, proj, Path("."), Path("rec")).prepare)


class Runner(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root, prepare=Prepare(("seed",), ("build",), 5))
        self.cfg.repo.mkdir(parents=True)
        self.events = []

    def git(self, args, **kw):
        if args[0] == "seed":
            self.events.append("prepare")
            return completed("", 1, "no cmake")
        if "--git-common-dir" in args:
            return completed("")
        if "rev-parse" in args:
            return completed(HEAD + "\n")
        if "add" in args:
            Path(args[args.index("add") + 3]).mkdir(parents=True, exist_ok=True)
        return completed()

    def test_a_failed_prepare_blocks_the_job_before_the_client_starts(self):
        rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None)
        rec["lane"] = "dispatch1"
        started = []

        def popen(*a, **k):
            started.append(1)
            return FakeClient([assistant("m1")])
        with mock.patch("tasks.dispatch_job.footer", return_value="You are dispatch1."), \
                mock.patch("tasks.dispatch_prepare.turn.project_build_lock", return_value=None):
            out = dispatch_run.run_job(self.cfg, mock.Mock(), rec, FakeHub(), lambda key, text: text, run=self.git,
                                       popen=popen, fill=lambda: None)
        self.assertEqual((out["state"], started, self.events), ("blocked", [], ["prepare"]))
        self.assertIn("dispatch.prepare (seed) exited 1", out["note"])
        self.assertIn("no cmake", out["note"])


class FillSelfTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root, prepare=Prepare(("seed", "{tree}"), (), 5))
        self.said, self.ran, self.code = [], [], 127
        for name, value in (("tasks.stop_writes.reason", None), ("tasks.dispatch_end.held_items", [])):
            patcher = mock.patch(name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name, kw in (("tasks.dispatch.lines_of", {"return_value": ["- one [ready: sonnet high]"]}), ("tasks.dispatch.load_project", {}),
                         ("tasks.dispatch_prepare.turn.project_build_lock", {"return_value": None}),
                         ("tasks.dispatch_prepare.main_root", {"return_value": self.root})):
            patcher = mock.patch(name, **kw)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.popen = mock.Mock(return_value=mock.Mock(pid=101))

    def git(self, args, **kw):
        if args[0] == "seed":
            self.ran.append(args)
            return completed("", self.code, "no such file")
        if args[0] == "git" and "add" in args:
            Path(args[-2]).mkdir(parents=True, exist_ok=True)
        return completed("")

    def fill(self):
        return dispatch.fill(self.cfg, self.said.append, popen=self.popen, run=self.git, free=lambda: 64.0)

    def test_a_failed_self_test_holds_the_fill_and_status_says_why_until_the_block_changes(self):
        self.assertEqual((self.fill(), self.popen.call_count, len(self.ran)), (0, 0, 1))
        self.assertTrue(any(s.startswith("fill starts nothing: dispatch.prepare failed its self-test") and "no such file" in s for s in self.said))
        self.assertEqual((self.fill(), len(self.ran)), (0, 1))
        lines = []
        dispatch.status(self.cfg, lines.append)
        self.assertTrue(any(s.startswith("fills held: dispatch.prepare failed") for s in lines))
        self.cfg = self.cfg._replace(prepare=Prepare(("seed", "{tree}", "again"), (), 5))
        self.code = 0
        self.assertEqual((self.fill(), self.popen.call_count, len(self.ran)), (1, 1, 2))

    def test_a_dry_run_runs_no_self_test(self):
        dispatch.fill(self.cfg, self.said.append, dry=True, popen=self.popen, run=self.git, free=lambda: 64.0)
        self.assertEqual(self.ran, [])


class System32(unittest.TestCase):
    def test_a_bare_name_that_system32_holds_is_refused_and_a_full_path_is_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            system = Path(tmp)
            (system / "bash.exe").write_text("")
            for program, want in (("bash", system / "bash.exe"), ("bash.exe", system / "bash.exe"), ("seed", None),
                                  ("C:/Git/bin/bash.exe", None), ("bin/bash", None), ("./bash", None)):
                with self.subTest(program):
                    self.assertEqual(dispatch_config._system_program(program, system), want)

    def test_parse_names_the_shadowing_file_and_asks_for_a_full_path(self):
        proj = mock.Mock(github="o/p", coordination=None)
        proj.name = "p"
        ok = {"client": "c", "settings_flag": "--s", "worktree_root": "w"}
        with mock.patch("tasks.dispatch_config._system_program", side_effect=lambda p: Path("C:/Windows/System32/bash.exe") if p == "bash" else None):
            with self.assertRaises(DispatchError) as ctx:
                dispatch_config.parse({**ok, "prepare": {"command": ["bash", "seed.sh"]}}, proj, Path("."), Path("rec"))
            self.assertIn("bash.exe", str(ctx.exception))
            self.assertIn("full path", str(ctx.exception))
            cfg = dispatch_config.parse({**ok, "prepare": {"command": ["C:/Git/bin/bash.exe", "seed.sh"]}}, proj, Path("."), Path("rec"))
            self.assertEqual(cfg.prepare.command[0], "C:/Git/bin/bash.exe")


class SelfTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.calls = []
        self.code = 0
        self.add_code = 0
        patcher = mock.patch("tasks.dispatch_prepare.turn.project_build_lock", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch("tasks.dispatch_prepare.main_root", return_value=self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def cfg(self, command=("seed", "{tree}"), **kw):
        return make_config(self.root, prepare=Prepare(command, ("build",), 5), **kw)

    def git(self, args, **kw):
        self.calls.append(args)
        if args[0] == "git" and "add" in args:
            Path(args[-2]).mkdir(parents=True, exist_ok=True)
            return completed("", self.add_code, "no ref")
        if args[0] == "git":
            return completed("")
        return completed("", self.code, "no such script")

    def test_it_runs_once_on_a_detached_trunk_worktree_then_not_again_until_the_block_changes(self):
        cfg = self.cfg()
        self.assertIsNone(dispatch_prepare.prove(cfg, None, self.git))
        add = next(c for c in self.calls if c[0] == "git" and "add" in c)
        self.assertEqual((add[add.index("add") + 1], add[-1]), ("--detach", "origin/main"))
        ran = [c for c in self.calls if c[0] == "seed"]
        self.assertEqual(len(ran), 1)
        self.assertTrue(ran[0][1].endswith("-prepare-check"))
        self.assertTrue(any("remove" in c for c in self.calls))
        self.calls.clear()
        self.assertIsNone(dispatch_prepare.prove(cfg, None, self.git))
        self.assertEqual(self.calls, [])
        self.assertIsNone(dispatch_prepare.prove(self.cfg(("seed2", "{tree}")), None, self.git))
        self.assertEqual([c[0] for c in self.calls if c[0] not in ("git",)], ["seed2"])

    def test_a_failure_holds_fills_with_the_error_until_the_block_changes(self):
        cfg = self.cfg()
        self.code = 127
        held = dispatch_prepare.prove(cfg, None, self.git)
        self.assertIn("exited 127", held)
        self.assertIn("no such script", held)
        self.assertEqual(dispatch_prepare.barred(cfg), held)
        self.calls.clear()
        self.assertEqual(dispatch_prepare.prove(cfg, None, self.git), held)
        self.assertEqual([c for c in self.calls if c[0] == "seed"], [])
        self.code = 0
        self.assertIsNone(dispatch_prepare.prove(self.cfg(("fixed", "{tree}")), None, self.git))
        self.assertIsNone(dispatch_prepare.barred(self.cfg(("fixed", "{tree}"))))

    def test_a_worktree_that_cannot_be_made_is_no_verdict(self):
        self.add_code = 1
        held = dispatch_prepare.prove(self.cfg(), None, self.git)
        self.assertIn("could not make a worktree", held)
        self.assertFalse(dispatch_prepare.proof_path(self.cfg()).exists())

    def test_nothing_is_run_when_no_prepare_is_configured(self):
        self.assertIsNone(dispatch_prepare.prove(make_config(self.root), None, self.git))
        self.assertEqual(self.calls, [])

    def test_the_self_test_ignores_skip_if(self):
        (self.root / "trees").mkdir()
        cfg = self.cfg()
        self.assertTrue(cfg.prepare.skip_if)
        dispatch_prepare.prove(cfg, None, self.git)
        self.assertEqual(len([c for c in self.calls if c[0] == "seed"]), 1)


if __name__ == "__main__":
    unittest.main()
