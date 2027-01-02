"""ADR-0206's save from fake transcripts and records: the config, the ask, the confirm, the hold check and the hooks."""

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

from agent_tools import coord, coord_checks, coord_save, lane_open
from plugin import settings_hooks
from plugin.hooks import common
from plugin.hooks import coord_restart as hook
from tasks import pr_notify
from tasks.coord_restart_config import RestartConfig, parse
from tasks.projects import ProjectError, load_project
from tests.coord_support import CoordCase

CONFIRM = "python -m agent_tools coord saved --project demo --question q1"


def said(uuid, mid, *blocks, size=0, stop="end_turn"):
    return {"type": "assistant", "uuid": uuid, "message": {"id": mid, "role": "assistant", "content": list(blocks),
            "stop_reason": stop, "usage": {"cache_read_input_tokens": size}}}


def text(words):
    return {"type": "text", "text": words}


def call(cid, command=CONFIRM):
    return {"type": "tool_use", "id": cid, "name": "Bash", "input": {"command": command}}


def result(uuid, cid):
    return {"type": "user", "uuid": uuid, "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": cid, "content": "ok"}]}}


def person(uuid, words, **more):
    return {"type": "user", "uuid": uuid, "message": {"role": "user", "content": words}, **more}


def background(out="Command running in background with ID: bx7"):
    """A run_in_background call and its result, which names the id its completion notice carries."""
    return [said("gb", "mgb", {"type": "tool_use", "id": "b1", "name": "Bash",
                               "input": {"command": "make", "run_in_background": True}}, stop="tool_use"),
            {"type": "user", "uuid": "rb", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "b1", "content": out}]}}]


def talk(turns, size):
    return [said(f"a{i}", f"m{i}", text("x"), size=size) for i in range(turns)]


def saved_rows(*tail):
    """A session whose last entry before the confirm is a4, then the confirm's call (its message split across two rows)."""
    return [*talk(5, 10), said("c1", "mc", text("saving"), stop=None), said("c2", "mc", call("t1"), stop="tool_use"),
            *tail]


class SaveCase(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(self.tmp / "records")}))
        self.transcript = self.tmp / "t.jsonl"
        self.record = {"session_id": "s1", "transcript_path": str(self.transcript)}
        self.told = []
        self.sent = True
        self.hashes = ("n1", "b1")

    def rule(self, coordinator="coord1", **knobs):
        return SimpleNamespace(restart=RestartConfig(**knobs), coordinator=coordinator)

    def write(self, rows, raw=""):
        self.transcript.write_text("".join(json.dumps(r) + "\n" for r in rows) + raw, encoding="utf-8")

    def tell(self, key, line):
        self.told.append(line)
        return self.sent

    def stop(self, rule, save=None, data=None, record=None):
        return coord_save.on_stop(SimpleNamespace(name="demo"), rule, {"session_id": "s1", **(data or {})},
                                  self.record if record is None else record, save or {}, lambda: self.hashes,
                                  self.tell, lambda: [], when=lambda: "T")


class ConfigTests(unittest.TestCase):

    def test_absent_is_off_an_empty_block_takes_the_defaults_and_a_bad_value_names_the_fix(self):
        self.assertIsNone(parse(None, "demo"))
        self.assertEqual(parse({}, "demo"), RestartConfig())
        self.assertEqual((RestartConfig().context_tokens, RestartConfig().max_asks, RestartConfig().min_turns),
                         (150_000, 2, 20))
        self.assertEqual((parse({}, "demo").idle_s, parse({}, "demo").input_idle_s, parse({}, "demo").focus_idle_s,
                          parse({}, "demo").typing_poll_s), (60, 120, 30, 20))
        self.assertEqual(parse({"context_tokens": 90_000}, "demo").context_tokens, 90_000)
        for bad, named in (({"context_tokens": 0}, "context_tokens"), ({"max_asks": True}, "max_asks"),
                           ({"start_file": ""}, "start_file"), ({"other": 1}, "takes an object"), ([], "takes an object"),
                           ({"quiet": ["01:00-07:00"]}, "takes an object"),
                           ({"batch_now_hold_min": 0}, "batch_now_hold_min takes a whole number, 1 or more (default 10)"),
                           ({"typing_poll_s": 0}, "typing_poll_s takes a whole number, 1 or more (default 20)")):
            with self.subTest(bad=bad), self.assertRaises(ProjectError) as why:
                parse(bad, "demo")
            self.assertIn(named, str(why.exception))


class AskTests(SaveCase):

    def test_the_size_is_read_against_the_projects_context_tokens_and_its_default(self):
        for knobs, size, asks, torn in (({}, 150_000, True, ""), ({}, 149_999, False, ""),
                                        ({"context_tokens": 5_000}, 5_000, True, ""),
                                        ({"context_tokens": 5_000}, 4_999, False, ""), ({}, 150_000, True, "{torn\n")):
            with self.subTest(knobs=knobs, size=size, torn=bool(torn)):
                self.write(talk(25, size), torn)
                reason, _ = self.stop(self.rule(**knobs))
                self.assertEqual(reason is not None, asks)

    def test_the_ask_names_the_save_and_the_confirm_and_marks_the_crossing(self):
        self.write(talk(25, 200_000))
        reason, fresh = self.stop(self.rule())
        for part in ("prepare to clear", "open question", "full text and context", "running work", "coord saved"):
            self.assertIn(part, reason)
        self.assertEqual(fresh, {"session_id": "s1", "asks": 1, "crossing_asked": True, "asked_utc": "T",
                                 "notes_at_ask": "n1", "board_at_ask": "b1"})

    def test_at_max_per_day_nothing_is_asked_a_save_is_dropped_and_a_person_is_told_once_until_the_cap_frees(self):
        """The cap is read before the ask: at it no ask and no ask again, a confirmed save goes (no restart could carry
        it out) and one line names the local time the oldest restart leaves the day; once that time passes, the ask."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        free = (now + timedelta(hours=21)).astimezone().strftime("%m-%d %H:%M")
        told = {"session_id": "s1", "asks": 0, "crossing_asked": False,
                "cap_told": (now + timedelta(hours=21)).strftime("%Y-%m-%dT%H:%M:%SZ")}
        self.write(talk(25, 200_000))
        for name, ages, save, cap, asks, lines in (
                ("cap reached", (1, 2, 3), {}, 3, False, [free]),
                ("cap reached, a confirmed save", (1, 2, 3), {"session_id": "s1", "asks": 1, "confirmed_utc": "C",
                                                              "again": True, "crossing_asked": True}, 3, False, [free]),
                ("cap reached, told already", (1, 2, 3), told, 3, False, []),
                ("four in the day: the second oldest frees it", (1, 2, 3, 4), {}, 3, False, [free]),
                ("cap 0", (), {}, 0, False, ["until a person raises max_per_day"]),
                ("cap freed by time", (1, 2, 25), {}, 3, True, []),
                ("cap freed by time after the line", (1, 2, 25), told, 3, True, [])):
            with self.subTest(name):
                self.told = []
                coord_save.write_json(self.tmp / "records" / "coord" / "demo-coord1-done.json", {"utc": [
                    (now - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ") for h in ages]})
                reason, fresh = self.stop(self.rule(max_per_day=cap), save)
                self.assertEqual(reason is not None, asks, reason)
                self.assertEqual(len(self.told), len(lines), self.told)
                for said_line, part in zip(self.told, lines):
                    self.assertIn(part, said_line)
                    self.assertIn("no save is asked", said_line)
                    self.assertIn("or for a /clear by hand", said_line)
                if not asks:
                    fresh = fresh or save
                    self.assertEqual(("confirmed_utc" in fresh, fresh["crossing_asked"]), (False, False))

    def test_no_ask_while_a_row_holds_it_back(self):
        self.write(talk(25, 200_000))
        asked = self.stop(self.rule())[1]
        for name, rule, kw in (("key absent", SimpleNamespace(restart=None), {}),
                               ("stop_hook_active", self.rule(), {"data": {"stop_hook_active": True}}),
                               ("under min_turns", self.rule(min_turns=30), {}),
                               ("same crossing", self.rule(), {"save": asked}),
                               ("confirmed", self.rule(), {"save": {**asked, "crossing_asked": False, "confirmed_utc": "T"}}),
                               ("no session_id", self.rule(), {"record": {"transcript_path": str(self.transcript)}}),
                               ("no transcript", self.rule(), {"record": {**self.record, "transcript_path": str(self.tmp / "x")}})):
            with self.subTest(name):
                self.assertIsNone(self.stop(rule, **kw)[0])
        self.assertEqual(self.told, [])

    def test_a_fall_under_the_size_opens_a_new_crossing_and_past_max_asks_a_person_is_told_once(self):
        self.write(talk(25, 200_000))
        _, save = self.stop(self.rule())
        self.write(talk(25, 10))
        _, save = self.stop(self.rule(), save)
        self.assertFalse(save["crossing_asked"])
        self.write(talk(25, 200_000))
        reason, save = self.stop(self.rule(), save)
        self.assertEqual((reason is not None, save["asks"]), (True, 2))
        save = {**save, "crossing_asked": False}
        self.sent = False
        self.assertEqual(self.stop(self.rule(), save), (None, None))
        self.sent, self.told = True, []
        reason, save = self.stop(self.rule(), save)
        self.assertEqual((reason, len(self.told)), (None, 1))
        self.assertEqual((self.stop(self.rule(), save), len(self.told)), ((None, None), 1))
        self.assertIn("asked to save 2 times", self.told[0])
        self.assertEqual(self.stop(self.rule(), {**save, "session_id": "old"})[1]["asks"], 1)

    def test_a_message_after_the_confirm_or_a_changed_note_cancels_the_save_and_the_next_ask_stays_within_max_asks(self):
        """The restart's request is the confirmed save, so a stale one cancels it; the next Stop past the size, or the
        next crossing, asks for a new save, and past max_asks a person is told instead of a third ask."""
        def rows(size, person):
            later = [{"type": "user", "uuid": "u1", "message": {"role": "user", "content": "one more thing"}},
                     said("z2", "my", text("ok"), size=size)] if person else []
            return saved_rows(result("r1", "t1"), said("z1", "mz", text("saved"), size=size), *later)

        rule = self.rule(min_turns=1)
        save = {"session_id": "s1", "asks": 1, "crossing_asked": True, "asked_utc": "T", "confirmed_utc": "U",
                "after_uuid": "a4", "notes_hash": "n1", "board_hash": "b1"}
        self.write(rows(200_000, False))
        self.assertEqual(self.stop(rule, save), (None, None))
        for cause, person, hashes in (("a message", True, ("n1", "b1")), ("notes changed", False, ("n9", "b1"))):
            for step, sizes in (("next stop past the size", (200_000,)), ("next crossing", (10, 200_000))):
                with self.subTest(cause=cause, step=step):
                    self.hashes, self.told = hashes, []
                    self.write(rows(200_000, person))
                    self.assertIsNotNone(coord_save.holds(save, self.record, lambda: self.hashes, lambda: []))
                    reason, now = self.stop(rule, save)
                    self.assertEqual((reason, "confirmed_utc" in now, now["crossing_asked"]), (None, False, False))
                    for size in sizes:
                        self.write(rows(size, person))
                        reason, fresh = self.stop(rule, now)
                        now = fresh or now
                    self.assertEqual((reason is not None, now["asks"], now["notes_at_ask"]), (True, 2, hashes[0]))
                    again = self.stop(rule, {**now, "crossing_asked": False, "confirmed_utc": "V"})[1]
                    self.assertEqual((self.stop(rule, again)[0], len(self.told)), (None, 1))

    def test_far_past_the_size_no_stop_makes_a_save_hold_without_its_confirm(self):
        """No lost state comes first: however far past context_tokens and however many asks, a Stop only asks or
        tells, and a save holds, so a restart may run, only once `coord saved` confirmed it."""
        rule = self.rule(min_turns=1)
        self.write(saved_rows(result("r1", "t1"), said("z1", "mz", text("saved"), size=100 * 150_000)))
        save, reasons = {}, []
        for _ in range(6):
            reason, fresh = self.stop(rule, save)
            reasons.append(reason)
            save = {**(fresh or save), "crossing_asked": False, "after_uuid": "a4", "notes_hash": "n1", "board_hash": "b1"}
            self.assertNotIn("confirmed_utc", save)
            self.assertEqual(coord_save.holds(save, self.record, lambda: self.hashes, lambda: []),
                             "no confirmed save for this session")
        self.assertEqual([r.split(":")[0] for r in reasons if r], ["prepare to clear"] * rule.restart.max_asks)
        self.assertEqual(len(self.told), 1)

    def test_the_owners_word_asks_once_per_message_at_any_size_outside_max_asks_and_max_per_day(self):
        """A person's last message asking to prepare to clear or to restart asks once, marked owner, under
        context_tokens, past max_asks and at max_per_day; an agent's line, a tag or meta row, the hook's own ask fed
        back, a later message that does not ask, or a session under min_turns asks nothing."""
        now = datetime.now(timezone.utc)
        coord_save.write_json(self.tmp / "records" / "coord" / "demo-coord1-done.json", {"utc": [
            (now - timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ") for h in (1, 2, 3)]})
        ask, seen = person("o1", "please prepare to restart now"), {"session_id": "s1", "asks": 0, "owner_uuid": "o1"}
        for name, rows, save, knobs, uuid in (
                ("the owner's word, under the size", [ask], {}, {}, "o1"),
                ("as text blocks, past max_asks", [person("o2", [text("Prepare for a clear")])],
                 {"session_id": "s1", "asks": 2}, {}, "o2"),
                ("the same message again", [ask], seen, {}, None),
                ("a newer message", [ask, person("o2", "prepare to clear")], seen, {}, "o2"),
                ("a later message that does not ask", [ask, person("o2", "never mind")], {}, {}, None),
                ("the request with a stop", [person("o1", "Prepare for a restart.")], {}, {}, "o1"),
                ("after the coordinator's name", [person("o1", "lead7, prepare to restart now")], {},
                 {"coordinator": "lead7"}, "o1"),
                ("a start text that names the phrase", [person("o1", 'You coordinate demo. When a message says "prepare '
                                                                     'to clear", do only the save it asks for.')], {}, {}, None),
                ("a quoted phrase", [person("o1", '"prepare to restart" is what the hook says')], {}, {}, None),
                ("a denied phrase", [person("o1", "don't prepare to restart yet")], {}, {}, None),
                ("an agent's line", [person("o1", "prepare to restart", origin={"kind": "peer"})], {}, {}, None),
                ("a tag row", [person("o1", "<command-name>prepare to restart</command-name>")], {}, {}, None),
                ("a meta row", [person("o1", "prepare to restart", isMeta=True)], {}, {}, None),
                ("the hook's ask fed back", [person("o1", coord_save.ask_reason("demo"))], {}, {}, None),
                ("under min_turns", [ask], {}, {"min_turns": 30}, None)):
            with self.subTest(name):
                self.write([*talk(25, 10), *rows, said("z", "mz", text("ok"), size=10)])
                reason, fresh = self.stop(self.rule(max_per_day=3, **knobs), save)
                self.assertEqual(reason is not None, uuid is not None, reason)
                if uuid:
                    self.assertTrue(reason.startswith("prepare to clear: the owner asked for a restart"), reason)
                    self.assertEqual((fresh["owner"], fresh["owner_uuid"], fresh["asks"]),
                                     (True, uuid, save.get("asks", 0)))
        self.assertEqual(self.told, [])
        confirmed = {**seen, "owner": True, "confirmed_utc": "U", "after_uuid": "a4", "notes_hash": "n1", "board_hash": "b1"}
        acted = [person("u9", "go", origin={"kind": "peer"}), said("z2", "my", call("t2", "gh pr view 3")), result("r2", "t2"),
                 said("z3", "m3", text("ok"), size=10)]
        for name, tail, asked in (("a confirmed save under the size and at the cap holds", [], None),
                                  ("an agent's line it acted on asks again", acted, "prepare to clear, again")):
            with self.subTest(name):
                self.write(saved_rows(result("r1", "t1"), said("z1", "mz", text("saved"), size=10), *tail))
                reason, fresh = self.stop(self.rule(max_per_day=3), confirmed)
                if asked:
                    self.assertTrue((reason or "").startswith(asked), reason)
                else:
                    self.assertEqual((reason, fresh), (None, None), "the save is kept for the handoff")

    def test_no_ask_while_a_helper_or_a_background_command_runs_and_the_first_stop_after_it_asks(self):
        """The ask, the ask again and the owner's ask each wait while a helper call has no result or a background
        call no completion notice, and come at the next Stop once it has one; a background call whose result names no
        id cannot be read, and holds every ask back."""
        task = [said("gk", "mgk", {"type": "tool_use", "id": "k1", "name": "Task", "input": {}}, stop="tool_use")]
        notice = person("nb", "<task-notification>bx7 completed</task-notification>", origin={"kind": "task-notification"})
        confirmed = {"session_id": "s1", "asks": 1, "crossing_asked": True, "asked_utc": "T", "confirmed_utc": "U",
                     "after_uuid": "a4", "notes_hash": "n1", "board_hash": "b1"}
        kinds = (("ask", lambda run: [*talk(25, 200_000), *run], {}, "prepare to clear: this coordinator"),
                 ("ask again", lambda run: saved_rows(result("r1", "t1"), said("z1", "mz", text("saved")),
                                                      person("u9", "go", origin={"kind": "peer"}), *run),
                  confirmed, "prepare to clear, again"),
                 ("owner ask", lambda run: [*talk(25, 10), person("o1", "prepare to restart"), *run], {},
                  "prepare to clear: the owner asked"))
        for (kind, rows, save, asked), (what, run, end) in ((k, r) for k in kinds for r in (
                ("an open Task", task, [result("rk", "k1")]), ("a background call", background(), [notice]),
                ("a background call with no id", background("started"), None))):
            with self.subTest(kind, runs=what):
                tail = said("zz", "mzz", text("ok"), size=200_000 if kind != "owner ask" else 10)
                self.write([*rows(run), tail])
                reason, fresh = self.stop(self.rule(min_turns=1), save)
                self.assertIsNone(reason)
                self.assertEqual((fresh or save).get("confirmed_utc"), save.get("confirmed_utc"))
                if end is not None:
                    self.write([*rows([*run, *end]), tail])
                    self.assertTrue((self.stop(self.rule(min_turns=1), save)[0] or "").startswith(asked), kind)


class ConfirmTests(SaveCase):

    def confirm(self, rule=None, save=None, pause=(), now=("n2", "b2")):
        self.hashes = now
        asked = {"session_id": "s1", "asks": 1, "asked_utc": "T", "notes_at_ask": "n1", "board_at_ask": "b1"}
        return coord_save.confirm(None, rule or self.rule(), self.record, asked if save is None else save,
                                  lambda: self.hashes, lambda: list(pause), ["q1 full text"], ["job j1: run_tasks"],
                                  when=lambda: "U")

    def test_a_confirm_records_the_entry_before_its_own_call_the_hashes_and_both_lists(self):
        self.write(saved_rows())
        out = self.confirm()
        self.assertEqual((out["after_uuid"], out["notes_hash"], out["board_hash"], out["confirmed_utc"]),
                         ("a4", "n2", "b2", "U"))
        self.assertEqual((out["questions"], out["running"]), (["q1 full text"], ["job j1: run_tasks"]))

    def test_each_refusal_names_its_cause(self):
        self.write(saved_rows())
        for name, kw, cause in (("key absent", {"rule": SimpleNamespace(restart=None)}, "not set"),
                                ("no ask", {"save": {"session_id": "s1"}}, "no ask"),
                                ("other session", {"save": {"session_id": "s0", "asked_utc": "T"}}, "no ask"),
                                ("notes same", {"now": ("n1", "b2")}, "notes file did not change"),
                                ("board same", {"now": ("n2", "b1")}, "board did not change"),
                                ("notes unread", {"now": (None, "b2")}, "notes file cannot be read"),
                                ("pause names", {"pause": ["worktree w1"]}, "worktree w1")):
            with self.subTest(name), self.assertRaises(coord_save.SaveError) as why:
                self.confirm(**kw)
            self.assertIn(cause, str(why.exception))
        for rows, cause in ((talk(5, 10), "no running"), (saved_rows(result("r1", "t1")), "no running")):
            self.write(rows)
            with self.subTest(cause), self.assertRaises(coord_save.SaveError) as why:
                self.confirm()
            self.assertIn(cause, str(why.exception))


class HoldsTests(SaveCase):

    SAVE = {"session_id": "s1", "confirmed_utc": "U", "after_uuid": "a4", "notes_hash": "n1", "board_hash": "b1"}

    def holds(self, save=None, pause=(), record=None):
        return coord_save.holds(save or self.SAVE, record or self.record, lambda: self.hashes, lambda: list(pause))

    def test_after_the_uuid_only_the_call_its_result_and_one_closing_reply_pass(self):
        reply = said("z1", "mz", text("saved"))
        note = {"type": "system", "uuid": "s9", "subtype": "stop_hook_summary"}
        for name, tail, why in (("pass", [result("r1", "t1"), reply], None),
                                ("other rows are not talk", [result("r1", "t1"), note, reply, note], None),
                                ("no reply", [result("r1", "t1")], "none"),
                                ("two replies", [result("r1", "t1"), reply, said("z2", "my", text("more"))], "more than one"),
                                ("a call after", [result("r1", "t1"), said("z1", "mz", call("t2", "git status"))], "more than one"),
                                ("no result", [reply], "its result"),
                                ("a person typed", [result("r1", "t1"), {"type": "user", "uuid": "u1", "message": {
                                    "role": "user", "content": "wait"}}, reply], "a message from the owner")):
            with self.subTest(name):
                self.write(saved_rows(*tail))
                found = self.holds()
                self.assertTrue(found is None if why is None else why in found, found)
        self.write([*talk(5, 10), said("c2", "mc", call("t1"), call("t3", "ls")), result("r1", "t1"), reply])
        self.assertIn("confirm's call alone", self.holds())

    def test_a_changed_hash_a_pause_line_another_session_or_an_unreadable_transcript_refuses(self):
        self.write(saved_rows(result("r1", "t1"), said("z1", "mz", text("saved"))))
        self.assertIsNone(self.holds())
        for name, kw, why in (("notes changed", {}, "changed since the save"), ("pause", {"pause": ["branch b"]}, "branch b"),
                              ("other session", {"save": {**self.SAVE, "session_id": "s0"}}, "no confirmed save"),
                              ("uuid gone", {"save": {**self.SAVE, "after_uuid": "nope"}}, "not in the transcript"),
                              ("no record", {"record": {"session_id": "s1"}}, "no session_id or transcript_path")):
            with self.subTest(name):
                if name == "notes changed":
                    self.hashes = ("n9", "b1")
                self.assertIn(why, self.holds(**kw))
                self.hashes = ("n1", "b1")
        self.write(saved_rows(), raw="{not json\n")
        self.assertIn("cannot be read", self.holds())


class HookTests(CoordCase):

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(self.tmp / "records")}))
        self.record = self.tmp / "records" / "lanes" / "demo-lane1.json"
        self.record.parent.mkdir(parents=True)
        self.record.write_text(json.dumps({"pid": 7}), encoding="utf-8")
        self.transcript = self.tmp / "t.jsonl"
        self.transcript.write_text("".join(json.dumps(r) + "\n" for r in talk(25, 200_000)), encoding="utf-8")
        self.env = {coord_save.RECORD_ENV: str(self.record)}
        self.ours = True

    def restart_on(self, block, **entry):
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", **block}, **entry)

    def run_hook(self, event, **data):
        return hook.run(common.parse(self.argv()), {"hook_event_name": event, "session_id": "s1",
                                                    "transcript_path": str(self.transcript), **data}, self.env,
                        owns=lambda pid: self.ours and pid == 7)

    def session(self):
        return coord_save.read_json(coord_save.session_path(self.record)).get("session_id")

    def test_with_the_key_absent_neither_event_writes_or_says_anything(self):
        self.restart_on({})
        before = self.record.read_text(encoding="utf-8")
        self.assertEqual((self.run_hook("SessionStart"), self.run_hook("Stop")), ("", ""))
        self.assertEqual(self.record.read_text(encoding="utf-8"), before)
        self.assertFalse(coord_save.session_path(self.record).exists())
        self.assertFalse((self.tmp / "records" / "coord").exists())
        hooks = {h.script for h in settings_hooks.wanted("/r", "--project demo", False, False)}
        self.assertNotIn("coord_restart", hooks)
        self.assertEqual([h.event for h in settings_hooks.wanted("/r", "--project demo", False, False, restart=True)
                          if h.script == "coord_restart"], ["SessionStart", "Stop"])

    def test_session_start_fills_the_file_beside_the_record_and_stop_past_the_size_asks_once(self):
        self.restart_on({"restart": {}})
        self.assertEqual(self.run_hook("Stop"), "")
        before = self.record.read_text(encoding="utf-8")
        self.assertEqual(self.run_hook("SessionStart"), "")
        self.assertEqual(self.record.read_text(encoding="utf-8"), before)
        record = coord_save.load_record(self.record)
        self.assertEqual((record["pid"], record["session_id"], record["transcript_path"]), (7, "s1", str(self.transcript)))
        out = json.loads(self.run_hook("Stop"))
        self.assertEqual(out["decision"], "block")
        self.assertTrue(out["reason"].startswith("prepare to clear"))
        self.assertEqual(json.loads(coord_save.save_path("demo", "lane1").read_text(encoding="utf-8"))["asks"], 1)
        self.assertEqual((self.run_hook("Stop"), self.run_hook("Stop", session_id="s2")), ("", ""))

    def test_only_the_recorded_pids_session_takes_the_record_and_after_it_only_its_clear(self):
        self.restart_on({"restart": {}})
        for name, change, data, held in (("no variable", {"env": {}}, {"session_id": "s0"}, None),
                                         ("another pid", {"ours": False}, {"session_id": "s0"}, None),
                                         ("the coordinator", {}, {}, "s1"),
                                         ("a client it starts", {}, {"session_id": "s3", "source": "startup"}, "s1"),
                                         ("its clear", {}, {"session_id": "s4", "source": "clear"}, "s4")):
            with self.subTest(name):
                self.env, self.ours = change.get("env", {coord_save.RECORD_ENV: str(self.record)}), change.get("ours", True)
                self.run_hook("SessionStart", **data)
                self.assertEqual(self.session(), held)
        table = {10: (8, "python"), 8: (7, "client"), 7: (1, "python")}
        self.assertEqual([coord_save.own_session(pid, table, me=10) for pid in (7, 10, 99, None, 0)],
                         [True, True, False, False, False])

    def test_coord_saved_reads_the_record_the_variable_names_and_refuses_on_stderr(self):
        self.restart_on({"restart": {}})
        self.record = self.record.with_name("demo-lane1-x.json")
        self.record.write_text(json.dumps({"pid": 7}), encoding="utf-8")
        self.env = {coord_save.RECORD_ENV: str(self.record)}
        self.run_hook("SessionStart")
        args = Namespace(action="saved", project="demo", question=None, running=None)
        for env, cause in (({}, "is not set"), (self.env, "no ask to confirm")):
            with self.subTest(cause), mock.patch.dict(os.environ, env), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                if not env:
                    os.environ.pop(coord_save.RECORD_ENV, None)
                self.assertEqual(coord.main(args, load=lambda name: load_project(name, self.projects)), 2)
            self.assertIn(cause, err.getvalue())

    def test_the_confirm_gives_the_closing_reply_naming_the_wait_and_that_a_message_cancels_the_restart(self):
        def unread():
            raise coord_checks.Unread("the focused window is not read on linux")

        for block, owner, focus, wait in (({}, False, unread, "once it has been idle for 120 s"),
                                          ({"idle_s": 900}, False, unread, "once it has been idle for 900 s"),
                                          ({}, False, lambda: 3, "once it has been idle for 60 s"),
                                          ({"focus_idle_s": 90}, False, lambda: 7, "once it has been idle for 90 s"),
                                          ({"idle_s": 900}, True, unread, "as soon as this turn ends, as the owner asked")):
            with self.subTest(block=block, owner=owner):
                self.restart_on({"restart": block})
                with mock.patch.object(coord_save, "confirm", return_value={"owner": True} if owner else {}):
                    line = coord.saved(load_project("demo", self.projects), [], [], environ=self.env,
                                       readers=coord_checks.Readers(markers=self.tmp / "no-markers", foreground=focus,
                                                                    table=lambda: {7: (3, "node"), 3: (1, "wt")}))[0]
                self.assertTrue(line.endswith(f"word for word: Saved. This session restarts {wait}; any message to it "
                                              "cancels this restart."), line)

    def test_a_save_that_leaves_out_a_running_measurement_is_refused_naming_the_text_to_add(self):
        markers = self.tmp / "gpu-run"
        markers.mkdir()
        (markers / "9-x.run").write_text("9 t9\nM-92 gpu run\n", encoding="utf-8")
        readers = coord_checks.Readers(markers=markers, is_alive=lambda pid: True, start_of=lambda pid: f"t{pid}")
        self.restart_on({"restart": {}})
        proj = load_project("demo", self.projects)
        for running, refused in ((["m92-gpu-run"], True), ([], True), (["bench M-92 gpu run"], False), (["pid 9 bench"], False),
                                (["bench M-92 gpu run-2"], True), (["bench XM-92 gpu run"], True)):
            with self.subTest(running=running), mock.patch.object(coord_save, "confirm", return_value={}):
                try:
                    coord.saved(proj, [], running, environ=self.env, readers=readers, tree=lambda *a: [])
                    error = ""
                except coord_save.SaveError as exc:
                    error = str(exc)
                self.assertEqual(bool(error), refused, error)
                if refused:
                    self.assertIn("add `M-92 gpu run` (or `pid 9`)", error)

    def test_coord_open_refuses_a_project_without_coordination_restart_before_it_writes_or_launches(self):
        start = self.tmp / "start.txt"
        start.write_text("You are lane1. Do this one task: x", encoding="utf-8")
        args = Namespace(action="open", project="demo", model="m", effort="e", start_file=str(start), task=None,
                         cwd=None, dry_run=False)
        for block, code, opened in (({}, 2, 0), ({"restart": {}}, 0, 1)):
            with self.subTest(block=block), mock.patch.object(lane_open, "open_lane", return_value=["opened"]) as opener, \
                    contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
                self.restart_on(block)
                self.assertEqual(coord.main(args, load=lambda name: load_project(name, self.projects)), code)
            self.assertEqual(opener.call_count, opened)
            self.assertEqual("coordination.restart" in err.getvalue(), not opened, err.getvalue())

    def test_past_max_asks_the_notice_goes_to_the_inbox_the_hooks_projects_file_names(self):
        box = self.tmp / "box.json"
        self.restart_on({"restart": {}}, notify={"inbox_file": str(box)})
        self.run_hook("SessionStart")
        coord_save.write_json(coord_save.save_path("demo", "lane1"), {"session_id": "s1", "asks": 2})
        sent = []

        def note(board, project, key, line):
            try:
                sent.append(pr_notify.inbox_file(board, project))
            except ProjectError as exc:
                sent.append(str(exc))
            return "noted: x"

        with mock.patch.object(pr_notify, "note", note):
            self.assertEqual(self.run_hook("Stop"), "")
        self.assertEqual(sent, [box])
        self.assertTrue(coord_save.read_json(coord_save.save_path("demo", "lane1"))["told_asks"])

    def test_tell_is_false_only_when_the_inbox_lines_send_failed(self):
        tell = coord.tell_for(SimpleNamespace(name="demo"))
        for out, told in (("noted: x", True), ("kept: x", True), ("", True), ("notify: the line is unsent", False)):
            with self.subTest(out):
                self.assertEqual(tell("k", "x", note=lambda *a, said=out: said), told)


if __name__ == "__main__":
    unittest.main()
