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
from tests import dispatch_fakes  # noqa: E402
from tests.dispatch_fakes import FakeClient, FakeHub, assistant, completed, make_config, with_hooks  # noqa: E402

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
        self.assertEqual((out["prepare_failed"], out["prepare_trunk"]), (True, HEAD))


class FakeTrunk:
    """git as the check reads it: which paths origin/main holds, and their modes."""

    def __init__(self, files=None):
        self.files = dict(files or {})
        self.calls = []

    def __call__(self, args, **kw):
        self.calls.append(args)
        if args[0] != "git":
            return completed("", 0)
        if "cat-file" in args:
            path = args[-1].split(":", 1)[1]
            return completed("", 0 if path in self.files else 128, "" if path in self.files else "no such path")
        if "ls-tree" in args:
            path = args[-1]
            return completed(f"{self.files[path]} blob abc\t{path}\n" if path in self.files else "")
        return completed("")


def seen(trunk):
    return [c[c.index("cat-file") + 2] if "cat-file" in c else c[c.index("ls-tree") + 1:] for c in trunk.calls if c[0] == "git"]


class FillCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root, prepare=Prepare(("bash", "{tree}/scripts/seed.sh"), (), 5))
        self.said = []
        self.trunk = FakeTrunk()
        for name, value in (("tasks.stop_writes.reason", None), ("tasks.dispatch_end.held_items", [])):
            patcher = mock.patch(name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name, kw in (("tasks.dispatch.lines_of", {"return_value": ["- one [ready: sonnet high]"]}), ("tasks.dispatch.load_project", {}),
                         ("tasks.dispatch_prepare.shutil.which", {"return_value": "/bin/seed"})):
            patcher = mock.patch(name, **kw)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.popen = mock.Mock(return_value=mock.Mock(pid=101))

    def fill(self):
        return dispatch.fill(self.cfg, self.said.append, popen=self.popen, run=self.trunk, free=lambda: 64.0)

    def test_a_script_the_trunk_lacks_holds_the_fill_and_status_says_why_until_the_trunk_has_it(self):
        self.assertEqual((self.fill(), self.popen.call_count), (0, 0))
        self.assertTrue(any(s.startswith("fill starts nothing: dispatch.prepare fails its check") and "scripts/seed.sh" in s for s in self.said))
        lines = []
        dispatch.status(self.cfg, lines.append)
        self.assertTrue(any(s.startswith("fills held: dispatch.prepare fails its check") for s in lines))
        self.trunk.files["scripts/seed.sh"] = "100644"
        self.assertEqual((self.fill(), self.popen.call_count), (1, 1))
        lines.clear()
        dispatch.status(self.cfg, lines.append)
        self.assertFalse(any(s.startswith("fills held") for s in lines))

    def test_a_job_whose_prepare_exited_127_holds_every_later_fill_with_the_error_until_the_block_changes(self):
        self.trunk.files["scripts/seed.sh"] = "100755"
        rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None)
        rec["branch"] = "dispatch/x"
        failing = lambda args, **kw: completed("", 127, "bash: not found") if args[0] == "bash" else self.trunk(args, **kw)  # noqa: E731
        with mock.patch("tasks.dispatch_prepare.turn.project_build_lock", return_value=None), \
                mock.patch("tasks.dispatch_prepare.main_root", return_value=self.root):
            with self.assertRaises(dispatch_job.JobError):
                dispatch_prepare.prepare(self.cfg, None, rec, self.root / "t", failing)
        self.said.clear()
        self.trunk.calls.clear()
        self.assertEqual((self.fill(), self.popen.call_count), (0, 0))
        self.assertTrue(any("exited 127" in s and "bash: not found" in s for s in self.said))
        self.assertEqual([c for c in self.trunk.calls if "cat-file" in c], [])
        lines = []
        dispatch.status(self.cfg, lines.append)
        self.assertTrue(any(s.startswith("fills held:") and "exited 127" in s for s in lines))
        self.cfg = self.cfg._replace(prepare=Prepare(("bash", "{tree}/scripts/seed.sh", "again"), (), 5))
        self.assertEqual((self.fill(), self.popen.call_count), (1, 1))

    def test_a_job_blocked_on_prepare_is_requeued_once_after_the_trunk_moves_and_its_check_passes(self):
        heads = {"head": "a" * 40}

        def trunk(args, **kw):
            if args[0] == "git" and "--verify" in args and args[-1] == "origin/main":
                return completed(heads["head"] + "\n")
            if args[0] == "git" and "rev-list" in args:
                return completed("0\n")
            return self.trunk(args, **kw)
        rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None)
        rec.update(state="blocked", note="the job could not run: dispatch.prepare (bash) exited 1: Configuring incomplete",
                   prepare_failed=True, prepare_trunk="a" * 40)
        dispatch_state.write(self.cfg.state_dir, rec)

        def fill():
            self.said.clear()
            with mock.patch("tasks.dispatch.lines_of", return_value=[]):
                dispatch.fill(self.cfg, self.said.append, popen=self.popen, run=trunk, free=lambda: 64.0)
            return self.popen.call_count
        self.assertEqual(fill(), 0)
        heads["head"] = "b" * 40
        self.assertEqual(fill(), 0)
        self.assertTrue(any(s.startswith("1 job(s) blocked on dispatch.prepare wait: dispatch.prepare fails its check") for s in self.said))
        self.trunk.files["scripts/seed.sh"] = "100755"
        self.assertEqual(fill(), 1)
        self.assertIn(f"x requeued once as dispatch1: dispatch.prepare failed at {'a' * 9}, the trunk is at {'b' * 9} and its prepare check "
                      "passes; a second failure stays blocked", self.said)
        again = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "x")
        self.assertEqual((again["round"], again["retry"], again["prepare_retry"]), (1, "fresh", "b" * 40))
        again.update(state="blocked", prepare_failed=True, prepare_trunk="b" * 40)
        dispatch_state.write(self.cfg.state_dir, again)
        heads["head"] = "c" * 40
        self.assertEqual(fill(), 1)

    def test_a_dry_run_checks_nothing(self):
        dispatch.fill(self.cfg, self.said.append, dry=True, popen=self.popen, run=self.trunk, free=lambda: 64.0)
        self.assertEqual([c for c in self.trunk.calls if "cat-file" in c], [])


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




class Check(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.trunk = FakeTrunk({"scripts/seed.sh": "100755", "scripts/plain.sh": "100644", "data/in.txt": "100644"})
        for name, kw in (("tasks.dispatch_prepare.shutil.which", {"side_effect": lambda p: "/bin/" + p if p in ("seed", "bash", "C:/Git/bin/bash.exe") else None}),
                         ("tasks.dispatch_prepare.main_root", {"return_value": self.root})):
            patcher = mock.patch(name, **kw)
            patcher.start()
            self.addCleanup(patcher.stop)

    def cfg(self, *command):
        return make_config(self.root, prepare=Prepare(command, ("build",), 5))

    def problem(self, *command):
        return dispatch_prepare.problem(self.cfg(*command), self.trunk)

    def test_a_program_that_is_no_file_is_found(self):
        self.assertIn("nosuch is not an existing file", self.problem("nosuch", "x"))
        self.assertIsNone(self.problem("seed", "x"))
        here = self.root / "tool.exe"
        here.write_text("")
        self.assertIsNone(self.problem(here.as_posix()))
        self.assertIn("is not an existing file", self.problem((self.root / "gone.exe").as_posix()))

    def test_the_program_and_a_shells_script_must_be_files_at_the_trunk_and_no_other_word_is(self):
        gone = "{tree}/scripts/gone.sh"
        for command, want in (
            (("seed", "{tree}/data/in.txt", "{main}/data/in.txt"), None),
            (("seed", "{tree}/data/gone.txt"), None),
            (("seed", "--flag", "plain", "{tree}", "--out={tree}/x"), None),
            (("bash", "{tree}/scripts/seed.sh"), None),
            (("bash", gone), "{tree}/scripts/gone.sh is not a file at origin/main"),
            (("C:/Git/bin/bash.exe", "{main}/scripts/gone.sh", "arg"), "{main}/scripts/gone.sh is not a file at origin/main"),
            (("bash", "-e", gone), "{tree}/scripts/gone.sh is not a file at origin/main"),
            (("bash", "-e", "{tree}/scripts/plain.sh"), None),
            (("{main}/scripts/gone.sh",), "{main}/scripts/gone.sh is not a file at origin/main"),
        ):
            with self.subTest(command):
                got = self.problem(*command)
                self.assertIsNone(got) if want is None else self.assertIn(want, got)

    def test_a_shell_reads_its_script_so_the_script_needs_no_exec_bit_and_a_program_in_the_tree_does(self):
        live = ("C:/Git/bin/bash.exe", "{tree}/scripts/plain.sh", "{tree}/build", "x64", "-DCMAKE_PREFIX_PATH=C:/Qt/6.12.0/msvc2022_64")
        for command, want in (
            (live, None),
            (("bash", "{tree}/scripts/plain.sh"), None),
            (("C:/Git/bin/bash.exe", "{main}/scripts/plain.sh", "arg"), None),
            (("bash", "-e", "{tree}/scripts/plain.sh"), None),
            (("{tree}/scripts/plain.sh",), "{tree}/scripts/plain.sh is not executable at origin/main (git mode 100644"),
            (("{main}/scripts/plain.sh", "x"), "{main}/scripts/plain.sh is not executable at origin/main (git mode 100644"),
            (("{tree}/scripts/seed.sh", "x"), None),
            (("seed", "-DCMAKE_PREFIX_PATH=C:/Qt", "-DX={tree}/scripts/plain.sh"), None),
        ):
            with self.subTest(command):
                got = self.problem(*command)
                self.assertIsNone(got) if want is None else self.assertIn(want, got)

    def test_the_check_runs_no_program_and_makes_no_worktree(self):
        self.assertIsNone(dispatch_prepare.check(self.cfg("bash", "{tree}/scripts/seed.sh"), self.trunk))
        self.assertTrue(self.trunk.calls)
        self.assertTrue(all(c[0] == "git" and ("cat-file" in c or "ls-tree" in c) for c in self.trunk.calls))

    def test_a_failed_check_is_kept_against_the_block_and_a_pass_clears_it(self):
        cfg = self.cfg("bash", "{tree}/scripts/gone.sh")
        held = dispatch_prepare.check(cfg, self.trunk)
        self.assertIn("gone.sh is not a file at origin/main", held)
        self.assertEqual(dispatch_prepare.barred(cfg), held)
        self.trunk.files["scripts/gone.sh"] = "100755"
        self.assertIsNone(dispatch_prepare.check(cfg, self.trunk))
        self.assertIsNone(dispatch_prepare.barred(cfg))

    def test_nothing_is_checked_when_no_prepare_is_configured(self):
        self.assertIsNone(dispatch_prepare.check(make_config(self.root), self.trunk))
        self.assertEqual(self.trunk.calls, [])


class NotRun(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None)
        self.rec["branch"] = "dispatch/x"
        for name, kw in (("tasks.dispatch_prepare.turn.project_build_lock", {"return_value": None}),
                         ("tasks.dispatch_prepare.main_root", {"return_value": self.root})):
            patcher = mock.patch(name, **kw)
            patcher.start()
            self.addCleanup(patcher.stop)

    def prepare(self, cfg, code):
        return dispatch_prepare.prepare(cfg, None, self.rec, self.root / "t", lambda args, **kw: completed("", code, "cannot run"))

    def cfg(self, *command):
        return make_config(self.root, prepare=Prepare(command, (), 5))

    def test_exit_126_and_127_record_the_failure_so_fills_hold_with_the_error(self):
        for code in (126, 127):
            with self.subTest(code):
                cfg = self.cfg("seed", str(code))
                with self.assertRaises(dispatch_job.JobError):
                    self.prepare(cfg, code)
                self.assertIn(f"exited {code}", dispatch_prepare.barred(cfg))
                self.assertIn("cannot run", dispatch_prepare.check(cfg, lambda *a, **k: self.fail("a held block reads no git")))

    def test_another_exit_code_records_nothing(self):
        cfg = self.cfg("seed")
        with self.assertRaises(dispatch_job.JobError):
            self.prepare(cfg, 1)
        self.assertIsNone(dispatch_prepare.barred(cfg))
        self.assertFalse(dispatch_prepare.proof_path(cfg).exists())

    def test_the_failure_holds_until_the_block_changes_or_a_run_succeeds(self):
        cfg = self.cfg("seed")
        with self.assertRaises(dispatch_job.JobError):
            self.prepare(cfg, 127)
        self.assertIsNotNone(dispatch_prepare.barred(cfg))
        self.assertIsNone(dispatch_prepare.barred(self.cfg("seed", "changed")))
        self.prepare(cfg, 0)
        self.assertIsNone(dispatch_prepare.barred(cfg))


class StaleTree(unittest.TestCase):
    """A resumed job whose branch predates the prepare script is the job's fault: it is told apart from the block's, and holds no fill."""

    BASE = "b" * 40

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.tree = self.root / "tree"
        self.tree.mkdir()
        self.trunk = FakeTrunk({"scripts/seed.sh": "100644"})
        self.ran = []
        self.cfg = make_config(self.root, prepare=Prepare(("bash", "{tree}/scripts/seed.sh"), ("build",), 5))
        self.cfg.repo.mkdir(parents=True, exist_ok=True)
        for name, kw in (("tasks.dispatch_prepare.turn.project_build_lock", {"return_value": None}),
                         ("tasks.dispatch_prepare.main_root", {"return_value": self.root}),
                         ("tasks.dispatch_prepare.shutil.which", {"return_value": "/bin/bash"})):
            patcher = mock.patch(name, **kw)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_git(self, args, **kw):
        if args[0] == "bash":
            self.ran.append(args)
            return completed("", 127, "bash: not found")
        if "merge-base" in args:
            return completed(self.BASE + "\n")
        return self.trunk(args, **kw)

    def record(self, **kw):
        rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None)
        rec.update(branch="dispatch/x", **kw)
        return rec

    def prepare(self, rec):
        return dispatch_prepare.prepare(self.cfg, None, rec, self.tree, self.run_git)

    def test_a_resumed_tree_without_the_script_is_stale_names_the_base_and_runs_nothing_and_holds_nothing(self):
        for retry in ("reuse", "resume"):
            with self.subTest(retry):
                with self.assertRaises(dispatch_prepare.Stale) as ctx:
                    self.prepare(self.record(retry=retry))
                said = str(ctx.exception)
                self.assertIn("scripts/seed.sh is not in the tree", said)
                self.assertIn("dispatch/x is based on " + self.BASE[:9], said)
                self.assertIn("merge origin/main into the branch", said)
                self.assertIn("requeue", said)
        self.assertEqual(self.ran, [])
        self.assertIsNone(dispatch_prepare.barred(self.cfg))
        self.assertFalse(dispatch_prepare.proof_path(self.cfg).exists())

    def test_a_fix_round_on_an_old_branch_is_stale_too(self):
        with self.assertRaises(dispatch_prepare.Stale):
            self.prepare(self.record(kind="fix"))

    def test_the_command_runs_when_the_tree_has_the_script_or_the_tree_is_fresh_or_the_trunk_lacks_it_too(self):
        (self.tree / "scripts").mkdir()
        (self.tree / "scripts" / "seed.sh").write_text("")
        with self.assertRaises(dispatch_job.JobError) as ctx:
            self.prepare(self.record(retry="reuse"))
        self.assertNotIsInstance(ctx.exception, dispatch_prepare.Stale)
        (self.tree / "scripts" / "seed.sh").unlink()
        with self.assertRaises(dispatch_job.JobError) as ctx:
            self.prepare(self.record())
        self.assertNotIsInstance(ctx.exception, dispatch_prepare.Stale)
        self.trunk.files.clear()
        with self.assertRaises(dispatch_job.JobError) as ctx:
            self.prepare(self.record(retry="reuse"))
        self.assertNotIsInstance(ctx.exception, dispatch_prepare.Stale)
        self.assertEqual(len(self.ran), 3)
        self.assertIn("exited 127", dispatch_prepare.barred(self.cfg))

    def test_a_resumed_job_ends_unfinished_with_its_worktree_kept_and_status_names_the_fix_while_the_fill_goes_on(self):
        rec = self.record(retry="reuse", prev_worktree=str(self.tree), lane="dispatch1")
        started = []
        with mock.patch("tasks.dispatch_job.footer", return_value="You are dispatch1."), \
                mock.patch("tasks.dispatch_leave.rebase", return_value=None):
            out = dispatch_run.run_job(self.cfg, mock.Mock(), rec, FakeHub(), lambda key, text: text,
                                       run=with_hooks(self.run_git, self.cfg.repo / "hooks"),
                                       popen=lambda *a, **k: started.append(1), fill=lambda: None)
        self.assertEqual((out["state"], out["prepare_stale"], started, self.ran), ("unfinished", True, [], []))
        self.assertTrue(any("worktree" in c and "lock" in c for c in self.trunk.calls))
        self.assertIsNone(dispatch_prepare.check(self.cfg, self.run_git))
        lines = []
        dispatch.status(self.cfg, lines.append, run=self.run_git)
        line = next((s for s in lines if s.startswith("x task0 unfinished")), None)
        self.assertIsNotNone(line, lines)
        self.assertIn("is based on " + self.BASE[:9], line)
        self.assertIn("restart: python -m tasks dispatch resume x", line)
        self.assertFalse(any(s.startswith("fills held") for s in lines))


def setUpModule():
    dispatch_fakes.unguarded()


if __name__ == "__main__":
    unittest.main()
