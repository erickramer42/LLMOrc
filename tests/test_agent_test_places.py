"""agent_tools test_places: a test line's opt-in places past the first, each behind a CPU idle floor and a settle time, and each test turn's own temp folder; fakes for time, CPU and processes, no process started."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import agent_tools  # noqa: E402
from agent_tools import build_lock, lane_status, test_lock, test_places, turn, turn_locks  # noqa: E402
from tests.test_agent_turn import DEAD, LIVE, Child, LockCase, alive  # noqa: E402

A, B, C, D = LIVE + 1, LIVE + 2, LIVE + 3, LIVE + 4
TWO = {"count": 2, "min_idle_pct": 40, "settle_s": 0}
THREE = TWO | {"count": 3}
BOTH = ["verify.2.lock", "verify.lock"]


class PlacesCase(LockCase):
    def setUp(self):
        super().setUp()
        side = tempfile.TemporaryDirectory()
        self.addCleanup(side.cleanup)
        self.side = Path(side.name)
        self.lanes, self.tmp = self.side / "lanes.json", self.side / "t"
        self.idle, self.asked = [90.0], []
        self.setting(TWO)

    def setting(self, tests, queue="verify", more=None):
        entry = {"test": ["t"]} | ({} if tests is None else {"tests": tests})
        self.lanes.write_text(json.dumps({"turn": {"queues": {queue: entry} | (more or {})}}), encoding="utf-8")
        test_places._cache.clear()

    def read_idle(self, **given):
        self.asked.append(given or 1)
        return self.idle[0]

    def line(self, pid, mode="tests", sleep=None, name="verify", clock=time.time) -> test_lock.Queue:
        me = test_lock.Who(pid, pid, f"/w/{pid - LIVE}", 3600.0)
        q = test_lock.Queue(self.root, name, me, is_alive=alive, sleep=sleep or self.fail_sleep, windows=False,
                            table=lambda: None, start_of=lambda pid: None, clock=clock)
        q.seed = test_places.Gate(self.lanes, name, clock, self.read_idle, base=self.tmp)
        q.gate = q.seed.armed(name, mode, pid)
        q.room = q.gate.room
        self.addCleanup(q.release)
        return q

    def asks(self, pid, mode="tests", **given) -> tuple:
        q = self.line(pid, mode, **given)
        q.enter(False)
        return q, q.attempt(False)

    def held(self) -> list:
        return sorted(p.name for p in self.root.iterdir() if p.name.endswith(".lock"))


class SecondPlaceTests(PlacesCase):
    def test_two_runs_hold_the_line_at_most_and_a_third_waits(self):
        (a, first), (b, second), (c, third) = self.asks(A), self.asks(B), self.asks(C)
        self.assertEqual((first, second, third, b.held.name), (True, True, False, "verify.2.lock"))
        self.assertEqual(self.held(), BOTH)
        self.assertEqual(c.free_places(), 0)
        a.release()
        self.assertTrue(c.attempt(False))
        self.assertEqual((self.held(), c.held.name), (BOTH, "verify.lock"))

    def test_no_second_place_while_the_cpu_is_busy_or_cannot_be_read_and_the_first_needs_no_reading(self):
        a, first = self.asks(A)
        self.assertEqual((first, self.asked), (True, []))
        clock = [time.time() + 1]
        b = self.line(B, clock=lambda: clock[0])
        b.enter(False)
        for idle, want, why in ((20.0, False, "no further test place: CPU 20% idle, 40 needed"),
                                (None, False, "no further test place: the CPU idle share cannot be read"),
                                (39.9, False, "no further test place: CPU 40% idle, 40 needed"), (40.0, True, "")):
            with self.subTest(idle=idle):
                self.idle[0] = idle
                clock[0] += test_places.FRESH_S
                self.assertEqual((b.ready(False), b.attempt(False), b.gate.why), (want, want, why))
                self.assertEqual(self.held(), BOTH if want else ["verify.lock"])
        self.assertTrue(a.owns(a.held))

    def test_the_line_keeps_its_order_and_a_priority_run_goes_first(self):
        a, _ = self.asks(A)
        self.idle[0] = 10.0
        (b, second), (c, third) = self.asks(B), self.asks(C)
        self.assertEqual((second, third), (False, False))
        self.idle[0] = 90.0
        b.gate.seen = c.gate.seen = [None, None]
        self.assertFalse(c.attempt(False), "the run behind took the second place ahead of the first in line")
        d = self.line(D)
        d.enter(True)
        self.assertFalse(b.attempt(False), "a plain run took the place ahead of a priority run")
        self.assertTrue(d.attempt(True))
        a.release()
        self.assertFalse(c.attempt(False))
        self.assertTrue(b.attempt(False))
        self.assertEqual(test_lock.file_text(self.root / "verify.lock" / "tree"), "/w/2")

    def test_a_reading_is_kept_for_a_poll_and_taken_again_after(self):
        clock = [time.time() + 1]
        self.asks(A)
        b = self.line(B, clock=lambda: clock[0])
        b.enter(False)
        self.idle[0] = 10.0
        self.assertEqual((b.ready(False), b.attempt(False), len(self.asked)), (False, False, 1))
        clock[0] += test_places.FRESH_S
        self.idle[0] = 90.0
        self.assertEqual((b.attempt(False), len(self.asked)), (True, 2))

    def test_a_stale_second_holder_is_cleared_and_the_first_is_not_freed(self):
        for idle, want in ((90.0, BOTH), (10.0, ["verify.lock"])):
            with self.subTest(idle=idle):
                a, _ = self.asks(A)
                stale = self.holder("verify.2.lock", winpid=DEAD)
                (stale / "tmp").write_text("x\n", encoding="utf-8")
                self.idle[0] = idle
                b, took = self.asks(B)
                self.assertEqual((took, self.held()), (idle == 90.0, want))
                self.assertEqual(test_lock.file_text(self.root / "verify.lock" / "nonce"), a.nonce)
                self.assertTrue(a.owns(a.held))
                self.assertEqual(test_lock.file_text(stale / "winpid"), str(B) if took else "")
                a.release()
                b.release()

    def test_a_count_lowered_while_two_run_stops_new_second_places_and_touches_neither(self):
        (a, _), (b, _) = self.asks(A), self.asks(B)
        self.setting({"count": 1})
        self.assertEqual((a.owns(a.held), b.owns(b.held)), (True, True))
        c, took = self.asks(C)
        self.assertFalse(took)
        a.release()
        self.assertFalse(c.attempt(False), "a run joined the second holder after the count went back to 1")
        self.assertTrue(b.owns(b.held))
        b.release()
        self.assertTrue(c.attempt(False))
        self.assertEqual(self.held(), ["verify.lock"])
        d, took = self.asks(D)
        self.assertFalse(took)
        self.setting(TWO)
        self.assertTrue(d.attempt(False), "a count raised in lanes.json did not hold at the next ask")

    def test_a_setting_that_cannot_be_read_means_one_place(self):
        self.asks(A)
        for text in ("{", json.dumps({"turn": {"queues": {"verify": {"test": ["t"], "tests": {"count": 0}}}}})):
            self.lanes.write_text(text, encoding="utf-8")
            test_places._cache.clear()
            self.assertFalse(self.asks(B)[1], text)
        self.lanes.unlink()
        self.assertFalse(self.asks(C)[1])

    def test_without_the_setting_the_line_and_its_files_are_as_before(self):
        self.setting(None)
        self.idle[0] = 100.0
        a, first = self.asks(A)
        plain = test_lock.Queue(self.root / "plain", "verify", a.me, is_alive=alive, sleep=self.fail_sleep,
                                windows=False, table=lambda: None, start_of=lambda pid: None)
        plain.take_lock(False, "", self.said.append)
        self.addCleanup(plain.release)
        names = sorted(p.name for p in plain.held.iterdir())
        self.assertEqual(sorted(p.name for p in a.held.iterdir()), names)
        self.assertEqual(names, ["nonce", "pid", "place", "tree", "turnpid", "winpid"])
        b, second = self.asks(B)
        self.assertEqual((first, second, self.asked, self.held()), (True, False, [], ["verify.lock"]))
        self.assertEqual(b.waiting_text(False), "1 in line, held by /w/1")
        self.assertIsNone(a.gate.tmp)


class MorePlacesTests(PlacesCase):
    def at(self, q: test_lock.Queue, when: float) -> None:
        os.utime(q.held / "tmp", (when, when))

    def test_three_runs_hold_a_line_of_three_each_past_the_first_on_a_reading_of_its_own(self):
        self.setting(THREE)
        took = [self.asks(pid) for pid in (A, B, C, D)]
        self.assertEqual(([t for _, t in took], len(self.asked)), ([True, True, True, False], 2))
        self.assertEqual(self.held(), ["verify.2.lock", "verify.3.lock", "verify.lock"])
        took[1][0].release()
        self.idle[0] = 10.0
        d = took[3][0]
        d.gate.seen = [None, None]
        self.assertEqual((d.attempt(False), d.gate.why), (False, "no further test place: CPU 10% idle, 40 needed"))
        self.idle[0] = 90.0
        d.gate.seen = [None, None]
        self.assertEqual((d.attempt(False), d.held.name), (True, "verify.2.lock"))

    def test_one_reading_never_admits_two_runs_the_next_waits_out_the_settle_time_and_reads_again(self):
        self.setting(THREE | {"settle_s": 20})
        clock = [time.time() + 100]
        a, _ = self.asks(A, clock=lambda: clock[0])
        self.at(a, clock[0])
        b = self.line(B, clock=lambda: clock[0])
        c = self.line(C, clock=lambda: clock[0])
        b.enter(False)
        c.enter(False)
        clock[0] += 5
        self.assertEqual((b.attempt(False), self.asked), (False, []))
        self.assertEqual(b.gate.why, "no further test place for 15 s: a test run just took its place")
        clock[0] += 15
        self.assertEqual((b.attempt(False), len(self.asked)), (True, 1))
        self.at(b, clock[0])
        c.gate.seen = list(b.gate.seen)
        self.assertEqual((c.ready(False), c.attempt(False), len(self.asked)), (False, False, 1))
        clock[0] += 20
        self.idle[0] = 10.0
        self.assertEqual((c.attempt(False), len(self.asked)), (False, 2))
        clock[0] += test_places.FRESH_S
        self.idle[0] = 90.0
        self.assertEqual((c.attempt(False), len(self.asked), c.held.name), (True, 3, "verify.3.lock"))

    def test_a_floor_changed_in_lanes_json_holds_at_the_next_ask(self):
        self.asks(A)
        self.idle[0] = 30.0
        b, took = self.asks(B)
        self.assertFalse(took)
        self.setting(TWO | {"min_idle_pct": 25})
        self.assertTrue(b.attempt(False))

    def test_an_ignore_list_set_in_lanes_json_is_read_at_the_next_ask_and_named_in_the_refusal(self):
        self.asks(A)
        self.idle[0] = 30.0
        b, took = self.asks(B)
        self.assertEqual((took, b.gate.why, self.asked), (False, "no further test place: CPU 30% idle, 40 needed", [1]))
        self.setting(TWO | {"ignore": ["llama-server", "ollama"]})
        self.assertFalse(b.attempt(False))
        self.assertEqual(b.gate.why, "no further test place: CPU 30% idle with llama-server, ollama left out, 40 needed")
        self.assertEqual(self.asked, [1, {"ignore": ("llama-server", "ollama")}])
        self.setting(TWO)
        self.assertFalse(b.attempt(False))
        self.assertEqual((b.gate.why, self.asked[-1]), ("no further test place: CPU 30% idle, 40 needed", 1))
        self.setting(TWO | {"ignore": ["llama-server"]})
        self.idle[0] = 45.0
        self.assertTrue(b.attempt(False))


class AloneTests(PlacesCase):
    def test_a_run_command_takes_the_line_alone_both_ways(self):
        a, first = self.asks(A, "run")
        self.assertEqual((first, (a.held / "tmp").exists()), (True, False))
        b, second = self.asks(B)
        self.assertEqual((second, b.gate.why), (False, "no further test place beside a run without a temp folder of its own"))
        a.release()
        self.assertTrue(b.attempt(False))
        self.assertFalse(self.asks(C, "run")[1], "a --run command took a place beside a test run")

    def test_no_second_place_beside_a_shell_scripts_lock_and_the_first_place_is_the_one_it_knows(self):
        self.holder("verify.lock", pid=A)
        early, took = self.asks(D)
        self.assertFalse(took)
        early.release()
        shutil.rmtree(self.root / "verify.lock")
        (b, _), (c, _) = self.asks(B), self.asks(C)
        self.assertEqual((b.held.name, c.held.name), ("verify.lock", "verify.2.lock"))
        b.release()
        self.assertEqual(self.asks(D)[0].held.name, "verify.lock")

    def test_a_queue_without_the_setting_stays_one_at_a_time_beside_one_that_has_it(self):
        self.setting(TWO, more={"linux": {"test": ["t"]}})
        self.assertEqual([self.asks(pid)[1] for pid in (A, B)], [True, True])
        self.assertEqual([self.asks(pid, name="linux")[1] for pid in (C, D)], [True, False])
        self.assertEqual(self.held(), ["linux.lock", "verify.2.lock", "verify.lock"])

    def test_more_than_one_place_is_refused_on_a_queue_that_takes_routed_runs(self):
        queues = {"verify": {"test": ["t"], "route": {"queue": "linux"}}, "linux": {"test": ["t"], "tests": TWO}}
        with self.assertRaisesRegex(test_places.PlacesError, r"turn\.queues\.linux\.tests\.count is 1 on a queue that "
                                                             r"turn\.queues\.verify\.route sends runs to"):
            test_places.rule_of(queues, "linux")
        queues["linux"]["tests"] = {"count": 1}
        self.assertTrue(test_places.rule_of(queues, "linux").on)
        self.setting(TWO, queue="linux", more={"verify": queues["verify"]})
        self.assertEqual([self.asks(pid, name="linux")[1] for pid in (A, B)], [True, False])


class LentTests(PlacesCase):
    def nested(self, holder: test_lock.Queue, pid: int, sleep) -> tuple:
        q = self.line(pid, sleep=sleep)
        env = {test_lock.MARKER: holder.marker}
        slot = build_lock.BuildLock.of(q, 0.0, env)
        return slot, test_lock.lent(env, slot.q)

    def test_a_nested_builds_give_back_frees_one_place_and_takes_that_place_again(self):
        (a, _), (b, _) = self.asks(A), self.asks(B)
        build = self.holder("build.lock", winpid=D)
        seen = []

        def sleep(_):
            seen.append((self.held(), test_lock.file_text(self.root / "verify.lock" / "nonce") == a.nonce))
            shutil.rmtree(build, ignore_errors=True)

        slot, outer = self.nested(b, C, sleep)
        self.assertEqual((outer.folder.name, outer.places()), ("verify.2.lock", 2))
        turn_locks.lend(slot, outer, False, "build", self.said.append)
        self.addCleanup(slot.drop)
        self.assertEqual(seen, [(["build.lock", "verify.lock"], True)])
        self.assertEqual(test_lock.file_text(self.root / "verify.2.lock" / "nonce"), b.nonce)
        self.assertEqual((b.owns(b.held), a.owns(a.held), b.lend_lost()), (True, True, False))
        self.assertEqual(test_lock.file_text(self.root / "verify.2.lock" / "tmp"), str(self.tmp / "tt" / str(B)))

    def test_a_lent_place_comes_back_to_its_own_folder_under_the_count_and_the_idle_floor(self):
        (a, _), (b, _) = self.asks(A), self.asks(B)
        steps = []

        def sleep(_):
            steps.append((self.held(), test_lock.file_text(self.root / "verify.2.lock" / "nonce") == b.nonce))
            if len(steps) == 1:
                c.release()
            elif len(steps) == 2:
                self.idle[0] = 90.0
                outer.gate.seen = [None, None]

        _, outer = self.nested(b, D, sleep)
        outer.give()
        c, took = self.asks(C)
        self.assertEqual((took, c.held.name), (True, "verify.2.lock"))
        self.idle[0] = 10.0
        outer.reclaim(self.said.append)
        outer.settle()
        self.assertEqual(steps, [(BOTH, False), (["verify.lock"], False)])
        self.assertEqual((b.owns(b.held), a.owns(a.held), self.held()), (True, True, BOTH))

    def test_a_lent_place_waits_out_the_other_holder_once_the_count_is_one(self):
        (a, _), (b, _) = self.asks(A), self.asks(B)
        polls = []

        def sleep(_):
            polls.append(self.held())
            a.release()

        _, outer = self.nested(b, D, sleep)
        outer.give()
        self.setting({"count": 1})
        outer.reclaim(self.said.append)
        outer.settle()
        self.assertEqual((polls, self.held(), b.owns(b.held)), ([["verify.lock"]], ["verify.2.lock"], True))


class TempTests(PlacesCase):
    def turned(self, pid, mode="tests", env=None, rc=0, during=None, extra=()):
        q = self.line(pid, mode)
        q.gate = q.room = None
        seen = {}

        def popen(argv, cwd, env):
            seen["env"] = dict(env)
            seen["there"] = Path(env.get("TEMP", "")).is_dir() if env.get("TEMP") else None
            seen["tmp"] = test_lock.file_text(q.held / "tmp")
            if during:
                during(env)
            return Child(rc, [], q.held)

        plan = turn.Plan("verify", {"test": ["t"]}, source=self.lanes)
        done = turn.turn(q, plan, mode, list(extra), ".", "f", env or {}, popen, self.said.append,
                         build=build_lock.BuildLock.of(q, 0.0, {}))
        return done, seen

    def test_a_test_turn_runs_in_a_temp_folder_of_its_own_that_is_gone_after_a_pass_a_failure_and_a_stop(self):
        own = self.tmp / "tt" / str(A)

        def stop(env):
            raise KeyboardInterrupt

        for name, rc, during in (("pass", 0, None), ("failure", 3, None), ("stop", 0, stop)):
            with self.subTest(name):
                try:
                    done, seen = self.turned(A, rc=rc, during=during)
                    self.assertEqual(done.rc, rc)
                    self.assertEqual({seen["env"][k] for k in test_places.TMP_VARS}, {str(own)})
                    self.assertEqual((seen["there"], seen["tmp"]), (True, str(own)))
                    self.assertEqual(seen["env"][agent_tools.MACHINE_TMP], tempfile.gettempdir())
                except KeyboardInterrupt:
                    self.assertEqual(name, "stop")
                self.assertEqual(sorted(p.name for p in (self.tmp / "tt").iterdir()), [])

    def test_the_env_map_fills_the_folder_and_the_state_folder_only_where_the_variable_is_unset(self):
        self.setting(TWO | {"env": {"APP_DIR": "{turn_tmp}/settings", "TURN_DIR": "{state}", "KEPT": "{turn_tmp}"}})
        _, seen = self.turned(A, env={"KEPT": "mine", "APP_DIR": "", agent_tools.MACHINE_TMP: "/outer"})
        own = (self.tmp / "tt" / str(A)).as_posix()
        got = {k: seen["env"][k] for k in ("APP_DIR", "TURN_DIR", "KEPT", agent_tools.MACHINE_TMP)}
        self.assertEqual(got, {"APP_DIR": f"{own}/settings", "TURN_DIR": self.root.as_posix(), "KEPT": "mine",
                               agent_tools.MACHINE_TMP: "/outer"})

    def test_without_the_setting_and_for_a_run_command_the_environment_is_as_before(self):
        for name, tests, mode, extra in (("no setting", None, "tests", ()), ("a --run command", TWO, "run", ("x",))):
            with self.subTest(name):
                self.setting(tests)
                _, seen = self.turned(A, mode, env={"TEMP": "/machine"}, extra=extra)
                self.assertEqual(set(seen["env"]) & {"TMP", "TMPDIR", agent_tools.MACHINE_TMP}, set())
                self.assertEqual((seen["env"]["TEMP"], seen["tmp"], self.tmp.exists()), ("/machine", "", False))

    def test_a_folder_left_by_a_run_that_is_gone_is_removed_and_one_whose_owner_runs_is_kept(self):
        base = self.tmp / "tt"
        outside = self.side / "outside"
        for folder in (base / str(DEAD), base / str(B), base / "noowner", outside):
            folder.mkdir(parents=True)
            (folder / "f").write_text("x", encoding="utf-8")
        (base / f"{DEAD}.owner").write_text(f"{DEAD}\n", encoding="utf-8")
        (base / f"{B}.owner").write_text(f"{B}\n", encoding="utf-8")
        linked = self.link(outside, base / str(DEAD) / "link")
        os.chmod(base / str(DEAD) / "f", 0o400)
        self.turned(A)
        self.assertEqual(sorted(p.name for p in base.iterdir()), [str(B), f"{B}.owner", "noowner"])
        self.assertEqual((outside / "f").read_text(encoding="utf-8"), "x", f"a link was followed (linked: {linked})")

    def test_a_folder_whose_pid_is_another_process_now_is_removed_and_a_link_in_its_place_is_not_followed(self):
        base = self.tmp / "tt"
        outside = self.side / "outside"
        (base / str(B)).mkdir(parents=True)
        outside.mkdir()
        (outside / "f").write_text("x", encoding="utf-8")
        (base / f"{B}.owner").write_text(f"{B} 111\n", encoding="utf-8")
        test_places.sweep(base, alive, lambda pid: 222)
        self.assertEqual(list(base.iterdir()), [])
        if self.link(outside, base / str(A)):
            test_places.make(base / str(A), A, alive, lambda pid: None)
            self.assertEqual(((outside / "f").read_text(encoding="utf-8"), os.path.islink(base / str(A))), ("x", False))
        (base / "file").write_text("x", encoding="utf-8")
        with self.assertRaisesRegex(test_places.PlacesError, "could not be made"):
            test_places.make(base / "file" / str(C), C, alive, lambda pid: None)
        self.assertTrue(test_places.remove(base / "missing"))

    @staticmethod
    def link(target: Path, at: Path) -> bool:
        try:
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(target), str(at))
            else:
                os.symlink(target, at, target_is_directory=True)
        except (OSError, ImportError, AttributeError):
            return False
        return True


class MachineTmpTests(PlacesCase):
    def test_a_run_inside_a_test_turn_resolves_the_state_folder_from_the_machines_temp_folder(self):
        before = tempfile.tempdir
        self.addCleanup(setattr, tempfile, "tempdir", before)
        agent_tools.keep_machine_tmp({agent_tools.MACHINE_TMP: str(self.side / "gone")})
        self.assertEqual(tempfile.tempdir, before)
        agent_tools.keep_machine_tmp({"TEMP": str(self.tmp), "TMP": str(self.tmp), "TMPDIR": str(self.tmp),
                                      agent_tools.MACHINE_TMP: str(self.side)})
        self.assertEqual(tempfile.gettempdir(), str(self.side))
        with mock.patch.object(lane_status.lane_config, "status", lambda proj: {"verify_dir": "{tmp}/verify-turn"}):
            self.assertEqual(lane_status.configured_dir(None, "verify_dir"), self.side / "verify-turn")


class ReadingTests(unittest.TestCase):
    def test_the_idle_share_is_read_from_two_readings_and_a_bad_reading_is_none(self):
        cases = [("40% idle", [(100.0, 1000.0), (140.0, 1100.0)], 40.0), ("no first reading", [None], None),
                 ("no second reading", [(1.0, 2.0), None], None), ("a clock that stood", [(1.0, 2.0), (1.0, 2.0)], None),
                 ("idle going back", [(5.0, 2.0), (1.0, 9.0)], None), ("above the total", [(0.0, 0.0), (9.0, 3.0)], 100.0)]
        for name, readings, want in cases:
            with self.subTest(name):
                slept = []
                got = test_places.idle_pct(3.0, lambda left=list(readings): left.pop(0), slept.append)
                self.assertEqual((got, slept), (want, [3.0] if len(readings) > 1 else []))

    def test_the_machines_cpu_times_read_or_are_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            stat = Path(tmp) / "stat"
            stat.write_text("cpu  10 0 10 70 10 0 0 0 0 0\ncpu0 1 1 1 1\n", encoding="utf-8")
            found = test_places.cpu_times(stat)
            if os.name != "nt":
                self.assertEqual(found, (80.0, 100.0))
                self.assertIsNone(test_places.cpu_times(Path(tmp) / "none"))
            self.assertTrue(found is None or (len(found) == 2 and 0 <= found[0] <= found[1]))

    def test_a_setting_that_cannot_be_used_names_the_key(self):
        cases = [([], r"tests is an object"), ({"places": 2}, r"tests has places"), ({"count": 0}, r"count is a whole number"),
                 ({"count": True}, r"count is a whole number"), ({"min_idle_pct": 101}, r"min_idle_pct is a number from 0 to 100"),
                 ({"settle_s": -1}, r"settle_s is a number of seconds"),
                 ({"env": {"A": 1}}, r"env is an object of strings"), ({"env": {"A": "{tree}"}}, r"env names \{tree\}")]
        names = r'verify\.tests\.ignore is a list of process names without a path, such as \["llama-server"\]'
        cases += [({"ignore": bad}, names) for bad in ("llama-server", {"a": 1}, [""], [" "], [".exe"], [" .EXE "], [3], [None],
                                                       ["C:/x/llama-server.exe"], ["bin\\llama-server"], ["/usr/bin/x"])]
        for value, want in cases:
            with self.subTest(value=value), self.assertRaisesRegex(build_lock.TurnError, want):
                test_places.parse(value, "verify")
        self.assertEqual(test_places.parse(None, "verify"), test_places.Rule())
        self.assertEqual(test_places.parse({"count": 7}, "verify"), test_places.Rule(7, 40.0, {}, True, 20.0))
        self.assertEqual(test_places.parse({"ignore": ["llama-server", "Ollama.exe"]}, "verify").ignore,
                         ("llama-server", "Ollama.exe"))
        self.assertEqual(test_places.parse({"ignore": []}, "verify").ignore, ())


class IgnoreTests(unittest.TestCase):
    """The idle share over a fake /proc whose stat files the sample's sleep rewrites: 10% idle before any process is
    left out (10 of 100 ticks), llama-server pid 11 and python pid 12 each at 100 ticks when the sample starts."""

    def setUp(self):
        side = tempfile.TemporaryDirectory()
        self.addCleanup(side.cleanup)
        self.proc = Path(side.name)
        self.stat(11, "llama-server", 100)
        self.stat(12, "python", 100)

    def stat(self, pid, comm, used, start=7, text=None):
        (self.proc / str(pid)).mkdir(exist_ok=True)
        rest = ["S"] + ["0"] * 10 + [str(used - 1), "1"] + ["0"] * 6 + [str(start)] + ["0"] * 5
        (self.proc / str(pid) / "stat").write_text(text or f"{pid} ({comm}) {' '.join(rest)}\n", encoding="utf-8")

    def share(self, during, ignore=("llama-server",), procs=None):
        readings = [(100.0, 1000.0), (110.0, 1100.0)]
        return test_places.idle_pct(5.0, lambda: readings.pop(0), lambda _: during(), ignore,
                                    procs or (lambda names: test_places.process_times(names, self.proc, False)))

    def used(self, llama=150, python=130):
        self.stat(11, "llama-server", llama)
        self.stat(12, "python", python)

    def test_a_named_process_counts_as_idle_and_an_unnamed_one_does_not(self):
        for ignore, want in ((("llama-server",), 60.0), (("LLAMA-SERVER.exe",), 60.0), (("python",), 40.0),
                             (("llama-server", "Python.EXE"), 90.0), (("other",), 10.0)):
            with self.subTest(ignore=ignore):
                self.setUp()
                self.assertEqual(self.share(self.used, ignore), want)

    def test_the_share_is_capped_at_100(self):
        self.assertEqual(self.share(lambda: self.used(llama=400)), 100.0)

    def test_a_reused_pid_a_process_gone_or_started_mid_sample_and_one_that_cannot_be_read_add_nothing(self):
        cases = {"a reused pid": lambda: self.stat(11, "llama-server", 150, start=8),
                 "gone": lambda: shutil.rmtree(self.proc / "11"),
                 "started": lambda: (shutil.rmtree(self.proc / "11"), self.stat(13, "llama-server", 150)),
                 "unreadable": lambda: self.stat(11, "", 0, text="11 (llama-server"),
                 "no such folder": lambda: shutil.rmtree(self.proc)}
        for name, during in cases.items():
            with self.subTest(name):
                self.setUp()
                self.assertEqual(self.share(during), 10.0)
        self.setUp()
        self.stat(11, "", 0, text="11 (llama-server) S x")
        self.assertEqual(self.share(lambda: self.used(llama=150)), 10.0)

    def test_no_ignore_reads_no_process_and_a_failed_total_admits_nobody(self):
        calls = []
        self.assertEqual(self.share(self.used, (), lambda names: calls.append(names) or {}), 10.0)
        self.assertEqual(calls, [])
        self.assertEqual(test_places.process_times([], self.proc, False), {})
        for readings in ([None], [(100.0, 1000.0), None]):
            with self.subTest(readings=readings):
                got = test_places.idle_pct(5.0, lambda left=list(readings): left.pop(0), lambda _: None,
                                           ("llama-server",), lambda names: {(11, "7"): 1e9})
                self.assertIsNone(got)

    def test_a_long_name_matches_the_15_characters_linux_keeps(self):
        self.stat(14, "a-very-long-ser", 100)
        found = test_places.process_times(["a-very-long-server"], self.proc, False)
        self.assertEqual(found, {(14, "7"): 100.0})

    def test_the_machines_reader_finds_this_process_and_finds_nothing_where_none_reads(self):
        own = Path("/proc/self/stat")
        if os.name == "nt":
            names = [Path(sys.executable).name, Path(getattr(sys, "_base_executable", sys.executable)).name]
        elif own.exists():
            text = own.read_text(encoding="utf-8")
            names = [text[text.index("(") + 1:text.rindex(")")]]
        else:
            self.assertEqual(test_places.process_times([Path(sys.executable).name]), {})
            return
        found = test_places.process_times(names)
        mine = [used for (pid, _), used in found.items() if pid == os.getpid()]
        self.assertEqual(len(mine), 1, found)
        self.assertGreater(mine[0], 0)
        again = test_places.process_times(names)
        self.assertEqual([key for key in again if key[0] == os.getpid()], [key for key in found if key[0] == os.getpid()])


class StatusTests(PlacesCase):
    def test_status_and_a_waiting_run_name_every_holder_and_one_holder_reads_as_before(self):
        now = time.time()
        a, _ = self.asks(A)
        self.assertRegex(lane_status.lock_line(self.root, now), r"^test lock: 1 \S+$")
        self.assertRegex(lane_status.verify_line(self.root, "/w/9", now), r"^verify: none \(test lock: 1\)$")
        b, _ = self.asks(B)
        c, _ = self.asks(C)
        self.assertRegex(lane_status.lock_line(self.root, now), r"^test lock: 1 \S+, 2 \S+$")
        self.assertEqual(c.waiting_text(False), "1 in line, held by /w/1; /w/2")
        wait = build_lock.waiting_on(self.root, "/w/3", now, alive, False, lambda: None)
        self.assertRegex(f"{wait.kind}: {wait.holder}", r"^test: 1 \S+, 2 \S+$")
        self.assertRegex(lane_status.verify_line(self.root, "/w/2", now), r"^verify: test lock \S+$")
        self.assertRegex(lane_status.verify_line(self.root, "/w/9", now), r"^verify: none \(test lock: 1, 2\)$")
        a.release()
        b.release()
        self.assertEqual(lane_status.lock_line(self.root, now), "test lock free")


if __name__ == "__main__":
    unittest.main()
