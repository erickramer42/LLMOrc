"""The start and clear hooks' side of the lane gates: when they ask `agent_tools lane-gate`, and how its answer reaches the call."""

import clean_env  # noqa: F401  # isort: skip
import subprocess
import unittest
from unittest import mock

from plugin.hooks import clear_gate, common, start_gate
from tests.coord_support import CoordCase, run_hook


def send(text):
    return {"tool_name": "SendMessage", "tool_input": {"message": text}}


def edit(path, old, new, **more):
    return {"tool_name": "Edit", "tool_input": {"file_path": str(path), "old_string": old, "new_string": new, **more}}


class StartHookTests(CoordCase):

    def setUp(self):
        super().setUp()
        for name in ("fire_prune",):
            patch = mock.patch.object(start_gate, name)
            patch.start()
            self.addCleanup(patch.stop)
        self.configure()
        self.board(("lane2", "cleared"), ("lane3", "working"))

    def test_a_cleared_lane_start_asks_the_gate_and_its_refusal_denies_the_start(self):
        with mock.patch.object(common, "lane_gate", return_value="denied: branch x is held by lane4") as gate:
            code, _, err = run_hook(start_gate, self.argv(), send("You are lane2. Take x."))
        self.assertEqual((code, err.strip()), (2, "denied: branch x is held by lane4"))
        self.assertEqual(gate.call_args.args[1:], ("start", "lane2", "You are lane2. Take x."))

    def test_a_pass_lets_it_go_and_no_other_message_asks(self):
        with mock.patch.object(common, "lane_gate", return_value=None) as gate:
            self.assertEqual(run_hook(start_gate, self.argv(), send("You are lane2. Task."))[0], 0)
            for text in ("You are lane3. Task.", "You are lane1. Task.", "report: lane2 is done"):
                run_hook(start_gate, self.argv(), send(text))
        self.assertEqual(gate.call_count, 1)


class GateCallTests(CoordCase):

    def ns(self):
        self.configure()
        return common.parse(self.argv())

    def test_exit_two_is_the_refusal_and_every_other_outcome_lets_the_call_go(self):
        ns = self.ns()
        for result, want in ((subprocess.CompletedProcess([], 2, "", "denied: x\n"), "denied: x"),
                             (subprocess.CompletedProcess([], 2, "", ""), "denied: lane2 fails the clear gate"),
                             (subprocess.CompletedProcess([], 3, "", "not read"), None),
                             (subprocess.CompletedProcess([], 0, "", ""), None)):
            with mock.patch("plugin.hooks.common.subprocess.run", return_value=result):
                self.assertEqual(common.lane_gate(ns, "clear", "lane2"), want)
        for failure in (OSError("no python"), subprocess.TimeoutExpired("x", 1)):
            with mock.patch("plugin.hooks.common.subprocess.run", side_effect=failure):
                self.assertIsNone(common.lane_gate(ns, "clear", "lane2"))

    def test_the_start_text_goes_in_on_stdin_with_the_project_and_its_file(self):
        ns = self.ns()
        with mock.patch("plugin.hooks.common.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
            common.lane_gate(ns, "start", "lane2", "You are lane2.")
        argv = run.call_args.args[0]
        self.assertEqual(argv[1:6], ["-m", "agent_tools", "lane-gate", "start", "--lane"])
        self.assertIn("demo", argv)
        self.assertEqual(run.call_args.kwargs["input"], "You are lane2.")


class ClearHookTests(CoordCase):

    def setUp(self):
        super().setUp()
        self.configure()
        self.board(("lane1", "running"), ("lane2", "working"), ("lane3", "working"), ("lane4", "cleared"))
        self.path = self.state / "coordination.md"

    def run_edit(self, data, answer=None):
        with mock.patch.object(common, "lane_gate", return_value=answer) as gate:
            code, _, err = run_hook(clear_gate, self.argv(), data)
        return code, err.strip(), gate

    def test_an_edit_that_marks_a_lane_cleared_asks_the_clear_gate_and_a_refusal_denies_it(self):
        code, err, gate = self.run_edit(edit(self.path, "| lane2 | working |", "| lane2 | cleared |"),
                                        "denied: lane2 is not clear: 1 unpushed commit")
        self.assertEqual((code, err), (2, "denied: lane2 is not clear: 1 unpushed commit"))
        self.assertEqual([c.args[1:] for c in gate.call_args_list], [("clear", "lane2")])
        self.assertEqual(self.run_edit(edit(self.path, "| lane2 | working |", "| lane2 | cleared |"))[0], 0)

    def test_a_write_asks_for_each_newly_cleared_lane_only_and_never_for_the_coordinator_or_a_lane_already_cleared(self):
        text = self.path.read_text(encoding="utf-8").replace("lane1 | running", "lane1 | cleared")
        text = text.replace("lane2 | working", "lane2 | cleared").replace("lane3 | working", "lane3 | cleared")
        _, _, gate = self.run_edit({"tool_name": "Write", "tool_input": {"file_path": str(self.path), "content": text}})
        self.assertEqual([c.args[2] for c in gate.call_args_list], ["lane2", "lane3"])

    def test_a_multiedit_and_replace_all_count_and_a_carried_slug_is_a_clear(self):
        data = {"tool_name": "MultiEdit", "tool_input": {"file_path": str(self.path), "edits": [
            {"old_string": "| lane2 | working |", "new_string": "| lane2 | cleared; next: a-b |"},
            {"old_string": "working", "new_string": "cleared", "replace_all": True}]}}
        _, _, gate = self.run_edit(data)
        self.assertEqual([c.args[2] for c in gate.call_args_list], ["lane2", "lane3"])

    def test_other_files_other_edits_and_unreadable_input_ask_nothing(self):
        for data in (edit(self.tmp / "other.md", "a", "b"),
                     edit(self.path, "| lane2 | working |", "| lane2 | still working |"),
                     edit(self.path, "| lane1 | running |", "| lane1 | cleared |"),
                     edit(self.path, "| lane4 | cleared |", "| lane4 | cleared, owner |"),
                     {"tool_name": "Edit", "tool_input": {"file_path": str(self.path), "old_string": None}},
                     {"tool_name": "Write", "tool_input": {"file_path": str(self.path), "content": None}},
                     {"tool_name": "Edit", "tool_input": "x"}, {}):
            with self.subTest(data):
                code, _, gate = self.run_edit(data, "denied")
                self.assertEqual((code, gate.call_count), (0, 0))

    def test_a_project_with_no_coordination_block_passes_everything(self):
        self.configure(None)
        self.assertEqual(self.run_edit(edit(self.path, "| lane2 | working |", "| lane2 | cleared |"), "denied")[0], 0)


if __name__ == "__main__":
    unittest.main()
