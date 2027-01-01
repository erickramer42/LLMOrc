"""ADR-0206's owner-only restart: origins at each stage, the held notifier lines, their release and the log."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from agent_tools import coord, coord_checks, coord_run, coord_save
from plugin.hooks import common
from plugin.hooks import coord_restart as hook
from tasks import coord_hold, dispatch_notify, pipe_inbox, pr_notify
from tasks.board import Board
from tasks.coord_restart_config import RestartConfig, parse
from tasks.projects import load_project
from tests.coord_support import CoordCase
from tests.test_coord_restart import RunCase, call, result, said, saved, text

LATE = "2027-01-15T09:22:30Z"
ORIGINS = (("peer", {"kind": "peer", "from": "lead@host", "name": "lead", "body": "go"}, True),
           ("task notification", {"kind": "task-notification"}, True),
           ("owner", None, False),
           ("origin kind unread", {"kind": 7}, False),
           ("origin not an object", "peer", False))


def line(uuid, origin, at=LATE):
    row = {"type": "user", "uuid": uuid, "timestamp": at, "message": {"role": "user", "content": "a line"}}
    return row if origin is None else {**row, "origin": origin}


def log_events(project="demo", coordinator="coord1"):
    where = coord_save.log_path(project, coordinator)
    rows = [json.loads(x) for x in where.read_text(encoding="utf-8").splitlines()] if where.exists() else []
    assert all(r.get("utc") for r in rows), rows
    return rows


class HoldCase(RunCase):

    def setUp(self):
        super().setUp()
        self.small = SimpleNamespace(coordinator="coord1", restart=RestartConfig(min_turns=1, context_tokens=1))
        self.box = self.tmp / "box.json"
        self.inbox("old")
        self.sent, self.refuse = [], ""

    def inbox(self, socket):
        self.box.write_text(json.dumps({"socket": socket, "token": "k"}), encoding="utf-8")

    def deliver(self, to, lines):
        if self.refuse:
            return self.refuse
        self.sent.append((Path(to), list(lines)))
        return ""

    def env(self):
        return super().env()._replace(deliver=self.deliver)

    def held(self):
        return [e["text"] for e in coord_hold.notice_hold.read(coord_hold.path_of("demo", "coord1", "held.json"))]

    def sweep(self):
        with mock.patch.object(coord_run, "record_path", return_value=self.where):
            return coord_run.sweep(self.proj, self.rule, self.env())


class OriginTests(HoldCase):

    def test_an_agents_line_the_session_did_nothing_with_is_carried_and_one_it_acted_on_asks_again(self):
        """Stages: the save's hold check, the Stop after it, the detached run's check and its log line (or the fresh
        session's start text), and the typing check; only the owner's activity (an origin that cannot be read counts
        as theirs) and an agent's line the session acted on (a tool call since) hold back."""
        acted = [said("z2", call("t5", command="gh pr view 3")), result("r5", "t5"), said("z3", text("ok"))]
        for (name, origin, agent), (how, reply) in ((o, t) for o in ORIGINS for t in (
                ("did nothing", [said("z2", text("ok"))]), ("acted", acted))):
            carried = agent and how == "did nothing"
            with self.subTest(name, how=how):
                self.write([*saved(), line("u9", origin), *reply])
                why = coord_save.holds(self.save, self.record, lambda: ("n1", "b1"), lambda: [])
                if carried:
                    self.assertIsNone(why)
                    self.assertEqual(coord_save.on_stop(self.proj, self.small, {"session_id": "s1"}, self.record,
                                                        self.save, lambda: ("n1", "b1"), self.told.append, lambda: [],
                                                        when=lambda: "T"), (None, None))
                    self.request()
                    self.opened = []
                    with mock.patch.object(coord_checks, "never_while", return_value=None):
                        self.assertIn("restarted;", self.restart()[0])
                    self.assertIn("reached the last session after its save, which it did nothing with: act on each "
                                  "as new.\n- a line\n", self.opened[0])
                    coord_run.path_of(self.proj, self.rule, "done").unlink()
                    self.alive, self.killed, self.opened = {100, 101}, [], []
                    coord_save.write_json(self.where, {k: v for k, v in self.record.items()
                                                       if k not in ("session_id", "transcript_path")})
                    continue
                self.assertEqual(why.startswith(coord_save.AGAIN), agent, why)
                self.assertEqual("a message from the owner" in why, not agent, why)

                reason, fresh = coord_save.on_stop(self.proj, self.small, {"session_id": "s1"}, self.record,
                                                   {**self.save, "asks": 2}, lambda: ("n1", "b1"), self.told.append,
                                                   lambda: [], when=lambda: "T")
                self.assertNotIn("confirmed_utc", fresh)
                if agent:
                    self.assertTrue(reason.startswith("prepare to clear, again"), reason)
                    self.assertEqual((fresh["asks"], fresh["reasks"], fresh["again"], fresh["crossing_asked"]),
                                     (2, 1, True, True), "outside max_asks")
                else:
                    self.assertEqual((reason, fresh["crossing_asked"]), (None, False))

                coord_save.log_path("demo", "coord1").unlink(missing_ok=True)
                self.request()
                self.assertIn("restart refused", self.restart()[0])
                self.assertEqual([(r["event"], r["condition"]) for r in log_events()],
                                 [("refused", coord_save.AGAIN if agent else "a message from the owner")])
                self.assertEqual((self.killed, self.opened), ([], []))

                ctx = coord_checks.Context(self.rule.restart, self.record, self.save, self.transcript, self.readers())
                typed = coord_checks.typing([*saved(), line("u9", origin)], ctx)
                self.assertEqual(typed is None, agent, typed)

    def test_past_max_reasks_an_agents_line_drops_the_save_and_an_ask_again_takes_unchanged_notes(self):
        self.write([*saved(), line("u9", ORIGINS[0][1]), said("z2", call("t5", command="gh pr view 3")),
                    result("r5", "t5"), said("z3", text("ok"))])
        for reasks, again in ((2, True), (3, False)):
            with self.subTest(reasks=reasks):
                reason, fresh = coord_save.on_stop(self.proj, self.small, {"session_id": "s1"}, self.record,
                                                   {**self.save, "reasks": reasks}, lambda: ("n1", "b1"),
                                                   self.told.append, lambda: [], when=lambda: "T")
                self.assertEqual((reason is not None, fresh["crossing_asked"]), (again, again))
        self.assertEqual(parse({"max_reasks": 0}, "demo").max_reasks, 0)
        self.write([*saved()[:5], said("c9", {"type": "tool_use", "id": "t9", "name": "Bash",
                                              "input": {"command": "python -m agent_tools coord saved"}})])
        asked = {"session_id": "s1", "asked_utc": "T", "notes_at_ask": "n1", "board_at_ask": "b1"}
        out = coord_save.confirm(None, self.rule, self.record, {**asked, "again": True}, lambda: ("n1", "b1"),
                                 lambda: [], [], [], when=lambda: "U")
        self.assertEqual(out["confirmed_utc"], "U")
        with self.assertRaises(coord_save.SaveError):
            coord_save.confirm(None, self.rule, self.record, asked, lambda: ("n1", "b1"), lambda: [], [], [])


class HeldLineTests(HoldCase):

    def test_held_lines_reach_the_fresh_session_once_each_oldest_first(self):
        coord_hold.open_window("demo", "coord1", self.box, "s1")
        other = self.tmp / "lane.json"
        with mock.patch.object(pipe_inbox, "send_raw", return_value="") as raw:
            self.assertEqual(pipe_inbox.send_texts(self.box, ["l1"]), "")
            self.assertEqual(pr_notify._deliver(self.box, ["l2", "l3"]), "")
            self.assertEqual(pipe_inbox.send_texts(other, ["lane line"]), "")
        self.assertEqual([c.args for c in raw.call_args_list], [(other, ["lane line"])])
        self.assertEqual(self.held(), ["l1", "l2", "l3"])
        self.request()
        with mock.patch.object(coord_checks, "never_while", return_value=None):
            lines = self.restart()
        self.assertIn("restarted;", lines[0])
        self.assertIn("has not written", lines[1], "the fresh session's inbox still names the old socket")
        self.assertEqual(self.sent, [])
        self.inbox("new")
        coord_save.write_json(coord_save.session_path(self.where), {"session_id": "s2",
                                                                  "transcript_path": str(self.transcript)})
        self.refuse = "pipe new closed"
        self.sweep()
        self.assertEqual((self.sent, self.held()), ([], ["l1", "l2", "l3"]), "a failed send keeps every line")
        self.refuse = ""
        self.sweep()
        self.sweep()
        self.assertEqual(self.sent, [(self.box, ["l1", "l2", "l3"])])
        self.assertEqual((self.held(), coord_hold.window("demo", "coord1")), ([], {}))
        self.assertFalse(coord_hold.gate(self.box, ["after"]), "the window is closed: lines go straight out")
        self.assertEqual([r["event"] for r in log_events()], ["restarted"])

    def test_a_dropped_or_held_restart_releases_the_lines_to_the_old_session(self):
        for name in ("dropped", "held"):
            with self.subTest(name):
                coord_hold.open_window("demo", "coord1", self.box, "s1")
                self.assertTrue(coord_hold.gate(self.box, ["l1", "l2"]))
                coord_save.log_path("demo", "coord1").unlink(missing_ok=True)
                if name == "dropped":
                    self.rule.restart = self.rule.restart._replace(max_retries=1)
                    self.idle = 5.0
                    self.request(refused="a person is typing", run_pid=None)
                    self.sweep()
                    self.assertEqual(self.sent, [])
                    self.assertIn("dropped", self.sweep()[0])
                    want = [("retry", None), ("refused", "a person is typing"), ("dropped", "a person is typing")]
                else:
                    self.stops, self.idle = False, 10_000.0
                    self.request()
                    with mock.patch.object(coord_checks, "never_while", return_value=None):
                        self.restart()
                    want = [("held", None)]
                self.assertEqual(self.sent, [(self.box, ["l1", "l2"])])
                self.assertEqual([(r["event"], r.get("condition")) for r in log_events()], want)
                self.sent = []
                coord_run.path_of(self.proj, self.rule, "hold").unlink(missing_ok=True)


    def test_lines_held_when_the_run_finds_the_cap_go_to_the_old_session_at_once_and_the_request_is_dropped(self):
        """No retry could run before the cap frees, so the lines do not wait for max_retries sweeps."""
        done = {"utc": [coord_run._utc(self.now - timedelta(hours=1))] * 3}
        for name, step in (("run", self.restart),
                           ("sweep retry", lambda: (self.request(refused="a person is typing", run_pid=None),
                                                    self.sweep())[1])):
            with self.subTest(name):
                self.sent = []
                coord_hold.open_window("demo", "coord1", self.box, "s1")
                self.assertTrue(coord_hold.gate(self.box, ["l1", "l2"]))
                coord_save.write_json(coord_run.path_of(self.proj, self.rule, "done"), done)
                self.request()
                self.assertIn("max_per_day", step()[0])
                self.assertEqual((self.sent, self.held(), coord_hold.window("demo", "coord1"), self.read("restart")),
                                 ([(self.box, ["l1", "l2"])], [], {}, {}))
                self.assertEqual((self.killed, self.opened), ([], []))


class HookHoldTests(CoordCase):

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(self.tmp / "records")}))
        self.record = self.tmp / "records" / "lanes" / "demo-lane1.json"
        self.record.parent.mkdir(parents=True)
        self.record.write_text(json.dumps({"pid": 7}), encoding="utf-8")
        self.transcript = self.tmp / "t.jsonl"
        rows = [said(f"a{i}", text("x")) for i in range(25)]
        for r in rows:
            r["message"]["usage"] = {"cache_read_input_tokens": 200_000}
        self.transcript.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        self.box = self.tmp / "box.json"
        self.box.write_text(json.dumps({"socket": "old", "token": "k"}), encoding="utf-8")
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "restart": {}},
                       notify={"inbox_file": str(self.box)})
        self.env = {coord_save.RECORD_ENV: str(self.record)}

    def run_hook(self, event, make=None, **data):
        return hook.run(common.parse(self.argv()), {"hook_event_name": event, "session_id": "s1",
                                                    "transcript_path": str(self.transcript), **data}, self.env,
                        owns=lambda pid: pid == 7, handoff_env=make)

    def test_the_ask_opens_the_hold_a_stop_with_no_confirmed_save_sends_the_lines_and_the_confirm_holds_again(self):
        self.run_hook("SessionStart")
        with mock.patch.object(coord, "pause_for", return_value=lambda: []):
            self.assertIn("prepare to clear", self.run_hook("Stop"))
        self.assertEqual(coord_hold.window("demo", "lane1")["to"], str(self.box))
        self.assertEqual([r["event"] for r in log_events("demo", "lane1")], ["asked"])
        self.assertTrue(coord_hold.gate(self.box, ["l1"]))
        with mock.patch.object(pipe_inbox, "send_raw", return_value="") as raw:
            self.assertEqual(self.run_hook("Stop", stop_hook_active=True), "")
        self.assertEqual([c.args for c in raw.call_args_list], [(self.box, ["l1"])])
        self.assertEqual(coord_hold.window("demo", "lane1"), {})
        with mock.patch.object(coord_save, "confirm", return_value={"confirmed_utc": "T"}):
            coord.saved(load_project("demo", self.projects), [], [], environ=self.env, tree=lambda *a: {},
                        projects_file=self.projects, readers=coord_checks.Readers(markers=self.box.parent / "no-markers"))
        self.assertEqual(coord_hold.window("demo", "lane1")["session_id"], "s1", "a confirm in a later turn holds again")
        saved_line = log_events("demo", "lane1")[-1]
        self.assertEqual((saved_line["event"], saved_line["trigger"], saved_line["confirmed_utc"], saved_line["tokens"]),
                         ("saved", "hook", "T", 200_000))
        self.assertTrue(coord_hold.gate(self.box, ["l2"]))

    def test_a_dispatcher_line_to_the_named_inbox_is_held_and_each_inbox_is_released_to_its_fresh_session(self):
        """dispatch_notify sends to the coordinator's named inbox when report_to names it (unset names it too): the
        hold covers it beside notify.inbox_file, each held line keeps its inbox, and each inbox is released once it
        was written for the fresh session, a failed send keeping its lines. A window of the old shape holds its one."""
        home = self.tmp / "home"
        named = pipe_inbox.session_inbox("demo", "lane1", home)
        named.parent.mkdir(parents=True)
        sent, refuse = [], {}

        def deliver(to, lines):
            if refuse.get(Path(to)):
                return refuse[Path(to)]
            sent.append((Path(to), list(lines)))
            return ""

        def box(where, socket):
            where.write_text(json.dumps({"socket": socket, "token": "k"}), encoding="utf-8")

        def release():
            return coord_hold.release("demo", "lane1", deliver, fresh=True)

        for n, report in enumerate((None, "lane1", "other")):
            draft = f"a #{n} draft"
            with self.subTest(report_to=report):
                self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "restart": {}},
                               notify={"inbox_file": str(self.box)},
                               dispatch={} if report is None else {"report_to": report})
                proj, rule = load_project("demo", self.projects), common.load(common.parse(self.argv()))
                sent.clear()
                box(self.box, "old"), box(named, "old-named")
                coord_hold.notice_hold.write(coord_hold.path_of("demo", "lane1", "held.json"), [])
                coord_hold.path_of("demo", "lane1", "window.json").unlink(missing_ok=True)
                with mock.patch.object(Path, "home", return_value=home):
                    self.assertEqual(coord.hold_lines(proj, rule, "s1", self.projects), "")
                notify = dispatch_notify.notifier(SimpleNamespace(project="demo", report_to="lane1"),
                                                  Board(projects_file=self.projects), home)
                with mock.patch.object(pr_notify, "send") as wire:
                    self.assertFalse(notify(f"dispatch:a:{n}:draft", draft).startswith("notify:"))
                    self.assertEqual(pr_notify._deliver(self.box, ["p1"]), "")
                if report == "other":
                    self.assertEqual([c.args[0] for c in wire.call_args_list], ["old-named"],
                                     "no hold for the named inbox of a project whose report_to names another")
                    self.assertEqual(self.held_at("lane1"), [(str(self.box), "p1")])
                    continue
                self.assertEqual(wire.call_args_list, [])
                self.assertEqual(self.held_at("lane1"), [(str(named), draft), (str(self.box), "p1")])
                self.assertIn("has not written", release())
                box(self.box, "new")
                self.assertIn(f"has not written {named}", release())
                self.assertEqual(sent, [(self.box, ["p1"])], "the written inbox goes on while the other waits")
                box(named, "new-named")
                refuse[named] = "pipe new-named closed"
                self.assertEqual(release(), "pipe new-named closed")
                self.assertEqual(self.held_at("lane1"), [(str(named), draft)], "a failed send keeps its line")
                refuse.clear()
                self.assertEqual(release(), "")
                self.assertEqual(sent, [(self.box, ["p1"]), (named, [draft])])
                self.assertEqual((self.held_at("lane1"), coord_hold.window("demo", "lane1")), ([], {}))

        sent.clear()
        box(self.box, "old")
        coord_hold.notice_hold.write(coord_hold.path_of("demo", "lane1", "held.json"), [])
        coord_hold.path_of("demo", "lane1", "window.json").write_text(json.dumps(
            {"to": str(self.box), "socket": "old", "session_id": "s1", "since": "2027-01-15T09:20:00Z"}), encoding="utf-8")
        self.assertEqual((coord_hold.gate(self.box, ["o1"]), coord_hold.gate(named, ["o2"])), (True, False))
        self.assertIn("has not written", release())
        box(self.box, "new")
        self.assertEqual((release(), sent), ("", [(self.box, ["o1"])]))

    def held_at(self, coordinator):
        return [(e["to"], e["text"]) for e in coord_hold.notice_hold.read(
            coord_hold.path_of("demo", coordinator, "held.json"))]

    def test_a_hold_that_cannot_open_is_logged_and_the_ask_still_goes_out(self):
        self.run_hook("SessionStart")
        for exc in (TimeoutError("held.lock stays taken"), OSError("disk full")):
            with self.subTest(exc=exc), mock.patch.object(coord, "pause_for", return_value=lambda: []), \
                    mock.patch.object(coord_hold, "open_window", side_effect=exc):
                coord_save.save_path("demo", "lane1").unlink(missing_ok=True)
                coord_save.log_path("demo", "lane1").unlink(missing_ok=True)
                self.assertIn("prepare to clear", json.loads(self.run_hook("Stop"))["reason"])
                self.assertEqual([(r["event"], r["reason"]) for r in log_events("demo", "lane1")],
                                 [("asked", "context 200,000 tokens, past 150,000"), ("hold failed", str(exc))])

    def test_at_max_per_day_the_stop_asks_nothing_holds_nothing_and_sends_the_held_lines_at_once(self):
        told = []
        self.run_hook("SessionStart")
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        coord_save.write_json(self.tmp / "records" / "coord" / "demo-lane1-done.json", {"utc": [stamp] * 3})
        for name, save in (("past the size, no save", {}),
                           ("a new crossing after an ask", {"session_id": "s1", "asks": 1, "crossing_asked": False})):
            with self.subTest(name), mock.patch.object(coord, "pause_for", return_value=lambda: []), \
                    mock.patch.object(coord, "tell_for", return_value=lambda key, text: told.append(text) or True), \
                    mock.patch.object(pipe_inbox, "send_raw", return_value="") as raw:
                told.clear()
                coord_save.write_json(coord_save.save_path("demo", "lane1"), save)
                coord_hold.open_window("demo", "lane1", self.box, "s1")
                self.assertTrue(coord_hold.gate(self.box, ["l1"]))
                self.assertEqual(self.run_hook("Stop"), "")
                self.assertEqual(self.run_hook("Stop"), "", "nor on the next Stop")
                self.assertEqual([c.args for c in raw.call_args_list], [(self.box, ["l1"])])
                self.assertEqual(coord_hold.window("demo", "lane1"), {})
                self.assertEqual(len(told), 1, told)
                self.assertIn("the restart waits until", told[0])
                self.assertEqual([r["event"] for r in log_events("demo", "lane1")][-1], "capped")

    def test_a_batch_now_line_waits_at_most_batch_now_hold_min_then_goes_to_the_old_session(self):
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state",
                        "restart": {}}, notify={"inbox_file": str(self.box), "batch_now": ["merged"]})
        proj, rule = load_project("demo", self.projects), common.load(common.parse(self.argv()))
        self.run_hook("SessionStart")
        sent = []
        env = coord_run.Env(None, lambda: ("n1", "b1"), lambda: [], lambda key, line: True, lambda words: 0,
                            deliver=lambda to, lines: sent.append((Path(to), list(lines))) or "")

        def sweep():
            with mock.patch.object(coord_run, "record_path", return_value=self.record):
                coord_run.sweep(proj, rule, env)

        def gate():
            with mock.patch.object(pipe_inbox, "send_raw", side_effect=lambda to, lines: sent.append(
                    (Path(to), list(lines))) or ""):
                self.assertTrue(coord_hold.gate(self.box, ["l3"]))

        opened = datetime(2027, 1, 15, 9, 20, tzinfo=timezone.utc)
        merged, draft = "#5 merged into dev", "#6 draft"
        for minutes, name, step, out in ((9, "gate", gate, []), (9, "sweep", sweep, []),
                                         (10, "gate", gate, [merged]), (10, "sweep", sweep, [merged])):
            with self.subTest(name, minutes=minutes):
                sent.clear()
                coord_hold.notice_hold.write(coord_hold.path_of("demo", "lane1", "held.json"), [])
                coord_hold.path_of("demo", "lane1", "window.json").unlink(missing_ok=True)
                with mock.patch.object(coord_hold.notice_hold, "now", return_value=opened):
                    self.assertEqual(coord.hold_lines(proj, rule, "s1", self.projects), "")
                    self.assertTrue(coord_hold.gate(self.box, [merged, draft]))
                with mock.patch.object(coord_hold.notice_hold, "now", return_value=opened + timedelta(minutes=minutes)):
                    step()
                self.assertEqual(sent, [(self.box, out)] if out else [])
                left = [merged] * (not out) + [draft] + ["l3"] * (name == "gate")
                self.assertEqual([e["text"] for e in coord_hold.notice_hold.read(
                    coord_hold.path_of("demo", "lane1", "held.json"))], left)
                self.assertEqual(coord_hold.window("demo", "lane1").get("session_id"), "s1", "the rest stays held")

    def test_after_a_clear_the_stop_and_the_sweep_send_the_held_lines_once_the_inbox_was_written_again(self):
        """A /clear gives a new session id in the same process, whose inbox keeps its socket: the lines go to it once
        its inbox was written after the hold opened, and stay held while the inbox is the one from before the hold."""
        small = self.tmp / "t2.jsonl"
        small.write_text(json.dumps(said("b1", text("x"))) + "\n", encoding="utf-8")
        proj, rule = load_project("demo", self.projects), common.load(common.parse(self.argv()))
        sent = []
        env = coord_run.Env(None, lambda: ("n1", "b1"), lambda: [], lambda key, line: True, lambda words: 0,
                            deliver=lambda to, lines: sent.append((Path(to), list(lines))) or "")

        def sweep():
            with mock.patch.object(coord_run, "record_path", return_value=self.record):
                coord_run.sweep(proj, rule, env)

        self.run_hook("SessionStart")
        self.run_hook("SessionStart", session_id="s2", source="clear", transcript_path=str(small))
        steps = (("Stop", lambda: self.run_hook("Stop", lambda *a: env, session_id="s2")), ("sweep", sweep))
        opened = datetime(2027, 1, 15, 9, 20, tzinfo=timezone.utc)
        cases = ((None, []), ("2027-01-15T09:19:00Z", []), ("2027-01-15T09:21:00Z", [(self.box, ["l1"])]))
        for name, step in steps:
            for written, out in cases:
                with self.subTest(name, written=written):
                    sent.clear()
                    coord_hold.notice_hold.write(coord_hold.path_of("demo", "lane1", "held.json"), [])
                    coord_hold.path_of("demo", "lane1", "window.json").unlink(missing_ok=True)
                    with mock.patch.object(coord_hold.notice_hold, "now", return_value=opened):
                        coord_hold.open_window("demo", "lane1", self.box, "s1")
                    self.assertTrue(coord_hold.gate(self.box, ["l1"]))
                    self.box.write_text(json.dumps({"socket": "old", "token": "k", "written_utc": written}),
                                        encoding="utf-8")
                    step()
                    step()
                    self.assertEqual(sent, out)
                    self.assertEqual(coord_hold.window("demo", "lane1").get("session_id"), None if out else "s1")


if __name__ == "__main__":
    import unittest

    unittest.main()
