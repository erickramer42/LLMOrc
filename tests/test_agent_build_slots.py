"""agent_tools build slots: a widened slot and its fallback time, a second named slot, the first free slot for a routed turn, and the status lines that name each holder (ADR-0168)."""

import clean_env  # noqa: F401  # isort: skip
import os
import re
import shlex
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

from agent_tools import build_lock, build_slots, lane_status, preland, test_lock, turn, turn_route  # noqa: E402
from tasks import dispatch, dispatch_gate, dispatch_job  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402
from tests.test_agent_build_lock import BuildCase, Waited, _Proj  # noqa: E402
from tests.test_agent_lanes import LANES, ProjectCase, call  # noqa: E402
from tests.test_agent_turn import DEAD, LIVE, Child  # noqa: E402

UNTIL = datetime(2026, 12, 25, 2, 0).timestamp()
WIDE = build_slots.Rule("build", 2, UNTIL, 8, {"JOBS": "{jobs}", "_CL_": "-MP{jobs}"})
WSL = build_slots.Rule("wsl")
ROUTE = {"queue": "linux", "args": ["--changed"], "scope": ["scope"], "plans": {"qml": "^QmlTest\\.", "areas": ""},
         "never": "Cli|J2534", "src_env": "SRC", "sync": ["sync", "{tree}"], "wsl": ["wsl", "-lc"],
         "run": "build -j {jobs} && ctest -R {ctest}", "log": "{tmp}/gate-{tree}.log", "jobs": 3}
QUEUES = {"verify": {"build": ["b"], "test": ["t"], "route": ROUTE},
          "linux": {"test": ["lt"], "slot": "wsl", "env": {"SRC": "$HOME/src/{tree}"}}}


def waited(_):
    raise Waited()


class SlotCase(BuildCase):
    def slot(self, rule=None, tree="/w/a", sleep=None, clock=time.time, floor=0.0, **readers):
        me = test_lock.Who(LIVE, LIVE, tree, 3600.0)
        tests = test_lock.Queue(self.root, "verify", me, is_alive=lambda pid: pid != DEAD, sleep=sleep or self.fail_sleep,
                                clock=clock, table=lambda: None)
        return build_lock.BuildLock.of(tests, floor, {}, rule, **readers)

    def place(self, name="build.lock", tree="/w/other", started=None, **files):
        folder = self.holder(name, **files)
        (folder / "tree").write_text(f"{tree}\n", encoding="utf-8")
        if started is not None:
            (folder / "started").write_text("\n", encoding="utf-8")
            stamp = time.time() - started
            os.utime(folder / "started", (stamp, stamp))
        return folder


class WidenedSlot(SlotCase):
    def test_a_slot_with_two_places_runs_two_builds_and_the_third_waits_naming_both(self):
        before = lambda: UNTIL - 60  # noqa: E731
        first, second = self.slot(WIDE, "/w/a", clock=before), self.slot(WIDE, "/w/b", clock=before)
        first.take(False, "c", self.said.append)
        second.take(False, "c", self.said.append)
        self.assertEqual(sorted(p.name for p in self.root.glob("build*.lock")), ["build.2.lock", "build.lock"])
        third = self.slot(WIDE, "/w/c", sleep=waited, clock=before)
        with self.assertRaises(Waited):
            third.take(False, "c", self.said.append)
        third.drop()
        self.assertRegex(self.said[0], r"^turn: waiting for the build lock, 2 at once until 12-25 02:00 \(1 in line, "
                                       r"held by /w/a c since \d\d:\d\d; /w/b c since \d\d:\d\d\)$")
        second.drop()
        self.slot(WIDE, "/w/c", clock=before).take(False, "c", self.said.append)

    def test_past_its_until_time_the_slot_is_one_build_again_and_drops_its_env(self):
        for now, room, env in ((UNTIL - 1, 2, {"JOBS": "8", "_CL_": "-MP8", "X": "1"}), (UNTIL, 1, {"_CL_": "-MP4", "X": "1"})):
            with self.subTest(room=room):
                slot = self.slot(WIDE, clock=lambda now=now: now)
                self.assertEqual((WIDE.room(now), slot.child_env({"_CL_": "-MP4", "X": "1"})), (room, env))
        self.assertEqual(build_slots.Rule("build", 2, None).room(UNTIL + 9e9), 2)

    def test_a_build_that_outlives_the_until_time_in_the_second_place_still_counts_as_the_one_build(self):
        self.place("build.2.lock", winpid=LIVE)
        late = self.slot(WIDE, sleep=waited, clock=lambda: UNTIL + 1)
        with self.assertRaises(Waited):
            late.take(False, "c", self.said.append)
        late.drop()
        self.assertFalse((self.root / "build.lock").exists())
        (self.root / "build.2.lock" / "winpid").write_text(f"{DEAD}\n", encoding="utf-8")
        self.slot(WIDE, clock=lambda: UNTIL + 1).take(False, "c", self.said.append)
        self.assertTrue((self.root / "build.lock").is_dir())

    def test_a_run_nested_in_the_second_place_passes_through(self):
        outer = self.slot(WIDE, "/w/b", clock=lambda: UNTIL - 60)
        self.place(winpid=LIVE)
        outer.take(False, "c", self.said.append)
        self.assertEqual(outer.q.held.name, "build.2.lock")
        inner = self.slot(WIDE, "/w/b", clock=lambda: UNTIL - 60)
        inner.environ = outer.child_env({})
        inner.take(False, "c", self.said.append)
        self.assertTrue(inner.nested)
        elsewhere = self.slot(WSL, "/w/b")
        elsewhere.environ = outer.child_env({})
        self.assertFalse(elsewhere.passes_through())


class NamedSlot(SlotCase):
    def test_a_queue_on_a_named_slot_builds_beside_the_default_slot_in_its_own_folders(self):
        self.place(winpid=LIVE)
        slot = self.slot(WSL)
        slot.take(False, "c", self.said.append)
        self.assertEqual((slot.q.held.name, self.said), ("build-wsl.lock", []))
        with self.assertRaises(Waited):
            self.slot(WSL, "/w/b", sleep=waited).take(False, "c", self.said.append)
        self.assertRegex(self.said[0], r"^turn: waiting for the wsl build lock \(1 in line, held by /w/a c since ")

    def test_a_run_waiting_in_both_lines_takes_the_first_place_that_frees_and_leaves_the_other_line(self):
        held = self.place(winpid=LIVE)
        other = self.place("build-wsl.lock", tree="/w/linux", winpid=LIVE)
        polls = []

        def sleep(_):
            polls.append(sorted(p.parent.name for p in self.root.glob("*.queue/*")))
            shutil.rmtree(other)

        slots = [self.slot(None, sleep=sleep), self.slot(WSL, sleep=sleep)]
        won = build_lock.first_free(slots, False, "ctest", self.said.append)
        self.assertEqual((won.rule.name, polls), ("wsl", [["build-wsl.queue", "build.queue"]]))
        self.assertEqual(list(self.root.glob("*.queue/*")), [])
        self.assertTrue(held.is_dir())
        self.assertRegex(self.said[0], r"^turn: waiting for the first free build slot \(build lock: 1 in line, held by "
                                       r"/w/other since \d\d:\d\d; wsl build lock: 1 in line, held by /w/linux since ")
        self.assertRegex((won.q.held / "nonce").read_text(encoding="utf-8"), r"^[0-9a-f]{32}\n$")

    def test_a_slot_is_free_at_once_only_with_a_place_left_and_nobody_alive_in_line(self):
        queue = self.root / "build.queue"
        queue.mkdir()
        for label, winpid, free in (("nobody", None, True), ("a dead ticket", DEAD, True), ("a live ticket", LIVE, False)):
            with self.subTest(label):
                if winpid:
                    (queue / f"{time.time_ns()}-w{winpid}-{winpid}").write_text("/w/x\n", encoding="utf-8")
                self.assertEqual(self.slot(None).free_now(), free)
        shutil.rmtree(queue)
        self.place(winpid=LIVE)
        self.assertFalse(self.slot(None).free_now())

    def test_with_both_free_the_first_named_slot_serves_the_run(self):
        slots = [self.slot(None), self.slot(WSL)]
        self.assertIs(build_lock.first_free(slots, False, "ctest", self.said.append), slots[0])
        self.assertEqual([s.q.held is not None for s in slots], [True, False])


class MemoryAcrossSlots(SlotCase):
    def take(self, free, builds=(), floor=6.0, **readers):
        """Takes a place beside `builds` (each as winpid and seconds since admitted), free memory reading `free`; returns
        the seconds waited and the slot."""
        now = [time.time()]

        def sleep(seconds):
            now[0] += seconds

        for name, (winpid, started) in zip(("build.lock", "build-x.lock", "build-y.lock"), builds):
            self.place(name, winpid=winpid, started=started)
        start = now[0]
        slot = self.slot(WSL, sleep=sleep, clock=lambda: now[0], floor=floor, free_gb=lambda: free, **readers)
        slot.take(False, "c", self.said.append)
        return now[0] - start, slot

    def test_a_build_is_admitted_by_free_memory_less_what_each_build_admitted_in_the_ramp_time_will_take(self):
        ramp = build_lock.RAMP_MIN * 60.0
        waits = r"^turn: waiting for memory \((\d+\.\d) GB free, (\d) ramping builds? at 5 GB each, 6 needed; biggest holder: x\)$"
        table = [("nobody else", 9.0, [], 0.0, 0),
                 ("one ramping, room for it", 12.0, [(LIVE, 20.0)], 0.0, 0),
                 ("two ramping, room for one", 12.0, [(LIVE, 30.0), (LIVE, 20.0)], ramp - 30.0, 2),
                 ("two ramping, room for neither", 10.0, [(LIVE, 30.0), (LIVE, 20.0)], ramp - 20.0, 2),
                 ("long admitted", 9.0, [(LIVE, ramp + 1.0), (LIVE, ramp + 9.0)], 0.0, 0),
                 ("gone", 9.0, [(DEAD, 1.0)], 0.0, 0)]
        for label, free, builds, left, ramping in table:
            with self.subTest(label):
                shutil.rmtree(self.root, ignore_errors=True)
                self.root.mkdir()
                self.said.clear()
                waited_s, slot = self.take(free, builds, biggest=lambda: "x")
                self.assertAlmostEqual(waited_s, left, delta=test_lock.POLL_S)
                if not ramping:
                    self.assertEqual(self.said, [])
                else:
                    self.assertRegex(self.said[0], waits)
                    self.assertEqual(re.match(waits, self.said[0]).groups(), (f"{free:.1f}", str(ramping)))
                    self.assertRegex(self.said[-1], r"^turn: memory freed after \d+ s \(\d+\.\d GB free\); resuming: c$")
                self.assertTrue((slot.q.held / "started").is_file())

    def test_the_ramp_time_and_the_memory_per_build_are_the_slots_own(self):
        waited_s, _ = self.take(9.0, [(LIVE, 20.0)], floor=6.0, per_build_gb=2.0, ramp_s=90.0)
        self.assertEqual(waited_s, 0.0)
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir()
        waited_s, _ = self.take(9.0, [(LIVE, 20.0)], floor=6.0, per_build_gb=4.0, ramp_s=90.0)
        self.assertAlmostEqual(waited_s, 70.0, delta=test_lock.POLL_S)

    def test_a_run_refused_past_its_wait_names_the_ramping_builds(self):
        with self.assertRaisesRegex(build_lock.LowMemory, r"\(8\.0 GB free, 2 ramping builds at 5 GB each, 6 needed; biggest holder: x\)"):
            self.take(8.0, [(LIVE, 5.0), (LIVE, 6.0)], biggest=lambda: "x", max_wait_s=60.0)

    def test_an_earlier_build_still_waiting_to_start_goes_first(self):
        now = [time.time() + 5.0]
        earlier = self.place(winpid=LIVE)
        os.utime(earlier / "tree", (now[0] - 30.0, now[0] - 30.0))
        polls = []

        def sleep(seconds):
            polls.append(seconds)
            now[0] += seconds
            (earlier / "started").write_text("\n", encoding="utf-8")
            stamp = now[0] - build_lock.RAMP_MIN * 60.0
            os.utime(earlier / "started", (stamp, stamp))

        self.slot(WSL, sleep=sleep, clock=lambda: now[0], floor=6.0, free_gb=lambda: 9.0).take(False, "c", self.said.append)
        self.assertEqual(polls, [test_lock.POLL_S])


class TakeNow(SlotCase):
    def test_a_take_at_once_takes_a_free_place_and_else_waits_for_nothing_and_leaves_nothing_in_line(self):
        """A place held, a live ticket ahead, the memory floor or an earlier build not admitted yet: each is False at
        once (the slot's sleep fails the test), with no place and no ticket of this run left."""
        def ahead():
            folder = self.place("build-x.lock", winpid=LIVE)
            os.utime(folder / "tree", (time.time() - 60.0, time.time() - 60.0))

        def ticket():
            (self.root / "build-wsl.queue").mkdir()
            (self.root / "build-wsl.queue" / f"{time.time_ns()}-w{LIVE}-{LIVE}").write_text("/w/x\n", encoding="utf-8")
        for label, setup, free, taken in (
                ("free", lambda: None, 9.0, True),
                ("a place held", lambda: self.place("build-wsl.lock", winpid=LIVE), 9.0, False),
                ("a live ticket ahead", ticket, 9.0, False),
                ("under the memory floor", lambda: None, 1.0, False),
                ("an earlier build not admitted yet", ahead, 9.0, False)):
            with self.subTest(label):
                shutil.rmtree(self.root, ignore_errors=True)
                self.root.mkdir()
                setup()
                before = sorted(p.name for p in self.root.glob("*/*"))
                slot = self.slot(WSL, floor=6.0, free_gb=lambda free=free: free)
                self.assertEqual(slot.take_now(False, "c", self.said.append), taken)
                if taken:
                    self.assertTrue((slot.q.held / "started").is_file())
                    slot.drop()
                self.assertEqual(sorted(p.name for p in self.root.glob("*/*")), before)
                self.assertEqual((slot.q.held, slot.q.ticket, self.said), (None, None, []))


class StatusNamesEachHolder(SlotCase):
    def test_the_live_holders_are_named_by_slot_and_a_gone_one_is_left_out(self):
        alive = {"is_alive": lambda pid: pid != DEAD, "windows": False, "table": lambda: None}
        self.place(tree="/w/a", winpid=LIVE)
        self.place("build-wsl.lock", tree="/w/linux", winpid=LIVE)
        self.place("build.2.lock", tree="/w/gone", winpid=DEAD)
        found = build_lock.live_holders(self.root, time.time(), **alive)
        self.assertEqual([(h.slot, h.text.split()[0]) for h in found], [("build", "a"), ("wsl", "linux")])
        self.assertRegex(build_lock.describe(found), r"^a \S+, linux \S+ \(wsl\)$")
        self.assertEqual((build_lock.describe([]), build_lock.live_holder(self.root / "nowhere", time.time())), ("", ""))

    def test_a_run_ticketed_in_two_lines_waits_on_the_holders_of_both(self):
        self.place(tree="/w/a", winpid=LIVE)
        self.place("build-wsl.lock", tree="/w/linux", winpid=LIVE)
        self.place("build-x.lock", tree="/w/unrelated", winpid=LIVE)
        for line in ("build", "build-wsl"):
            (self.root / f"{line}.queue").mkdir()
            (self.root / f"{line}.queue" / f"{time.time_ns()}-w{LIVE}-{LIVE}").write_text("/w/job\n", encoding="utf-8")
        got = build_lock.waiting_on(self.root, "/w/job", time.time(), is_alive=lambda pid: pid != DEAD, windows=False,
                                    table=lambda: None)
        self.assertEqual(got.kind, "slot")
        self.assertRegex(got.holder, r"^a \S+, linux \S+ \(wsl\)$")

    def test_a_ticket_in_a_second_queues_test_line_is_a_wait_for_the_tests_naming_that_lines_holder(self):
        self.place("linux.lock", tree="/w/mutation", winpid=LIVE)
        (self.root / "linux.queue").mkdir()
        (self.root / "linux.queue" / f"{time.time_ns()}-w{LIVE}-{LIVE}").write_text("/w/job\n", encoding="utf-8")
        got = build_lock.waiting_on(self.root, "/w/job", time.time(), is_alive=lambda pid: pid != DEAD, windows=False,
                                    table=lambda: None)
        self.assertEqual(got.kind, "test")
        self.assertRegex(got.holder, r"^mutation \S+$")

    def test_a_worktrees_verify_line_names_the_slot_it_builds_in(self):
        self.place("build-wsl.lock", tree="/w/job", winpid=LIVE)
        self.assertRegex(lane_status.verify_line(self.root, "/w/job", time.time()), r"^verify: wsl build lock \S+$")

    def test_the_status_line_names_each_slots_holders_and_a_widened_slots_fallback_time(self):
        cfg, proj, now = make_config(self.root), object(), UNTIL - 60
        rules = {"build": WIDE, "wsl": WSL}

        def read(what):
            with mock.patch("tasks.dispatch_gate.lane_status.verify_dir", return_value=self.root), \
                    mock.patch("tasks.dispatch_gate.turn.slot_rules", return_value=rules):
                return what(cfg, proj, now)

        self.assertEqual(read(dispatch_gate.slots_line), "build slots: build: free (2 at once until 12-25 02:00); wsl: free")
        mine = os.getpid()
        self.place(tree="/w/a", winpid=mine)
        self.place("build-wsl.lock", tree="/w/linux", winpid=mine)
        self.place("build.2.lock", tree="/w/b", winpid=mine)
        self.assertRegex(read(dispatch_gate.slots_line), r"^build slots: build: a \S+, b \S+ \(2 at once until 12-25 02:00\); "
                                                         r"wsl: linux \S+$")
        now = UNTIL
        self.assertRegex(read(dispatch_gate.slots_line), r"^build slots: build: a \S+, b \S+; wsl: linux \S+$")


    def test_dispatch_status_prints_the_slots_line_before_the_counts(self):
        said, asked = [], []
        with mock.patch("tasks.dispatch.dispatch_gate.slots_line", return_value="build slots: build: a 4m; wsl: free"), \
                mock.patch("tasks.dispatch.hosts_state.run_lines",
                           side_effect=lambda project: asked.append(project) or ["on linux1: demo parity 6d4ac2d 12 min"]):
            dispatch.status(make_config(self.root), said.append)
        self.assertEqual(said, ["build slots: build: a 4m; wsl: free", "on linux1: demo parity 6d4ac2d 12 min", "no jobs"])
        self.assertEqual(asked, ["demo"])


class SlotConfig(ProjectCase):
    def lanes(self, turn_section):
        self.write_lanes(LANES | {"turn": turn_section, "status": {"verify_dir": str(self.dir / "state-dir")}})
        return _Proj(self.dir)

    def test_a_queue_names_its_slot_and_the_slots_section_widens_one_until_a_time(self):
        proj = self.lanes({"queues": QUEUES, "slots": {"build": {"count": 2, "jobs": 8, "until": "2026-12-25T02:00",
                                                                 "env": {"_CL_": "-MP{jobs}"}}}})
        _, verify = turn.load(proj, None)
        _, linux = turn.load(proj, "linux")
        self.assertEqual((verify.rule, linux.rule.line, sorted(verify.rules)),
                         (build_slots.Rule("build", 2, UNTIL, 8, {"_CL_": "-MP{jobs}"}), "build-wsl", ["build", "wsl"]))
        self.assertEqual(turn.slot_rules(proj), verify.rules)
        self.assertEqual(turn.project_build_lock(proj, str(self.root), "x", {}, slot="wsl").q.name, "build-wsl")
        with self.assertRaisesRegex(turn.TurnError, "no build slot 'mac'"):
            turn.project_build_lock(proj, str(self.root), "x", {}, slot="mac")
        self.assertEqual(list(turn.slot_rules(object())), ["build"])

    def test_a_turn_builds_in_its_queues_slot_with_the_slot_rules_env(self):
        proj = self.lanes({"queues": QUEUES | {"linux": {"build": ["lb"], "test": ["lt"], "slot": "wsl"}},
                           "slots": {"wsl": {"jobs": 3, "env": {"JOBS": "{jobs}"}}}})
        root, plan = turn.load(proj, "linux")
        seen = []

        def popen(argv, cwd, env):
            seen.append((argv, sorted(p.name for p in root.glob("*.lock")), env.get("JOBS")))
            return Child(0, [], root / "build-wsl.lock")

        q = test_lock.Queue(root, plan.queue, test_lock.Who(LIVE, LIVE, "/w/a", 3600.0), is_alive=lambda pid: pid != DEAD,
                            table=lambda: None)
        run = turn.turn(q, plan, "split", [], "/w/a", "x", {}, popen=popen, say=lambda text: None)
        self.assertEqual((run.rc, seen), (0, [(["lb"], ["build-wsl.lock"], "3"), (["lt"], ["linux.lock"], None)]))

    def test_the_turn_command_hands_its_run_to_the_route_and_writes_the_routed_result(self):
        self.lanes({"queues": QUEUES})
        self.track()
        result = self.dir / "verify-result"
        routed = turn.Run("split", ["routed to the wsl build lock: ctest -R 'x'"], 0)
        with mock.patch("agent_tools.turn_route.serve", return_value=routed) as serve:
            status, printed, _ = call("turn", "--repo", str(self.root), "--result", str(result), "--", "--changed")
        self.assertEqual((status, printed.strip()), (0, "turn: verify split, exit 0"))
        self.assertEqual((serve.call_args.args[3], serve.call_args.args[4]), ("split", ["--changed"]))
        self.assertIn("step=routed to the wsl build lock: ctest -R 'x'", result.read_text(encoding="utf-8").splitlines())

    def test_a_slot_rule_that_cannot_be_used_is_refused_with_the_fix(self):
        cases = [({"build": {"count": 0}}, "slots.build.count is a whole number, 1 or more"),
                 ({"build": {"until": "soon"}}, "slots.build.until is a local time like"),
                 ({"build": {"env": {"J": "{jobs}"}}}, "names {jobs} and the slot has no jobs"),
                 ({"build": {"size": 2}}, "slots.build has size; it takes count, until, jobs, env"),
                 ({"mac": {"count": 2}}, "slots.mac is no slot a queue names: the slots are build, wsl")]
        for slots, message in cases:
            with self.subTest(message):
                with self.assertRaisesRegex(turn.TurnError, message):
                    turn.load(self.lanes({"queues": QUEUES, "slots": slots}), None)
        with self.assertRaisesRegex(turn.TurnError, "queues.linux.slot is a slot name"):
            turn.load(self.lanes({"queues": QUEUES | {"linux": {"test": ["t"], "slot": "W S L"}}}), None)

    def test_the_preland_rebuild_takes_the_slot_its_section_names(self):
        self.assertEqual(preland.config({"build": ["b"], "slot": "wsl"}).slot, "wsl")
        self.assertIsNone(preland.config({"build": ["b"]}).slot)
        with self.assertRaisesRegex(preland.PrecheckError, "preland.slot is the name of the build slot"):
            preland.config({"build": ["b"], "slot": 2})


class RoutedTurn(SlotCase, ProjectCase):
    def setUp(self):
        ProjectCase.setUp(self)
        self.root = self.dir / "state-dir"
        self.root.mkdir()
        self.said = []
        self.write_lanes(LANES | {"turn": {"queues": QUEUES}, "status": {"verify_dir": str(self.root)}})
        self.proj = _Proj(self.dir)
        self.ran, self.scoped = [], []

    def serve(self, found=None, extra=("--changed",), env=None, rc=0, ready=0, sleep=None, sync=0):
        _, plan = turn.load(self.proj, None)
        slot = self.slot(plan.rule, "/w/job", sleep=sleep)
        q = test_lock.Queue(self.root, "verify", slot.q.me, is_alive=slot.q.is_alive, sleep=slot.q.sleep, table=lambda: None)

        def run_process(argv, cwd, env):
            self.ran.append(argv)
            return (ready if argv[0] == "wsl" else sync), "out\nlast line"

        def popen(argv, cwd, env):
            self.ran.append(argv)
            self.held = sorted(p.name for p in self.root.glob("*.lock"))
            return Child(rc, [], self.root / "build-wsl.lock")

        def scope(argv, top, paths):
            self.scoped.append((argv, paths))
            return {"plan": "areas", "cross": "no", "regex": "^(BridgeTest)\\."} if found is None else found

        with mock.patch("agent_tools.turn_route.turn.main_tree", return_value="/w/main"), \
                mock.patch("agent_tools.turn_route.tempfile.gettempdir", return_value=str(self.dir)):
            run = turn_route.serve(self.proj, q, plan, "split", list(extra), "/w/job", "dispatch/x",
                                   {turn_route.ENV: "1"} if env is None else env, slot, self.said.append, popen,
                                   run_process, lambda top, base: ["app/a.cpp"], scope)
        return run, slot

    def test_a_scoped_run_is_served_by_the_second_slot_while_the_queues_own_is_held(self):
        self.place(winpid=LIVE)
        run, slot = self.serve(sleep=waited)
        log = self.dir / "gate-job.log"
        self.assertEqual(self.scoped, [(["scope"], ["app/a.cpp"])])
        self.assertEqual(self.ran[:2], [["wsl", "-lc", "true"], ["sync", "job"]])
        self.assertEqual(self.ran[2][:2], ["wsl", "-lc"])
        self.assertEqual(self.ran[2][2], f"cd \"$HOME/src/job\" && ( build -j 3 && ctest -R '^(BridgeTest)\\.' ) > "
                                         f"{shlex.quote(turn_route.mutate_changed.wsl_path(log))} 2>&1")
        self.assertEqual(self.held, ["build-wsl.lock", "build.lock", "linux.lock"])
        self.assertEqual((run.mode, run.rc, run.steps[0]), ("split", 0, "routed to the wsl build lock: ctest -R '^(BridgeTest)\\.'"))
        self.assertEqual((slot.q.held, list(self.root.glob("*.queue/*")), sorted(p.name for p in self.root.glob("*.lock"))),
                         (None, [], ["build.lock"]))
        self.assertRegex(self.said[-1], r"^turn: passed on the wsl build lock: ctest -R '\^\(BridgeTest\)\\\.'; log ")

    def test_a_failed_routed_run_fails_the_turn_with_the_log_tail_and_a_failed_copy_runs_nothing(self):
        self.place(winpid=LIVE)
        (self.dir / "gate-job.log").write_text("compiling\nFAILED: app/a.o\n", encoding="utf-8")
        run, _ = self.serve(rc=1, sleep=waited)
        self.assertEqual(run.rc, 1)
        self.assertRegex(self.said[-1], r"^turn: the linux run failed, exit 1; log \S+gate-job\.log\ncompiling\nFAILED: app/a\.o$")
        self.ran.clear()
        run, _ = self.serve(sync=3, sleep=waited)
        self.assertEqual((run.rc, len(self.ran)), (3, 2))
        self.assertIn("the copy to the linux tree failed: out | last line", self.said[-1])

    def test_with_its_own_slot_free_the_run_is_the_queues_own_and_the_second_queue_is_never_asked(self):
        run, slot = self.serve()
        self.assertEqual((run, slot.q.held, self.scoped, self.ran, self.said), (None, None, [], [], []))

    def test_a_run_whose_own_slot_frees_first_holds_that_place_for_the_queues_own_steps(self):
        held = self.place(winpid=LIVE)
        self.place("build-wsl.lock", tree="/w/linux", winpid=LIVE)
        run, slot = self.serve(sleep=lambda _: shutil.rmtree(held))
        self.assertIsNone(run)
        self.assertEqual((slot.q.held.name, list(self.root.glob("*.queue/*")), self.ran), ("build.lock", [], [["wsl", "-lc", "true"]]))
        with slot.held(False, "b", self.said.append):
            self.assertEqual(slot.q.held.name, "build.lock")
        self.assertFalse((self.root / "build.lock").exists())

    def test_a_run_the_second_slot_may_not_serve_stays_in_its_own_line_and_says_why(self):
        cases = [({"plan": "full"}, "plan full is not one the linux queue serves"),
                 ({"plan": "areas", "cross": "yes", "regex": "^A"}, "the change takes the cross steps"),
                 ({"plan": "areas", "cross": "no", "regex": "^(CliLogTest)\\."}, "its tests include Cli, which the linux queue never serves"),
                 ({"plan": "areas", "cross": "no"}, "plan areas names no test"),
                 ({}, "plan unknown is not one")]
        self.place(winpid=LIVE)
        for found, why in cases:
            with self.subTest(why):
                self.said.clear()
                run, slot = self.serve(found)
                self.assertEqual((run, slot.q.held, self.ran), (None, None, []))
                self.assertIn(f"turn: this run stays on the build lock: {why}", self.said[0])
        self.assertEqual(turn_route.served(turn_route.parse(ROUTE, "verify"), {"plan": "qml"}), ("^QmlTest\\.", ""))
        self.assertEqual(turn_route.served(turn_route.parse(ROUTE, "verify"), None), ("", "the scope command failed"))
        run, _ = self.serve(ready=1)
        self.assertIsNone(run)
        self.assertIn("the linux queue is not ready (out | last line)", self.said[-1])

    def test_a_second_slot_that_counts_in_the_queues_own_never_serves_the_run(self):
        self.write_lanes(LANES | {"turn": {"queues": QUEUES, "slots": {"wsl": {"counts_in": "build"}}},
                                  "status": {"verify_dir": str(self.root)}})
        self.place(winpid=LIVE)
        run, slot = self.serve(sleep=waited)
        self.assertEqual((run, slot.q.held, self.ran), (None, None, []))
        self.assertIn("turn: this run stays on the build lock: the wsl build lock counts in it", self.said[-1])

    def test_only_an_opted_in_run_with_exactly_the_routes_arguments_is_routed(self):
        self.place(winpid=LIVE)
        for label, kwargs in (("not opted in", {"env": {}}), ("opted out", {"env": {turn_route.ENV: "0"}}),
                              ("other arguments", {"extra": ("--changed", "--no-devices")})):
            with self.subTest(label):
                self.assertEqual((self.serve(**kwargs)[0], self.scoped, self.ran, self.said), (None, [], [], []))

    def test_a_job_opts_in_unless_its_dispatcher_was_told_otherwise(self):
        cfg = make_config(self.dir)
        files = mock.Mock(deny=self.dir / "deny.json")
        self.assertEqual(dispatch_job.env(cfg, "dispatch1", files, {})[turn_route.ENV], "1")
        self.assertEqual(dispatch_job.env(cfg, "dispatch1", files, {turn_route.ENV: "0"})[turn_route.ENV], "0")

    def test_a_route_that_cannot_be_used_is_refused_with_the_fix(self):
        cases = [({k: v for k, v in ROUTE.items() if k != "scope"}, "route lacks scope"),
                 (ROUTE | {"when": 1}, "route has when; it takes"),
                 (ROUTE | {"plans": {}}, "route.plans is an object"),
                 (ROUTE | {"never": "("}, "route.never is a bad regex"),
                 (ROUTE | {"run": "x {where}"}, r"route names \{where\}"),
                 (ROUTE | {"queue": "verify"}, "route.queue is another queue"),
                 (ROUTE | {"jobs": 0}, "route.jobs is a whole number")]
        for section, message in cases:
            with self.subTest(message):
                with self.assertRaisesRegex(turn.TurnError, message):
                    turn_route.parse(section, "verify")


if __name__ == "__main__":
    unittest.main()
