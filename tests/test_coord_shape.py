import clean_env  # noqa: F401  # isort: skip
import json
import os
import unittest
from unittest import mock

from plugin.hooks import lane_session, message_shape, model_gate, start_gate
from tasks.projects import ProjectError, load_project
from tests.coord_support import CoordCase, run_hook

SILENT = "Silent terminal: write to the terminal only what the owner must act on."
BLOCK = {"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state"}


def send(message, to="lane2"):
    return {"tool_name": "SendMessage", "tool_input": {"to": to, "message": message}}


def helper(prompt, **extra):
    return {"tool_name": "Agent", "tool_input": {"prompt": prompt, **extra}}


def row(kind, **fields):
    return json.dumps({"type": kind, **fields})


def said(text):
    return row("user", message={"role": "user", "content": f"<local-command-stdout>{text}</local-command-stdout>"})


def turn(model, effort):
    return row("assistant", effort=effort, message={"role": "assistant", "model": model, "content": []})


class ShapeCase(CoordCase):

    def shape(self, data, **block):
        self.configure({**BLOCK, **block})
        return run_hook(message_shape, self.argv(), data)[::2]

    def transcript(self, name, *rows, agent="lane2", age=0):
        folder = self.tmp / "sessions"
        folder.mkdir(exist_ok=True)
        path = folder / f"{name}.jsonl"
        path.write_text("\n".join([row("agent-name", agentName=agent), *rows]) + "\n", encoding="utf-8")
        os.utime(path, (path.stat().st_atime - age, path.stat().st_mtime - age))
        return path


class SilentRuleTests(ShapeCase):

    def test_a_start_and_a_helpers_brief_must_open_with_the_silent_terminal_rule(self):
        for data, code in [
            (send(f"You are lane2. {SILENT} Task: x"), 0),
            (send("You are lane2. Task: x"), 2),
            (send("You are lane2. " + "Task: x. " * 100 + SILENT), 2),
            (send("You are lane2. Task: x. silent-terminal rule applies"), 0),
            (send("You are lane1. Task: x"), 0),
            (send("lane2: do x", to="lane2"), 0),
            (helper(f"{SILENT} Find where x is defined."), 0),
            (helper("Find where x is defined."), 2),
            ({"tool_name": "Task", "tool_input": {"prompt": "Find x"}}, 2),
            (helper("Find x", subagent_type="fork"), 0),
        ]:
            with self.subTest(data):
                self.assertEqual(self.shape(data)[0], code)

    def test_the_refusal_names_the_fix_and_the_knob_turns_the_check_off(self):
        code, err = self.shape(send("You are lane2. Task: x"))
        self.assertEqual(code, 2)
        self.assertIn("does not open with the silent-terminal rule", err)
        self.assertEqual(self.shape(send("You are lane2. Task: x"), start_silent=False)[0], 0)
        self.assertEqual(self.shape(helper("Find x"), start_silent=False)[0], 0)

    def test_a_config_that_cannot_be_read_never_blocks_this_hook(self):
        self.configure(None)
        self.assertEqual(run_hook(message_shape, self.argv(), send("You are lane2. x"))[0], 0)


class ReportLengthTests(ShapeCase):

    def test_a_message_to_the_coordinator_has_at_most_report_lines_lines(self):
        six = "\n".join(f"line {n}" for n in range(6))
        for message, to, code in [
            (six, "lane1", 0),
            (six + "\nseven", "lane1", 2),
            (six + "\n\n\n", "lane1", 0),
            ("x" * 1300, "lane1", 0),
            ("x" * 5000, "lane1", 2),
            ("\n".join("x" * 400 for _ in range(5)), "lane1", 2),
            ("\n".join("x" * 250 for _ in range(7)), "lane1", 2),
            (six + "\nseven", "lane-1", 2),
            (six + "\nseven", "lane3", 0),
        ]:
            with self.subTest(message[:20], to=to):
                self.assertEqual(self.shape(send(message, to))[0], code)

    def test_the_knob_sets_the_limit_and_the_refusal_names_it(self):
        text = "a\nb\nc"
        self.assertEqual(self.shape(send(text, "lane1"), report_lines=3)[0], 0)
        code, err = self.shape(send(text, "lane1"), report_lines=2)
        self.assertEqual(code, 2)
        self.assertIn("at most 2 lines (3 here", err)
        code, err = self.shape(send("x" * 700, "lane1"), report_lines=2)
        self.assertEqual(code, 2)
        self.assertIn("at most 600 characters (700 here", err)


class BrokenConfigTests(ShapeCase):

    def test_an_unreadable_or_malformed_projects_file_refuses_with_the_error(self):
        report = send("x" * 5000, "lane1")
        for name, text in (("missing", None), ("not json", "{"), ("a bad knob", json.dumps(
                {"projects": {"demo": {"root": ".", "coordination": {**BLOCK, "start_silent": "yes"}}}}))):
            with self.subTest(name):
                self.configure()
                self.projects.unlink()
                if text is not None:
                    self.projects.write_text(text, encoding="utf-8")
                code, err = run_hook(message_shape, self.argv(), report)[::2]
                self.assertEqual(code, 2)
                self.assertIn(str(self.projects) if name != "a bad knob" else "start_silent", err)

    def test_a_project_without_a_coordination_block_still_passes(self):
        self.configure(None)
        self.assertEqual(run_hook(message_shape, self.argv(), send("x" * 5000, "lane1"))[0], 0)


class LaneModelTests(ShapeCase):

    def lane(self, message, require=False, sessions=True):
        extra = {"task_tokens": {"transcripts": [str(self.tmp / "sessions")], "coordinator": "lane1"}} if sessions else {}
        self.configure({**BLOCK, "start_model": require}, **extra)
        return run_hook(message_shape, self.argv(), send(f"You are lane2. {SILENT} {message}"))[::2]

    def test_a_start_that_names_a_model_or_effort_the_lane_does_not_run_is_refused(self):
        self.transcript("a", turn("m-sonnet", "high"))
        for message, code in [
            ("Model: sonnet, effort: high.", 0),
            ("Model: Sonnet, Effort: High.", 0),
            ("Model: opus, effort: high.", 2),
            ("Model: sonnet, effort: xhigh.", 2),
            ("Model: sonnet.", 0),
            ("Effort: medium.", 2),
            ("Task: x", 0),
            ("Sonnet, high effort.", 0),
            ("High effort, Sonnet.", 0),
            ("Sonnet, effort: high.", 0),
            ("Effort: high, model: Sonnet.", 0),
            ("Opus, high effort.", 2),
            ("Sonnet, xhigh effort.", 2),
            ("Sonnet, medium effort.", 2),
        ]:
            with self.subTest(message):
                self.assertEqual(self.lane(message)[0], code)

    def test_the_refusal_says_what_the_lane_runs_and_the_fix(self):
        self.transcript("a", turn("m-sonnet", "high"))
        code, err = self.lane("Model: opus, effort: high.")
        self.assertEqual(code, 2)
        self.assertIn("model opus, not sonnet", err)
        self.assertIn("/model and /effort", err)

    def test_the_last_switch_in_a_session_wins_and_a_switch_after_a_clear_counts(self):
        self.transcript("old", turn("m-opus", "high"), turn("m-opus", "medium"), age=100)
        self.assertEqual(self.lane("Model: opus, effort: medium.")[0], 0)
        self.transcript("new", said("Set model to `Sonnet` and saved as your default"),
                        said("Set effort level to xhigh (saved as your default): deep"), age=0)
        for message, code in [("Model: sonnet, effort: xhigh.", 0), ("Model: opus, effort: medium.", 2)]:
            with self.subTest(message):
                self.assertEqual(self.lane(message)[0], code)

    def test_a_newer_session_never_borrows_an_older_sessions_model_or_effort(self):
        self.transcript("old", turn("m-opus", "medium"), age=100)
        self.transcript("new", said("Set effort level to high (saved as your default)"))
        for message, code in [("Model: opus, effort: high.", 0), ("Model: haiku, effort: high.", 0), ("Model: opus, effort: medium.", 2)]:
            with self.subTest(message):
                self.assertEqual(self.lane(message)[0], code)
        self.transcript("new", row("user", message={"role": "user", "content": "<command-name>/clear</command-name>"}))
        self.assertEqual(lane_session.current([str(self.tmp / "sessions")], "lane2"), (None, None))
        self.assertEqual(self.lane("Model: haiku, effort: low.")[0], 0)

    def test_effort_and_model_output_is_read_from_a_system_row_too(self):
        out = "<local-command-stdout>Set {} ...</local-command-stdout>"
        for text, message in [("effort level to medium", "Model: sonnet, effort: high."), ("model to `Opus`", "Model: sonnet.")]:
            with self.subTest(text):
                self.transcript("a", row("system", subtype="local_command", content=out.format(text)))
                self.assertEqual(self.lane(message)[0], 2)

    def test_another_lanes_session_and_a_helper_sidechain_are_not_the_lanes(self):
        self.transcript("other", turn("m-opus", "high"), agent="lane3")
        self.transcript("mine", turn("m-sonnet", "low"),
                        row("assistant", isSidechain=True, effort="max", message={"model": "m-opus"}), age=50)
        self.assertEqual(self.lane("Model: sonnet, effort: low.")[0], 0)
        self.assertEqual(self.lane("Model: opus.")[0], 2)

    def test_what_cannot_be_read_never_blocks(self):
        self.assertEqual(self.lane("Model: opus, effort: low.", sessions=False)[0], 0)
        self.assertEqual(self.lane("Model: opus, effort: low.")[0], 0)
        self.transcript("a", row("system"), agent="lane9")
        self.assertEqual(self.lane("Model: opus, effort: low.")[0], 0)

    def test_the_knob_requires_a_start_to_name_both(self):
        self.transcript("a", turn("m-sonnet", "high"))
        for message, code in [("Model: sonnet, effort: high.", 0), ("Sonnet, high effort.", 0), ("Model: sonnet.", 2),
                              ("A high effort task.", 2), ("Task: x", 2)]:
            with self.subTest(message):
                code_got, err = self.lane(message, require=True)
                self.assertEqual(code_got, code)
        self.assertIn("Model: <fable|opus|sonnet|haiku>, effort:", self.lane("Task: x", require=True)[1])

    def test_a_session_names_its_lane_by_title_or_agent_name_with_or_without_a_dash(self):
        path = self.transcript("a", turn("m-haiku", "low"), agent="lane-2")
        self.assertTrue(lane_session.named(path, "lane2"))
        self.assertFalse(lane_session.named(path, "lane3"))
        self.assertEqual(lane_session.family("m-sonnet"), "sonnet")
        self.assertIsNone(lane_session.family("<synthetic>"))


class KnobTests(CoordCase):

    def test_the_start_knobs_default_and_refuse_a_non_boolean(self):
        self.configure()
        rule = load_project("demo", self.projects).coordination
        self.assertEqual((rule.start_silent, rule.start_model), (True, False))
        for key in ("start_silent", "start_model"):
            with self.subTest(key):
                self.configure({**BLOCK, key: "yes"})
                with self.assertRaisesRegex(ProjectError, f"coordination.{key} takes true or false"):
                    load_project("demo", self.projects)


class ModelGateTests(ShapeCase):

    def gate(self, prompt, *rows):
        path = self.transcript("mine", *rows)
        self.configure(BLOCK, notify={"inbox_file": str(self.tmp / "box.json")})
        data = {"prompt": prompt, "transcript_path": str(path), "cwd": str(self.tmp)}
        with mock.patch("tasks.pipe_inbox.send_texts", return_value="") as sent:
            code, _, err = run_hook(model_gate, self.argv(), data, environ={})
        return code, err, sent

    def test_a_start_naming_a_model_the_session_runs_differently_is_blocked_and_told_to_the_coordinator(self):
        code, err, sent = self.gate(f"You are lane2. {SILENT} Model: opus, effort: high.", turn("m-sonnet", "high"))
        self.assertEqual(code, 2)
        self.assertIn("model opus, not sonnet", err)
        self.assertIn("model opus, not sonnet", sent.call_args[0][1][0])

    def tool_gate(self, prompt, *rows, session="s1"):
        path = self.transcript("mine", row("user", message={"role": "user", "content": prompt}), *rows)
        self.configure(BLOCK, notify={"inbox_file": str(self.tmp / "box.json")})
        data = {"tool_name": "Bash", "session_id": session, "transcript_path": str(path), "cwd": str(self.tmp)}
        with mock.patch("tempfile.gettempdir", return_value=str(self.tmp)), \
                mock.patch("tasks.pipe_inbox.send_texts", return_value="") as sent:
            code, _, err = run_hook(model_gate, self.argv(), data, environ={})
        return code, err, sent

    def test_the_first_tool_call_is_judged_on_the_first_assistant_rows_model_once_per_session(self):
        start = f"You are lane2. {SILENT} Model: opus."
        code, err, sent = self.tool_gate(start, turn("m-sonnet", "high"))
        self.assertEqual(code, 2)
        self.assertIn("model opus, not sonnet", err)
        self.assertIn("model opus, not sonnet", sent.call_args[0][1][0])
        code, again, sent = self.tool_gate(start, turn("m-sonnet", "high"))
        self.assertEqual((code, again), (2, err))
        sent.assert_not_called()
        fixed = said("Set model to `Opus` and saved as your default")
        code, silent, sent = self.tool_gate(start, turn("m-sonnet", "high"), fixed)
        self.assertEqual((code, silent), (0, ""))
        self.assertEqual(self.tool_gate(start, turn("m-sonnet", "high"), fixed)[0], 0)

    def test_a_matching_first_assistant_row_and_a_session_with_none_yet_pass_and_the_latter_is_judged_later(self):
        start = f"You are lane2. {SILENT} Model: sonnet."
        self.assertEqual(self.tool_gate(start, turn("m-sonnet", "high"), session="a")[:2], (0, ""))
        self.assertEqual(self.tool_gate(start, session="b")[0], 0)
        self.assertEqual(self.tool_gate(f"You are lane2. {SILENT} Model: opus.", turn("m-sonnet", "high"), session="b")[0], 2)

    def test_a_matching_start_a_session_with_no_setting_and_any_other_prompt_pass(self):
        for prompt, rows in [
            (f"You are lane2. {SILENT} Model: sonnet, effort: high.", [turn("m-sonnet", "high")]),
            (f"You are lane2. {SILENT} Model: opus.", []),
            ("Model: opus.", [turn("m-sonnet", "high")]),
        ]:
            with self.subTest(prompt):
                code, err, sent = self.gate(prompt, *rows)
                self.assertEqual((code, err), (0, ""))
                sent.assert_not_called()


class BadProjectsFileCase(CoordCase):
    """A projects file with a null, wrong-typed or missing field refuses with a message; a hook error would switch the check off."""

    BAD = {
        "null root": {"projects": {"demo": {"root": None, "coordination": BLOCK}}},
        "null projects": {"projects": None},
        "null project entry": {"projects": {"demo": None}},
        "null coordination field": {"projects": {"demo": {"root": ".", "coordination": {**BLOCK, "state_dir": None}}}},
        "wrong-type root": {"projects": {"demo": {"root": 5, "coordination": BLOCK}}},
        "wrong-type projects": {"projects": []},
        "wrong-type coordination": {"projects": {"demo": {"root": ".", "coordination": "x"}}},
        "missing root": {"projects": {"demo": {"coordination": BLOCK}}},
        "missing projects": {},
        "top level a list": [],
    }

    def test_each_bad_file_refuses_in_both_hooks_naming_the_fix(self):
        for name, body in self.BAD.items():
            self.projects.write_text(json.dumps(body), encoding="utf-8")
            data = send(f"You are lane2. {SILENT}")
            for module in (message_shape, start_gate):
                with self.subTest(name, hook=module.__name__):
                    code, _, err = run_hook(module, self.argv(), data)
                    self.assertEqual(code, 2)
                    self.assertIn(f"cannot read {self.projects}", err)


if __name__ == "__main__":
    unittest.main()
