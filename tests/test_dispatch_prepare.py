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

from tasks import dispatch_config, dispatch_job, dispatch_prepare, dispatch_run, dispatch_state  # noqa: E402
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
        with mock.patch.dict("os.environ", {"PROGRAMFILES(X86)": "C:/pf86"}), mock.patch("tasks.dispatch_env.WINDOWS", True):
            said, calls = self.go(self.cfg())
        self.assertIn("prepared the build tree", said)
        (args, kw), = calls
        self.assertEqual(args[:2], ["bash", "seed.sh"])
        self.assertEqual(args[2], self.tree.as_posix())
        self.assertEqual(args[3], (self.root / "repo").resolve().as_posix())
        self.assertEqual((kw["cwd"], kw["timeout"], kw["env"]["ProgramFiles(x86)"]), (str(self.tree), 300, "C:/pf86"))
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


if __name__ == "__main__":
    unittest.main()
