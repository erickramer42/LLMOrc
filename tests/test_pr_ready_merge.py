"""The ready check (ADR-0193) on real git merges, with a fake step runner, build slot and fix route."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from agent_tools import build_lock, build_slots, test_lock  # noqa: E402
from tasks import (  # noqa: E402
    dispatch,
    dispatch_config,
    dispatch_m68,
    dispatch_notify,
    pr_ci,
    pr_notify,
    pr_ready_host,
    pr_ready_merge,
)
from tasks.board import TaskError  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402

FILE = "src/tests.txt"
SECTION = {"on": True, "steps": [{"name": "test-registration", "run": ["check-reg", "{tree}", "{trunk}"]},
                                 {"name": "abi", "run": ["abi-check"], "build": True}],
           "fail_patterns": ["^FAILED: "]}
HOST = "u@h"
LOCK = "$HOME/havne-turn.lock"
HOST_STEP = {"name": "abi", "run": ["abi-check"], "build": True, "host": "abi-check --jobs {jobs} {head}"}
HOST_SETTING = {"sync": ["sync-tree", "{tree}"], "src_env": "HAVNE_WSL_SRC", "check": "test -x ~/venv"}
HOST_SECTION = {**SECTION, "steps": [SECTION["steps"][0], HOST_STEP], "host": HOST_SETTING, "slot": "wsl"}
REMOTE = {"kind": "ssh", "host_env": "HAVNE_LINUX_HOST", "fallback": "wsl", "src": "$HOME/src/havne", "jobs": 6,
          "lock_env": "HAVNE_SYNC_LOCK", "env": {"HAVNE_LINUX_JOBS": "{jobs}", "HAVNE_SYNC_LOCK": LOCK}}
TURN = {"queues": {"verify": {"test": ["t"]}, "linux": {"slot": "wsl", "test": ["t"]}}, "slots": {"remote": REMOTE}}


def git(root, *args):
    done = subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, check=True)
    return done.stdout.decode("utf-8").strip()


class Slot:
    """A build slot stand-in: free or taken at the check, each take at once won or lost in turn (won past the list), and
    counting the steps run holding it."""

    def __init__(self, free=True, takes=()):
        self.free, self.takes, self.taken, self.holding = free, list(takes), [], False

    def free_now(self):
        return self.free

    def what(self):
        return "slot wsl, held by another build"

    def take_now(self, priority, command, say=None):
        if self.takes and not self.takes.pop(0):
            return False
        self.taken.append(command)
        self.holding = True
        return True

    def drop(self):
        self.holding = False

    def child_env(self, env):
        return {**env, "SLOT": "held" if self.holding else "dropped"}


class MergedCase(unittest.TestCase):
    """A clone with a topic head and a moved trunk, a profile, a fake step runner and fix route."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.root = self.tmp / "clone"
        self.root.mkdir()
        git(self.root, "init", "-q", "-b", "main")
        self.base = self.commit("a\nb\nc\n")
        git(self.root, "checkout", "-q", "-b", "topic")
        self.head = self.commit("a\nb\nc\nd\n", "src/topic.txt")
        git(self.root, "checkout", "-q", "main")
        self.trunk = self.commit("a\nb\nc\ne\n", "src/other.txt")
        self.profile = self.tmp / "profile"
        self.profile.mkdir()
        self.setting(SECTION)
        root = self.root

        def run_git(*args, cwd=None, **kw):
            try:
                return git(cwd or root, *args)
            except subprocess.CalledProcessError as exc:
                raise ProjectError(exc.stderr.decode("utf-8", "replace")) from None
        self.proj = SimpleNamespace(name="demo", root=root, github="o/r", profile=self.profile, git=run_git,
                                    resolve=lambda s: git(root, "rev-parse", s))
        self.projects = self.tmp / "projects.json"
        self.projects.write_text(json.dumps({"projects": {"demo": {"dispatch": {}}}}), encoding="utf-8")
        self.board = SimpleNamespace(dir=self.tmp / "state" / "board", projects_file=self.projects)
        self.ran, self.fixes, self.tags, self.slot = [], [], [], Slot()
        self.codes = {}

    def commit(self, text, path=FILE):
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_text(text, encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "c")
        return git(self.root, "rev-parse", "HEAD")

    def setting(self, section):
        data = {"turn": {}} if section is None else {"ready_check": section}
        (self.profile / "lanes.json").write_text(json.dumps(data), encoding="utf-8")

    def step(self, argv, cwd, env, timeout):
        tree = Path(cwd)
        self.ran.append((argv, {p: (tree / p).is_file() for p in ("src/topic.txt", "src/other.txt")}, env.get("SLOT")))
        return self.codes.get(argv[0], (0, "ok\n"))

    def fix(self, board, proj, number, head, text, tag):
        self.fixes.append(text)
        self.tags.append(tag)
        return "fix job 1 for #5 started"

    def check(self, head=None, trunk=None):
        pull = {"number": 5, "head": head or self.head, "base_ref": "main"}
        return pr_ready_merge.refusal(self.board, self.proj, pull, trunk_of=lambda proj, base: trunk or self.trunk,
                                      step=self.step, build_of=lambda proj, where, cfg: self.slot, fix=self.fix)


class ReadyCheck(MergedCase):

    def test_the_setting_off_runs_nothing_and_holds_nothing(self):
        for section in (None, {"on": False, "steps": [{"name": "x", "run": ["x"]}]}):
            self.setting(section)
            self.assertIsNone(self.check())
        (self.profile / "lanes.json").unlink()
        self.assertIsNone(self.check())
        self.assertEqual((self.ran, self.fixes), ([], []))
        self.assertFalse(pr_ready_merge.state_path(self.board, "demo").exists())

    def test_a_project_whose_jobs_run_in_a_sandbox_runs_no_step_of_the_merged_tree_on_the_host(self):
        projects = self.tmp / "projects.json"
        self.board.projects_file = projects
        for block, steps in (({"run_in": {"distro": {"wsl": "jobs", "user": "job"}}}, []), ({}, ["check-reg", "abi-check"])):
            with self.subTest(run_in="run_in" in block):
                projects.write_text(json.dumps({"projects": {"demo": {"dispatch": block}}}), encoding="utf-8")
                self.ran = []
                self.assertIsNone(self.check())
                self.assertEqual([argv[0] for argv, _, _ in self.ran], steps)

    def test_a_projects_file_that_cannot_be_read_holds_the_ready_naming_the_error_and_runs_no_step(self):
        """Not knowing whether the project's jobs run under run_in is no answer of no: the merged tree is not run on the host."""
        for label, text in (("missing", None), ("not json", "{not json"), ("not utf-8", b"\xff\xfe\x00"),
                            ("a list", "[]"), ("a string", '"x"'), ("projects null", '{"projects": null}'),
                            ("projects a list", '{"projects": []}'), ("the project a string", '{"projects": {"demo": "x"}}')):
            with self.subTest(label):
                self.projects.unlink(missing_ok=True)
                if text is not None:
                    (self.projects.write_bytes if isinstance(text, bytes) else self.projects.write_text)(text)
                self.ran = []
                why = self.check()
                self.assertIn(f"the projects file {self.projects} cannot be read", why)
                self.assertIn("run_in", why)
                self.assertEqual((self.ran, self.fixes), ([], []))
        self.assertFalse(pr_ready_merge.state_path(self.board, "demo").exists())

    def test_a_pass_runs_each_step_on_the_head_merged_with_the_trunk_and_the_build_step_holds_the_slot(self):
        self.assertIsNone(self.check())
        self.assertEqual([argv[0] for argv, _, _ in self.ran], ["check-reg", "abi-check"])
        for _, files, _ in self.ran:
            self.assertEqual(files, {"src/topic.txt": True, "src/other.txt": True})
        reg = self.ran[0][0]
        self.assertEqual(reg[2], self.trunk)
        self.assertTrue(reg[1].replace("\\", "/").split("/")[-1].startswith("ready_check_"))
        self.assertEqual([slot for _, _, slot in self.ran], [None, "held"])
        self.assertEqual(self.slot.taken, ["abi-check"])
        self.assertEqual(self.fixes, [])

    def test_a_pass_is_cached_by_head_and_trunk_and_a_moved_trunk_runs_it_again(self):
        self.assertIsNone(self.check())
        self.assertIsNone(self.check())
        self.assertEqual(len(self.ran), 2)
        kept = json.loads(pr_ready_merge.state_path(self.board, "demo").read_text(encoding="utf-8"))["5"]
        self.assertEqual((kept["head"], kept["trunk"], kept["result"]), (self.head, self.trunk, "pass"))
        moved = self.commit("a\nb\nc\ne\nf\n", "src/other.txt")
        self.codes["abi-check"] = (1, "FAILED: the ABI drops qttune_open\n")
        why = self.check(trunk=moved)
        self.assertEqual(len(self.ran), 4)
        self.assertIn(f"on main at {moved[:7]} failed: abi", why)
        self.setting({**SECTION, "timeout_s": 60})
        self.codes.clear()
        self.assertIsNone(self.check(trunk=moved))
        self.assertEqual(len(self.ran), 6)

    def test_a_failure_keeps_the_draft_and_sends_its_error_lines_as_one_fix_note_once(self):
        self.codes["check-reg"] = (1, "building\nTestFoo is not registered in tests/CMakeLists.txt\n")
        self.codes["abi-check"] = (0, "FAILED: abidiff found an incompatible change\n")
        why = self.check()
        self.assertIn("failed: test-registration, abi", why)
        self.assertTrue(why.endswith("; fix job 1 for #5 started"), why)
        note, = self.fixes
        self.assertIn(f"#5's head {self.head[:7]} merged with main at {self.trunk[:7]}", note.splitlines()[0])
        self.assertIn("  TestFoo is not registered in tests/CMakeLists.txt", note)
        self.assertIn("exit 0, but the output matches a fail pattern: FAILED: abidiff found an incompatible change", note)
        again = self.check()
        self.assertIn("fix note sent at", again)
        self.assertEqual((len(self.ran), len(self.fixes)), (2, 1))

    def test_a_fix_note_not_taken_is_kept_and_sent_at_the_next_pass_without_running_again(self):
        self.codes["abi-check"] = (2, "abi.txt: error\n")

        def refuse(*args):
            raise TaskError("#5 has had its extra round")
        pull = {"number": 5, "head": self.head, "base_ref": "main"}
        why = pr_ready_merge.refusal(self.board, self.proj, pull, trunk_of=lambda p, b: self.trunk, step=self.step,
                                     build_of=lambda p, w, c: self.slot, fix=refuse)
        self.assertIn("fix note not sent, tried again next pass: #5 has had its extra round", why)
        self.assertTrue(self.check().endswith("; fix job 1 for #5 started"))
        self.assertEqual((len(self.ran), len(self.fixes)), (2, 1))

    def test_a_conflict_keeps_the_draft_names_the_files_and_runs_no_step(self):
        git(self.root, "checkout", "-q", "topic")
        head = self.commit("a\nB\nc\n")
        git(self.root, "checkout", "-q", "main")
        trunk = self.commit("a\nb2\nc\n")
        why = self.check(head=head, trunk=trunk)
        self.assertIn(f"{head[:7]} conflicts with main at {trunk[:7]} in {FILE}", why)
        note, = self.fixes
        self.assertIn("conflicts in 1 file(s), so it stays a draft", note)
        self.assertIn(FILE, note.splitlines()[1])
        self.assertEqual(self.ran, [])
        self.assertIn("fix note sent at", self.check(head=head, trunk=trunk))
        self.assertEqual(len(self.fixes), 1)

    def test_a_tree_that_cannot_be_made_is_reported_not_ready_and_not_kept(self):
        told = []
        with mock.patch.object(pr_notify, "note", side_effect=lambda b, p, key, text: told.append(text) or "noted: x"):
            why = self.check(trunk="0" * 40)
            unread = pr_ready_merge.refusal(self.board, self.proj, {"number": 5, "head": self.head},
                                            trunk_of=lambda p, b: "", step=self.step, fix=self.fix)
        self.assertIn("could not be made or checked", why)
        self.assertIn("main's head could not be read, so no merged tree was made", unread)
        self.assertEqual(len(told), 2)
        self.assertEqual((self.ran, self.fixes), ([], []))
        self.assertFalse(pr_ready_merge.state_path(self.board, "demo").exists())
        self.assertIsNone(self.check())

    def test_a_build_slot_not_free_at_once_at_any_build_step_leaves_the_check_to_a_later_pass_and_keeps_nothing(self):
        """The pass never waits for the slot: taken at the check, between the check and the take, or at a later build
        step, even after a step failed, the draft stays one with the busy line, no result is kept and no note goes."""
        self.setting({**SECTION, "steps": SECTION["steps"] + [{"name": "pack", "run": ["pack"], "build": True}]})
        busy = "the ready check waits for the build slot (slot wsl, held by another build); it runs at a later pass"
        for label, free, takes, codes, ran in (
                ("taken at the check", False, [], {}, []),
                ("taken between the check and the take", True, [False], {}, ["check-reg"]),
                ("taken at the second build step", True, [True, False], {}, ["check-reg", "abi-check"]),
                ("taken after a step failed", True, [False], {"check-reg": (1, "FAILED: x\n")}, ["check-reg"])):
            with self.subTest(label):
                self.ran, self.slot, self.codes = [], Slot(free, takes), codes
                self.assertEqual(self.check(), busy)
                self.assertEqual([argv[0] for argv, _, _ in self.ran], ran)
                self.assertEqual((self.fixes, self.slot.holding), ([], False))
                self.assertFalse(pr_ready_merge.state_path(self.board, "demo").exists())
        self.ran, self.slot, self.codes = [], Slot(), {}
        self.assertIsNone(self.check())
        self.assertEqual([slot for _, _, slot in self.ran], [None, "held", "held"])

    def test_a_setting_that_does_not_load_holds_the_ready(self):
        for section, words in ((["x"], "is an object"), ({"on": True}, "steps is a non-empty list"),
                               ({"on": True, "steps": [{"name": "x", "run": ["{nope}"]}]}, "names {nope}"),
                               ({"on": True, "steps": [{"name": "x", "run": ["x"], "build": "yes"}]}, "build is true"),
                               ({"on": "yes", "steps": []}, "on is true or false"),
                               ({**SECTION, "timeout_s": pr_ready_merge.MAX_TIMEOUT + 1},
                                f"at most {pr_ready_merge.MAX_TIMEOUT}"),
                               ({"on": True, "steps": [{"name": "x", "run": ["x"], "host": "make"}]},
                                "steps[0].host is the step's command run by bash in the ssh slot's copy"),
                               ({"on": True, "steps": [HOST_STEP]}, "host is needed by a step's host command"),
                               ({**HOST_SECTION, "host": {**HOST_SETTING, "check": "sudo -n ip link"}}, "runs sudo"),
                               ({**HOST_SECTION, "host": {"sync": ["sync"]}}, "host.src_env is the variable"),
                               ({"on": True, "steps": [{**HOST_STEP, "host": "make -C {tree}"}], "host": HOST_SETTING},
                                "names {tree} in a command run on the host")):
            self.setting(section)
            self.assertIn(words, self.check())
        self.assertEqual(self.ran, [])

    def test_the_timeout_cap_follows_pr_watchs_silent_limit(self):
        from tasks import pr_stall
        self.assertEqual(pr_ready_merge.SILENT_MINUTES, pr_stall.SILENT_MINUTES)

    def test_the_steps_share_one_deadline_and_a_step_the_time_left_unrun_is_no_failure(self):
        """With no step failed the check is undecided, left to a later pass; with one failed only that one counts."""
        cfg = pr_ready_merge.config({**SECTION, "timeout_s": 60})
        for times, gave, reg, failed in (([0, 0, 50], [60, 10], 0, []), ([0, 0, 61], [60], 0, None),
                                         ([0, 0, 61], [60], 1, ["test-registration"])):
            got, self.slot = [], Slot()

            def step(argv, cwd, env, timeout, got=got, reg=reg):
                got.append(timeout)
                return (reg if argv[0] == "check-reg" else 0), "ok\n"
            clock = iter(times).__next__
            with self.subTest(times=times, reg=reg):
                if failed is None:
                    with self.assertRaisesRegex(pr_ready_merge._Busy, "timeout_s of 60 s for every step together ran "
                                                                      "out before abi; it runs at a later pass"):
                        pr_ready_merge.run_steps(self.proj, self.tmp, cfg, self.trunk, self.head, step, self.slot, clock)
                else:
                    self.assertEqual([n for n, _ in pr_ready_merge.run_steps(
                        self.proj, self.tmp, cfg, self.trunk, self.head, step, self.slot, clock)], failed)
                self.assertEqual(got, gave)
                self.assertEqual(self.slot.taken, ["abi-check"] if times[2] < 60 else [])

    def test_a_fix_note_is_keyed_by_the_trunk_and_the_setting(self):
        self.codes["abi-check"] = (1, "FAILED: x\n")
        self.check()
        moved = self.commit("a\nb\nc\ne\nf\n", "src/other.txt")
        self.check(trunk=moved)
        digest = pr_ready_merge.read_config(self.profile).digest
        self.assertEqual(self.tags, [f"{self.trunk[:12]} {digest}", f"{moved[:12]} {digest}"])

    def test_a_state_file_that_cannot_be_read_holds_the_ready_with_its_own_reason(self):
        with mock.patch.object(pr_ci, "read_json", side_effect=OSError("disk gone")):
            why = self.check()
        self.assertIn("the ready check's state", why)
        self.assertIn("disk gone", why)


class FakeHost:
    """ssh to the host: each call's kind (probe, check, tree, step) and command kept, each kind's exit given."""

    def __init__(self, said="ok\n", **codes):
        self.said, self.codes, self.calls = said, {"probe": 0, "check": 0, "tree": 0, "step": 0, **codes}, []

    def __call__(self, argv, out=None, timeout=None, given=None):
        cmd = argv[-1]
        kind = "probe" if cmd == "true" else "tree" if cmd.endswith(" true") else "step" if "timeout -k" in cmd \
            else "check"
        self.calls.append((kind, cmd))
        if kind == "step" and out is not None:
            out.write(self.said.encode("utf-8"))
        return self.codes[kind]

    def kinds(self):
        return [k for k, _ in self.calls]


class HostSteps(MergedCase):
    """A build step with a host command on the ssh slot's host (ADR-0168) when its place is free now, with the real
    place and a fake ssh and copy; every other outcome leaves it to the build slot here, and neither slot is waited
    for."""

    turn = TURN

    def setUp(self):
        super().setUp()
        self.state = self.tmp / "state-dir"
        self.setting(HOST_SECTION)
        self.ssh, self.synced, self.sync_code = FakeHost(), [], 0
        self.environ = {"HAVNE_LINUX_HOST": HOST}

    def setting(self, section):
        data = {"ready_check": section, "status": {"verify_dir": str(self.tmp / "state-dir")}}
        (self.profile / "lanes.json").write_text(json.dumps({**data, "turn": self.turn} if self.turn else data),
                                                 encoding="utf-8")

    def sync(self, argv, cwd, env, timeout):
        self.synced.append((argv, cwd, env))
        return self.sync_code, "copied\n"

    def checked(self):
        """check(), with what it said on stderr."""
        err = io.StringIO()
        with mock.patch.object(pr_ready_host.remote_slot, "run_ssh", self.ssh), \
                mock.patch.object(pr_ready_host.preland, "run_step", self.sync), \
                mock.patch.dict(os.environ, self.environ), contextlib.redirect_stderr(err):
            if "HAVNE_LINUX_HOST" not in self.environ:
                os.environ.pop("HAVNE_LINUX_HOST", None)
            return self.check(), err.getvalue()

    def hold_remote(self):
        rule = build_slots.parse(TURN["slots"], TURN["queues"])["remote"]
        lock = build_lock.BuildLock.of(test_lock.Queue(self.state, "remote", test_lock.who(str(self.tmp))), 0.0, {},
                                       rule)
        self.assertTrue(lock.take_now(False, "parity build on remote", lambda *_: None))
        self.addCleanup(lock.drop)
        return lock

    def remote_held(self):
        return [p.name for p in self.state.glob("build-remote*") if p.is_dir() and any(p.iterdir())]

    def test_a_free_host_runs_the_build_step_there_holding_no_build_slot_here(self):
        """The wsl slot is taken all along: the host's place frees the pass from it. A failure there fails the check
        as one here does and is not run again here."""
        for said, code, why in (("ok\n", 0, None), ("FAILED: abidiff found a change\n", 1, "failed: abi")):
            with self.subTest(code=code):
                pr_ready_merge.state_path(self.board, "demo").unlink(missing_ok=True)
                self.ran, self.fixes, self.synced, self.slot = [], [], [], Slot(free=False)
                self.ssh = FakeHost(said, step=code)
                got, err = self.checked()
                self.assertEqual(got is None, why is None, got)
                if why:
                    self.assertIn(why, got)
                    self.assertIn("  FAILED: abidiff found a change", self.fixes[0])
                self.assertEqual([argv[0] for argv, _, _ in self.ran], ["check-reg"])
                self.assertEqual((self.slot.taken, self.ssh.kinds()), ([], ["probe", "check", "tree", "step"]))
                (argv, cwd, env), = self.synced
                self.assertEqual(argv, ["sync-tree", Path(cwd).as_posix()])
                self.assertEqual({k: env[k] for k in ("HAVNE_LINUX_HOST", "HAVNE_WSL_SRC", "HAVNE_SYNC_LOCK",
                                                      "HAVNE_LINUX_JOBS")}, {"HAVNE_LINUX_HOST": HOST,
                                 "HAVNE_WSL_SRC": "$HOME/src/havne", "HAVNE_SYNC_LOCK": LOCK, "HAVNE_LINUX_JOBS": "6"})
                step = self.ssh.calls[-1][1]
                self.assertRegex(step, rf'^flock -n -E 75 "{re.escape(LOCK)}" timeout -k 30 \d+ bash -lc ')
                self.assertEqual(shlex.split(step)[-1], f'cd "$HOME/src/havne" && ( abi-check --jobs 6 {self.head} )')
                self.assertEqual(self.ssh.calls[1][1], "bash -lc 'test -x ~/venv'")
                self.assertEqual((err, self.remote_held()), ("", []))
        self.checked()
        self.assertEqual(len(self.ran), 1)

    def test_a_busy_host_or_one_lost_leaves_the_step_to_the_build_slot_here_at_once(self):
        asked = ["probe", "check", "tree"]
        cases = [("the host unset", {}, {}, [], "HAVNE_LINUX_HOST is not set"),
                 ("the place busy", {}, {"hold": True}, ["probe"], "the remote build lock is busy with another run"),
                 ("no answer", {"probe": 124}, {}, ["probe"],
                  f"{HOST} did not answer over ssh within 10 s, so it is taken as off"),
                 ("the host check fails", {"check": 1}, {}, asked[:2], f"the ready check's host check failed on {HOST}"),
                 ("a run on the host holds its tree", {"tree": 75}, {}, asked,
                  f"a run on {HOST} still holds {LOCK}, the lock on its copy of the tree"),
                 ("the copy fails", {}, {"sync": 1}, asked, f"the copy to {HOST} failed: copied"),
                 ("the connection lost during the step", {"step": 255}, {}, asked + ["step"],
                  f"{HOST} went quiet over ssh during abi"),
                 ("the host's lock taken first", {"step": 75}, {}, asked + ["step"],
                  f"a run on {HOST} took {LOCK} before abi")]
        for label, codes, how, kinds, why in cases:
            with self.subTest(label):
                pr_ready_merge.state_path(self.board, "demo").unlink(missing_ok=True)
                self.ran, self.slot, self.sync_code = [], Slot(), how.get("sync", 0)
                self.ssh = FakeHost(**codes)
                self.environ = {} if label == "the host unset" else {"HAVNE_LINUX_HOST": HOST}
                other = self.hold_remote() if how.get("hold") else None
                got, err = self.checked()
                if other is not None:
                    other.drop()
                self.assertIsNone(got)
                self.assertEqual(self.ssh.kinds(), kinds)
                self.assertEqual([(argv[0], slot) for argv, _, slot in self.ran], [("check-reg", None),
                                                                                  ("abi-check", "held")])
                self.assertEqual(self.slot.taken, ["abi-check"])
                self.assertIn(f"ready check: {why}: abi runs on this machine's build slot instead\n", err)
                self.assertEqual(self.remote_held(), [])

    def test_with_both_slots_busy_the_check_waits_for_neither_and_is_left_to_a_later_pass(self):
        self.slot = Slot(free=False)
        self.hold_remote()
        got, _ = self.checked()
        self.assertEqual(got, "the ready check waits for the build slot (slot wsl, held by another build); it runs "
                              "at a later pass")
        self.assertEqual((self.ran, self.ssh.calls, self.fixes), ([], [], []))
        self.assertFalse(pr_ready_merge.state_path(self.board, "demo").exists())

    def test_no_ssh_slot_for_the_checks_slot_runs_the_build_step_here_and_asks_no_host(self):
        for label, turn, section in (("no ssh slot", {**TURN, "slots": {}}, HOST_SECTION),
                                     ("no turn section", None, HOST_SECTION),
                                     ("the check's slot has none", TURN, {**HOST_SECTION, "slot": "build"})):
            with self.subTest(label):
                pr_ready_merge.state_path(self.board, "demo").unlink(missing_ok=True)
                self.turn, self.ran, self.slot = turn, [], Slot()
                self.setting(section)
                self.assertEqual(self.checked(), (None, ""))
                self.assertEqual(self.ssh.calls + self.synced, [])
                self.assertEqual([(argv[0], slot) for argv, _, slot in self.ran], [("check-reg", None),
                                                                                  ("abi-check", "held")])


class Routes(unittest.TestCase):

    def send(self, rec, line, told=False, report_to="coord"):
        cfg = SimpleNamespace(state_dir=Path("s"), report_to=report_to, project="demo")
        board, proj = SimpleNamespace(projects_file=None), SimpleNamespace(name="demo")
        keys = []

        def notify(cfg_, board_):
            return lambda key, text: keys.append(key) or line
        load = mock.patch("tasks.dispatch_config.load", return_value=cfg) if rec else \
            mock.patch("tasks.dispatch_config.load", side_effect=dispatch_config.NoDispatch("none"))
        with load, mock.patch("tasks.dispatch_state.read_all", return_value=[rec] if rec else []), \
                mock.patch("tasks.dispatch_state.for_pr", return_value=rec), \
                mock.patch.object(dispatch_notify, "notifier", side_effect=notify), \
                mock.patch.object(pr_notify, "note", side_effect=lambda b, p, key, text: keys.append(key) or line), \
                mock.patch.object(pr_notify, "told", return_value=told):
            try:
                return pr_ready_merge.send_fix(board, proj, 5, "a" * 40, "the note", "b" * 12 + " d1"), keys
            except TaskError as exc:
                return f"refused: {exc}", keys

    def test_an_inbox_or_safety_note_not_delivered_is_not_taken(self):
        safety = {"item": "x", "round": 1, "pr": 5, "safety": True}
        unsent = "notify: the line for k is unsent, pipe p closed (OSError)"
        for rec in (None, safety):
            self.assertEqual(self.send(rec, unsent)[0], f"refused: {unsent}")
            self.assertEqual(self.send(rec, "")[0], "refused: no inbox is configured for the note")
            self.assertTrue(self.send(rec, "", told=True)[0].endswith(": sent before"))
            said, keys = self.send(rec, "noted: the note")
            self.assertTrue(said.endswith(": sent"), said)
            self.assertIn("a" * 40 + " " + "b" * 12 + " d1", keys[0])
        self.assertTrue(self.send(safety, "noted: n")[0].startswith("fix note for coord: "))

    def test_a_dispatcher_job_takes_the_note_as_a_fix_round_started_by_the_ready_check(self):
        cfg = SimpleNamespace(state_dir=Path("s"))
        rec = {"item": "x", "round": 1, "pr": 5}
        board, proj = SimpleNamespace(projects_file=None), SimpleNamespace(name="demo")
        with mock.patch("tasks.dispatch_config.load", return_value=cfg), \
                mock.patch("tasks.dispatch_state.read_all", return_value=[rec]), \
                mock.patch("tasks.dispatch_state.for_pr", return_value=rec), \
                mock.patch.object(dispatch, "pre_fix", return_value="fix job 2 for #5 started") as pre:
            said = pr_ready_merge.send_fix(board, proj, 5, "a" * 40, "the note")
        self.assertEqual(said, "fix note: fix job 2 for #5 started")
        self.assertEqual(pre.call_args.kwargs["by"], pr_ready_merge.BY)

    def test_a_round_the_ready_check_started_is_the_dispatchers_in_m68(self):
        rounds = [{"kind": "fix", "round": 2, "state": "draft", "owner_note": "n", "started_by": pr_ready_merge.BY}]
        self.assertEqual(dispatch_m68.record_steps("x", rounds), [])
        rounds[0]["started_by"] = "a person"
        self.assertEqual(len(dispatch_m68.record_steps("x", rounds)), 1)


if __name__ == "__main__":
    unittest.main()
