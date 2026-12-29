"""ADR-0206's never-while checks from fakes: each condition's pass, refuse and unreadable rows, and each OS's idle reader."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from agent_tools import coord_checks
from tasks.coord_restart_config import RestartConfig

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


def result(uuid, cid, out="ok"):
    return {"type": "user", "uuid": uuid, "timestamp": STAMP, "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": cid, "content": out}]}}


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
        self.table = {1: (0, "init"), 100: (1, "node"), 101: (100, "mcp")}
        self.idle, self.now = 10_000.0, T0 + timedelta(seconds=5_000)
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

    def readers(self):
        return coord_checks.Readers(table=lambda: dict(self.table), start_of=lambda pid: f"t{pid}",
                                    is_alive=lambda pid: pid in self.alive, input_idle=self.input_idle,
                                    markers=self.markers, clock=lambda: self.now.timestamp())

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
            "background, no id": (saved(said("g", bg), result("g1", "b1", "started")), {},
                                  "a background command runs cannot be read"),
            "a process in the tree": (saved(), {"table": {102: (101, "sleep")}}, "pid 102 (sleep)"),
            "tree not listed": (saved(), {"empty": True}, "a background command runs cannot be read"),
            "measurement not listed": (saved(), {"marker": (300, "other run")}, "the save does not list"),
            "measurement listed": (saved(), {"marker": (300, "bench M-80")}, None),
            "markers unreadable": (saved(), {"markers": True}, "a measurement runs cannot be read"),
            "user entry lately": ([*saved()[:-1], person("p", "hi", at="2027-01-15T09:20:00Z"), saved()[-1]], {},
                                  "a user entry within 600 s"),
            "user entry, no time": ([*saved()[:-1], person("p", "hi", at="later"), saved()[-1]], {},
                                    "a person is typing cannot be read"),
            "input idle under": (saved(), {"idle": 30.0}, "idle 30 s, under 600 s"),
            "input idle unreadable": (saved(), {"idle": coord_checks.Unread("Wayland")}, "typing cannot be read: Wayland"),
            "last entry not a reply": (saved()[:-1], {}, "the session is busy"),
            "changed lately": (saved(), {"mtime": 100}, "changed within 300 s"),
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


if __name__ == "__main__":
    unittest.main()
