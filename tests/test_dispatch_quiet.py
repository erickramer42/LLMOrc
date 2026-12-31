"""dispatch.quiet_hours: a window that crosses midnight, the hold on a start and the wait of a running job's next build-slot claim."""

import clean_env  # noqa: F401  # isort: skip
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import quiet_hold, test_lock  # noqa: E402
from tasks import dispatch, dispatch_config, dispatch_gate, dispatch_queue, dispatch_quiet  # noqa: E402
from tasks.pr_github import JOB_VAR  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402
from tests.test_agent_build_lock import BuildCase  # noqa: E402

NIGHT = (dispatch_quiet.parse_one("23:00-04:00"),)


def at(hour, minute=0, day=26):
    return datetime(2026, 12, day, hour, minute)


class Windows(unittest.TestCase):
    def test_a_window_that_crosses_midnight_holds_both_sides_of_it_and_ends_at_the_next_end_time(self):
        for now, ends in ((at(23, 0), at(4, 0, 27)), (at(23, 59), at(4, 0, 27)), (at(0, 0, 27), at(4, 0, 27)), (at(3, 59), at(4, 0))):
            with self.subTest(now=now):
                self.assertEqual(dispatch_quiet.until(NIGHT, now), ends)
        for now in (at(4, 0), at(12, 0), at(22, 59)):
            with self.subTest(now=now):
                self.assertIsNone(dispatch_quiet.until(NIGHT, now))
        self.assertEqual(dispatch_quiet.why(NIGHT, at(23, 30)), "quiet hours 23:00-04:00 (dispatch.quiet_hours) until 04:00")

    def test_a_same_day_window_and_windows_that_meet_count_as_one_stretch(self):
        day = (dispatch_quiet.parse_one("12:00-13:30"),)
        self.assertEqual((dispatch_quiet.until(day, at(12, 0)), dispatch_quiet.until(day, at(13, 30))), (at(13, 30), None))
        both = (dispatch_quiet.parse_one("22:00-23:00"), dispatch_quiet.parse_one("23:00-04:00"))
        self.assertEqual(dispatch_quiet.until(both, at(22, 30)), at(4, 0, 27))

    def test_the_format_is_checked_and_the_message_names_the_fix(self):
        proj = mock.Mock(github="o/r", coordination=None, owner=None)
        proj.name = "demo"
        base = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}
        root = Path(".")
        self.assertEqual(dispatch_config.parse(base, proj, root, root).quiet_hours, ())
        got = dispatch_config.parse({**base, "quiet_hours": ["23:00-04:00", " 12:00 - 13:00 "]}, proj, root, root).quiet_hours
        self.assertEqual(got, ((23 * 60, 4 * 60), (12 * 60, 13 * 60)))
        for bad in ("23:00-04:00", ["23:00"], ["25:00-04:00"], ["23:00-04:60"], ["23:00-23:00"], ["9:00-10:00"], [2300], ["23:00-04:00", "x"]):
            with self.subTest(bad=bad), self.assertRaisesRegex(dispatch_config.DispatchError, r"quiet_hours takes a list of local windows written \"HH:MM-HH:MM\".*\[\"23:00-04:00\"\]"):
                dispatch_config.parse({**base, "quiet_hours": bad}, proj, root, root)


class StartHold(unittest.TestCase):
    def test_inside_a_window_no_job_starts_and_the_plan_says_why_while_wait_gpu_is_unchanged(self):
        cfg = make_config(Path("."), quiet_hours=NIGHT)
        held = dispatch_gate.machine_wait(cfg, gpu=lambda: "", now=at(23, 30))
        self.assertEqual(held, "quiet hours 23:00-04:00 (dispatch.quiet_hours) until 04:00: no job starts")
        self.assertIsNone(dispatch_gate.machine_wait(cfg, gpu=lambda: "", now=at(12, 0)))
        loaded = lambda: "ollama qwen3:14b 11 GB"  # noqa: E731
        self.assertEqual(dispatch_gate.machine_wait(make_config(Path("."), wait_gpu=True), gpu=loaded, now=at(12, 0)), "the GPU holds ollama qwen3:14b 11 GB")
        self.assertIsNone(dispatch_gate.machine_wait(make_config(Path("."), wait_gpu=False), gpu=loaded, now=at(23, 30)))
        item = dispatch_queue.Item("a", "do a", "sonnet", "low", False, None, None, None)
        entries, _ = dispatch_queue.plan([item], [], 2, 4, machine=held)
        self.assertEqual(entries[0].blocker, held)

    def test_status_names_the_hold_and_that_a_running_jobs_build_claim_waits(self):
        said = []
        cfg = make_config(Path("."), quiet_hours=NIGHT)
        real = dispatch_quiet.why
        with mock.patch("tasks.dispatch.dispatch_quiet.why", side_effect=lambda windows, now: real(windows, at(23, 30))):
            dispatch.status(cfg, said.append)
        self.assertTrue(any(s.startswith("fills held: quiet hours 23:00-04:00") and "build-slot claim waits" in s for s in said), said)


class BuildWait(BuildCase):
    def clocked(self, start):
        box = [start]

        def sleep(seconds):
            box[0] += timedelta(seconds=seconds)
        return box, sleep

    def test_a_jobs_build_claim_waits_until_the_window_ends_holding_no_place_and_says_so(self):
        box, sleep = self.clocked(at(23, 50))
        slot = self.build(sleep=sleep)
        slot.quiet = quiet_hold.Quiet(NIGHT, clock=lambda: box[0], sleep=sleep)
        seen = []

        def clock_sleep(seconds):
            seen.append((box[0], (self.root / "build.lock").exists(), any((self.root / "build.queue").iterdir()) if (self.root / "build.queue").exists() else False))
            sleep(seconds)
        slot.quiet.sleep = clock_sleep
        with slot.held(False, "cmake --build", self.said.append):
            self.assertTrue((self.root / "build.lock").is_dir())
            self.assertGreaterEqual(box[0], at(4, 0, 27))
        self.assertEqual(self.said[0], "turn: quiet hours 23:00-04:00 (dispatch.quiet_hours) until 04:00: this job's build waits for its slot claim until then (its running work is not stopped)")
        self.assertEqual(sum(1 for s in self.said if "quiet hours" in s), 1)
        self.assertTrue(seen and not any(held or queued for _, held, queued in seen))
        self.assertLess(box[0], at(4, 0, 27) + timedelta(seconds=test_lock.POLL_S + 1))

    def test_outside_the_window_the_claim_is_not_held(self):
        box, sleep = self.clocked(at(12, 0))
        slot = self.build(sleep=sleep)
        slot.quiet = quiet_hold.Quiet(NIGHT, clock=lambda: box[0], sleep=sleep)
        with slot.held(False, "cmake --build", self.said.append):
            pass
        self.assertEqual((self.said, box[0]), ([], at(12, 0)))

    def test_the_wait_is_reported_so_the_dispatcher_counts_it_as_a_wait(self):
        with tempfile.TemporaryDirectory() as folder:
            box, sleep = self.clocked(at(3, 55))
            quiet = quiet_hold.Quiet(NIGHT, clock=lambda: box[0], sleep=lambda s: (sleep(s), self.assertEqual(test_lock.reported_wait(Path(folder), time.time()), "quiet")))
            quiet.wait(lambda text: None, {test_lock.WAIT_DIR: folder})
            self.assertEqual(test_lock.reported_wait(Path(folder), time.time()), "quiet")

    def test_a_wait_given_no_environment_writes_no_mark_even_with_the_variable_set_in_the_process(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict("os.environ", {test_lock.WAIT_DIR: folder}):
            box, sleep = self.clocked(at(3, 55))
            quiet_hold.Quiet(NIGHT, clock=lambda: box[0], sleep=sleep).wait(lambda text: None)
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_only_a_dispatch_job_of_a_project_with_quiet_hours_is_held(self):
        proj = mock.Mock()
        proj.name = "demo"
        cfg = make_config(Path("."), quiet_hours=NIGHT)
        with mock.patch("agent_tools.quiet_hold.dispatch_config.load", return_value=cfg):
            self.assertIsNone(quiet_hold.of(proj, {}))
            self.assertEqual(quiet_hold.of(proj, {JOB_VAR: "deny.json"}).windows, NIGHT)
            self.assertIsNone(quiet_hold.of(None, {JOB_VAR: "deny.json"}))
        with mock.patch("agent_tools.quiet_hold.dispatch_config.load", return_value=make_config(Path("."))):
            self.assertIsNone(quiet_hold.of(proj, {JOB_VAR: "deny.json"}))
        with mock.patch("agent_tools.quiet_hold.dispatch_config.load", side_effect=dispatch_config.DispatchError("x")):
            self.assertIsNone(quiet_hold.of(proj, {JOB_VAR: "deny.json"}))


if __name__ == "__main__":
    unittest.main()
