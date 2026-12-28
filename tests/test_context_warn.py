import clean_env  # noqa: F401  # isort: skip
import json
import os
import unittest
from argparse import Namespace
from datetime import datetime
from pathlib import Path
from unittest import mock

from agent_tools import health_digest, task_tokens
from plugin.hooks import context_warn as hook
from tasks import context_warn, dispatch_run, job_guard
from tasks.projects import ProjectError, load_project
from tests.coord_support import CoordCase, run_hook

REPO = Path(__file__).resolve().parent.parent


def rows(turns, cache=1000):
    return [json.dumps({"type": "assistant", "message": {"id": f"m{i}", "usage": {"cache_read_input_tokens": cache}}})
            for i in range(turns)]


class WarnCase(CoordCase):

    def transcript(self, turns, name="t1", cache=1000):
        path = self.tmp / f"{name}.jsonl"
        path.write_text("\n".join(rows(turns, cache)) + "\n", encoding="utf-8")
        return path

    def call(self, path, session="s1"):
        code, out, err = run_hook(hook, self.argv(), {"transcript_path": str(path), "session_id": f"{self.tmp.name}-{session}"})
        self.assertEqual((code, err), (0, ""))
        return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""


class CountTests(WarnCase):

    def test_a_turn_is_one_message_however_many_rows_repeat_it_and_a_helper_is_not_the_context(self):
        path = self.tmp / "t.jsonl"
        same = json.dumps({"type": "assistant", "message": {"id": "a", "usage": {"cache_read_input_tokens": 5}}})
        side = json.dumps({"type": "assistant", "isSidechain": True, "message": {"id": "b", "usage": {"cache_read_input_tokens": 9}}})
        path.write_text("\n".join([same, same, side, "not json"]) + "\n", encoding="utf-8")
        self.assertEqual(context_warn.turns_of(path), (1, 5))
        self.assertEqual(context_warn.turns_of(self.tmp / "none.jsonl"), (0, 0))

    def test_the_line_names_turns_cache_reads_and_the_split_step(self):
        text = context_warn.line(152, 4_210_000, 150)
        self.assertIn("152 turns", text)
        self.assertIn("4,210,000 cache-read tokens", text)
        self.assertIn("report", text)
        self.assertIn("clear", text)
        self.assertIn("fresh", text)
        self.assertNotIn("\n", text)


class HookTests(WarnCase):

    def test_nothing_below_the_first_threshold(self):
        self.configure()
        self.assertEqual(self.call(self.transcript(149)), "")

    def test_the_first_threshold_speaks_once(self):
        self.configure()
        path = self.transcript(150, cache=2000)
        text = self.call(path)
        self.assertIn("150 turns", text)
        self.assertIn("300,000 cache-read tokens", text)
        self.assertEqual(self.call(path), "")
        self.assertEqual(self.call(self.transcript(200)), "")

    def test_the_second_threshold_speaks_once_after_the_first(self):
        self.configure()
        self.assertIn("past 150", self.call(self.transcript(150)))
        text = self.call(self.transcript(300))
        self.assertIn("past 300", text)
        self.assertEqual(self.call(self.transcript(301)), "")

    def test_a_jump_past_both_says_the_higher_once_and_the_lower_never(self):
        self.configure()
        self.assertIn("past 300", self.call(self.transcript(320)))
        self.assertEqual(self.call(self.transcript(321)), "")

    def test_a_second_call_reads_only_the_appended_lines(self):
        self.configure()
        path = self.transcript(140)
        self.assertEqual(self.call(path), "")
        old = path.stat().st_size
        with path.open("r+b") as handle:
            handle.write(b"\x00" * old)
        with path.open("a", encoding="utf-8") as handle:
            handle.write("\n".join(rows(20)[10:]) + "\n")
            handle.write("\n".join(json.dumps({"type": "assistant", "message": {"id": f"n{i}", "usage": {"cache_read_input_tokens": 1000}}})
                                   for i in range(10)) + "\n")
        text = self.call(path)
        self.assertIn("150 turns", text)
        self.assertIn("150,000 cache-read tokens", text)

    def test_a_half_written_last_line_waits_for_its_newline(self):
        path = self.tmp / "half.jsonl"
        path.write_text("\n".join(rows(3)) + "\n" + rows(4)[3][:20], encoding="utf-8")
        turns, _, state = context_warn.advance(path)
        self.assertEqual(turns, 3)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(rows(4)[3][20:] + "\n")
        self.assertEqual(context_warn.advance(path, state)[0], 4)

    def test_a_shorter_file_starts_the_count_over(self):
        self.configure()
        path = self.transcript(160, cache=1)
        self.assertIn("past 150", self.call(path))
        state = hook.state_of(hook.marker({"session_id": f"{self.tmp.name}-s1"}))
        self.assertEqual(len(state["seen"]), 160)
        path.write_text("\n".join(rows(5, cache=7)) + "\n", encoding="utf-8")
        turns, cache, again = context_warn.advance(path, state)
        self.assertEqual((turns, cache, len(again["seen"])), (5, 35, 5))
        self.assertEqual(again["offset"], path.stat().st_size)

    def test_a_session_is_judged_alone(self):
        self.configure()
        self.assertIn("past 150", self.call(self.transcript(160), session="a"))
        self.assertIn("past 150", self.call(self.transcript(160), session="b"))

    def test_the_project_sets_the_thresholds_and_an_empty_list_turns_it_off(self):
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "context_warn": [5, 8]})
        self.assertIn("past 5", self.call(self.transcript(6)))
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "context_warn": []})
        self.assertEqual(self.call(self.transcript(400), session="off"), "")

    def test_a_missing_transcript_or_config_passes(self):
        self.configure(None)
        self.assertEqual(self.call(self.transcript(400)), "")
        self.configure()
        self.assertEqual(self.call(self.tmp / "gone.jsonl"), "")

    def test_a_bad_threshold_list_names_the_fix(self):
        for bad in ([150, 100], [0], ["a"], 150, [True]):
            self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "context_warn": bad})
            with self.assertRaises(ProjectError) as why:
                load_project("demo", self.projects)
            self.assertIn("context_warn", str(why.exception))


def sized(i, size):
    use = {"input_tokens": 10, "cache_creation_input_tokens": 90, "cache_read_input_tokens": size - 100}
    return json.dumps({"type": "assistant", "message": {"id": f"z{i}", "usage": use}})


class SizeTests(WarnCase):

    def on(self, marks=True, **entry):
        prof = self.tmp / "prof"
        prof.mkdir(exist_ok=True)
        body = {"template": ["{lane} {task}"]}
        if marks is not None:
            body["context_size_warn"] = marks
        (prof / "lanes.json").write_text(json.dumps(body), encoding="utf-8")
        self.configure(profile="prof", **entry)

    def grow(self, path, *sizes):
        start = len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0
        with path.open("a", encoding="utf-8") as handle:
            handle.write("".join(sized(start + n, s) + "\n" for n, s in enumerate(sizes)))
        return path

    def test_the_size_is_the_last_messages_input_cache_creation_and_cache_read(self):
        path = self.grow(self.tmp / "t.jsonl", 40_000, 90_000)
        self.assertEqual(context_warn.advance(path)[2]["size"], 90_000)
        self.assertEqual(context_warn.message_size({"input_tokens": 3, "cache_creation_input_tokens": 4, "cache_read_input_tokens": 5}), 12)

    def test_each_mark_is_said_once_with_the_size_in_the_line(self):
        self.on()
        path = self.grow(self.tmp / "t.jsonl", 50_000)
        self.assertEqual(self.call(path), "")
        text = self.call(self.grow(path, 101_000))
        self.assertIn("101,000 tokens in this context (past 100,000)", text)
        self.assertIn("write the notes and clear at the next idle point", text)
        self.assertNotIn("\n", text)
        self.assertEqual(self.call(self.grow(path, 120_000)), "")
        self.assertIn("past 160,000", self.call(self.grow(path, 161_000)))
        self.assertEqual(self.call(self.grow(path, 170_000)), "")

    def test_a_jump_past_both_marks_says_the_higher_once(self):
        self.on()
        path = self.grow(self.tmp / "t.jsonl", 165_000)
        self.assertIn("past 160,000", self.call(path))
        self.assertEqual(self.call(self.grow(path, 166_000)), "")

    def test_after_a_compaction_the_size_falls_and_the_marks_count_again(self):
        self.on()
        path = self.grow(self.tmp / "t.jsonl", 162_000)
        self.assertIn("past 160,000", self.call(path))
        self.assertEqual(self.call(self.grow(path, 30_000)), "")
        self.assertIn("past 100,000", self.call(self.grow(path, 104_000)))
        self.assertIn("past 160,000", self.call(self.grow(path, 163_000)))

    def test_an_unreadable_transcript_between_calls_is_no_compaction(self):
        self.on()
        path = self.grow(self.tmp / "t.jsonl", 162_000)
        self.assertIn("past 160,000", self.call(path))
        aside = path.rename(self.tmp / "aside.jsonl")
        path.mkdir()  # trap: a folder in its place passes the stat and fails the read
        self.assertEqual(self.call(path), "")
        self.assertEqual(hook.state_of(hook.marker({"session_id": f"{self.tmp.name}-s1"}))["size_said"], [100_000, 160_000])
        path.rmdir()
        aside.rename(path)
        self.assertEqual(self.call(self.grow(path, 163_000)), "")
        self.assertEqual(context_warn.advance(self.tmp / "gone.jsonl", {"offset": 9, "seen": {"a": 4}, "size": 7}),
                         (1, 4, {"offset": 9, "seen": {"a": 4}, "size": 7}))

    def test_a_bad_entry_of_any_kind_gives_no_marks_and_the_hook_returns_0(self):
        self.on()
        for exc in (TypeError("always"), AttributeError("projects"), KeyError("profile")):
            with mock.patch.object(hook.projects, "load_project", side_effect=exc):
                self.assertEqual(hook.size_marks(Namespace(project="demo", projects_file=self.projects)), ())

    def test_a_half_written_last_line_is_sized_once_its_newline_lands(self):
        self.on()
        path = self.grow(self.tmp / "t.jsonl", 50_000)
        row = sized(9, 120_000)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(row[:25])
        self.assertEqual(self.call(path), "")
        with path.open("a", encoding="utf-8") as handle:
            handle.write(row[25:] + "\n")
        self.assertIn("120,000 tokens", self.call(path))

    def test_a_job_session_keeps_its_turn_marks_alone(self):
        self.on()
        path = self.tmp / "job.jsonl"
        path.write_text("\n".join(rows(150, cache=170_000)) + "\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {job_guard.ENV: str(self.tmp / "deny.json")}):
            text = self.call(path)
        self.assertIn("past 150", text)
        self.assertNotIn("tokens in this context", text)
        self.assertEqual(dispatch_run._context_warn(None, path).count("tokens in this context"), 0)

    def test_a_project_without_the_key_is_unchanged(self):
        for marks in (None, False, []):
            self.on(marks)
            path = self.tmp / f"t{marks}.jsonl"
            path.write_text("\n".join(rows(150, cache=170_000)) + "\n", encoding="utf-8")
            text = self.call(path, session=f"k{marks}")
            self.assertEqual(text, context_warn.line(150, 150 * 170_000, 150))
        self.configure()
        self.assertEqual(self.call(self.grow(self.tmp / "bare.jsonl", 170_000), session="bare"), "")

    def test_the_marks_are_config_and_a_bad_value_names_the_fix(self):
        self.on([5000, 9000], **{})
        self.assertIn("past 5,000", self.call(self.grow(self.tmp / "t.jsonl", 6000)))
        self.assertEqual(context_warn.size_marks(self.tmp / "prof"), (5000, 9000))
        self.assertEqual(context_warn.size_marks(self.tmp / "none"), ())
        self.on(True)
        self.assertEqual(context_warn.size_marks(self.tmp / "prof"), context_warn.DEFAULT_SIZES)
        for n, bad in enumerate(([9000, 5000], [0], "big", 100000, [True])):
            self.on(bad)
            with self.assertRaises(ValueError) as why:
                context_warn.size_marks(self.tmp / "prof")
            self.assertIn("context_size_warn", str(why.exception))
            self.assertEqual(self.call(self.grow(self.tmp / f"bad{n}.jsonl", 170_000), session=f"bad{n}"), "")

    def test_the_profiles_turn_it_on(self):
        for name in ("llmorch", "havne"):
            self.assertEqual(context_warn.size_marks(REPO / "profiles" / name), (100_000, 160_000))


class DigestTests(WarnCase):

    def test_the_digest_reports_cache_reads_per_coordinator_message(self):
        folder = self.tmp / "sessions"
        folder.mkdir()
        lead = [json.dumps({"type": "agent-name", "agentName": "lane-1"}),
                json.dumps({"type": "assistant", "message": {"id": "a", "usage": {"cache_read_input_tokens": 1000}}}),
                json.dumps({"type": "assistant", "message": {"id": "b", "usage": {"input_tokens": 5, "cache_read_input_tokens": 3000}}})]
        (folder / "lead.jsonl").write_text("\n".join(lead) + "\n", encoding="utf-8")
        (folder / "other.jsonl").write_text("\n".join([json.dumps({"type": "agent-name", "agentName": "lane2"})] + rows(9)) + "\n",
                                            encoding="utf-8")
        self.configure(task_tokens={"transcripts": [str(folder)]})
        found = health_digest.coordinator_lines(self.projects)
        self.assertEqual(found, ["demo lane1: 2 messages, 2,000 cache-read tokens per message, 3,005 tokens in its last message's context"])
        self.assertIn("coordinator demo lane1: 2 messages", health_digest.message([], datetime(2026, 12, 28), found))
        self.configure()
        self.assertEqual(health_digest.coordinator_lines(self.projects), [])

    def lead(self, folder, name="lead"):
        rows_in = [json.dumps({"type": "agent-name", "agentName": "lane1"}),
                   json.dumps({"type": "assistant", "message": {"id": "a", "usage": {"cache_read_input_tokens": 1000}}})]
        (folder / f"{name}.jsonl").write_text("\n".join(rows_in) + "\n", encoding="utf-8")

    def test_a_transcript_gone_since_the_glob_is_left_out_and_a_failed_lookup_drops_only_its_line(self):
        folder = self.tmp / "sessions"
        folder.mkdir()
        self.lead(folder)
        self.configure(task_tokens={"transcripts": [str(folder)]})
        real = health_digest.lane_session.glob.glob
        with mock.patch.object(health_digest.lane_session.glob, "glob", lambda p: real(p) + [str(folder / "gone.jsonl")]):
            self.assertEqual(len(health_digest.coordinator_lines(self.projects)), 1)
        with mock.patch.object(health_digest.lane_session, "transcript_files", side_effect=PermissionError("locked")):
            self.assertEqual(health_digest.coordinator_lines(self.projects), [])

    def test_the_coordinator_is_found_past_the_newest_sixty_transcripts(self):
        folder = self.tmp / "sessions"
        folder.mkdir()
        self.lead(folder)
        os.utime(folder / "lead.jsonl", (1_000_000, 1_000_000))
        for n in range(health_digest.lane_session.FILES_READ + 5):
            (folder / f"job{n}.jsonl").write_text("\n".join([json.dumps({"type": "agent-name", "agentName": "lane2"})] + rows(1)) + "\n",
                                                  encoding="utf-8")
        self.configure(task_tokens={"transcripts": [str(folder)]})
        self.assertEqual(health_digest.coordinator_lines(self.projects),
                         ["demo lane1: 1 messages, 1,000 cache-read tokens per message, 1,000 tokens in its last message's context"])


class DispatchTests(WarnCase):

    def test_a_job_past_a_threshold_gets_the_line_in_its_log_and_a_short_one_gets_none(self):
        log = self.tmp / "job.stream.log"
        log.write_text("\n".join(rows(151)) + "\n", encoding="utf-8")
        text = dispatch_run._context_warn(None, log)
        self.assertIn("151 turns", text)
        last = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((last["type"], last["subtype"], last["text"]), ("system", "context_warn", text))
        short = self.tmp / "short.log"
        short.write_text("\n".join(rows(10)) + "\n", encoding="utf-8")
        self.assertIsNone(dispatch_run._context_warn(None, short))
        self.assertEqual(len(short.read_text(encoding="utf-8").splitlines()), 10)


class TaskTokensTests(unittest.TestCase):

    def test_tasks_past_the_threshold_are_counted_with_their_cache_read(self):
        rows_ = [{"turns": 46, "cache_read": 2_600_000}, {"turns": 450, "cache_read": 37_900_000},
                 {"turns": 200, "cache_read": 9_000_000}]
        found = task_tokens.past_threshold(rows_, 150)
        self.assertEqual(found, {"turns": 150, "tasks": 2, "of": 3, "median_cache_read": 23_450_000, "max_cache_read": 37_900_000})
        self.assertIsNone(task_tokens.past_threshold(rows_, None))
        self.assertEqual(task_tokens.past_threshold(rows_, 500)["tasks"], 0)

    def test_the_flag_wins_and_a_config_without_one_has_none(self):
        self.assertEqual(task_tokens.warn_turns(Namespace(warn_turns=80, config=None, project=None), {}), 80)
        self.assertIsNone(task_tokens.warn_turns(Namespace(warn_turns=None, config="x.json", project=None), {}))
        self.assertEqual(task_tokens.warn_turns(Namespace(warn_turns=None, config="x.json", project=None), {"context_warn": [90]}), 90)

    def test_the_summary_prints_the_count(self):
        summary = {"counted": 1, "cut": 0, "median": {"wall_s": 0}, "base_median": {}, "base_sessions": {},
                   "past": {"turns": 150, "tasks": 1, "of": 3, "median_cache_read": 5, "max_cache_read": 5}}
        text = "\n".join(task_tokens.describe("x", [], summary, False))
        self.assertIn("past 150 turns: 1 of 3 tasks, median cache read 5, most 5", text)


if __name__ == "__main__":
    unittest.main()
