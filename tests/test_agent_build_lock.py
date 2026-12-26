"""agent_tools build_lock: the machine-wide build slot, its line, its nested marker and its memory floor."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import shutil
import sys
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import build_lock, test_lock, turn  # noqa: E402
from tests.test_agent_lanes import LANES, ProjectCase, call  # noqa: E402
from tests.test_agent_turn import DEAD, LIVE, Child, LockCase  # noqa: E402

OLLAMA = ("NAME ID SIZE PROCESSOR UNTIL\n"
          "qwen3:14b abc123 11 GB 100% GPU 4 minutes from now\n"
          "nomic-embed:latest def456 600 MB 100% GPU 3 minutes from now\n")
PS = "  120000 firefox\n 8388608 java\n"
TASKLIST = '"System","4","Services","0","144 K"\n"java.exe","812","Console","1","8,388,608 K"\n'


NONCE, OTHER = "a" * 32, "b" * 32


class Waited(Exception):
    pass


class BuildCase(LockCase):
    def build(self, tree="/w/a", sleep=None, environ=None, floor=0.0, clock=time.time, start_of=lambda pid: None,
              **readers):
        me = test_lock.Who(LIVE, LIVE, tree, 3600.0)
        tests = test_lock.Queue(self.root, "verify", me, is_alive=lambda pid: pid != DEAD,
                                sleep=sleep or self.fail_sleep, clock=clock, table=lambda: None, start_of=start_of)
        return build_lock.BuildLock.of(tests, floor, {} if environ is None else environ, **readers)

    def lock(self, **files):
        return self.holder("build.lock", **files)


class LineTests(BuildCase):
    def test_a_run_takes_the_slot_with_the_shell_scripts_files_and_a_command_and_releases_it(self):
        slot = self.build()
        with slot.held(False, "bash verify.sh --build-only", self.said.append):
            folder = self.root / "build.lock"
            self.assertEqual((folder / "pid").read_text(encoding="utf-8"), f"{LIVE}\n")
            self.assertEqual((folder / "tree").read_text(encoding="utf-8"), "/w/a\n")
            self.assertEqual((folder / "cmd").read_text(encoding="utf-8"), "bash verify.sh --build-only\n")
            self.assertEqual(list((self.root / "build.queue").iterdir()), [])
        self.assertFalse((self.root / "build.lock").exists())
        self.assertEqual(self.said, [])

    def test_two_queues_build_one_after_the_other_never_side_by_side(self):
        seen = {}

        def popen(argv, cwd, env):
            if argv[0] == "b-verify":
                other = self.build(sleep=lambda _: (_ for _ in ()).throw(Waited()), tree="/w/b")
                linux = test_lock.Queue(self.root, "linux", other.q.me, is_alive=other.q.is_alive,
                                        sleep=other.q.sleep)
                try:
                    turn.turn(linux, turn.Plan("linux", {"build": ["b-linux"], "test": ["t"]}), "build", [], ".",
                              "feat/b", {}, popen, self.said.append, build=other)
                except Waited:
                    seen["waited"] = True
                other.drop()
            seen.setdefault("ran", []).append(argv[0])
            return Child(0, [], self.root / "verify.lock")

        q = self.queue()
        turn.turn(q, turn.Plan("verify", {"build": ["b-verify"], "test": ["t"]}), "build", [], ".", "feat/a", {},
                  popen, self.said.append)
        self.assertTrue(seen["waited"])
        self.assertEqual(seen["ran"], ["b-verify"])
        self.assertRegex(self.said[0], r"^turn: waiting for the build lock \(1 in line, held by /w/a b-verify since "
                                       r"\d\d:\d\d\)$")
        done = self.build(tree="/w/b")
        with done.held(False, "b-linux", self.said.append):
            self.assertTrue((self.root / "build.lock").is_dir())

    def test_a_priority_run_goes_first_in_line_and_never_beside_a_running_build(self):
        queue = self.root / "build.queue"
        queue.mkdir()
        (queue / f"1-w{LIVE}-{LIVE}").write_text("/w/x\n", encoding="utf-8")
        first = self.build()
        first.take(True, "p", self.said.append)
        self.assertTrue((self.root / "build.lock").is_dir())
        first.drop()
        self.lock(winpid=LIVE)
        with self.assertRaises(Waited):
            self.build(sleep=lambda _: (_ for _ in ()).throw(Waited())).take(True, "p", self.said.append)
        self.assertIn("waiting for the build lock", self.said[0])

    def test_a_plain_run_waits_behind_a_priority_ticket(self):
        queue = self.root / "build.queue"
        queue.mkdir()
        (queue / f"0{3}-w{LIVE}-{LIVE}").write_text("/w/x\n", encoding="utf-8")
        with self.assertRaises(Waited):
            self.build(sleep=lambda _: (_ for _ in ()).throw(Waited())).take(False, "c", self.said.append)
        self.assertFalse((self.root / "build.lock").exists())

    def test_a_gone_holders_slot_is_taken_at_once_and_a_live_ones_is_waited_for(self):
        cases = (("its pid is dead", DEAD, None, 7, True),
                 ("another process took its pid", LIVE, f"{LIVE} 6", 7, True),
                 ("its pid runs at the written start", LIVE, f"{LIVE} 7", 7, False),
                 ("winstart names a pid a script wrote over", LIVE, f"{DEAD} 6", 7, False),
                 ("its start cannot be read", LIVE, f"{LIVE} 6", None, False),
                 ("a shell script's holder with no winstart", LIVE, None, 7, False))
        for name, winpid, written, now, taken in cases:
            with self.subTest(name):
                shutil.rmtree(self.root / "build.lock", ignore_errors=True)
                self.said = []
                held = self.lock(winpid=winpid)
                if written:
                    (held / "winstart").write_text(f"{written}\n", encoding="utf-8")
                slot = self.build(sleep=lambda _: (_ for _ in ()).throw(Waited()), start_of=lambda pid, now=now: now)
                if not taken:
                    with self.assertRaises(Waited):
                        slot.take(False, "c", self.said.append)
                    slot.drop()
                    continue
                slot.take(False, "c", self.said.append)
                self.assertEqual((held / "tree").read_text(encoding="utf-8"), "/w/a\n")
                self.assertEqual(((held / "winstart").read_text(encoding="utf-8"), self.said), (f"{LIVE} 7\n", []))
                slot.drop()

    def test_the_holders_start_follows_the_pid_its_winpid_names(self):
        starts = {LIVE: 7, 4242: 9}
        slot = self.build(start_of=starts.get)
        slot.take(False, "c", self.said.append)
        winstart = self.root / "build.lock" / "winstart"
        self.assertEqual(winstart.read_text(encoding="utf-8"), f"{LIVE} 7\n")
        slot.q.mark(4242)
        self.assertEqual(winstart.read_text(encoding="utf-8"), "4242 9\n")
        slot.q.mark(31)
        self.assertFalse(winstart.exists())
        slot.q.mark(None)
        self.assertEqual(winstart.read_text(encoding="utf-8"), f"{LIVE} 7\n")
        slot.drop()

    def test_the_waiting_line_repeats_when_it_changes_and_not_on_each_poll(self):
        held = self.lock(winpid=LIVE, pid=LIVE)
        (held / "cmd").write_text("cmake --build .\n", encoding="utf-8")
        polls = []

        def sleep(_):
            polls.append(1)
            if len(polls) == 3:
                (self.root / "build.queue" / f"9-w{LIVE}-{LIVE}").write_text("/w/z\n", encoding="utf-8")
            if len(polls) == 5:
                shutil.rmtree(held)

        stamp = datetime.fromtimestamp((held / "tree").stat().st_mtime).strftime("%H:%M")
        self.build(sleep=sleep).take(False, "c", self.said.append)
        self.assertEqual(len(polls), 5)
        self.assertEqual(self.said, [
            f"turn: waiting for the build lock (1 in line, held by /w/other cmake --build . since {stamp})",
            f"turn: waiting for the build lock (2 in line, held by /w/other cmake --build . since {stamp})"])


class NestedTests(BuildCase):
    def test_a_marker_naming_a_held_slot_passes_a_nested_run_through(self):
        outer = self.build()
        outer.take(False, "outer", self.said.append)
        marked = outer.child_env({})
        inner = self.build(environ=marked)
        inner.take(False, "inner", self.said.append)
        self.assertTrue(inner.nested)
        self.assertEqual((self.root / "build.lock" / "cmd").read_text(encoding="utf-8"), "outer\n")
        inner.drop()
        self.assertTrue((self.root / "build.lock").is_dir())
        outer.drop()
        self.assertFalse((self.root / "build.lock").exists())

    def test_a_marker_left_after_the_slot_was_released_takes_the_slot(self):
        slot = self.build(environ={build_lock.MARKER: f"{NONCE}@{self.root / 'build.lock'}"})
        slot.take(False, "c", self.said.append)
        self.assertFalse(slot.nested)
        self.assertTrue((self.root / "build.lock" / "pid").is_file())

    def test_a_marker_never_makes_a_run_wait_on_itself_only_a_matching_live_holder_passes_it(self):
        path = self.root / "build.lock"
        cases = [("another holder's nonce", f"{OTHER}@{path}", dict(winpid=LIVE), True),
                 ("a dead holder's own nonce", f"{NONCE}@{path}", dict(winpid=DEAD), True),
                 ("another folder", f"{NONCE}@{self.root / 'elsewhere.lock'}", dict(winpid=LIVE), True),
                 ("no nonce", f"@{path}", dict(winpid=LIVE), True),
                 ("the live holder's nonce and folder", f"{NONCE}@{path}", dict(winpid=LIVE), False)]
        for name, marker, files, waits in cases:
            with self.subTest(name):
                shutil.rmtree(path, ignore_errors=True)
                (self.lock(**files) / "nonce").write_text(f"{NONCE}\n", encoding="utf-8")
                slot = self.build(sleep=lambda _: (_ for _ in ()).throw(Waited()), environ={build_lock.MARKER: marker})
                if waits and files["winpid"] == LIVE:
                    with self.assertRaises(Waited):
                        slot.take(False, "c", self.said.append)
                else:
                    slot.take(False, "c", self.said.append)
                    self.assertEqual(slot.nested, not waits)
                slot.drop()

    def test_the_markers_path_is_compared_by_one_spelling(self):
        cases = [("/usr/a/./b/", "/usr/a/b"), ("/usr/a//b", "/usr/a/b")]
        if os.name == "nt":
            cases += [(r"E:\a\build.lock", "e:/a/build.lock"), ("/e/a/build.lock/", "e:/a/build.lock"),
                      ("/cygdrive/e/a/./build.lock", "e:/a/build.lock")]
        for given, want in cases:
            with self.subTest(given):
                self.assertEqual(build_lock.normal(given), want)
        slot = self.build()
        slot.take(False, "outer", self.said.append)
        nonce, _, path = slot.marker.partition("@")
        respelled = self.build(environ={build_lock.MARKER: f"{nonce}@{Path(path).as_posix()}"})
        self.assertTrue(respelled.passes_through())

    def test_the_command_run_under_a_turn_carries_the_marker(self):
        got = []

        def popen(argv, cwd, env):
            got.append(env.get(build_lock.MARKER))
            return Child(0, [], self.root / "verify.lock")

        q = self.queue()
        turn.turn(q, turn.Plan("verify", {"build": ["b"], "test": ["t"]}), "build", [], ".", "x", {}, popen)
        self.assertRegex(got[0], r"^[0-9a-f]{32}@")
        self.assertTrue(got[0].endswith(str(self.root / "build.lock")))

    def test_the_test_lock_inside_a_command_that_holds_the_build_slot_is_refused_with_the_fix(self):
        self.lock(winpid=LIVE)
        (self.root / "build.lock" / "nonce").write_text(f"{NONCE}\n", encoding="utf-8")
        env = {build_lock.MARKER: f"{NONCE}@{self.root / 'build.lock'}"}
        for mode in ("tests", "whole", "split", "run"):
            with self.subTest(mode=mode):
                plan = turn.Plan("verify", {"test": ["t"]})
                with self.assertRaisesRegex(turn.TurnError, r"inside a command that holds the build slot.*turn --build-lock"):
                    turn.turn(self.queue(), plan, mode, ["x"], ".", "f", env, None, self.said.append,
                              build=self.build(environ=env))
        self.assertFalse((self.root / "verify.lock").exists())

    def test_a_build_lock_command_inside_a_held_slot_runs_without_waiting(self):
        self.lock(winpid=LIVE)
        (self.root / "build.lock" / "nonce").write_text(f"{NONCE}\n", encoding="utf-8")
        env = {build_lock.MARKER: f"{NONCE}@{self.root / 'build.lock'}"}
        ran = []

        def popen(argv, cwd, env):
            ran.append(argv)
            return Child(0, [], self.root / "verify.lock")

        done = turn.turn(self.queue(), turn.Plan("verify", {"test": ["t"]}), "build-lock", ["echo", "hi"], ".", "x", env,
                         popen, self.said.append, build=self.build(environ=env))
        self.assertEqual((done.rc, ran), (0, [["echo", "hi"]]))
        self.assertTrue((self.root / "build.lock").is_dir())


class ModeTests(BuildCase):
    def test_each_mode_holds_the_locks_its_commands_need(self):
        cases = [("build", False, (False, True)), ("tests", False, (True, False)), ("whole", False, (True, True)),
                 ("run", False, (True, False)), ("run", True, (True, True)), ("build-lock", False, (False, True))]
        for mode, with_build, want in cases:
            with self.subTest(mode=mode, with_build=with_build):
                held = []

                def popen(argv, cwd, env, held=held):
                    held.append(((self.root / "verify.lock").exists(), (self.root / "build.lock").exists()))
                    return Child(0, [], self.root / "verify.lock")

                plan = turn.Plan("verify", {"build": ["b"], "test": ["t"]})
                turn.turn(self.queue(), plan, mode, ["x"], ".", "f", {}, popen, with_build=with_build)
                self.assertEqual(held, [want])
                self.assertFalse((self.root / "build.lock").exists())

    def test_the_slot_and_the_test_lock_are_marked_with_the_running_commands_pid_while_it_runs(self):
        for mode, lock in (("build", "build.lock"), ("whole", "build.lock"), ("whole", "verify.lock")):
            with self.subTest(mode=mode, lock=lock):
                marks = []

                def popen(argv, cwd, env, marks=marks, lock=lock):
                    return Child(0, marks, self.root / lock)

                plan = turn.Plan("verify", {"build": ["b"], "test": ["t"]})
                turn.turn(self.queue(), plan, mode, [], ".", "f", {}, popen)
                self.assertEqual(marks, ["4242"])


class MemoryTests(BuildCase):
    def test_a_build_waits_for_free_memory_holding_the_slot_and_names_the_biggest_holder(self):
        frees = [1.0, 1.0, 9.0]
        locked = []

        def sleep(_):
            locked.append((self.root / "build.lock").is_dir())

        slot = self.build(sleep=sleep, floor=6.0, free_gb=lambda: frees.pop(0),
                          biggest=lambda: "ollama qwen3:14b 11 GB")
        slot.take(False, "c", self.said.append)
        self.assertEqual(locked, [True, True])
        self.assertEqual(self.said, ["turn: waiting for memory (1.0 GB free, 6 needed; biggest holder: "
                                     "ollama qwen3:14b 11 GB)",
                                     "turn: memory freed after 0 s (9.0 GB free); resuming: c"])
        self.assertTrue((self.root / "build.lock").is_dir())

    def test_a_build_that_waited_for_memory_says_one_resume_line_with_its_command(self):
        frees = [1.0, 1.0, 9.0]
        slot = self.build(sleep=lambda _: None, floor=6.0, free_gb=lambda: frees.pop(0), biggest=lambda: "x")
        slot.take(False, "cmake --build .", self.said.append)
        self.assertEqual(len(self.said), 2)
        self.assertRegex(self.said[1], r"^turn: memory freed after \d+ s \(9\.0 GB free\); resuming: cmake --build \.$")

    def test_a_build_that_never_waited_says_no_resume_line(self):
        self.build(floor=6.0, free_gb=lambda: 9.0).take(False, "c", self.said.append)
        self.assertEqual(self.said, [])

    def test_a_build_past_the_memory_bound_is_refused_naming_the_holder_and_the_free_memory_and_gives_up_the_slot(self):
        now = [1000.0]

        def sleep(_):
            now[0] += 300.0

        slot = self.build(sleep=sleep, floor=6.0, clock=lambda: now[0], free_gb=lambda: 1.5, biggest=lambda: "java 8.0 GB")
        slot.max_wait_s = 600.0
        with self.assertRaisesRegex(build_lock.LowMemory, r"still low after 600 s \(1\.5 GB free, 6 needed; "
                                                          r"biggest holder: java 8\.0 GB\)"):
            with slot.held(False, "c", self.said.append):
                self.fail("the build must not start")
        self.assertEqual(self.said, ["turn: waiting for memory (1.5 GB free, 6 needed; biggest holder: java 8.0 GB)"])
        self.assertFalse((self.root / "build.lock").exists())
        self.assertIsInstance(build_lock.LowMemory("x"), turn.TurnError)

    def test_a_whole_run_waits_for_memory_before_it_takes_the_test_lock(self):
        frees, seen = [1.0, 9.0], []

        def sleep(_):
            seen.append(("waiting", (self.root / "verify.lock").exists(), (self.root / "build.lock").exists()))

        def popen(argv, cwd, env):
            seen.append(("run", (self.root / "verify.lock").exists(), (self.root / "build.lock").exists()))
            return Child(0, [], self.root / "verify.lock")

        slot = self.build(sleep=sleep, floor=6.0, free_gb=lambda: frees.pop(0), biggest=lambda: "x")
        done = turn.turn(self.queue(sleep=sleep), turn.Plan("verify", {"test": ["t"]}), "whole", [], ".", "f", {}, popen,
                         self.said.append, build=slot)
        self.assertEqual((done.rc, seen), (0, [("waiting", False, True), ("run", True, True)]))

    def test_no_floor_never_waits_and_an_unreadable_memory_waits_then_is_refused(self):
        slot = self.build(floor=0.0, free_gb=lambda: 0.1)
        slot.take(False, "c", self.said.append)
        slot.drop()
        self.assertEqual(self.said, [])
        now = [1000.0]

        def sleep(_):
            now[0] += 300.0
        slot = self.build(sleep=sleep, floor=6.0, clock=lambda: now[0], free_gb=lambda: None, biggest=lambda: "x")
        slot.max_wait_s = 600.0
        with self.assertRaisesRegex(build_lock.LowMemory, r"free memory unreadable, 6 needed.*0 where memory cannot be read"):
            with slot.held(False, "c", self.said.append):
                self.fail("the build must not start")
        self.assertEqual(self.said, ["turn: waiting for memory (free memory unreadable, 6 needed; biggest holder: x)"])

    def test_the_biggest_holder_is_a_loaded_ollama_model_else_the_biggest_process(self):
        self.assertEqual(build_lock.ollama_model(OLLAMA), "ollama qwen3:14b 11 GB")
        self.assertEqual(build_lock.ollama_model("NAME ID SIZE\n"), "")
        self.assertEqual(build_lock.biggest_process(PS, windows=False), "java 8.0 GB")
        self.assertEqual(build_lock.biggest_process(TASKLIST, windows=True), "java.exe 8.0 GB")
        answers = {"ollama": OLLAMA, "ps": PS}
        self.assertEqual(build_lock.biggest_holder(lambda argv: answers.get(argv[0], ""), windows=False),
                         "ollama qwen3:14b 11 GB")
        self.assertEqual(build_lock.biggest_holder(lambda argv: {"ps": PS}.get(argv[0], ""), windows=False),
                         "java 8.0 GB")
        self.assertEqual(build_lock.biggest_holder(lambda argv: "", windows=False), "unknown")


class CommandTests(ProjectCase):
    def setUp(self):
        super().setUp()
        self.state = self.dir / "state-dir"
        self.write_lanes(LANES | {"turn": {"queues": {"verify": {"test": ["t"]}}},
                                  "status": {"verify_dir": str(self.state)}})

    def test_a_refused_test_lock_leaves_a_failed_result_file_for_the_pre_push_hook(self):
        self.track()
        lock = self.state / "build.lock"
        lock.mkdir(parents=True)
        (lock / "winpid").write_text(f"{os.getpid()}\n", encoding="utf-8")
        (lock / "nonce").write_text(f"{NONCE}\n", encoding="utf-8")
        result = self.dir / "verify-result"
        with mock.patch.dict(os.environ, {build_lock.MARKER: f"{NONCE}@{lock}"}):
            status, _, err = call("turn", "--repo", str(self.root), "--tests-only", "--result", str(result))
        self.assertEqual(status, 2)
        self.assertIn("inside a command that holds the build slot", err)
        lines = result.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[3:6], ["mode=tests", "status=fail", "rc=2"])
        self.assertTrue(lock.is_dir())

    def test_build_lock_runs_the_command_alone_in_the_slot_with_the_marker_and_needs_a_command(self):
        self.track()
        self.assertIn("--build-lock needs a command", call("turn", "--repo", str(self.root), "--build-lock")[2])
        out = self.dir / "seen.json"
        probe = ("import json,os,sys,pathlib; pathlib.Path(sys.argv[1]).write_text(json.dumps("
                 f"[os.environ.get('{build_lock.MARKER}'), os.path.isdir(sys.argv[2]), os.path.isdir(sys.argv[3])]),"
                 " encoding='utf-8')")
        lock, tests = self.state / "build.lock", self.state / "verify.lock"
        status, printed, _ = call("turn", "--repo", str(self.root), "--build-lock", "--", sys.executable, "-c", probe,
                                  str(out), str(lock), str(tests))
        self.assertEqual((status, printed.strip()), (0, "turn: verify build-lock, exit 0"))
        marker, held, tests_held = json.loads(out.read_text(encoding="utf-8"))
        self.assertRegex(marker, r"^[0-9a-f]{32}@")
        self.assertTrue(marker.endswith(str(lock)))
        self.assertEqual((held, tests_held), (True, False))
        self.assertFalse(lock.exists())

    def test_the_project_slot_is_none_without_a_turn_section_and_carries_the_branch_priority(self):
        self.track()
        proj = _Proj(self.dir)
        (self.state).mkdir(parents=True)
        (self.state / "verify.priority").write_text("^release/\n", encoding="utf-8")
        slot = turn.project_build_lock(proj, str(self.root), branch="release/v1", environ={})
        self.assertEqual((slot.priority, slot.q.name, slot.max_wait_s), (True, "build", 600.0))
        self.write_lanes(LANES | {"turn": {"queues": {"verify": {"test": ["t"]}}, "min_free_gb": 8, "min_free_wait_s": 45},
                                  "status": {"verify_dir": str(self.state)}})
        slot = turn.project_build_lock(proj, str(self.root), branch="feat/x", environ={})
        self.assertEqual((slot.min_free_gb, slot.max_wait_s, slot.per_build_gb, slot.ramp_s), (8.0, 45.0, 5.0, 600.0))
        self.write_lanes(LANES | {"turn": {"queues": {"verify": {"test": ["t"]}}, "min_free_gb": 7, "per_build_gb": 4,
                                           "ramp_min": 3}, "status": {"verify_dir": str(self.state)}})
        slot = turn.project_build_lock(proj, str(self.root), branch="feat/x", environ={})
        self.assertEqual((slot.per_build_gb, slot.ramp_s), (4.0, 180.0))
        self.assertFalse(turn.project_build_lock(proj, str(self.root), branch="feat/x", environ={}).priority)
        self.write_lanes(LANES)
        self.assertIsNone(turn.project_build_lock(proj, str(self.root), branch="x", environ={}))


class WaitingTests(BuildCase):
    def wait_of(self, tree="/w/job"):
        return build_lock.waiting_on(self.root, tree, time.time(), is_alive=lambda pid: pid != DEAD, windows=False,
                                     table=lambda: None)

    def ticket(self, tree, winpid=LIVE, line="build"):
        queue = self.root / f"{line}.queue"
        queue.mkdir(exist_ok=True)
        (queue / f"{time.time_ns()}-w{winpid}-{winpid}").write_text(f"{tree}\n", encoding="utf-8")

    def test_a_live_ticket_naming_the_tree_is_a_wait_for_the_slot_naming_its_holder(self):
        self.lock(winpid=LIVE)
        self.ticket("/w/job")
        got = self.wait_of()
        self.assertEqual(got.kind, "slot")
        self.assertRegex(got.holder, r"^other ")

    def test_only_a_live_ticket_of_that_tree_is_a_wait(self):
        self.lock(winpid=LIVE)
        cases = [("another tree", "/w/else", LIVE), ("a dead run", "/w/job", DEAD)]
        for label, tree, winpid in cases:
            with self.subTest(label):
                self.ticket(tree, winpid)
                self.assertIsNone(self.wait_of())
        self.assertIsNone(build_lock.waiting_on(self.root / "nowhere", "/w/job", time.time()))

    def test_a_live_ticket_in_the_test_line_is_a_wait_for_the_tests_and_a_build_ticket_wins(self):
        cases = [("live", "/w/job", LIVE, "test"), ("another tree", "/w/else", LIVE, None), ("dead", "/w/job", DEAD, None)]
        for label, tree, winpid, kind in cases:
            with self.subTest(label):
                shutil.rmtree(self.root / "verify.queue", ignore_errors=True)
                self.ticket(tree, winpid, line="verify")
                got = self.wait_of()
                self.assertEqual(got.kind if got else None, kind)
        self.ticket("/w/job", line="build")
        self.assertEqual(self.wait_of().kind, "slot")

    def test_the_test_wait_names_the_lock_holder_else_the_live_ticket_ahead_else_a_free_lock(self):
        """With no lock folder (lent to a nested build, or a run keeping the head through its memory floor) the run
        waits behind the first live ticket ahead of it, so that ticket is named, never a gone holder."""
        queue = self.root / "verify.queue"
        queue.mkdir()
        early = f"{time.time_ns() - 10 ** 9}-w{LIVE}-{LIVE}"
        (queue / f"{time.time_ns() - 2 * 10 ** 9}-w{DEAD}-{DEAD}").write_text("/w/dead\n", encoding="utf-8")
        self.ticket("/w/job", line="verify")
        self.assertEqual(self.wait_of().holder, "nobody, the lock is free")
        (queue / early).write_text("/w/lender\n", encoding="utf-8")
        self.assertEqual(self.wait_of().holder, "lender, first in line")
        (self.root / "verify.lent").mkdir()
        (self.root / "verify.lent" / early).write_text("4242\n", encoding="utf-8")
        self.assertEqual(self.wait_of().holder, "lender, first in line, its lock lent to a build nested in its command")
        lock = self.root / "verify.lock"
        lock.mkdir()
        for tree, holder in (("/w/other", r"^other "), (". (run)", r"^\. ")):
            (lock / "tree").write_text(f"{tree}\n", encoding="utf-8")
            self.assertRegex(self.wait_of().holder, holder)

    def test_the_holder_with_the_memory_mark_is_a_wait_for_memory_and_a_build_that_runs_is_not(self):
        folder = self.lock(winpid=LIVE)
        (folder / "tree").write_text("/w/job\n", encoding="utf-8")
        self.assertIsNone(self.wait_of())
        (folder / "memory-wait").write_text("1.0 GB free, 6 needed; biggest holder: java 8.0 GB\n", encoding="utf-8")
        self.assertEqual(self.wait_of(), build_lock.Wait("memory", "1.0 GB free, 6 needed; biggest holder: java 8.0 GB"))
        self.assertIsNone(self.wait_of("/w/else"))
        (folder / "winpid").write_text(f"{DEAD}\n", encoding="utf-8")
        self.assertIsNone(self.wait_of())

    def test_the_memory_mark_stands_only_while_the_build_waits_for_memory(self):
        frees = [1.0, 9.0]
        seen = []

        def sleep(_):
            seen.append(self.wait_of("/w/a"))

        slot = self.build(sleep=sleep, floor=6.0, free_gb=lambda: frees.pop(0), biggest=lambda: "java 8.0 GB")
        slot.take(False, "c", self.said.append)
        self.assertEqual([w.kind for w in seen], ["memory"])
        self.assertIsNone(self.wait_of("/w/a"))
        self.assertFalse((self.root / "build.lock" / "memory-wait").exists())


class _Proj:
    def __init__(self, folder: Path):
        self.profile = folder / "profile"
        self.root = folder / "proj"
        self.name = "demo"


if __name__ == "__main__":
    unittest.main()
