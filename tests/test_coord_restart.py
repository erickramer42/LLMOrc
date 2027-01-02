"""ADR-0206's restart from fakes: the never-while rows, idle readers, both triggers, the run, the hold, the sweep and the caps."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import tempfile
import unittest
from argparse import Namespace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from agent_tools import coord, coord_checks, coord_run, coord_save, lane_open
from plugin.hooks import common
from plugin.hooks import coord_restart as hook
from tasks.coord_restart_config import RestartConfig
from tasks.projects import load_project
from tests.coord_support import CoordCase

T0 = datetime(2027, 1, 15, 8, 0, tzinfo=timezone.utc)
STAMP = "2027-01-15T08:00:00Z"
CONFIRM = "python -m agent_tools coord saved --project demo"


def said(uuid, *blocks, mid=None, stop="end_turn", at=STAMP):
    return {"type": "assistant", "uuid": uuid, "timestamp": at, "message": {
        "id": mid or uuid, "role": "assistant", "content": list(blocks), "stop_reason": stop,
        "usage": {"cache_read_input_tokens": 10}}}


def person(uuid, words, at=STAMP):
    return {"type": "user", "uuid": uuid, "timestamp": at, "message": {"role": "user", "content": words}}


def call(cid, name="Bash", **given):
    return {"type": "tool_use", "id": cid, "name": name, "input": given}


def result(uuid, cid, out="ok", error=False):
    return {"type": "user", "uuid": uuid, "timestamp": STAMP, "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": cid, "content": out, **({"is_error": True} if error else {})}]}}


def text(words):
    return {"type": "text", "text": words}


def saved(*before):
    """A session idle after a confirmed save: talk, then the confirm's call, its result and one closing reply."""
    return [*(said(f"a{i}", text("x")) for i in range(5)), *before, said("c1", call("t1", command=CONFIRM)),
            result("r1", "t1"), said("z1", text("Saved."))]


class RestartCase(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(self.tmp / "records")}))
        self.transcript = self.tmp / "t.jsonl"
        self.markers = self.tmp / "gpu-run"
        self.markers.mkdir()
        self.alive = {100, 101}
        self.table = {1: (0, "init"), 50: (1, "WindowsTerminal.exe"), 100: (50, "node"), 101: (100, "mcp")}
        self.idle, self.now = 10_000.0, T0 + timedelta(seconds=5_000)
        self.fg = coord_checks.Unread("the focused window is not read on linux")
        self.record = {"pid": 100, "start": "t100", "session_id": "s1", "transcript_path": str(self.transcript),
                       "model": "m", "effort": "e", "cwd": str(self.tmp)}
        self.save = {"session_id": "s1", "confirmed_utc": STAMP, "after_uuid": "a4", "notes_hash": "n1",
                     "board_hash": "b1", "questions": ["q1: may the release go out? context: tag v2 waits"],
                     "running": ["job j1: dispatch status", "measurement bench M-80"], "tree": [[101, "t101"]]}
        self.write(saved())

    def write(self, rows, raw=""):
        self.transcript.write_text("".join(json.dumps(r) + "\n" for r in rows) + raw, encoding="utf-8")
        os.utime(self.transcript, (T0.timestamp(), T0.timestamp()))

    def input_idle(self):
        if isinstance(self.idle, Exception):
            raise self.idle
        return self.idle

    def foreground(self):
        if isinstance(self.fg, Exception):
            raise self.fg
        return self.fg

    def readers(self):
        return coord_checks.Readers(table=lambda: dict(self.table), start_of=lambda pid: f"t{pid}",
                                    is_alive=lambda pid: pid in self.alive, input_idle=self.input_idle,
                                    markers=self.markers, clock=lambda: self.now.timestamp(), foreground=self.foreground)

    def never(self, save=None, cfg=None):
        return coord_checks.never_while(cfg or RestartConfig(), self.record, save or self.save, self.readers())

    def mark(self, pid, label, parent=1):
        self.alive.add(pid)
        self.table[pid] = (parent, "python")
        (self.markers / f"{pid}-x.run").write_text(f"{pid} t{pid}\n{label}\n", encoding="utf-8")


class NeverWhileTests(RestartCase):

    def test_each_condition_passes_refuses_and_refuses_when_unreadable(self):
        """A listed open question never refuses; an open AskUserQuestion refuses as an open tool call."""
        helpers = self.tmp / "s1" / "side"
        bg = call("b1", command="make", run_in_background=True)
        agent = call("b2", "Agent", prompt="look", run_in_background=True)
        launched = "Async agent launched successfully.\nagentId: a1b2c3 (This is an internal ID for your use)"
        rows = {
            "pass": (saved(), {}, None),
            "AskUserQuestion open": ([*saved(), said("q", call("t9", "AskUserQuestion"), stop="tool_use")], {},
                                     "a tool call is open (AskUserQuestion)"),
            "transcript does not parse": (None, {"raw": "{no\n"}, "a tool call is open cannot be read"),
            "helper call open": ([*saved(), said("h", call("t8", "Task"), stop="tool_use")], {}, "a helper runs: its call"),
            "helper wrote lately": (saved(), {"helper": 0}, "a helper runs: a.jsonl"),
            "helper wrote long ago": (saved(), {"helper": 4_000}, None),
            "helpers unreadable": (saved(), {"rglob": True}, "a helper runs cannot be read"),
            "background, no notice": (saved(said("g", bg), result("g1", "b1", "running with ID: bx7")), {},
                                      "bx7 has no completion notice"),
            "background, its notice": (saved(said("g", bg), result("g1", "b1", "running with ID: bx7"),
                                             person("n1", "<task-notification>bx7 done</task-notification>")), {}, None),
            "background, notice queued mid-turn": (saved(said("g", bg), result("g1", "b1", "running with ID: bx7"), {
                "type": "attachment", "uuid": "q1", "timestamp": STAMP, "attachment": {
                    "type": "queued_command", "prompt": "<task-notification>bx7 done</task-notification>"}}), {}, None),
            "background, queue-operation row only": (saved(said("g", bg), result("g1", "b1", "running with ID: bx7"), {
                "type": "queue-operation", "operation": "enqueue", "timestamp": STAMP,
                "content": "<task-notification>bx7 done</task-notification>"}), {}, "bx7 has no completion notice"),
            "background, stopped": (saved(said("g", bg), result("g1", "b1", "running with ID: bx7"),
                                          said("s", call("k1", "TaskStop", task_id="bx7")),
                                          result("s1", "k1", "Successfully stopped task: bx7 (make)")), {}, None),
            "background, stop failed": (saved(said("g", bg), result("g1", "b1", "running with ID: bx7"),
                                              said("s", call("k1", "TaskStop", task_id="bx7")),
                                              result("s1", "k1", "Failed to stop task bx7", error=True)), {},
                                        "bx7 has no completion notice"),
            "background agent, no notice": (saved(said("g", agent), result("g1", "b2", launched)), {},
                                            "a1b2c3 has no completion notice"),
            "background agent, its notice": (saved(said("g", agent), result("g1", "b2", launched),
                                                   person("n1", "<task-notification>a1b2c3 done</task-notification>")),
                                             {}, None),
            "background, no id": (saved(said("g", bg), result("g1", "b1", "started")), {},
                                  "a background command runs cannot be read"),
            "a process in the tree": (saved(), {"table": {102: (101, "sleep")}}, "pid 102 (sleep)"),
            "tree not listed": (saved(), {"empty": True}, "a background command runs cannot be read"),
            "measurement not listed": (saved(), {"marker": (300, "other run")}, "the save does not list"),
            "measurement listed": (saved(), {"marker": (300, "bench M-80")}, None),
            "markers unreadable": (saved(), {"markers": True}, "a measurement runs cannot be read"),
            "user entry lately": ([*saved()[:-1], person("p", "hi", at="2027-01-15T09:22:30Z"), saved()[-1]], {},
                                  "a user entry within 120 s"),
            "user entry, no time": ([*saved()[:-1], person("p", "hi", at="later"), saved()[-1]], {},
                                    "a person is typing cannot be read"),
            "input idle under": (saved(), {"idle": 30.0}, "the machine's input has been idle 30 s, under 120 s"),
            "input idle unreadable": (saved(), {"idle": coord_checks.Unread("Wayland")}, "typing cannot be read: Wayland"),
            "last entry not a reply": (saved()[:-1], {}, "the session is busy"),
            "changed lately": (saved(), {"mtime": 30}, "changed within 60 s"),
        }
        for name, (rows_, how, want) in rows.items():
            with self.subTest(name), contextlib.ExitStack() as stack:
                self.write(rows_ or saved(), how.get("raw", ""))
                if "mtime" in how:
                    stamp = self.now.timestamp() - how["mtime"]
                    os.utime(self.transcript, (stamp, stamp))
                if "helper" in how:
                    helpers.mkdir(parents=True, exist_ok=True)
                    (helpers / "a.jsonl").write_text("{}", encoding="utf-8")
                    stamp = self.now.timestamp() - how["helper"]
                    os.utime(helpers / "a.jsonl", (stamp, stamp))
                if how.get("rglob"):
                    helpers.mkdir(parents=True, exist_ok=True)
                    stack.enter_context(mock.patch.object(Path, "rglob", side_effect=OSError("denied")))
                saved_table, saved_idle = dict(self.table), self.idle
                self.table.update(how.get("table", {}))
                if how.get("empty"):
                    self.table = {}
                if "marker" in how:
                    self.mark(*how["marker"])
                if how.get("markers"):
                    self.markers.rmdir()
                    self.markers.write_text("", encoding="utf-8")
                self.idle = how.get("idle", self.idle)
                found = self.never()
                self.assertTrue(found is None if want is None else want in (found or ""), found)
                self.table, self.idle = saved_table, saved_idle
                for path in [*self.markers.glob("*.run")] if self.markers.is_dir() else [self.markers]:
                    path.unlink()
                if not self.markers.is_dir():
                    self.markers.mkdir()
                if helpers.exists():
                    (helpers / "a.jsonl").unlink(missing_ok=True)

    def test_a_measurement_in_the_clients_tree_refuses_though_the_save_lists_it_and_busy_unreadable(self):
        self.mark(300, "bench M-80", parent=100)
        ctx = coord_checks.Context(RestartConfig(), self.record, self.save, self.transcript, self.readers())
        self.assertIn("in the client's tree", coord_checks.measurement([], ctx))
        with self.assertRaises(coord_checks.Unread):
            coord_checks.busy(saved(), ctx._replace(transcript=self.tmp / "gone.jsonl"))

    def test_on_the_owners_word_typing_and_the_idle_time_are_left_out_and_the_other_checks_stay(self):
        owner = {**self.save, "owner": True}
        bg = said("g", call("b1", command="make", run_in_background=True))
        lately = [*saved()[:-1], person("p", "hi", at="2027-01-15T09:22:30Z"), saved()[-1]]
        for name, rows, idle, mtime, want in (
                ("a user entry within input_idle_s", lately, 10_000.0, 5_000, "a user entry within 120 s"),
                ("input idle under input_idle_s", saved(), 30.0, 5_000, "idle 30 s, under 120 s"),
                ("the transcript changed within idle_s", saved(), 10_000.0, 30, "changed within 60 s"),
                ("the last entry is not a reply", saved()[:-1], 10_000.0, 5_000, "the session is busy"),
                ("a background command runs", saved(bg, result("g1", "b1", "running with ID: bx7")), 10_000.0, 5_000,
                 "bx7 has no completion notice")):
            with self.subTest(name):
                self.write(rows)
                os.utime(self.transcript, (self.now.timestamp() - mtime,) * 2)
                self.idle = idle
                self.assertIn(want, self.never() or "")
                found = self.never(owner)
                self.assertTrue(want in (found or "") if "busy" in want or "bx7" in want else found is None, found)

    def test_the_focused_window_decides_the_typing_wait_and_the_log_names_the_rule(self):
        """2027-01-02: refused with input 0, 30 and 9 s old while the owner worked in another window. The session's
        terminal is pid 100's parent 50; a window that cannot be read keeps the machine-wide input_idle_s."""
        focus_host = {60: (50, "C:\\Windows\\System32\\conhost.exe")}
        other_host = {61: (62, "conhost.exe"), 62: (1, "cmd.exe")}
        base = dict(self.table)
        for name, fg, idle, table, want, rule in (
                ("focused, typing", 50, 10.0, {}, "the coordinator's window has the focus and its input has been idle "
                                                  "10 s, under 30 s", "focused"),
                ("focused through its console host", 60, 10.0, focus_host, "has the focus and its input", "focused"),
                ("focused, idle past focus_idle_s", 50, 40.0, {}, None, "focused"),
                ("another window, fresh input", 999, 0.0, {999: (1, "code.exe")}, None, "not focused"),
                ("another terminal's console host, fresh input", 61, 0.0, other_host, None, "not focused"),
                ("unreadable window", coord_checks.Unread("no window has the focus"), 30.0, {},
                 "the machine's input has been idle 30 s, under 120 s", "unread"),
                ("the session not in the table", 50, 30.0, {100: None}, "the machine's input has been idle 30 s",
                 "unread")):
            with self.subTest(name):
                self.fg, self.idle, seen = fg, idle, {}
                self.table = {k: v for k, v in {**base, **table}.items() if v is not None}
                found = coord_checks.never_while(RestartConfig(), self.record, self.save, self.readers(), seen)
                self.assertTrue(found is None if want is None else want in (found or ""), found)
                self.assertEqual(seen, {"window": rule, "input_idle": round(idle)})

    def test_the_tree_at_the_confirm_leaves_out_the_confirms_own_process(self):
        self.table.update({102: (101, "x"), 5: (102, "python")})
        self.assertEqual(coord_checks.tree_now(100, 5, self.readers()), [[101, "t101"], [102, "t102"]])
        self.assertEqual(coord_checks.tree_now(None, 5, self.readers()), [])

    def test_each_os_idle_reader_and_each_unreadable_reading(self):
        def ran(out):
            return lambda argv, **kw: SimpleNamespace(stdout=out)

        found = lambda name: "/bin/" + name  # noqa: E731
        idle = coord_checks.input_idle
        self.assertEqual(idle("macos", ran('| "HIDIdleTime" = 42000000000\n'), {}, found), 42.0)
        self.assertEqual(idle("linux", ran("1500\n"), {"DISPLAY": ":0"}, found), 1.5)
        for name, os_name, run, env, which in (
                ("wayland", "linux", ran("1"), {"DISPLAY": ":0", "WAYLAND_DISPLAY": "w"}, found),
                ("no display", "linux", ran("1"), {}, found),
                ("no xprintidle", "linux", ran("1"), {"DISPLAY": ":0"}, lambda n: None),
                ("no ioreg answer", "macos", ran("nothing"), {}, found),
                ("tool fails", "linux", mock.Mock(side_effect=OSError("x")), {"DISPLAY": ":0"}, found)):
            with self.subTest(name), self.assertRaises(coord_checks.Unread):
                idle(os_name, run, env, which)
        with mock.patch.object(coord_checks, "_windows_idle", return_value=7.0):
            self.assertEqual(idle("windows"), 7.0)
        for os_name in ("macos", "linux"):
            with self.subTest(os_name), self.assertRaises(coord_checks.Unread):
                coord_checks.foreground_pid(os_name)
        with mock.patch.object(coord_checks, "_windows_foreground", return_value=50):
            self.assertEqual(coord_checks.foreground_pid("windows"), 50)


class RunCase(RestartCase):

    def setUp(self):
        super().setUp()
        self.start = self.tmp / "start.txt"
        self.start.write_text("You are {coordinator}. Run agent_tools start; read the notes and the board.",
                              encoding="utf-8")
        self.proj = SimpleNamespace(name="demo", root=self.tmp, profile=None)
        self.rule = SimpleNamespace(coordinator="coord1", restart=RestartConfig(start_file=str(self.start), min_turns=1))
        self.where = self.tmp / "records" / "lanes" / "demo-coord1.json"
        coord_save.write_json(self.where, {k: v for k, v in self.record.items() if k not in ("session_id", "transcript_path")})
        coord_save.write_json(coord_save.session_path(self.where), {"session_id": "s1", "transcript_path": str(self.transcript)})
        coord_save.write_json(coord_save.save_path("demo", "coord1"), self.save)
        self.told, self.killed, self.opened, self.slept, self.started = [], [], [], [], []
        self.fresh, self.fixed, self.stops = 200, 1_000, True

    def kill(self, pid):
        self.killed.append(pid)
        if self.stops:
            self.alive.discard(pid)

    def open(self, proj, lane, model, effort, start_file, cwd=None, coord=False, wait=None):
        self.opened.append(Path(start_file).read_text(encoding="utf-8"))
        if isinstance(self.fresh, Exception):
            raise self.fresh
        if self.fresh:
            self.alive.add(self.fresh)
            lane_open.write_record(self.where, {"pid": self.fresh, "start": f"t{self.fresh}"})
        else:
            lane_open.write_record(self.where, {})
        return ["opened"]

    def fixed_size(self, text):
        if isinstance(self.fixed, Exception):
            raise self.fixed
        return self.fixed

    def env(self):
        def start(argv, log, cwd, env, flags, fallback):
            self.started.append((argv, env))
            return 555

        return coord_run.Env(self.readers(), lambda: ("n1", "b1"), lambda: [],
                             lambda key, line: self.told.append(line) or True, self.fixed_size, start=start,
                             kill=self.kill, open=self.open, sleep=self.slept.append, now=lambda: self.now)

    def request(self, **more):
        coord_save.write_json(coord_run.path_of(self.proj, self.rule, "restart"),
                              {"confirmed_utc": STAMP, "record": str(self.where), "retries": 0, **more})

    def read(self, kind):
        return coord_save.read_json(coord_run.path_of(self.proj, self.rule, kind))

    def restart(self):
        return coord_run.run(self.proj, self.rule, self.env())


class HandoffAndRunTests(RunCase):

    def test_the_hooks_handoff_starts_the_run_outside_the_tree_once_per_save_and_only_on_a_save_that_holds(self):
        self.assertEqual(coord_run.handoff(self.proj, self.rule, self.where, self.save, self.env()), 555)
        argv, env = self.started[0]
        self.assertEqual(argv[1:], ["-m", "agent_tools", "coord", "restart", "--run", "--project", "demo"])
        self.assertNotIn(coord_save.RECORD_ENV, env)
        self.assertEqual((self.read("restart")["run_pid"], self.read("restart")["run_start"]), (555, "t555"))
        self.assertIsNone(coord_run.handoff(self.proj, self.rule, self.where, self.save, self.env()))
        coord_run.path_of(self.proj, self.rule, "restart").unlink()
        self.assertIsNone(coord_run.handoff(self.proj, self.rule, self.where, {**self.save, "notes_hash": "n9"}, self.env()))
        self.assertEqual((len(self.started), self.read("restart")), (1, {}))

    def test_on_the_owners_word_the_run_waits_out_the_hooks_chain_runs_at_the_cap_and_counts_no_restart(self):
        """handoff lists the hook's chain under the recorded pid (me 300 and its parent 301); the run polls while one of
        them runs with its start time in place of the idle wait, and at max_per_day it still restarts and adds no time
        to the done file."""
        self.table.update({301: (100, "bash"), 300: (301, "python")})
        self.alive |= {300, 301}
        owner = {**self.save, "owner": True}
        coord_save.write_json(coord_save.save_path("demo", "coord1"), owner)
        self.assertEqual(coord_run.handoff(self.proj, self.rule, self.where, owner, self.env(), me=300), 555)
        self.assertEqual(self.read("restart")["wait_pids"], [[300, "t300"], [301, "t301"]])
        day = [coord_run._utc(self.now - timedelta(hours=h)) for h in (1, 2, 3)]
        coord_save.write_json(coord_run.path_of(self.proj, self.rule, "done"), {"utc": day})

        def sleep(seconds):
            self.slept.append((seconds, 300 in self.alive, bool(self.killed)))
            self.alive -= {300, 301} if len(self.slept) == 2 else set()

        with mock.patch.object(coord_checks, "never_while", return_value=None):
            lines = coord_run.run(self.proj, self.rule, self.env()._replace(sleep=sleep))
        self.assertIn("restarted;", lines[0])
        self.assertEqual(self.slept[:2], [(coord_run.POLL_S, True, False)] * 2)
        self.assertEqual(self.slept[2][1:], (False, True), "the stop comes once the chain has exited")
        self.assertEqual(self.read("done"), {"utc": day, "confirmed_utc": STAMP})

    def test_the_run_waits_since_the_confirm_then_stops_only_the_recorded_pid_and_opens_once_it_no_longer_runs(self):
        """The run is outside the client's tree: the stop ends pid 100's tree and the run still opens the fresh session."""
        self.now = T0 + timedelta(seconds=100)
        self.request()
        with mock.patch.object(coord_checks, "never_while", return_value=None):
            lines = self.restart()
        self.assertEqual((self.slept[0], self.killed, len(self.opened)), (20.0, [100], 1), lines)
        self.assertIn("q1: may the release go out? context: tag v2 waits", self.opened[0])
        self.assertIn("job j1: dispatch status", self.opened[0])
        self.assertTrue(self.opened[0].startswith("You are coord1."))
        self.assertEqual((self.read("restart"), len(self.read("done")["utc"])), ({}, 1))
        for name, record, killed in (("another start time", {"start": "tOLD"}, []), ("pid gone", {"pid": 999}, [])):
            with self.subTest(name), mock.patch.object(coord_checks, "never_while", return_value=None):
                self.killed, self.opened, self.alive = [], [], {100, 101}
                coord_save.write_json(self.where, {**self.record, **record})
                self.request()
                self.restart()
                self.assertEqual((self.killed, len(self.opened)), (killed, 1))
        coord_run.path_of(self.proj, self.rule, "done").unlink()
        self.fg, self.slept, self.alive, self.now = 999, [], {100, 101}, T0 + timedelta(seconds=40)
        coord_save.write_json(self.where, self.record)
        self.request()
        with mock.patch.object(coord_checks, "never_while", return_value=None):
            self.assertIn("restarted;", self.restart()[0])
        self.assertEqual(self.slept[0], 20.0, "a window that can be read waits idle_s 60, not input_idle_s 120")

    def test_a_stop_that_does_not_take_holds_and_opens_nothing(self):
        self.stops = False
        self.request()
        with mock.patch.object(coord_checks, "never_while", return_value=None):
            self.restart()
        self.assertEqual((self.killed, self.opened), ([100], []))
        self.assertIn("still runs 60 s after the stop", self.read("hold")["why"])
        self.assertIn("restart held", self.told[0])

    def test_a_failed_start_holds_with_the_resume_line_and_clear_hold_lifts_it(self):
        for name, fresh, why in (("launcher fails", lane_open.LaneOpenError("no wt.exe"), "did not start: no wt.exe"),
                                 ("no pid", 0, "no pid in"), ("exits at once", 201, "exited within 120 s")):
            with self.subTest(name), mock.patch.object(coord_checks, "never_while", return_value=None):
                self.fresh, self.alive = fresh, {100, 101}
                coord_save.write_json(self.where, self.record)
                self.request()
                if name == "exits at once":
                    self.open = lambda *a, **k: lane_open.write_record(self.where, {"pid": 201, "start": "t201"})
                self.restart()
                held = self.read("hold")
                self.assertIn(why, held["why"])
                self.assertEqual((held["session_id"], held["resume"].endswith("--model m --effort e --resume s1")),
                                 ("s1", True))
                self.assertIn("--resume s1", self.told[-1])
                self.assertIn("--resume s1", coord_save.read_json(coord_save.save_path("demo", "coord1"))["resume"])
                self.request()
                self.assertIn("held", self.restart()[0])
                coord_run.path_of(self.proj, self.rule, "hold").unlink()
                self.__dict__.pop("open", None)

    def test_each_cap_and_a_stale_save_refuse_and_mark_the_request(self):
        def recent(n, age):
            coord_save.write_json(coord_run.path_of(self.proj, self.rule, "done"),
                                  {"utc": [coord_run._utc(self.now - timedelta(hours=age))] * n})

        for name, change, want in (
                ("hold", lambda: coord_save.write_json(coord_run.path_of(self.proj, self.rule, "hold"), {"why": "x"}),
                 "held (x)"),
                ("max_per_day", lambda: recent(3, 2), "max_per_day"),
                ("min_turns", lambda: setattr(self, "rule", SimpleNamespace(coordinator="coord1", restart=RestartConfig(
                    start_file=str(self.start), min_turns=50))), "under min_turns 50"),
                ("fixed context past the size", lambda: setattr(self, "fixed", 150_000), "already pass 150,000"),
                ("fixed context unread", lambda: setattr(self, "fixed", coord_checks.Unread("no role")), "no role"),
                ("a message after the confirm", lambda: self.write([*saved(), person("u9", "wait")]), "does not hold"),
                ("a condition", lambda: setattr(self, "idle", 5.0), "a person is typing")):
            with self.subTest(name):
                change()
                self.request()
                self.assertIn(want, self.restart()[0])
                if name == "max_per_day":
                    self.assertEqual(self.read("restart"), {}, "no retry runs before the cap frees")
                else:
                    self.assertIn(want, self.read("restart")["refused"])
                self.assertEqual((self.killed, self.opened), ([], []))
                for kind in ("hold", "done"):
                    coord_run.path_of(self.proj, self.rule, kind).unlink(missing_ok=True)
                self.rule = SimpleNamespace(coordinator="coord1", restart=RestartConfig(start_file=str(self.start), min_turns=1))
                self.fixed, self.idle = 1_000, 10_000.0
                self.write(saved())
        recent(3, 25)
        self.request()
        with mock.patch.object(coord_checks, "never_while", return_value=None):
            self.assertIn("restarted", self.restart()[0])

    def test_after_a_refusal_for_typing_the_run_reads_every_check_each_poll_until_a_pass_a_stale_save_or_its_end(self):
        """2027-01-02: a save refused for typing at 02:16 was read again only by the sweep, at 02:17 and 02:27. Now the
        detached run reads every check again each typing_poll_s for up to 10 minutes, counting no retry and logging
        one line; a newer save's request ends it without a write, and a /clear by hand drops the request."""
        newer = "2027-01-15T08:30:00Z"
        for name, at, change, want, polls, events in (
                ("a pass inside the polling window", 3, lambda: setattr(self, "idle", 10_000.0), "restarted;", 3,
                 [("restarted", "focused", 10_000)]),
                ("a stale save during the polling", 2, lambda: self.write([*saved(), person("u9", "wait")]),
                 "does not hold", 2, [("refused", None, None)]),
                ("a newer save's request during the polling", 2, lambda: self.request(confirmed_utc=newer),
                 "a newer save's request", 2, []),
                ("a /clear by hand during the polling", 2, lambda: coord_save.write_json(coord_save.session_path(
                    self.where), {"session_id": "s2", "transcript_path": str(self.transcript)}), None, 2,
                 [("cleared", None, None)]),
                ("the polling's end", None, None, "has the focus and its input has been idle 5 s, under 30 s", 30,
                 [("refused", "focused", 5)])):
            with self.subTest(name):
                self.fg, self.idle, self.alive, self.opened, slept = 50, 5.0, {100, 101}, [], []
                self.write(saved())
                coord_save.write_json(self.where, self.record)
                coord_save.write_json(coord_save.session_path(self.where),
                                      {"session_id": "s1", "transcript_path": str(self.transcript)})
                coord_save.log_path("demo", "coord1").unlink(missing_ok=True)
                coord_run.path_of(self.proj, self.rule, "done").unlink(missing_ok=True)
                self.request()

                def sleep(seconds, slept=slept, at=at, change=change):
                    slept.append(seconds)
                    if seconds == self.rule.restart.typing_poll_s and slept.count(seconds) == at:
                        change()

                lines = coord_run.run(self.proj, self.rule, self.env()._replace(sleep=sleep))
                self.assertTrue(lines == [] if want is None else want in lines[0], lines)
                self.assertEqual(slept.count(20), polls)
                rows = [json.loads(x) for x in coord_save.log_path("demo", "coord1").read_text("utf-8").splitlines()] \
                    if coord_save.log_path("demo", "coord1").exists() else []
                self.assertEqual([(r["event"], r.get("window"), r.get("input_idle")) for r in rows], events)
                self.assertEqual([r.get("polls") for r in rows if r["event"] != "cleared"],
                                 [polls] * len([r for r in rows if r["event"] != "cleared"]))
                left = self.read("restart")
                if name.startswith("a /clear"):
                    self.assertEqual(left, {})
                elif name.startswith("a newer"):
                    self.assertEqual((left["confirmed_utc"], "refused" in left), (newer, False))
                elif events[0][0] == "refused":
                    self.assertEqual((left["retries"], want in left["refused"]), (0, True), "no poll uses up a retry")


class ClearedByHandTests(RunCase):

    def test_a_request_whose_session_was_cleared_by_hand_is_dropped_at_once_but_a_save_that_fails_in_its_session_is_refused(self):
        """12-31: the save was confirmed for s1, /clear made s2, and the run refused twice with 'no confirmed save for
        this session'. A save that fails to hold in its own session (a message after the confirm) keeps its refusal."""
        for name, session, change, dropped in (
                ("cleared by hand", "s2", lambda: None, True),
                ("a message after the confirm in the same session", "s1",
                 lambda: self.write([*saved(), person("u9", "wait")]), False)):
            with self.subTest(name):
                coord_save.write_json(coord_save.session_path(self.where),
                                      {"session_id": session, "transcript_path": str(self.transcript)})
                change()
                self.request()
                self.told.clear()
                coord_save.log_path("demo", "coord1").unlink(missing_ok=True)
                with mock.patch.object(coord_run.coord_hold, "release", return_value="") as release, \
                        mock.patch.object(coord_checks, "never_while", return_value=None):
                    lines = self.restart()
                events = [json.loads(x) for x in coord_save.log_path("demo", "coord1").read_text("utf-8").splitlines()]
                self.assertEqual((self.killed, self.opened, self.told), ([], [], []))
                if dropped:
                    self.assertEqual((lines, self.read("restart"), release.call_count), ([], {}, 1))
                    self.assertEqual([(e["event"], e["reason"].split(":")[0]) for e in events],
                                     [("cleared", "cleared by hand")])
                else:
                    self.assertIn("does not hold", lines[0])
                    self.assertIn("does not hold", self.read("restart")["refused"])
                    self.assertEqual(([e["event"] for e in events], release.call_count), (["refused"], 0))


class SweepTests(RunCase):

    def sweep(self):
        with mock.patch.object(coord_run, "record_path", return_value=self.where):
            return coord_run.sweep(self.proj, self.rule, self.env())

    def test_the_sweep_carries_out_a_save_whose_handoff_died_or_never_ran_and_leaves_a_live_run(self):
        self.request(run_pid=555, run_start="t555")
        self.alive.add(555)
        self.assertIn("a restart run is on", self.sweep()[0])
        self.alive.discard(555)
        with mock.patch.object(coord_checks, "never_while", return_value=None):
            self.assertIn("restarted;", self.sweep()[0])
            self.assertEqual(self.read("done")["confirmed_utc"], STAMP)
            self.alive, self.opened = {100, 101}, []
            coord_save.write_json(self.where, self.record)
            self.assertIn("restarted already", self.sweep()[0], "the session file still names s1: no second restart")
            self.assertIsNone(coord_run.handoff(self.proj, self.rule, self.where, self.save, self.env()))
            self.assertEqual((self.read("restart"), self.opened, self.started), ({}, [], []))
            coord_run.path_of(self.proj, self.rule, "done").unlink()
            self.now = T0 + timedelta(seconds=60)
            self.assertIn("waits for its handoff", self.sweep()[0], "the window unread: input_idle_s 120 applies")
            self.fg = 999
            self.assertIn("restarted;", self.sweep()[0], "the window read: idle_s 60 applies")
        self.assertEqual(len(self.opened), 1)

    def test_a_refused_request_is_retried_at_most_max_retries_times_then_dropped_and_a_dead_run_counts_none(self):
        self.idle = 5.0
        self.request(run_pid=555, run_start="t555")
        self.assertIn("a person is typing", self.sweep()[0])
        self.assertEqual(self.read("restart")["retries"], 0)
        for n in range(1, 7):
            self.assertIn("a person is typing", self.sweep()[0])
            self.assertEqual(self.read("restart")["retries"], n)
        self.assertIn("dropped after 6 retries", self.sweep()[0])
        self.assertEqual((self.read("restart"), self.killed, len(self.told)), ({}, [], 2))
        self.assertNotIn(self.rule.restart.typing_poll_s, self.slept, "the sweep's runs read once and do not poll")
        self.assertIn("refused twice", self.told[0])
        self.assertIn("refused 7 times", self.told[1])

    def test_a_restart_refused_twice_for_the_same_reason_sends_it_once_and_a_new_reason_counts_again(self):
        self.request()
        for idle, told in ((5.0, 0), (5.0, 1), (5.0, 1), (6.0, 1), (6.0, 2)):
            self.idle = idle
            self.restart()
            self.assertEqual(len(self.told), told, (idle, self.told))
        self.assertIn("refused twice for the same reason: a person is typing", self.told[0])
        self.idle = 7.0
        self.restart()
        self.assertEqual(len(self.told), 2)

    def test_past_the_size_with_no_save_the_sweep_tells_once_per_crossing_and_stops_nothing(self):
        coord_save.write_json(coord_save.save_path("demo", "coord1"), {"session_id": "s1", "asks": 2})
        for size, said_, told in ((200_000, "nothing stopped", 1), (200_000, "nothing stopped", 1),
                                  (10, "under the size", 1), (200_000, "nothing stopped", 2)):
            with mock.patch.object(coord_run.context_warn, "advance", return_value=(30, 0, {"size": size})):
                self.assertIn(said_, self.sweep()[0])
            self.assertEqual(len(self.told), told)
        self.assertEqual((self.killed, self.opened), ([], []))


class TriggerTests(CoordCase):

    def test_the_stop_hook_hands_off_only_on_a_confirmed_save_and_the_command_line_reaches_restart(self):
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "restart": {}})
        records = self.tmp / "records"
        self.enterContext(mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(records)}))
        record = records / "lanes" / "demo-lane1.json"
        coord_save.write_json(record, {"pid": 7})
        coord_save.write_json(coord_save.session_path(record), {"session_id": "s1", "transcript_path": "t"})
        ns = common.parse(self.argv())
        for save, reason, calls in (({"confirmed_utc": STAMP}, None, 1), ({"confirmed_utc": STAMP}, "ask", 0),
                                    ({}, None, 0)):
            with self.subTest(save=save, reason=reason), \
                    mock.patch.object(coord_save, "on_stop", return_value=(reason, None)), \
                    mock.patch.object(coord_run, "handoff") as handoff:
                coord_save.write_json(coord_save.save_path("demo", "lane1"), save)
                hook.run(ns, {"hook_event_name": "Stop", "session_id": "s1"}, {coord_save.RECORD_ENV: str(record)},
                         handoff_env=lambda *a: None)
                self.assertEqual(handoff.call_count, calls)
        load = lambda name: load_project(name, self.projects)  # noqa: E731
        base = dict(action="restart", project="demo", run=False, clear_hold=False, install=False, apply=False, os=None)
        hold = coord_run.path_of(load("demo"), load("demo").coordination, "hold")
        coord_save.write_json(hold, {"why": "x"})
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(coord.main(Namespace(**{**base, "clear_hold": True}), load=load), 0)
            self.assertEqual(coord.main(Namespace(**{**base, "install": True, "os": "linux"}), load=load), 0)
        self.assertFalse(hold.exists())
        self.assertIn("coord restart --project demo", out.getvalue())
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state"})
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(coord.main(Namespace(**base), load=load), 2)
        self.assertIn("sets no coordination.restart", err.getvalue())

    def test_the_resume_line_takes_launch_resume_with_the_session_filled(self):
        with mock.patch.object(coord_run.lane_config, "launch", return_value={"resume": ["cl", "-n", "{lane}", "-r", "{session}"]}):
            self.assertEqual(coord_run.resume_line(None, {"lane": "c1"}, "s9"), "cl -n c1 -r s9")


if __name__ == "__main__":
    unittest.main()
