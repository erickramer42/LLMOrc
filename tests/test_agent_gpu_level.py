"""agent_tools gpu_level: the two load levels of build slots and test places, picked by whether a GPU run is on (an Ollama model loaded or a live run marker), read at each ask; fakes for Ollama, processes and time."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import build_lock, build_slots, gpu_level, test_lock, test_places  # noqa: E402
from tasks import dispatch_gate  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402
from tests.test_agent_build_lock import Waited  # noqa: E402
from tests.test_agent_build_slots import SlotCase, waited  # noqa: E402
from tests.test_agent_test_places import TWO, A, B, C, D, PlacesCase  # noqa: E402
from tests.test_agent_turn import DEAD, LIVE  # noqa: E402

IDLE = gpu_level.Level(True, "no GPU run")
BUSY = gpu_level.Level(False, "GPU run on: ollama qwen3:14b 11 GB loaded")
LEVELED = build_slots.Rule("build", 2, idle_count=3)
POOLED = build_slots.Rule("wsl", counts_in="build")


def unread():
    raise gpu_level.GpuUnread("`ollama ps` exited 1: boom")


def never():
    raise AssertionError("the GPU was read for a slot or queue without gpu_idle")


class Folder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.where = Path(tmp.name) / gpu_level.FOLDER
        self.asked = []

    def model(self, name=""):
        def read():
            self.asked.append(1)
            return name
        return read

    def level(self, read=None, clock=time.time, **procs):
        return gpu_level.level(self.where, clock, read or self.model(), **procs)

    def marker(self, text, name="1-x.run"):
        self.where.mkdir(parents=True, exist_ok=True)
        (self.where / name).write_text(text, encoding="utf-8")


class ReadsTheGpu(Folder):
    def test_no_model_and_no_marker_is_the_gpu_idle_level_and_a_loaded_model_is_a_run(self):
        self.assertEqual(self.level(), IDLE)
        self.assertEqual(self.level(self.model("ollama qwen3:14b 11 GB")), BUSY)
        self.assertEqual((IDLE.text(), BUSY.name), ("gpu_idle level: no GPU run", "plain"))

    def test_a_gpu_that_cannot_be_read_counts_as_a_run(self):
        got = self.level(unread)
        self.assertEqual((got.idle, got.why), (False, "the GPU state cannot be read, so it counts as a run: "
                                                      "`ollama ps` exited 1: boom"))
        self.where.parent.joinpath("file").write_text("x", encoding="utf-8")
        self.where = self.where.parent / "file"
        self.assertFalse(self.level().idle, "a marker folder that cannot be listed read as no run")

    def test_a_live_marker_is_a_run_with_no_model_loaded_and_ollama_is_not_asked(self):
        with gpu_level.hold("m-81 gpu arm", self.where) as path:
            self.assertTrue(path.is_file())
            got = self.level()
            self.assertEqual((got.idle, got.why, self.asked), (False, f"GPU run on: m-81 gpu arm (pid {os.getpid()})", []))
        self.assertEqual((list(self.where.iterdir()), self.level()), ([], IDLE))

    def test_the_marker_goes_when_the_block_fails(self):
        with self.assertRaises(ValueError), gpu_level.hold("run", self.where):
            raise ValueError
        self.assertEqual(list(self.where.iterdir()), [])

    def test_a_dead_owners_marker_counts_for_nothing_and_the_next_hold_removes_it(self):
        procs = {"is_alive": lambda pid: pid != DEAD, "start_of": lambda pid: 5}
        self.marker(f"{DEAD} 5\nkilled run\n")
        self.assertEqual(self.level(**procs), IDLE)
        self.marker(f"{LIVE} 4\nold run\n", "2-x.run")
        self.assertEqual(self.level(**procs), IDLE, "a pid another process holds now counted as the run")
        self.marker(f"{LIVE} 5\nlive run\n", "3-x.run")
        self.assertEqual(self.level(**procs).why, f"GPU run on: live run (pid {LIVE})")
        with gpu_level.hold("next", self.where, pid=LIVE, **procs):
            self.assertEqual(sorted(p.name for p in self.where.iterdir())[:1], ["3-x.run"])
            self.assertEqual(len(list(self.where.iterdir())), 2)

    def test_a_marker_that_names_no_pid_counts_as_a_run(self):
        self.marker("garbage\n")
        self.assertRegex(self.level().why, r"cannot be read, so it counts as a run: the run marker 1-x\.run names no pid$")

    def test_ollama_is_asked_once_in_the_cache_time_and_again_after(self):
        now = [1000.0]
        read = self.model()
        for _ in range(3):
            self.level(read, lambda: now[0])
        now[0] += gpu_level.CACHE_S
        self.level(read, lambda: now[0])
        self.assertEqual(len(self.asked), 2)
        calls = []

        def failing():
            calls.append(1)
            raise gpu_level.GpuUnread("x")
        self.assertEqual([self.level(failing, lambda: now[0]).idle for _ in range(2)], [False, False])
        self.assertEqual(len(calls), 1)

    def test_the_marker_folder_is_the_machines_temp_folder(self):
        self.assertEqual(gpu_level.folder(), Path(tempfile.gettempdir()) / "gpu-run")


class SlotLevels(SlotCase):
    def setUp(self):
        super().setUp()
        self.now = [IDLE]

    def gpu(self):
        return self.now[0]

    def builds(self, *trees, rule=LEVELED):
        found = []
        for tree in trees:
            slot = self.slot(rule, tree, gpu=self.gpu)
            slot.take(False, "c", self.said.append)
            found.append(slot)
        return found

    def waits(self, tree="/w/z", rule=LEVELED, **readers):
        slot = self.slot(rule, tree, sleep=waited, **({"gpu": self.gpu} | readers))
        with self.assertRaises(Waited):
            slot.take(False, "c", self.said.append)
        slot.drop()
        return "Waited"

    def places(self):
        return sorted(p.name for p in self.root.glob("build*.lock"))

    def test_three_builds_at_the_gpu_idle_level_and_two_at_the_plain_level(self):
        held = self.builds("/w/a", "/w/b", "/w/c")
        self.assertEqual((self.places(), self.waits()), (["build.2.lock", "build.3.lock", "build.lock"], "Waited"))
        self.assertRegex(self.said[0], r"^turn: waiting for the build lock, 3 at once, gpu_idle level: no GPU run \(1 in "
                                       r"line, held by ")
        held[2].drop()
        self.now[0] = BUSY
        self.assertEqual(self.waits(), "Waited")
        self.assertRegex(self.said[-1], r"^turn: waiting for the build lock, 2 at once, plain level: GPU run on: ollama "
                                        r"qwen3:14b 11 GB loaded \(1 in line, ")

    def test_the_switch_both_ways_while_builds_hold_stops_only_new_builds(self):
        held = self.builds("/w/a", "/w/b", "/w/c")
        self.now[0] = BUSY
        self.assertEqual(self.waits(), "Waited")
        self.assertEqual(len(self.places()), 3, "a running build was stopped at the switch")
        held[0].drop()
        self.assertEqual(self.waits(), "Waited", "a build took a place past the plain count of 2")
        held[1].drop()
        self.builds("/w/d")
        self.now[0] = IDLE
        self.builds("/w/e")
        self.assertEqual(len(self.places()), 3)
        self.now[0] = BUSY
        self.assertEqual(self.waits(), "Waited")

    def test_an_unreadable_gpu_keeps_the_plain_level(self):
        self.now[0] = gpu_level.level(self.root / "none", read=unread)
        self.builds("/w/a", "/w/b")
        self.assertEqual(self.waits(), "Waited")

    def test_the_memory_floor_holds_at_the_gpu_idle_level(self):
        self.builds("/w/a", "/w/b")
        now = [time.time()]

        def sleep(seconds):
            now[0] += seconds

        slot = self.slot(LEVELED, "/w/c", sleep=sleep, clock=lambda: now[0], floor=6.0, free_gb=lambda: 2.0,
                         biggest=lambda: "x", max_wait_s=30.0, gpu=self.gpu)
        with self.assertRaises(build_lock.LowMemory):
            slot.take(False, "c", self.said.append)

    def test_a_slot_that_counts_in_a_pool_takes_the_pools_count_at_its_level(self):
        self.builds("/w/a", "/w/b")

        def pooled(tree, sleep=None):
            tests = test_lock.Queue(self.root, "verify", test_lock.Who(LIVE, LIVE, tree, 3600.0),
                                    is_alive=lambda pid: pid != DEAD, sleep=sleep or self.fail_sleep, table=lambda: None)
            return build_lock.BuildLock.of(tests, 0.0, {}, POOLED, LEVELED, gpu=self.gpu)

        self.now[0] = BUSY
        late = pooled("/w/l", waited)
        with self.assertRaises(Waited):
            late.take(False, "c", self.said.append)
        late.drop()
        self.assertEqual(self.places(), ["build.2.lock", "build.lock"])
        self.now[0] = IDLE
        won = pooled("/w/l")
        won.take(False, "c", self.said.append)
        self.assertEqual((won.pool.q.held.name, won.q.held.name), ("build.3.lock", "build-wsl.lock"))

    def test_without_the_setting_the_gpu_is_never_read_and_every_text_is_as_before(self):
        plain = build_slots.parse({"build": {"count": 2}}, {})["build"]
        self.assertEqual((plain, plain.leveled), (build_slots.Rule("build", 2), False))
        self.assertEqual((plain.note(0.0), plain.note(0.0, IDLE), plain.room(0.0, True)), ("2 at once", "2 at once", 2))
        held = [self.slot(plain, tree, gpu=never) for tree in ("/w/a", "/w/b")]
        for slot in held:
            slot.take(False, "c", self.said.append)
        self.assertEqual(self.waits(rule=plain, gpu=never), "Waited")
        self.assertRegex(self.said[0], r"^turn: waiting for the build lock, 2 at once \(1 in line, held by ")

    def test_the_status_line_names_the_level_in_force_and_why(self):
        cfg, rules = make_config(self.root), {"build": LEVELED, "wsl": POOLED}

        def line(level):
            with mock.patch("tasks.dispatch_gate.lane_status.verify_dir", return_value=self.root), \
                    mock.patch("tasks.dispatch_gate.turn.slot_rules", return_value=rules):
                return dispatch_gate.slots_line(cfg, object(), time.time(), gpu=lambda: level)

        self.assertEqual(line(IDLE), "build slots: build: free (3 at once, gpu_idle level: no GPU run); wsl: free")
        self.assertEqual(line(BUSY), "build slots: build: free (2 at once, plain level: GPU run on: ollama qwen3:14b "
                                     "11 GB loaded); wsl: free")
        with mock.patch("tasks.dispatch_gate.lane_status.verify_dir", return_value=self.root), \
                mock.patch("tasks.dispatch_gate.turn.slot_rules", return_value={"build": build_slots.Rule()}):
            self.assertEqual(dispatch_gate.slots_line(cfg, object(), time.time(), gpu=never), "")

    def test_a_slot_rule_reads_gpu_idle_and_refuses_one_it_cannot_use(self):
        self.assertEqual(build_slots.parse({"build": {"count": 2, "gpu_idle": {"count": 3}}}, {})["build"], LEVELED)
        for value in ({}, {"count": 0}, {"count": True}, {"count": 3, "min_idle_pct": 40}, 3):
            with self.subTest(value=value), self.assertRaisesRegex(build_slots.SlotError,
                                                                   r"^turn\.slots\.build\.gpu_idle is an object with count"):
                build_slots.parse({"build": {"gpu_idle": value}}, {})
        ssh = {"kind": "ssh", "host_env": "H", "fallback": "build", "src": "s", "gpu_idle": {"count": 2}}
        with self.assertRaisesRegex(build_slots.SlotError, r"remote\.gpu_idle is not for an ssh slot"):
            build_slots.parse({"remote": ssh}, {})


class PlaceLevels(PlacesCase):
    def setUp(self):
        super().setUp()
        self.now = [IDLE]
        self.setting(TWO | {"gpu_idle": {"count": 3, "min_idle_pct": 20}})

    def line(self, pid, *args, **kwargs):
        q = super().line(pid, *args, **kwargs)
        q.seed.gpu = q.gate.gpu = lambda: self.now[0]
        return q

    def test_three_places_at_the_gpu_idle_level_and_two_at_the_plain_level(self):
        self.assertEqual([self.asks(pid)[1] for pid in (A, B, C)], [True, True, True])
        d, fourth = self.asks(D)
        self.assertFalse(fourth)
        self.assertIn("test places at the gpu_idle level: no GPU run", d.waiting_text(False))

    def test_a_run_command_waiting_names_no_level_it_gets_no_place_from(self):
        self.asks(A)
        solo, took = self.asks(B, mode="run")
        self.assertEqual((took, solo.gate.tmp, solo.room()), (False, None, 1))
        self.assertIsNotNone(solo.gate.level)
        self.assertNotIn("test places at the", solo.waiting_text(False))

    def test_the_switch_both_ways_while_runs_hold_stops_only_new_runs(self):
        held = [self.asks(pid)[0] for pid in (A, B, C)]
        self.now[0] = BUSY
        d, took = self.asks(D)
        self.assertEqual((took, len(self.held())), (False, 3))
        self.assertIn("test places at the plain level: GPU run on: ollama", d.waiting_text(False))
        held[0].release()
        self.assertFalse(d.attempt(False), "a run took a place past the plain count of 2")
        held[1].release()
        self.assertTrue(d.attempt(False))
        self.now[0] = IDLE
        self.assertTrue(self.asks(A + 10)[1])

    def test_the_gpu_idle_floor_replaces_the_plain_one_only_while_no_gpu_run_is_on(self):
        self.idle[0] = 30.0
        self.asks(A)
        self.now[0] = BUSY
        b, took = self.asks(B)
        self.assertEqual((took, b.gate.why), (False, "no further test place: CPU 30% idle, 40 needed"))
        self.now[0] = IDLE
        b.gate.seen = [None, None]
        self.assertTrue(b.attempt(False))

    def test_an_unreadable_gpu_keeps_the_plain_level(self):
        self.now[0] = gpu_level.level(self.side / "none", read=unread)
        self.assertEqual([self.asks(pid)[1] for pid in (A, B, C)], [True, True, False])

    def test_without_the_setting_the_gpu_is_never_read(self):
        self.setting(TWO)
        self.now = None
        got = [self.line(pid) for pid in (A, B, C)]
        for q in got:
            q.seed.gpu = q.gate.gpu = never
            q.enter(False)
        self.assertEqual([q.attempt(False) for q in got], [True, True, False])
        self.assertNotIn("level", got[2].waiting_text(False))
        self.assertEqual(test_places.parse(TWO, "verify"), test_places.Rule(2, 40.0, {}, True, 0.0, ()))

    def test_the_setting_is_checked(self):
        at = r"^turn\.queues\.verify\.tests\.gpu_idle"
        for value, message in (({}, at + " is an object with min_idle_pct and/or count"),
                               ({"settle_s": 1}, at + " is an object"), ({"count": 0}, at + r"\.count is a whole number"),
                               ({"min_idle_pct": 101}, at + r"\.min_idle_pct is a number from 0 to 100")):
            with self.subTest(value=value), self.assertRaisesRegex(test_places.PlacesError, message):
                test_places.parse(TWO | {"gpu_idle": value}, "verify")
        routed = {"verify": {"tests": {"gpu_idle": {"count": 2}}}, "other": {"route": {"queue": "verify"}}}
        with self.assertRaisesRegex(test_places.PlacesError, r"verify\.tests\.gpu_idle\.count is 1 on a queue"):
            test_places.rule_of(routed, "verify")


class HavneProfile(unittest.TestCase):
    def test_havne_builds_three_at_once_and_three_while_no_gpu_run_is_on_and_its_test_floor_waits(self):
        section = json.loads((REPO_ROOT / "profiles" / "havne" / "lanes.json").read_text(encoding="utf-8"))["turn"]
        rule = build_slots.parse(section["slots"], section["queues"])["build"]
        tests = section["queues"]["verify"]["tests"]
        self.assertEqual((rule.count, rule.idle_count, tests["min_idle_pct"], "gpu_idle" in tests), (3, 3, 25, False))


if __name__ == "__main__":
    unittest.main()
