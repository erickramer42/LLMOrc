"""The capacity line of agent_tools round and the two numbers dispatch nightly adds, from fake readers: no gh, no machine reads."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import build_busy, build_slots, capacity, hosts, hosts_state, round_digest  # noqa: E402
from tasks import dispatch_nightly  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402
from tests.test_agent_build_lock import BuildCase  # noqa: E402

HOUR = 3600.0
NOW = datetime(2026, 12, 26, 6, 0, tzinfo=timezone.utc)


def stamp(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def fake_readers(machine=None, jobs=None, queue=None) -> capacity.Readers:
    machine = capacity.Machine(1, 2, 14.24, 8.0, 63.4) if machine is None else machine
    jobs = {"havne": 1, "llmorch": 0} if jobs is None else jobs
    queue = {"o/havne": 12.4, "o/llmorch": 0.0} if queue is None else queue
    return capacity.Readers(lambda: machine, lambda: jobs, lambda: queue)


class Line(unittest.TestCase):
    def test_the_line_names_slots_in_use_of_count_free_ram_against_the_floor_cpu_idle_jobs_and_ci_queue_per_repository(self):
        self.assertEqual(capacity.lines(fake_readers()),
                         ["build slots 1 of 2; free RAM 14.2 GB (floor 8 GB); cpu idle 63%; jobs havne 1, llmorch 0; "
                          "ci queue o/havne 12 min, o/llmorch 0 min"])
        readers = fake_readers(jobs={}, queue={})
        readers.hosts = lambda: "hosts linux1 1/1, laptop1 drained"
        self.assertEqual(capacity.lines(readers), ["build slots 1 of 2; free RAM 14.2 GB (floor 8 GB); cpu idle 63%; "
                                                   "hosts linux1 1/1, laptop1 drained; jobs none; ci queue none"])

    def test_a_number_that_could_not_be_read_says_unread_and_the_rest_still_show(self):
        got = capacity.line(capacity.Machine(), {"havne": None}, {"o/havne": None})
        self.assertEqual(got, "build slots unread; free RAM unread; cpu idle unread; jobs havne unread; ci queue o/havne unread")

    def test_no_dispatcher_and_no_repository_say_none(self):
        self.assertEqual(capacity.line(capacity.Machine(0, 1, 9.0, 0.0, 100.0), {}, {}),
                         "build slots 0 of 1; free RAM 9.0 GB (floor 0 GB); cpu idle 100%; jobs none; ci queue none")

    def test_the_round_digest_puts_the_line_in_a_capacity_section_and_leaves_it_out_without_readers(self):
        ctx = SimpleNamespace(capacity=fake_readers())
        section = round_digest.Section("capacity", round_digest.capacity_lines(ctx))
        self.assertEqual(section.render(), ["capacity: " + capacity.lines(fake_readers())[0]])
        none = round_digest.Section("capacity", round_digest.capacity_lines(SimpleNamespace(capacity=None)))
        self.assertEqual(none.render(), [])


class Hosts(unittest.TestCase):
    SSH = {"transport": "ssh", "os": "linux", "roles": ["build"]}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder, self.path = Path(tmp.name, "places"), Path(tmp.name, "hosts.json")
        self.folder.mkdir()
        for name in ("host-desk.lock", "host-desk.2.lock", "host-desk.3.lock", "host-linux1.lock", "host-linux1.queue"):
            (self.folder / name).mkdir()
        self.live = lambda folder, now: folder.name != "host-desk.3.lock"

    def test_the_hosts_part_counts_live_places_in_file_order_and_names_a_host_the_placer_skips(self):
        self.assertEqual(capacity.host_part(self.path, self.folder, 1000.0), "")
        self.path.write_text(json.dumps({"hosts": {
            "desk": {"transport": "local", "os": "windows", "limits": {"max_jobs": 3}},
            "linux1": {**self.SSH, "address_env": "LINUX1_HOST"}, "laptop1": {**self.SSH, "address_env": "LAPTOP1_HOST"},
            "jobs-wsl": {"transport": "wsl", "distro": "jobs-ubuntu", "os": "linux"},
            "off1": {**self.SSH, "address_env": "OFF1_HOST", "on": False}}}), encoding="utf-8")
        hosts_state.drain("laptop1", self.folder)
        hosts_state.drain("off1", self.folder)
        hosts_state.mark_down("jobs-wsl", self.folder, 900.0)
        filed = hosts.load(self.path)
        rows = [(1000.0, "hosts desk 2/3, linux1 1/1, laptop1 drained, jobs-wsl down, off1 off"),
                (900.0 + hosts_state.DOWN_S, "hosts desk 2/3, linux1 1/1, laptop1 drained, jobs-wsl 0/1, off1 off")]
        for now, says in rows:
            with self.subTest(now=now):
                self.assertEqual(hosts_state.capacity(filed, self.folder, now, self.live), says)
        self.assertTrue(capacity.host_part(self.path, self.folder, 1000.0).startswith("hosts desk "))
        self.path.write_text("{", encoding="utf-8")
        self.assertEqual(capacity.host_part(self.path, self.folder, 1000.0), "hosts unread")

    def test_dispatch_status_gets_a_line_per_run_of_its_project_on_a_host(self):
        now = time.time()
        for name, what, age in (("host-linux1.lock", "demo parity 6d4ac2d", 12), ("host-desk.lock", "havne verify 1234567", 3),
                                ("host-desk.3.lock", "demo mutation 89abcde", 5), ("host-desk.2.lock", "", 1)):
            folder = self.folder / name
            (folder / "cmd").write_text(what, encoding="utf-8")
            (folder / "tree").write_text("/w/job", encoding="utf-8")
            os.utime(folder / "tree", (now - age * 60 - 1, now - age * 60 - 1))
        self.assertEqual(hosts_state.run_lines("demo", self.folder, now, self.live), ["on linux1: demo parity 6d4ac2d 12 min"])
        self.assertEqual(hosts_state.run_lines("havne", self.folder, now, self.live), ["on desk: havne verify 1234567 3 min"])


class Machine(unittest.TestCase):
    def test_slots_count_the_builds_a_slot_runs_at_once_and_leave_out_a_slot_that_counts_in_a_pool(self):
        rules = {"build": build_slots.Rule("build", 2), "havne": build_slots.Rule("havne", 3, counts_in="build"),
                 "wide": build_slots.Rule("wide", 4, until=NOW.timestamp() - 1)}
        self.assertEqual(capacity.places(rules, NOW.timestamp()), {"build": 2, "wide": 1})

    def test_cpu_idle_is_the_idle_share_of_the_time_between_two_reads(self):
        reads = iter([(100, 1000), (400, 1400)])
        slept = []
        self.assertEqual(capacity.cpu_idle(lambda: next(reads), slept.append), 75.0)
        self.assertEqual(slept, [capacity.CPU_SPAN_S])

    def test_cpu_idle_is_none_when_a_read_is_missing_or_no_time_passed(self):
        self.assertIsNone(capacity.cpu_idle(lambda: None, lambda s: None))
        same = iter([(1, 5), (2, 5)])
        self.assertIsNone(capacity.cpu_idle(lambda: next(same), lambda s: None))


class NoVerifyDir(unittest.TestCase):
    def test_a_profile_with_a_turn_section_and_no_verify_dir_has_no_slot_in_use_and_keeps_the_memory_floor(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = SimpleNamespace(profile=Path(tmp) / "profile", root=Path(tmp) / "proj", name="demo")
            proj.profile.mkdir()
            section = {"queues": {"verify": {"test": ["t"]}}, "min_free_gb": 8}
            (proj.profile / "lanes.json").write_text(json.dumps({"turn": section}), encoding="utf-8")
            with mock.patch.object(capacity.build_lock, "system_free_gb", return_value=14.2), \
                    mock.patch.object(capacity, "cpu_idle", return_value=60.0):
                got = capacity.live_readers(proj).machine()
        self.assertEqual(capacity.line(got, {}, {}),
                         "build slots 0 of 1; free RAM 14.2 GB (floor 8 GB); cpu idle 60%; jobs none; ci queue none")


class Queue(unittest.TestCase):
    def test_the_queue_is_the_wait_so_far_of_each_queued_run_added_up(self):
        runs = [{"status": "queued", "created_at": stamp(10)}, {"status": "queued", "created_at": stamp(2.5)},
                {"status": "in_progress", "created_at": stamp(90)}, {"status": "queued", "created_at": "bad"}]
        self.assertAlmostEqual(capacity.queued_wait(runs, NOW.timestamp()), 12.5)

    def test_a_days_ci_wait_is_each_runs_wait_before_it_started_and_a_run_still_queued_waits_until_now(self):
        runs = [{"status": "completed", "created_at": stamp(60), "run_started_at": stamp(55)},
                {"status": "in_progress", "created_at": stamp(30), "run_started_at": stamp(27)},
                {"status": "queued", "created_at": stamp(4)},
                {"status": "completed", "created_at": stamp(20), "run_started_at": None}]
        self.assertAlmostEqual(capacity.day_wait(runs, NOW.timestamp()), 12.0)


class StaleQueued(unittest.TestCase):
    CASES = [("queued 25 h ago adds nothing", 25 * 60, 0.0), ("queued 10 min ago adds 10", 10, 10.0),
             ("queued just under the limit still counts", 24 * 60 - 1, 24 * 60 - 1.0)]

    def test_queued_wait_skips_a_ghost_run_queued_over_a_day(self):
        for name, minutes, want in self.CASES:
            with self.subTest(name):
                runs = [{"status": "queued", "created_at": stamp(minutes)}]
                self.assertAlmostEqual(capacity.queued_wait(runs, NOW.timestamp()), want)

    def test_day_wait_skips_a_ghost_run_queued_over_a_day(self):
        for name, minutes, want in self.CASES:
            with self.subTest(name):
                runs = [{"status": "queued", "created_at": stamp(minutes)}]
                self.assertAlmostEqual(capacity.day_wait(runs, NOW.timestamp()), want)

    def test_a_ghost_run_does_not_hide_the_other_runs_wait(self):
        runs = [{"status": "queued", "created_at": stamp(25 * 60)}, {"status": "queued", "created_at": stamp(10)}]
        self.assertAlmostEqual(capacity.queued_wait(runs, NOW.timestamp()), 10.0)
        self.assertAlmostEqual(capacity.day_wait(runs, NOW.timestamp()), 10.0)


class Busy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_idle_minutes_are_the_places_times_the_window_less_the_busy_minutes_cut_to_the_window(self):
        now = 100 * HOUR
        since = now - 24 * HOUR
        rows = [("build", since - HOUR, since + HOUR), ("build", now - 2 * HOUR, now - HOUR), ("build", now - 2 * HOUR, now - HOUR),
                ("other", now - 5 * HOUR, now - 4 * HOUR)]
        self.assertEqual(build_busy.idle_minutes(rows, {"build": 2}, since, now), 2 * 1440 - 180)
        self.assertEqual(build_busy.idle_minutes([], {"build": 1}, since, now), 1440)

    def test_idle_minutes_never_go_below_zero(self):
        self.assertEqual(build_busy.idle_minutes([("build", 0.0, 7200.0)] * 3, {"build": 1}, 0.0, 3600.0), 0.0)

    def test_the_file_skips_a_line_that_does_not_parse_and_a_missing_file_reads_nothing(self):
        self.assertEqual(build_busy.read(self.root), [])
        build_busy.record(self.root, "build", 10.0, 70.0)
        build_busy.record(self.root, "build", 80.0, 80.0)
        with (self.root / build_busy.FILE).open("a", encoding="utf-8") as out:
            out.write("not json\n{}\n")
        self.assertEqual(build_busy.read(self.root), [("build", 10.0, 70.0)])


class Dropped(BuildCase):
    def test_a_build_that_ends_leaves_its_slot_and_how_long_it_held_the_place(self):
        slot = self.build(clock=lambda: time.time() + 600)
        with slot.held(False, "bash verify.sh --build-only", self.said.append):
            self.assertEqual(build_busy.read(self.root), [])
        (got,) = build_busy.read(self.root)
        self.assertEqual(got[0], "build")
        self.assertAlmostEqual(got[2] - got[1], 600, delta=30)

    def test_a_run_that_never_started_leaves_no_line(self):
        slot = self.build()
        slot.take(False, "bash verify.sh", self.said.append)
        (self.root / "build.lock" / "started").unlink()
        slot.drop()
        self.assertEqual(build_busy.read(self.root), [])


class Nightly(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = make_config(Path(tmp.name))
        self.out = []

    def test_nightly_adds_the_idle_build_slot_minutes_and_the_ci_wait_minutes_of_the_day_after_its_head(self):
        day = capacity.Day(lambda: 1234.4, lambda: 56.0)
        dispatch_nightly.report(self.cfg, self.out.append, now=NOW, day=day)
        self.assertEqual(self.out[0], "dispatch nightly demo, 2026-12-26, last 24 h: no job a person touched")
        self.assertEqual(self.out[1], "capacity demo: idle build slots 1234 min, CI wait 56 min")

    def test_a_number_that_could_not_be_read_says_unread(self):
        dispatch_nightly.report(self.cfg, self.out.append, now=NOW, day=capacity.Day(lambda: None, lambda: 0.0))
        self.assertIn("capacity demo: idle build slots unread, CI wait 0 min", self.out)

    def test_without_readers_nightly_prints_no_capacity_line(self):
        dispatch_nightly.report(self.cfg, self.out.append, now=NOW)
        self.assertFalse([x for x in self.out if x.startswith("capacity")])


if __name__ == "__main__":
    unittest.main()
