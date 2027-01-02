"""ADR-0206's restart log: each event kind's line from its code path, and a log that cannot be written stops nothing."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from agent_tools import coord_checks, coord_run, coord_save
from tests import test_coord_restart as restart
from tests import test_coord_save as saves

KEYS = ["utc", "confirmed_utc", "trigger", "event", "reason", "tokens"]
AGENT = {"type": "user", "uuid": "u1", "origin": {"kind": "peer"}, "message": {"role": "user", "content": "a line"}}
OWNER = {"type": "user", "uuid": "u1", "message": {"role": "user", "content": "one more thing"}}


def lines(project="demo", coordinator="coord1"):
    where = coord_save.log_path(project, coordinator)
    return [json.loads(x) for x in where.read_text(encoding="utf-8").splitlines()] if where.exists() else []


class HookEventTests(saves.SaveCase):

    def test_the_hooks_ask_an_ask_again_and_a_dropped_save_each_write_their_line(self):
        confirmed = {"session_id": "s1", "asks": 1, "crossing_asked": True, "asked_utc": "T", "confirmed_utc": "U",
                     "after_uuid": "a4", "notes_hash": "n1", "board_hash": "b1"}
        after = [saves.result("r1", "t1"), saves.said("z1", "mz", saves.text("saved"), size=200_000)]
        acted = [AGENT, saves.said("z2", "my", saves.call("t2", "gh pr view 3"), size=200_000), saves.result("r2", "t2")]
        again = coord_save.AGAIN + " and the session acted on it: ask for the save again"
        cases = (
            ("the ask past the size", saves.talk(25, 200_000), {}, dict(
                confirmed_utc=None, event="asked", reason="context 200,000 tokens, past 150,000", again=False, asks=1,
                reasks=0)),
            ("an agent's line after the save", saves.saved_rows(*after, *acted), confirmed, dict(
                confirmed_utc="U", event="asked", reason=again, again=True, asks=1, reasks=1)),
            ("the owner's line after the save", saves.saved_rows(*after, OWNER), confirmed, dict(
                confirmed_utc="U", event="stale", reasks=0,
                reason="a message from the owner, or one whose origin cannot be read, came after the save")),
            ("an agent's line past max_reasks", saves.saved_rows(*after, *acted), {**confirmed, "reasks": 3}, dict(
                confirmed_utc="U", event="stale", reason=again, reasks=3)),
            ("the ask held back, once", [*saves.talk(25, 200_000), *saves.background(),
                                         saves.said("z3", "m3", saves.text("ok"), size=200_000)], {}, dict(
                confirmed_utc=None, event="held back", reason="a background command runs: bx7 has no completion notice")),
        )
        for name, rows, save, want in cases:
            with self.subTest(name):
                coord_save.log_path("demo", "coord1").unlink(missing_ok=True)
                self.write(rows)
                _, fresh = self.stop(self.rule(min_turns=1), save)
                if want["event"] == "held back":
                    self.stop(self.rule(min_turns=1), fresh)
                got = lines()
                self.assertEqual(len(got), 1, got)
                expected = {"utc": "T", "trigger": "hook", "tokens": 200_000, **want}
                self.assertEqual({k: got[0][k] for k in expected}, expected)
                self.assertEqual(list(got[0])[:len(KEYS)], KEYS)

    def test_no_line_without_an_event(self):
        self.write(saves.talk(25, 10))
        self.stop(self.rule(min_turns=1))
        self.assertEqual(lines(), [])


class ContextSizeTests(unittest.TestCase):

    def test_tokens_is_none_unless_the_transcript_gave_a_message_size(self):
        said = json.dumps(saves.said("a1", "m1", saves.text("hi"), size=1234))
        cases = (
            ("an assistant message", said + "\n", False, 1234),
            ("a transcript with no assistant message yet", json.dumps(AGENT) + "\n", False, None),
            ("an empty transcript", "", False, None),
            ("a transcript that cannot be read", said + "\n", True, None),
            ("a transcript that is not there", None, False, None),
        )
        for name, text, unreadable, want in cases:
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "t.jsonl"
                if text is not None:
                    path.write_text(text, encoding="utf-8")
                record = {"session_id": "s1", "transcript_path": str(path)}
                with mock.patch.object(Path, "open", side_effect=OSError("locked")) if unreadable \
                        else contextlib.nullcontext():
                    self.assertEqual(coord_save.context_size(record), want)


class RunEventTests(restart.RunCase):

    NOW = "2027-01-15T09:23:20Z"

    def sweep(self):
        with mock.patch.object(coord_run, "record_path", return_value=self.where):
            return coord_run.sweep(self.proj, self.rule, self.env())

    def check(self, want):
        got = lines()
        self.assertEqual([{k: r.get(k) for k in w} for r, w in zip(got, want)], want)
        self.assertEqual(len(got), len(want), got)
        for row in got:
            self.assertEqual(list(row)[:len(KEYS)], KEYS)

    def test_the_run_writes_refused_held_and_restarted_with_the_old_sessions_tokens(self):
        base = {"utc": self.NOW, "confirmed_utc": restart.STAMP, "trigger": "run", "tokens": 10}
        cases = (
            ("refused", {"never": "a person is typing"}, dict(
                event="refused", reason="a person is typing", condition="a person is typing", retries=0)),
            ("held", {"never": None, "stops": False}, dict(
                event="held", reason="pid 100 still runs 60 s after the stop; nothing opened")),
            ("restarted", {"never": None}, dict(event="restarted", reason="the save held and every check passed",
                                                pid=200)),
        )
        for name, how, want in cases:
            with self.subTest(name):
                coord_save.log_path("demo", "coord1").unlink(missing_ok=True)
                coord_run.path_of(self.proj, self.rule, "hold").unlink(missing_ok=True)
                self.stops = how.get("stops", True)
                self.alive.add(100)
                self.request()
                with mock.patch.object(coord_checks, "never_while", return_value=how["never"]):
                    self.restart()
                self.check([{**base, **want}])

    def test_the_sweeps_own_lines_and_its_runs_say_sweep(self):
        base = {"confirmed_utc": restart.STAMP, "trigger": "sweep", "tokens": 10}
        self.rule.restart = self.rule.restart._replace(max_retries=1)
        self.request(refused="a person is typing", run_pid=None)
        with mock.patch.object(coord_checks, "never_while", return_value="a person is typing"):
            self.sweep()
            self.sweep()
        self.check([
            {**base, "event": "retry", "reason": "a person is typing", "retries": 1},
            {**base, "event": "refused", "reason": "a person is typing", "condition": "a person is typing", "retries": 1},
            {**base, "event": "dropped", "reason": "a person is typing", "condition": "a person is typing", "retries": 1}])

    def test_a_confirmed_save_whose_handoff_died_restarts_from_the_sweep(self):
        self.now = restart.T0 + timedelta(seconds=5_000)
        with mock.patch.object(coord_checks, "never_while", return_value=None):
            self.sweep()
        self.check([{"event": "restarted", "trigger": "sweep", "confirmed_utc": restart.STAMP, "tokens": 10}])

    def test_a_log_that_cannot_be_written_never_stops_the_restart(self):
        blocked = self.tmp / "blocked"
        blocked.write_text("a file where the folder goes", encoding="utf-8")
        self.request()
        with mock.patch.object(coord_save, "log_path", return_value=blocked / "log.jsonl"), \
                mock.patch.object(coord_checks, "never_while", return_value=None):
            out = self.restart()
            coord_save.log("demo", "coord1", "asked", "hook", "r", None, None, when=lambda: 1 / 0)
        self.assertIn("restarted;", out[0])
        self.assertEqual(blocked.read_text(encoding="utf-8"), "a file where the folder goes")


if __name__ == "__main__":
    unittest.main()
