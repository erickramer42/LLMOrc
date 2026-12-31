"""agent_tools reap on fake process tables: which parentless trees stay and why, which go, the guards read from lock folders and job records, and the checked stop."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import reap, reap_guards, reap_table  # noqa: E402

NOW = 1_800_000_000.0
MB = 1048576
DEAD = 9999


def row(pid, ppid, name, command, minutes, mb=10, now=NOW):
    return {"ProcessId": pid, "ParentProcessId": ppid, "Name": name, "CommandLine": command,
            "CreationDate": f"/Date({int((now - minutes * 60) * 1000)})/", "WorkingSetSize": mb * MB}


def guards(**extra):
    return reap_guards.Guards(**reap_guards.config(None), **extra)


DEFAULTS = reap_guards.config(None)
CLIENT = sorted(DEFAULTS["clients"])[-1]
HOSTED = f"{sorted(DEFAULTS['hosts'])[-1]} C:/{DEFAULTS['script'].pattern}-code/cli.js"
SESSION = [row(10, 1, "explorer.exe", "explorer", 900), row(20, 10, CLIENT, CLIENT, 120),
           row(21, 20, "bash.exe", "bash -c 'make'", 60)]


def verdicts(rows, msys=None, **extra):
    answer = reap.plan(guards(**extra), rows, {} if msys is None else msys, NOW)
    return {f.roots[0].pid: (f.reap, f.reason) for f in answer.families}


class JudgeTests(unittest.TestCase):
    def test_each_guard_keeps_its_tree_and_a_dead_sessions_shell_past_grace_goes(self):
        cases = [
            ("a runner with a live record", [row(30, DEAD, "python.exe", "python -m tasks dispatch job fix-1 --project havne", 90)],
             {"jobs": {"fix-1"}}, False, "runs the live dispatch job fix-1"),
            ("a runner whose record ended", [row(30, DEAD, "python.exe", "python -m tasks dispatch job fix-1 --project havne", 90)],
             {"jobs": {"other"}}, True, "gone"),
            ("a runner while the records cannot be read", [row(30, DEAD, "python.exe", "python -m tasks dispatch job fix-1", 90)],
             {"jobs_known": False}, False, "job records cannot all be read"),
            ("a canary while the canary files cannot be read", [row(30, DEAD, "python.exe", "python -m tasks dispatch canary --project havne", 90)],
             {"canary_known": False}, False, "canary files cannot all be read"),
            ("a canary whose file is read and not running", [row(30, DEAD, "python.exe", "python -m tasks dispatch canary --project havne", 90)],
             {}, True, "gone"),
            ("a run-queue run with a live record", [row(30, DEAD, "python.exe", "python -m tasks run-queue exec --project p", 90)],
             {"queued": {30: ("runs the live run-queue run train of project p", NOW - 90 * 60 - 2)}}, False,
             "runs the live run-queue run train"),
            ("a run-queue pid reused long after its record", [row(30, DEAD, "python.exe", "python -m tasks run-queue exec --project p", 90)],
             {"queued": {30: ("runs the live run-queue run train of project p", NOW - 5 * 3600)}}, True, "gone"),
            ("a run-queue run whose record is over", [row(30, DEAD, "python.exe", "python -m tasks run-queue exec --project p", 90)],
             {}, True, "gone"),
            ("a run-queue run while its records cannot be read", [row(30, DEAD, "python.exe", "python -m tasks run-queue exec --project p", 90)],
             {"queue_known": False}, False, "run records cannot all be read"),
            ("a coord restart while its requests cannot be read",
             [row(30, DEAD, "python.exe", "python -m agent_tools coord restart --run --project p", 90)],
             {"restart_known": False}, False, "request files cannot all be read"),
            ("a lock holder below a parentless shell", [row(30, DEAD, "bash.exe", "bash scripts/verify-turn.sh", 90),
                                                        row(31, 30, "python.exe", "python -m agent_tools turn", 80)],
             {"pids": {31: "holds the verify.lock lock"}}, False, "pid 31 python.exe holds the verify.lock lock"),
            ("an allowlisted service", [row(30, DEAD, "python.exe", "python scripts/run_tasks.py lumo-keeper watch", 900)],
             {}, False, "is the Lumo keeper"),
            ("a young process", [row(30, DEAD, "bash.exe", "bash -c 'sleep 60'", 4)], {}, False, "under the 10 min grace"),
            ("an unreadable command line", [row(30, DEAD, "bash.exe", None, 90)], {}, False, "cannot be read"),
            ("an unreadable start time", [row(30, DEAD, "bash.exe", "bash", 90) | {"CreationDate": None}], {}, False,
             "cannot be read"),
            ("a client run by a script host", [row(30, DEAD, sorted(DEFAULTS["hosts"])[-1], HOSTED, 90)], {}, False,
             "is a coding-agent client"),
            ("a client below a parentless shell", [row(30, DEAD, "bash.exe", "bash", 90), row(31, 30, CLIENT, CLIENT, 90)],
             {}, False, "is a coding-agent client"),
            ("a process of no kind reap stops", [row(30, DEAD, "firefox.exe", "firefox", 90)], {}, False, "no kind reap stops"),
            ("a dead session's shell past grace", [row(30, DEAD, "bash.exe", "bash -c 'tail -f x.log'", 90),
                                                    row(31, 30, "tail.exe", "tail -f x.log", 89)], {}, True, "parent 9999 gone"),
        ]
        for label, rows, extra, gone, why in cases:
            with self.subTest(label):
                found = verdicts(SESSION + rows, **extra)
                self.assertEqual(found[30][0], gone)
                self.assertIn(why, found[30][1])
                self.assertNotIn(21, found)

    def test_a_reused_parent_pid_counts_as_gone_and_a_live_sessions_child_is_never_listed(self):
        rows = SESSION + [row(40, 41, "bash.exe", "bash -c 'loop'", 90), row(41, 1, "notepad.exe", "notepad", 5)]
        found = verdicts(rows)
        self.assertTrue(found[40][0])
        self.assertNotIn(20, found)
        self.assertNotIn(21, found)

    def test_a_pipeline_peer_of_a_kept_process_stays_with_it(self):
        rows = SESSION + [row(30, 7001, "bash.exe", "bash scripts/verify-turn.sh --changed", 60),
                          row(31, 7002, "tail.exe", "tail -30", 60)]
        msys = {30: (500, 400, 500), 31: (501, 400, 500)}
        found = reap.plan(guards(pids={30: "holds the build.lock lock"}), rows, msys, NOW)
        family = next(f for f in found.families if 31 in [p.pid for p in f.members])
        self.assertFalse(family.reap)
        self.assertIn("holds the build.lock lock", family.reason)
        self.assertEqual(sorted(p.pid for p in family.roots), [30, 31])

    def test_with_no_msys_table_nothing_is_reaped(self):
        rows = SESSION + [row(30, DEAD, "bash.exe", "bash -c 'tail -f x.log'", 90)]
        answer = reap.plan(guards(), rows, None, NOW)
        self.assertEqual(answer.reaped, [])
        self.assertIn("MSYS process table cannot be read", answer.notes[-1])

    def test_describe_lists_each_process_with_its_size_age_reason_and_command(self):
        rows = SESSION + [row(30, DEAD, "bash.exe", "bash -c 'tail -f x.log'", 90, mb=12),
                          row(31, 30, "tail.exe", "tail -f x.log", 89, mb=3)]
        lines = reap.describe(reap.plan(guards(), rows, {}, NOW), now=NOW, verbose=True)
        self.assertIn("reap: 1 orphaned trees (2 processes, 15 MB), 1 parentless trees kept", lines[0])
        self.assertIn("reap 30 bash.exe 12 MB 1.5 h: parent 9999 gone", lines[1])
        self.assertTrue(lines[1].endswith(": bash -c 'tail -f x.log'"))
        self.assertIn("reap 31 tail.exe 3 MB 1.5 h: under 30: tail -f x.log", lines[2])
        self.assertIn("keep 10 explorer.exe", lines[3])


class ApplyTests(unittest.TestCase):
    def test_apply_stops_each_unchanged_pid_roots_first_and_skips_a_reused_one_and_a_console_host(self):
        rows = SESSION + [row(30, DEAD, "bash.exe", "bash -c x", 90), row(31, 30, "conhost.exe", "conhost 0x4", 90),
                          row(32, 30, "tail.exe", "tail -f x", 90), row(33, 30, "sleep.exe", "sleep 600", 90)]
        answer = reap.plan(guards(), rows, {}, NOW)
        later = [r for r in rows if r["ProcessId"] not in (32, 33)] + [row(32, 1, "tail.exe", "tail -f y", 1)]
        stopped = []
        done, failed = reap.apply(answer, later, lambda pid: stopped.append(pid))
        self.assertEqual((stopped, failed), ([30], 0))
        self.assertIn("left 31 conhost.exe", done[1])
        self.assertTrue(done[2].startswith("skipped 32"))
        self.assertTrue(done[3].startswith("gone 33"))

    def test_a_failed_stop_counts(self):
        rows = [row(30, DEAD, "bash.exe", "bash -c x", 90)]
        done, failed = reap.apply(reap.plan(guards(), rows, {}, NOW), rows, lambda pid: "Access is denied.")
        self.assertEqual((done, failed), (["failed 30 bash.exe: Access is denied."], 1))


class TableTests(unittest.TestCase):
    def setUp(self):
        patched = mock.patch.object(reap_table, "WINDOWS", True)
        patched.start()
        self.addCleanup(patched.stop)

    def test_the_table_is_parsed_from_powershell_json_and_a_failure_names_it(self):
        one = row(30, DEAD, "bash.exe", "bash", 90)
        for label, done, expect in [
            ("one row as an object", SimpleNamespace(returncode=0, stdout=json.dumps(one).encode(), stderr=b""), [one]),
            ("failed", SimpleNamespace(returncode=1, stdout=b"", stderr=b"denied"), "Win32_Process failed: denied"),
            ("not JSON", SimpleNamespace(returncode=0, stdout=b"<x>", stderr=b""), "not JSON"),
            ("empty", SimpleNamespace(returncode=0, stdout=b"[]", stderr=b""), "empty"),
        ]:
            with self.subTest(label):
                fake = mock.Mock(return_value=done)
                if isinstance(expect, list):
                    self.assertEqual(reap_table.read_table(fake), expect)
                else:
                    with self.assertRaisesRegex(reap_table.ReapError, expect):
                        reap_table.read_table(fake)

    def test_iso_and_date_stamps_both_parse_and_a_bad_field_reads_as_none(self):
        procs = reap_table.parse([row(1, 0, "a", "a", 0) | {"CreationDate": "2027-01-15T08:00:00+00:00"},
                                  row(2, "x", 7, "", 0) | {"CreationDate": "soon"}, {"ProcessId": "3"}])
        self.assertEqual([p.pid for p in procs], [1, 2])
        self.assertEqual(procs[0].started, NOW)
        self.assertEqual((procs[1].ppid, procs[1].name, procs[1].command, procs[1].started), (None, "", None, None))

    def test_the_msys_listing_maps_each_windows_pid(self):
        text = ("      PID    PPID    PGID     WINPID   TTY         UID    STIME COMMAND\n"
                "  1346976 1346971 1346975      41148  ?         197609 15:03:59 /usr/bin/tail\n")
        self.assertEqual(reap_table.read_msys(lambda: text), {41148: (1346976, 1346971, 1346975)})
        self.assertIsNone(reap_table.read_msys(lambda: None))


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))
        self.state = self.dir / "verify-turn"
        self.profile = self.dir / "profile"
        self.profile.mkdir()
        (self.profile / "lanes.json").write_text(json.dumps({"status": {"verify_dir": str(self.state)}}), encoding="utf-8")
        self.jobs = self.dir / "dispatch"
        self.records = self.dir / "records"
        patch = mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(self.records)})
        patch.start()
        self.addCleanup(patch.stop)
        self.projects = self.dir / "projects.json"
        self.projects.write_text(json.dumps({"projects": {"p": {
            "root": str(self.dir), "github": "o/p", "profile": str(self.profile),
            "dispatch": {"client": "agent", "settings_flag": "--settings", "worktree_root": str(self.dir / "trees"),
                         "state_dir": str(self.jobs)}}}}), encoding="utf-8")

    def write(self, path: Path, text: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_lock_files_tickets_and_running_records_name_their_pids(self):
        self.write(self.state / "verify.lock" / "winpid", "25408\n")
        self.write(self.state / "verify.lock" / "turnpid", "31092 134426215495235196\n")
        self.write(self.state / "build.lock" / "pid", "1338832\n")
        self.write(self.state / "build.queue" / "1798147059629036800-w40220-1351720", "")
        self.write(self.jobs / "jobs" / "a-0.json", json.dumps({"item": "a", "round": 0, "state": "running", "runner_pid": 700,
                                                                "client_pid": 701}))
        self.write(self.jobs / "jobs" / "b-0.json", json.dumps({"item": "b", "round": 0, "state": "merged", "runner_pid": 800}))
        found = reap_guards.gather(None, self.projects, table=lambda: {1338832: 40300})
        self.assertEqual(found.pids[25408], "holds the verify.lock lock")
        self.assertEqual(found.pids[31092], "holds the verify.lock lock")
        self.assertEqual(found.pids[40300], "holds the build.lock lock")
        self.assertEqual((found.pids[40220], found.pids[1351720]), ("waits in build.queue", "waits in build.queue"))
        self.assertEqual((found.pids[700], found.pids[701]), ("runs the live dispatch job a", "runs the live dispatch job a"))
        self.assertNotIn(800, found.pids)
        self.assertEqual((found.jobs, found.jobs_known), ({"a"}, True))
        self.assertEqual(found.pids[os.getpid()], "is this reap")

    def test_a_running_canary_with_a_matching_start_keeps_its_pid_and_an_unreadable_file_is_a_doubt(self):
        canary = self.jobs / "prepare-canary.json"
        cases = [("running, start matches", {"state": "running", "pid": 650, "start": "t1"}, True, {650}),
                 ("running, pid reused", {"state": "running", "pid": 650, "start": "other"}, True, set()),
                 ("passed", {"state": "passed", "pid": 650, "start": "t1"}, True, set()),
                 ("running, pid not recorded yet", {"state": "running"}, False, set())]
        for label, state, known, kept in cases:
            with self.subTest(label):
                self.write(canary, json.dumps(state))
                with mock.patch.object(reap_guards.dispatch_state, "alive_pid", return_value=True), \
                        mock.patch.object(reap_guards.lane_status, "start_time", return_value="t1"):
                    found = reap_guards.gather(None, self.projects, table=dict)
                self.assertEqual(({p for p in found.pids if p == 650}, found.canary_known), (kept, known))
        self.write(canary, "{")
        self.assertFalse(reap_guards.gather(None, self.projects, table=dict).canary_known)
        canary.unlink()
        self.assertTrue(reap_guards.gather(None, self.projects, table=dict).canary_known)

    def test_live_run_queue_runs_and_coord_restarts_keep_their_pids_and_an_unreadable_record_is_a_doubt(self):
        began = "2027-01-15T08:00:00Z"
        queue = self.records / "run_queue" / "p"
        epoch = reap_guards.run_queue._moment(began).timestamp()
        self.write(queue / "train.1.json", json.dumps({"item": "train", "pid": 410, "started_utc": began}))
        self.write(queue / "old.1.json", json.dumps({"item": "old", "pid": 411, "started_utc": began}))
        self.write(queue / "old.1.end.json", json.dumps({"kind": "succeeded"}))
        self.write(queue / "train-2.1.json", json.dumps({"item": "train-2", "pid": 412, "started_utc": began}))
        self.write(self.records / "coord" / "p-lead1-restart.json", json.dumps({"run_pid": 420, "run_start": "t1"}))
        self.write(self.records / "coord" / "p-lead2-restart.json", json.dumps({"run_pid": 421, "run_start": "other"}))
        gone = {412}
        with mock.patch.object(reap_guards.lane_status, "alive", side_effect=lambda pid: pid not in gone), \
                mock.patch.object(reap_guards.lane_status, "denied", return_value=False), \
                mock.patch.object(reap_guards.lane_status, "start_time", return_value="t1"):
            found = reap_guards.gather(None, self.projects, table=dict)
            self.assertEqual(found.queued, {410: ("runs the live run-queue run train of project p", epoch)})
            self.assertEqual({p: found.pids[p] for p in (420,)}, {420: "runs the coord restart of p-lead1"})
            self.assertNotIn(421, found.pids)
            self.assertEqual((found.queue_known, found.restart_known), (True, True))
            self.write(queue / "bad.1.json", "{")
            self.write(self.records / "coord" / "p-lead3-restart.json", "[")
            found = reap_guards.gather(None, self.projects, table=dict)
        self.assertEqual((found.queue_known, found.restart_known), (False, False))

    def test_missing_job_records_are_a_doubt_and_lanes_json_adds_keep_patterns(self):
        lanes = {"status": {"verify_dir": str(self.state)}, "reap": {"keep": ["my-daemon"], "grace_min": 30}}
        (self.profile / "lanes.json").write_text(json.dumps(lanes), encoding="utf-8")
        proj = SimpleNamespace(name="p", profile=self.profile, root=self.dir)
        found = reap_guards.gather(proj, self.projects, table=dict)
        self.assertFalse(found.jobs_known)
        self.assertIn("no job records", found.notes[0])
        self.assertEqual(found.grace_s, 1800)
        self.assertTrue(any(p.search("python my-daemon.py") for _, p in found.keep))

    def test_a_bad_pattern_is_a_config_error(self):
        (self.profile / "lanes.json").write_text(json.dumps({"reap": {"keep": ["("]}}), encoding="utf-8")
        with self.assertRaisesRegex(reap_guards.GuardError, "lanes.json reap"):
            reap_guards.config(SimpleNamespace(name="p", profile=self.profile, root=self.dir))


class CommandTests(GuardTests):
    def setUp(self):
        super().setUp()
        self.records = self.dir / "records"
        for patch in (mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.projects),
                                                   "LLMORCH_RECORDS_DIR": str(self.records)}),
                      mock.patch("agent_tools.reap.read_table", return_value=[
                          row(10, 1, "explorer.exe", "explorer", 900, now=time.time()),
                          row(30, DEAD, "bash.exe", "bash -c x", 90, now=time.time())]),
                      mock.patch("agent_tools.reap.read_msys", return_value={})):
            patch.start()
            self.addCleanup(patch.stop)
        self.stopped = []
        patch = mock.patch("agent_tools.reap.stop_pid", lambda pid: self.stopped.append(pid))
        patch.start()
        self.addCleanup(patch.stop)

    def call(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            status = cli.main(["reap", "--project", "p", *argv])
        return status, out.getvalue()

    def test_a_dry_run_stops_nothing_and_apply_stops_and_logs(self):
        status, out = self.call()
        self.assertEqual((status, self.stopped), (0, []))
        self.assertIn("reap: 1 orphaned trees (1 processes, 10 MB)", out)
        status, out = self.call("--apply")
        self.assertEqual((status, self.stopped), (0, [30]))
        self.assertIn("stopped 30 bash.exe", (self.records / "reap" / "p.log").read_text(encoding="utf-8"))

    def test_an_unreadable_table_is_2(self):
        with mock.patch("agent_tools.reap.read_table", side_effect=reap_table.ReapError("the process table is empty")):
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                status = cli.main(["reap", "--project", "p"])
        self.assertEqual(status, 2)
        self.assertIn("cannot reap: the process table is empty", err.getvalue())


if __name__ == "__main__":
    unittest.main()
