import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from plugin.hooks import ci_inbox, deny_commands, start_gate, state_check
from tests.coord_support import EXAMPLE_DENY, CoordCase, run_hook

ROOT = Path(__file__).resolve().parent.parent


def send(text):
    return {"tool_name": "SendMessage", "tool_input": {"message": text}}


class StartGateTests(CoordCase):

    def gate(self, text):
        return run_hook(start_gate, self.argv(), send(text))[::2]

    def test_a_start_goes_only_to_a_lane_the_board_marks_cleared(self):
        self.configure()
        self.board(("lane2", "cleared"), ("lane3", "working"), ("lane4", "uncleared"), ("lane5", "not yet"),
                   ("lane6", "not cleared"), ("lane7", "Cleared"))
        for text, code in [
            ("You are lane2. Task: x", 0),
            ("You are lane-2. Task: x", 0),
            ("  You are lane3. Task: x", 2),
            ("You are lane4. Task: x", 2),
            ("You are lane5. Task: x", 2),
            ("You are lane9. Task: x", 2),
            ("You are lane6. Task: x", 2),
            ("You are lane7. Task: x", 0),
            ("You are lane1. Task: x", 0),
            ("You are havne9. Task: x", 0),
            ("lane3: you are lane3 now", 0),
            ("report: lane3 is done", 0),
        ]:
            with self.subTest(text):
                self.assertEqual(self.gate(text)[0], code)

    def test_a_message_or_tool_input_of_the_wrong_type_is_not_a_start(self):
        self.configure()
        self.board(("lane3", "working"))
        for data in ({"tool_input": {"message": ["You are lane3."]}}, {"tool_input": {"message": None}},
                     {"tool_input": "You are lane3."}, {"tool_input": None}, {}):
            with self.subTest(data):
                self.assertEqual(run_hook(start_gate, self.argv(), data)[0], 0)
        self.assertEqual(run_hook(start_gate, self.argv(), send("You are lane3."))[0], 2)

    def test_the_refusal_names_the_lane_the_board_file_and_the_fix(self):
        self.configure()
        self.board(("lane3", "working"))
        code, err = self.gate("You are lane3. Task: x")
        self.assertEqual(code, 2)
        for part in ("lane3", "coordination.md", "'cleared'", "then send the start"):
            self.assertIn(part, err)

    def test_a_missing_board_gates_every_start_and_the_coordinator_still_passes(self):
        self.configure()
        self.assertEqual(self.gate("You are lane2.")[0], 2)
        self.assertEqual(self.gate("You are lane1.")[0], 0)

    def test_the_prefix_and_board_come_from_the_config(self):
        self.configure({"lane_prefix": "agent", "coordinator": "agent1", "state_dir": "state",
                        "board": {"file": "board.md", "allowed": ["board.md"]}})
        (self.state / "board.md").write_text("| agent2 | cleared |\n", encoding="utf-8")
        self.assertEqual(self.gate("You are agent2.")[0], 0)
        self.assertEqual(self.gate("You are agent3.")[0], 2)
        self.assertEqual(self.gate("You are lane3.")[0], 0)

    def test_a_config_that_cannot_be_read_denies_starts_and_lets_other_messages_by(self):
        self.configure(None)
        code, err = self.gate("You are lane2.")
        self.assertEqual(code, 2)
        self.assertIn("has no coordination block", err)
        self.assertEqual(self.gate("report: done")[0], 0)
        self.projects.write_text("{", encoding="utf-8")
        self.assertEqual(self.gate("You are lane2.")[0], 2)


class DenyRulesTests(unittest.TestCase):

    def setUp(self):
        self.rules = deny_commands.load_rules(EXAMPLE_DENY)

    def denied(self, tool, **ti):
        return [r.id for r in deny_commands.hits(self.rules, {"tool_name": tool, "tool_input": ti})]

    def test_the_example_denies_these_commands(self):
        for command, rule in [
            ("git push --force origin feat/x", "force-push"),
            ("git push -f origin feat/x", "force-push"),
            ("git push -uf origin feat/x", "force-push"),
            ("git push -fu origin feat/x", "force-push"),
            ("git push --force-with-lease origin feat/x", "force-push"),
            ("git push origin +feat/x", "force-push"),
            ("git push origin main", "push-main-or-tags"),
            ("git push origin main; echo done", "push-main-or-tags"),
            ("git push origin main && ls", "push-main-or-tags"),
            ("git push --tags", "push-main-or-tags"),
            ("git push origin --delete main", "push-main-or-tags"),
            ("git push origin :main", "push-main-or-tags"),
            ("git push origin HEAD:main", "push-main-or-tags"),
            ("git push origin HEAD:refs/heads/main", "push-main-or-tags"),
            ("git commit --no-verify -m x", "no-verify"),
            ("cd x && git push origin main", "push-main-or-tags"),
        ]:
            for tool in ("Bash", "PowerShell"):
                with self.subTest(command, tool=tool):
                    self.assertIn(rule, self.denied(tool, command=command))

    def test_the_example_allows_these_commands(self):
        for command in [
            "git push origin feat/x", "git push origin fix/main", "git push origin HEAD:fix/main",
            "git push -u origin chore/x-f", "git push -u origin feat/x", "git push -n origin feat/x", "git push origin main-fix", "git commit -m 'no-verify is banned'",
            "cat docs/force-push.md", "git log --oneline -n 3", "git push origin feat/x; echo main",
            "echo main | git push origin feat/y", "git status\necho --no-verify",
        ]:
            with self.subTest(command):
                self.assertEqual(self.denied("Bash", command=command), [])

    def test_a_deny_rule_for_edits_reads_the_path_and_never_a_shell_command(self):
        self.assertEqual(self.denied("Edit", file_path="/w/generated/x.h"), ["generated-files"])
        self.assertEqual(self.denied("Write", file_path="C:\\w\\generated\\x.h"), ["generated-files"])
        self.assertEqual(self.denied("Edit", file_path="/w/src/x.h"), [])
        self.assertEqual(self.denied("Edit", file_path="/w/regenerated/x.h"), [])
        self.assertEqual(self.denied("Bash", command="cat generated/x.h"), [])
        self.assertEqual(self.denied("Read", file_path="/w/generated/x.h"), [])

    def test_a_call_of_the_wrong_type_is_matched_against_nothing_and_never_raises(self):
        for data in ({"tool_name": "Bash", "tool_input": "git push --force"},
                     {"tool_name": "Bash", "tool_input": {"command": ["git", "push", "--force"]}},
                     {"tool_name": "Edit", "tool_input": None}, {"tool_name": "Bash", "cwd": 3}):
            with self.subTest(data):
                self.assertEqual(deny_commands.hits(self.rules, data), [])

    def test_unless_cwd_and_ask_shape_a_rule(self):
        rules = deny_commands.Rule
        import re
        rule = rules("wsl", ("Bash",), re.compile("wsl"), "set the variable", unless=re.compile("NOPATH"),
                     cwd=re.compile("/work/"), ask=True)
        base = {"tool_name": "Bash", "cwd": "C:\\work\\x"}
        self.assertEqual(deny_commands.hits([rule], {**base, "tool_input": {"command": "wsl ls"}}), [rule])
        self.assertEqual(deny_commands.hits([rule], {**base, "tool_input": {"command": "NOPATH=1 wsl ls"}}), [])
        self.assertEqual(deny_commands.hits([rule], {"tool_name": "Bash", "cwd": "/home", "tool_input": {"command": "wsl"}}), [])


class DenyFileTests(CoordCase):

    def write(self, body):
        path = self.tmp / "deny.json"
        path.write_text(body if isinstance(body, str) else json.dumps(body), encoding="utf-8")
        return path

    def test_each_malformed_deny_file_is_refused_naming_the_fix(self):
        good = {"id": "a", "tools": ["shell"], "match": "x", "message": "m"}
        cases = [
            ("missing", None, "copy plugin/hooks/deny.example.json"),
            ("not json", "{", "fix the JSON"),
            ("no rules list", {"rules": {}}, "takes {\"rules\""),
            ("a stray key", {"rules": [{**good, "when": 1}]}, "takes id, tools, match and message"),
            ("no message", {"rules": [{k: v for k, v in good.items() if k != "message"}]}, "takes id, tools, match and message"),
            ("a repeated id", {"rules": [good, good]}, "id takes a name no other rule has"),
            ("an unknown tool", {"rules": [{**good, "tools": ["Bash"]}]}, "tools takes a list"),
            ("an empty message", {"rules": [{**good, "message": " "}]}, "message takes the fix"),
            ("a bad regex", {"rules": [{**good, "match": "("}]}, "is not a regular expression"),
            ("a bad unless", {"rules": [{**good, "unless": "["}]}, "unless is not a regular expression"),
            ("ask as text", {"rules": [{**good, "ask": "yes"}]}, "ask takes true or false"),
        ]
        for label, body, fragment in cases:
            with self.subTest(label):
                path = self.tmp / "deny.json" if body is None else self.write(body)
                with self.assertRaises(deny_commands.DenyFileError) as cm:
                    deny_commands.load_rules(path)
                self.assertIn(fragment, str(cm.exception))
                self.assertIn("deny.json", str(cm.exception))

    def call(self, tool, **ti):
        return run_hook(deny_commands, self.argv(), {"tool_name": tool, "tool_input": ti})

    def test_the_hook_denies_with_the_rules_messages_and_exits_zero_otherwise(self):
        self.write(json.loads(EXAMPLE_DENY.read_text(encoding="utf-8")))
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "deny_file": "deny.json"})
        code, _, err = self.call("Bash", command="git push --force origin x")
        self.assertEqual((code, err), (2, "denied: no force push; rebase or merge instead\n"))
        self.assertEqual(self.call("Bash", command="git push origin x")[0], 0)
        self.assertEqual(self.call("Read", file_path="x")[0], 0)
        code, out, _ = self.call("Edit", file_path="/a/generated/x")
        self.assertEqual(code, 2)

    def test_an_ask_rule_asks_and_a_deny_rule_wins_over_it(self):
        self.write({"rules": [{"id": "a", "tools": ["shell"], "match": "rm", "message": "careful", "ask": True},
                              {"id": "b", "tools": ["shell"], "match": "rm -rf", "message": "never"}]})
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "deny_file": "deny.json"})
        code, out, _ = self.call("Bash", command="rm x")
        self.assertEqual((code, json.loads(out)["hookSpecificOutput"]["permissionDecision"]), (0, "ask"))
        code, out, err = self.call("Bash", command="rm -rf x")
        self.assertEqual((code, out, err), (2, "", "denied: never\n"))

    def test_a_project_without_a_deny_file_denies_nothing(self):
        self.configure()
        self.assertEqual(self.call("Bash", command="git push --force")[0], 0)

    def test_a_broken_config_denies_every_call_except_an_edit_of_the_config_files(self):
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "deny_file": "deny.json"})
        code, _, err = self.call("Bash", command="ls")
        self.assertEqual(code, 2)
        self.assertIn("cannot read its rules", err)
        self.assertIn("copy plugin/hooks/deny.example.json", err)
        self.assertEqual(self.call("Edit", file_path=str(self.tmp / "deny.json"))[0], 0)
        self.assertEqual(self.call("Edit", file_path=str(self.projects))[0], 0)
        self.assertEqual(self.call("Edit", file_path=str(self.tmp / "other.py"))[0], 2)
        self.assertEqual(self.call("Bash", command=f"echo x > {self.tmp / 'deny.json'}")[0], 2)
        self.assertEqual(self.call("Read", file_path="x")[0], 0)


class StateCheckTests(CoordCase):

    def setUp(self):
        super().setUp()
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "board": {
            "allowed": ["coordination.md", "roadmap.md", "sweeps/"], "max_lines": {"coordination.md": 5},
            "max_bytes": 100}})

    def problems(self):
        return state_check.problems(self.state, state_check.common.load(type("N", (), {
            "project": "demo", "projects_file": self.projects})()))

    def put(self, rel, text="x"):
        path = self.state / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_a_tree_inside_its_allowlist_has_no_problems(self):
        for rel in ("coordination.md", "roadmap.md", "sweeps/a.csv"):
            self.put(rel)
        (self.state / ".git").mkdir()
        self.put(".git/config")
        self.assertEqual(self.problems(), [])

    def test_each_stray_name_is_one_problem_that_names_the_fix(self):
        for rel, why in [("notes.md", "not an allowed name"), ("a.log", "a log"), ("sweeps/a.log", "a log"),
                         ("sweeps/deep/a.csv", "flat"), ("other/a.csv", "not allowed here"),
                         ("sweeps/notes.md", "an .md outside the allowed top files")]:
            with self.subTest(rel):
                self.put(rel)
                found = [p for p in self.problems() if p.startswith(rel.split("/")[0] + ("/" if "/" in rel else ""))
                         or p.startswith(rel)]
                self.assertTrue(any(why in p and "raw output and logs go outside" in p for p in found), found)
                (self.state / rel).unlink()

    def test_a_big_file_and_a_long_board_are_problems(self):
        self.put("roadmap.md", "x" * 101)
        self.assertEqual(len(self.problems()), 1)
        self.assertIn("over 100 bytes", self.problems()[0])
        self.put("roadmap.md")
        self.put("coordination.md", "a\n" * 6)
        self.assertIn("over 5 lines (replace, never append)", self.problems()[0])
        self.put("coordination.md", "a\n" * 5)
        self.assertEqual(self.problems(), [])

    def run_mode(self, *flags, data=None):
        return run_hook(state_check, self.argv() + list(flags), data)

    def test_the_modes_report_the_same_problems_with_their_own_exit_codes(self):
        self.put("notes.md")
        inside = {"tool_input": {"file_path": str(self.state / "notes.md")}}
        outside = {"tool_input": {"file_path": str(self.tmp / "src.py")}}
        self.assertEqual(self.run_mode()[0], 1)
        self.assertIn("over its allowlist", self.run_mode()[2])
        code, out, _ = self.run_mode("--session")
        self.assertEqual(code, 0)
        self.assertIn("notes.md: not an allowed name", out)
        self.assertEqual(self.run_mode("--hook", data=inside)[0], 2)
        self.assertEqual(self.run_mode("--hook", data=outside)[0], 0)
        self.assertEqual(self.run_mode("--hook", data={})[0], 0)

    def test_a_missing_state_folder_is_a_failure_only_when_run_by_hand(self):
        self.state.rmdir()
        self.assertEqual(self.run_mode()[0], 2)
        self.assertIn("coordination.state_dir", self.run_mode()[2])
        self.assertEqual(self.run_mode("--session")[0], 0)
        self.assertEqual(self.run_mode("--hook", data={})[0], 0)

    def test_a_config_that_cannot_be_read_is_reported_without_failing_a_session(self):
        self.configure(None)
        code, out, _ = self.run_mode("--session")
        self.assertEqual(code, 0)
        self.assertIn("no coordination block", out)
        self.assertEqual(self.run_mode()[0], 2)


class CiInboxTests(CoordCase):
    ENV = {"CLAUDE_CODE_MESSAGING_SOCKET": "sock", "CLAUDE_CODE_MESSAGING_TOKEN": "tok"}

    def test_the_sessions_pipe_is_saved_where_the_projects_notify_entry_says(self):
        inbox = self.tmp / "in" / "box.json"
        self.configure(notify={"inbox_file": str(inbox)})
        self.assertEqual(run_hook(ci_inbox, self.argv(), environ=self.ENV)[::2], (0, ""))
        saved = json.loads(inbox.read_text(encoding="utf-8"))
        self.assertEqual((saved["socket"], saved["token"]), ("sock", "tok"))

    def test_no_notify_entry_writes_nothing_and_a_missing_pipe_warns_without_failing(self):
        self.configure()
        self.assertEqual(run_hook(ci_inbox, self.argv(), environ=self.ENV)[::2], (0, ""))
        inbox = self.tmp / "box.json"
        self.configure(notify={"inbox_file": str(inbox)})
        code, _, err = run_hook(ci_inbox, self.argv(), environ={})
        self.assertEqual(code, 0)
        self.assertIn("CLAUDE_CODE_MESSAGING_SOCKET", err)
        self.assertFalse(inbox.exists())


class ScriptTests(CoordCase):

    def test_a_hook_runs_as_a_script_from_another_directory(self):
        self.configure()
        self.board(("lane2", "cleared"))
        script = ROOT / "plugin" / "hooks" / "start_gate.py"
        for text, code in (("You are lane2.", 0), ("You are lane3.", 2)):
            done = subprocess.run([sys.executable, str(script), *self.argv()], input=json.dumps(send(text)),
                                  capture_output=True, text=True, cwd=self.tmp, env={**os.environ, "PYTHONPATH": ""})
            self.assertEqual(done.returncode, code, done.stderr)


if __name__ == "__main__":
    unittest.main()
