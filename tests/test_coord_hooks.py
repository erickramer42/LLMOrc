import clean_env  # noqa: F401  # isort: skip
import argparse
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from plugin.hooks import deny_rules, last_good, start_gate
from tests.coord_support import EXAMPLE_DENY, CoordCase, run_hook

ROOT = Path(__file__).resolve().parent.parent
CLIENT = "/." + "cl" + "aude"


def send(text):
    return {"tool_name": "SendMessage", "tool_input": {"message": text}}


class StartGateTests(CoordCase):

    def setUp(self):
        super().setUp()
        self.real_fire = start_gate.fire_prune
        patch = mock.patch.object(start_gate, "fire_prune")
        self.fired = patch.start()
        self.addCleanup(patch.stop)

    def test_a_cleared_start_fires_prune_once_and_nothing_else_does(self):
        self.configure()
        self.board(("lane2", "cleared"), ("lane3", "working"))
        for text, fires in [("You are lane2. Task: x", 1), ("You are lane3. Task: x", 0), ("You are lane1. Task: x", 0),
                            ("report: lane2 is done", 0)]:
            with self.subTest(text):
                self.fired.reset_mock()
                self.gate(text)
                self.assertEqual(self.fired.call_count, fires)
        self.fired.assert_not_called()

    def test_the_prune_launch_is_detached_with_no_output_and_a_failed_launch_changes_nothing(self):
        with mock.patch("plugin.hooks.start_gate.subprocess.Popen") as popen:
            self.assertTrue(self.real_fire("demo"))
        argv = popen.call_args.args[0]
        self.assertEqual(argv[1:], ["-m", "agent_tools", "tidy", "--prune", "--project", "demo", "--apply"])
        self.assertEqual(popen.call_args.kwargs["stdout"], subprocess.DEVNULL)
        with mock.patch("plugin.hooks.start_gate.subprocess.Popen", side_effect=OSError("no python")):
            self.assertFalse(self.real_fire("demo"))
        with mock.patch("plugin.hooks.start_gate.subprocess.Popen") as popen, mock.patch.dict(os.environ, {"LLMORCH_NO_AUTOPRUNE": "1"}):
            self.assertFalse(self.real_fire("demo"))
        popen.assert_not_called()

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

    def test_a_board_that_keeps_the_word_in_its_task_cell_passes_by_the_row_and_a_status_column_by_its_cell(self):
        task = "\n".join(["| Session | Model | Task |", "|---|---|---|", "| lane2 | Opus | cleared (owner); #362 branch |",
                          "| lane3 | Opus | not cleared yet |", "| lane4 | Opus | isn't cleared |",
                          "| lane5 | Opus | uncleared |", ""])
        self.configure()
        (self.state / "coordination.md").write_text(task, encoding="utf-8")
        for lane, code in (("lane2", 0), ("lane3", 2), ("lane4", 2), ("lane5", 2)):
            self.assertEqual(self.gate(f"You are {lane}.")[0], code, lane)
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state",
                        "board": {"status_column": "Status"}})
        self.board(("lane2", "cleared"), ("lane3", "cleared; waits"), ("lane4", "Cleared"))
        for lane, code in (("lane2", 0), ("lane3", 2), ("lane4", 0), ("lane9", 2)):
            self.assertEqual(self.gate(f"You are {lane}.")[0], code, lane)
        (self.state / "coordination.md").write_text(task, encoding="utf-8")
        code, err = self.gate("You are lane2.")
        self.assertEqual(code, 2)
        self.assertIn("no table column named 'Status'", err)

    def test_a_row_that_carries_the_slug_passes_a_start_naming_it_and_refuses_one_that_does_not(self):
        self.configure()
        self.board(("lane2", "cleared; next: fix-gate"), ("lane3", "CLEARED; Next: Fix-Gate"), ("lane4", "working on fix-gate"),
                   ("lane5", "not cleared; next: fix-gate"), ("lane6", "started: other-job"), ("lane7", "cleared"))
        for text, code in [
            ("You are lane2. Task: fix-gate in the hook", 0),
            ("You are lane2. Task: fix-gates", 2),
            ("You are lane2. Task: something else", 2),
            ("You are lane3. Task: fix-gate", 0),
            ("You are lane3. Task: other-job", 2),
            ("You are lane4. Task: fix-gate", 2),
            ("You are lane5. Task: fix-gate", 2),
            ("You are lane6. Task: fix-gate", 2),
            ("You are lane6. Task: other-job", 2),
            ("You are lane7. Task: anything", 0),
        ]:
            with self.subTest(text):
                self.assertEqual(self.gate(text)[0], code)
        code, err = self.gate("You are lane2. Task: something else")
        self.assertIn("'fix-gate'", err)
        self.assertIn("does not name it", err)

    def test_a_slug_in_a_row_without_a_status_column_is_read_the_same_way(self):
        task = "\n".join(["| Session | Model | Task |", "|---|---|---|", "| lane2 | Opus | cleared (owner); next: fix-gate |",
                          "| lane3 | Opus | started: fix-gate; #5 |", "| lane4 | Opus | not cleared; next: fix-gate |", ""])
        self.configure()
        (self.state / "coordination.md").write_text(task, encoding="utf-8")
        for text, code in [("You are lane2. fix-gate", 0), ("You are lane2. other", 2), ("You are lane3. fix-gate", 2),
                           ("You are lane3. other", 2), ("You are lane4. fix-gate", 2)]:
            with self.subTest(text):
                self.assertEqual(self.gate(text)[0], code)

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
        self.rules = deny_rules.load_rules(EXAMPLE_DENY)

    def denied(self, tool, **ti):
        return [r.id for r in deny_rules.hits(self.rules, {"tool_name": tool, "tool_input": ti})]

    def test_the_example_denies_these_commands(self):
        for command, rule in [
            ("git push --force origin feat/x", "force-push"),
            ("git push -f origin feat/x", "force-push"),
            ("git push -uf origin feat/x", "force-push"),
            ("git push -fu origin feat/x", "force-push"),
            ("git push --force-with-lease origin feat/x", "force-push"),
            ("git push origin +feat/x", "force-push"),
            ("git push origin feat/x\npush --force", "force-push"),
            ("git push origin main\npush --force", "force-push"),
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
            ("scripts/gate.sh | tail -5 && git push origin feat/x", "gate-into-push"),
            ("python -c \"print('a\\b')\"", "script-in-shell-string"),
            ("python - <<EOF\nprint(1)\nEOF", "script-in-shell-string"),
            ("sed -i s/a/b/ f.txt", "sed-in-place"),
            ("gh run watch 123", "watchers"),
            ("taskkill /F /IM app.exe", "kill-by-name"),
            ("pkill app", "kill-by-name"),
            ("git checkout -- f.txt", "restore-by-checkout"),
            ("git restore f.txt", "restore-by-checkout"),
            ("gh pr create --title t --body \"cost $5\"", "pr-body-inline"),
            ("gh.exe pr create --title t", "pr-body-inline"),
            ("git restore --staged --worktree f.txt", "restore-by-checkout"),
            ("gh pr checks 3 -w", "watchers"),
            ("git push --mirror origin", "push-main-or-tags"),
            ("git push --all origin", "push-main-or-tags"),
            ("git push --prune origin", "push-main-or-tags"),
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
            "gate.sh && git push origin feat/x", "set -o pipefail && gate.sh | tail -5 && git push origin feat/x", "a || b && git push origin feat/x", "python -c \"print(1)\"", "python tool.py --flag", "git checkout feat/x", "git restore --staged f.txt", "gh pr create --title t --body-file body.md", "sed -n 1,5p f.txt", "kill 1234",
        ]:
            with self.subTest(command):
                self.assertEqual(self.denied("Bash", command=command), [])

    def test_only_a_whole_plain_heredoc_or_inline_body_command_passes_in_every_shipped_set(self):
        sets = [self.rules, deny_rules.load_rules(ROOT / "profiles" / "havne" / "coordination-deny.json")]
        push, script, body = "force-push", "script-in-shell-string", "pr-body-inline"
        bad = "gh pr create --title t --body \"x $(cat f)\""
        for command, rule in [
            ("python - <<'EOF'\nprint(\"$HOME\\n\", 'it\\'s')\nx = r\"\\d\" + `\nEOF", None),
            ("python <<\"EOF\"\nprint('$x')\nEOF", None),
            ("cd x/y && python3 -I -u - <<'PY_1'\nprint(1)\n PY_1\nPY_1x\nPY_1", None),
            ("python - << 'EOF'\nprint(1)\nEOF", script),
            ("python - <<-'EOF'\n\tprint(1)\nEOF", script),
            ("python - <<\\EOF\nprint(1)\nEOF", script),
            ("python - <<EOF\nprint(1)\nEOF", script),
            ("python - <<'E-F'\nprint(1)\nE-F", script),
            ("python - <<E'O'F\nprint(1)\nEOF", script),
            ("python - <<< \"print($x)\"", script),
            ("python -c \"print('$x')\"", script),
            ("python -c \"print(1)\"", None),
            ("python - <<'EOF'\nprint(1)\nEOF\n", script),
            ("python - <<'EOF' # note\nprint(1)\nEOF", script),
            ("python - <<'EOF'\r\nprint(1)\r\nEOF", script),
            ("python - <<'EOF'\nprint(1)\nEOF\x00\ngit push --force origin x\nEOF", script),
            ("python - <<'EOF'\nprint(1)\nEOF\nEOF", script),
            ("python - <<'EOF'\nprint(1)\nEOF\ngit push --force origin x", [push, script]),
            ("bash <<'EOF'\ngit push --force origin x\nEOF", push),
            ("bash -c \"python - <<'EOF'\nprint('$(git push --force origin x)')\nEOF\"", [push, script]),
            ("eval \"python - <<'EOF'\nprint(1)\nEOF\"", script),
            ("bash <<'EOF'\npython - <<'X'\nprint(1)\nX\nEOF", script),
            (": `python - <<'EOF'\n`; git push --force origin x; : `\nEOF\n`", script),
            ("python - <<'EOF' `echo\ngit push --force origin x\n`\nEOF", script),
            ("python - <<'EOF' $(echo\ngit push --force origin x\n)\nEOF", script),
            ("python - <<'EOF'\rX\nprint(1)\nEOF\rX\ngit push --force origin x\nEOF", script),
            ("(true)#python - <<'EOF'\ngit push --force origin x\nEOF", script),
            ("python - <<\"E\\$OF\"\nprint(1)\nE$OF\ngit push --force origin x\nE\\$OF", [push, script]),
            ("gh pr create --title \"x\" --body \"plain words\"", None),
            ("gh pr create --title t --body=plain --base dev --draft", None),
            ("cd x && gh pr create --title t --body \"it's plain\"", None),
            ("env -u GH_TOKEN gh pr create --title t -b 'plain text'", None),
            ("gh pr create --title t \\\n  --body-file body.md", None),
            ("gh pr create --title t --body-file \\\n body.md", None),
            ("gh pr create --title t --body-file body.md", None),
            ("git commit -m \"gh pr create notes\" && gh pr create --title t --body-file b.md", None),
            ("gh pr create --title t", body),
            ("gh pr create --title t --body", body),
            ("gh pr create --title t -b 'plain text' 2>&1", body),
            ("gh pr create --title t \\\n  --body ok", body),
            ("gh pr create --title t --body \"costs $5\"", body),
            ("gh pr create --title t --body 'see `x`'", body),
            ("gh pr create --title t --body \"line one\nline two\"", body),
            ("gh pr create --title t --body \"line one\r\"", body),
            ("gh pr create --title t --body <(cat notes.md)", body),
            ("gh pr create --title t --body ok\\ `rm -rf build`", body),
            ("gh pr create --title t --body ok --body plain", body),
            ("gh pr create --title t --body ok -b 'see `x`'", body),
            ("gh pr create --title t --body z && gh pr create --title u", body),
            ("gh pr create --title t --body z; " + bad, body),
            (bad + "; gh pr create --title t --body z", body),
            ("gh pr create --title t --body z\n" + bad, body),
            ("echo pr create -b ok; " + bad, body),
            ("cat <<'EOF'\nit's\nEOF\n" + bad + " # it's\ngh pr create --title t --body z", body),
            ("cat <<'EOF'\nit's\nEOF\n" + bad + " # it's\necho gh pr create --title t --body z", body),
            (": $'\\'' '; gh pr create --title t --body z; : '; " + bad + " #'", body),
            ("(gh pr create --fill)# --body y", body),
            ("gh pr create --fill <<< --body=x", body),
            ("gh pr create --fill --title --body=x", body),
            (("PowerShell", "gh pr create --fill <# --body x #>"), body),
            (("PowerShell", "gh pr create --title t --body (Get-Content body.md -Raw)"), body),
            (("PowerShell", "gh pr create --title t --body (git push --force origin x)"), [push, body]),
            (("PowerShell", "gh pr create --title t --body \"plain words\""), None),
            (("PowerShell", "gh pr create --title --% --draft --body %GH_TOKEN%"), body),
            (("PowerShell", "gh pr create --title t --body --%"), body),
            (("PowerShell", "gh pr create --title '--%' --draft --body '%GH_TOKEN%'"), body),
            (("PowerShell", "gh pr create --title \"--%\" --draft --body '%GH_TOKEN%'"), body),
            (("PowerShell", "gh pr create --title --'%' --draft --body '%GH_TOKEN%'"), body),
            ("npm test | tee log \\\n  && git push origin dev", "gate-into-push"),
            ("set -o pipefail; npm test | tee log \\\n  && git push origin dev", None),
        ]:
            tool, command = command if isinstance(command, tuple) else ("Bash", command)
            for rules in sets:
                with self.subTest(command, tool=tool):
                    ids = [r.id for r in deny_rules.hits(rules, {"tool_name": tool, "tool_input": {"command": command}})]
                    self.assertEqual(ids, rule if isinstance(rule, list) else [rule] if rule else [])

    def test_each_shipped_unless_whole_answers_a_long_near_miss_at_once(self):
        tails = ("; git push --force origin x", " --body \"$(cat f)\"", "\nX", " x")
        heads = ["gh pr create --head ", "gh pr create --title ", "gh pr create --title t --body ",
                 "cd x && gh pr create --body z --label ", "python - <<'W'\n"]
        runs = ["a" * 200, "a-" * 100, "'a'" * 66, "a'b'" * 50, "\"a\"b" * 40, " --draft" * 25, "W\n" * 100]
        commands = [h + r + t for h in heads for r in runs for t in tails]
        child = ("import json, re, sys, time\n"
                 "pattern, commands = json.load(sys.stdin)\n"
                 "whole = re.compile(pattern, re.M)\n"
                 "slowest = 0.0\n"
                 "for c in commands:\n"
                 "    start = time.perf_counter()\n"
                 "    whole.fullmatch(c)\n"
                 "    slowest = max(slowest, time.perf_counter() - start)\n"
                 "print(slowest)\n")
        for path in (EXAMPLE_DENY, ROOT / "profiles" / "havne" / "coordination-deny.json"):
            for rule in (r for r in deny_rules.load_rules(path) if r.unless_whole is not None):
                with self.subTest(rule.id, path=path.name):
                    try:
                        done = subprocess.run([sys.executable, "-I", "-c", child], capture_output=True, text=True,
                                              input=json.dumps([rule.unless_whole.pattern, commands]), timeout=30)
                    except subprocess.TimeoutExpired:
                        self.fail(f"{rule.id}: unless_whole backtracks without end on a long near miss")
                    self.assertLess(float(done.stdout), 0.5, done.stderr)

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
                self.assertEqual(deny_rules.hits(self.rules, data), [])

    def test_unless_and_cwd_shape_a_rule(self):
        rules = deny_rules.Rule
        import re
        rule = rules("wsl", ("Bash",), re.compile("wsl"), "set the variable", unless=re.compile("NOPATH"),
                     cwd=re.compile("/work/"))
        base = {"tool_name": "Bash", "cwd": "C:\\work\\x"}
        self.assertEqual(deny_rules.hits([rule], {**base, "tool_input": {"command": "wsl ls"}}), [rule])
        self.assertEqual(deny_rules.hits([rule], {**base, "tool_input": {"command": "NOPATH=1 wsl ls"}}), [])
        joined = rule._replace(unless=re.compile("NOPATH=1 wsl"))
        self.assertEqual(deny_rules.hits([joined], {**base, "tool_input": {"command": "NOPATH=1 \\\nwsl ls"}}), [])
        self.assertEqual(deny_rules.hits([rule], {"tool_name": "Bash", "cwd": "/home", "tool_input": {"command": "wsl"}}), [])


class RestoreCleanPathsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        for args in (["init", "-q"], ["config", "user.email", "a@b"], ["config", "user.name", "n"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)
        for name in ("a.txt", "b.txt"):
            (self.repo / name).write_text("x\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=self.repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-qm", "c"], cwd=self.repo, check=True, capture_output=True)
        (self.repo / "b.txt").write_text("y\n", encoding="utf-8")
        self.other = self.repo / "other"
        self.other.mkdir()
        for args in (["init", "-q"], ["config", "user.email", "a@b"], ["config", "user.name", "n"]):
            subprocess.run(["git", *args], cwd=self.other, check=True, capture_output=True)
        for name in ("a.txt", "c.txt"):
            (self.other / name).write_text("x\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=self.other, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-qm", "c"], cwd=self.other, check=True, capture_output=True)
        (self.other / "a.txt").write_text("y\n", encoding="utf-8")
        root = Path(__file__).resolve().parent.parent
        files = [root / "profiles" / "havne" / "coordination-deny.json", root / "plugin" / "hooks" / "deny.example.json"]
        self.rule_sets = [deny_rules.load_rules(f) for f in files]

    def asks(self, command):
        data = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(self.repo)}
        return [bool(deny_rules.hits(rules, data)) for rules in self.rule_sets]

    def test_a_restore_asks_only_when_a_named_path_has_uncommitted_work(self):
        for command, asks in [
            ("git checkout origin/main -- a.txt", False),
            ("git checkout HEAD -- a.txt", False),
            ("git restore a.txt", False),
            ("git restore --source=HEAD~1 a.txt", False),
            ("git checkout HEAD -- b.txt", True),
            ("git restore b.txt", True),
            ("git restore .", True),
            ("git checkout HEAD -- a.txt b.txt", True),
            ("git restore a.txt && git restore b.txt", True),
            ("git restore 'a.txt", True),
            ("cd {other} && git checkout origin/main -- a.txt", True),
            ("cd {other} && git checkout origin/main -- c.txt", False),
            ("cd {other}; git --no-pager restore a.txt; git restore c.txt", True),
            ("cd {other} && cd .. && git restore a.txt", False),
            ("cd nope && git restore a.txt", True),
            ("cd && git restore a.txt", True),
            ("git -C {other} checkout HEAD -- a.txt; git restore a.txt", True),
            ("git --no-pager restore a.txt; git restore a.txt", False),
            ("git restore sub\\a.txt", True),
            ("git --git-dir={other}/.git --work-tree={other} checkout origin/main -- c.txt", True),
            ("git --git-dir {other}/.git restore c.txt", True),
            ("git --work-tree {other} restore c.txt", True),
            ("git --work-tree={other} checkout HEAD -- a.txt", True),
            ("git -C {other} checkout origin/main -- c.txt", False),
            ("git restore --staged b.txt", False),
            ("(cd {other} && git checkout HEAD -- a.txt)", True),
            ("{{ cd {other}; git restore a.txt; }}", True),
            ("if true; then cd {other}; git restore a.txt; fi", True),
            ("echo x && $(cd {other} && git restore a.txt)", True),
            ("GIT_DIR={other}/.git GIT_WORK_TREE={other} git restore a.txt", True),
            ("export GIT_WORK_TREE={other}; git restore a.txt", True),
            ("git -c core.worktree={other} restore a.txt", True),
            ("cd {other} & git restore b.txt", True),
            ("cd {other} | git restore b.txt", True),
            ("false && cd {other}; git restore b.txt", True),
            ("true || cd {other}; git restore b.txt", True),
            ("Set-Location {other}; git restore a.txt", True),
            ("git restore a.txt && bash -c 'git restore b.txt'", True),
            ("git --config-env=core.worktree=X restore a.txt", True),
            ("cd {other} && git restore c.txt 2>&1", False),
        ]:
            with self.subTest(command):
                self.assertEqual(self.asks(command.format(other=self.other.as_posix())), [asks] * len(self.rule_sets))


class RestoreCleanTrackedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.here, self.tree = base / "here", base / "tree"
        for repo in (self.here, self.tree):
            repo.mkdir()
            self.git(repo, "init", "-q", "-b", "main")
            self.git(repo, "config", "user.email", "a@b")
            self.git(repo, "config", "user.name", "n")
            for name in ("a.txt", "b.txt", "c.txt"):
                (repo / name).write_text("x\n", encoding="utf-8")
            self.git(repo, "add", ".")
            self.git(repo, "commit", "-qm", "c")
        root = Path(__file__).resolve().parent.parent
        files = [root / "profiles" / "havne" / "coordination-deny.json", root / "plugin" / "hooks" / "deny.example.json"]
        self.rule_sets = [deny_rules.load_rules(f) for f in files]

    @staticmethod
    def git(repo, *args, check=True):
        return subprocess.run(["git", *args], cwd=repo, check=check, capture_output=True, text=True)

    def asks(self, command, cwd=None, tool="Bash"):
        data = {"tool_name": tool, "tool_input": {"command": command}, "cwd": str(cwd or self.here)}
        got = [bool(deny_rules.hits(rules, data)) for rules in self.rule_sets]
        self.assertEqual(got[0], got[1], command)
        return got[0]

    def conflict(self, rebase):
        self.git(self.tree, "checkout", "-qb", "side")
        for name in ("a.txt", "b.txt"):
            (self.tree / name).write_text(f"side{int(rebase)}\n", encoding="utf-8")
        self.git(self.tree, "commit", "-qam", "side")
        self.git(self.tree, "checkout", "-q", "main")
        for name in ("a.txt", "b.txt"):
            (self.tree / name).write_text(f"main{int(rebase)}\n", encoding="utf-8")
        self.git(self.tree, "commit", "-qam", "main")
        if rebase:
            self.git(self.tree, "checkout", "-q", "side")
            self.git(self.tree, "rebase", "main", check=False)
        else:
            self.git(self.tree, "merge", "side", check=False)
        self.assertIn("UU", self.git(self.tree, "status", "--porcelain").stdout)

    def test_a_branch_checkout_in_another_tree_does_not_ask(self):
        tree = self.tree.as_posix()
        (self.here / "a.log").write_text("x\n", encoding="utf-8")
        for command in (f"cd {tree} && git checkout -q --detach HEAD && git log --oneline -1",
                        f"cd {tree} && git checkout -q main && git log --oneline -1"):
            with self.subTest(command):
                self.assertFalse(self.asks(command))
        (self.tree / "a.txt").write_text("y\n", encoding="utf-8")
        self.assertFalse(self.asks(f"cd {tree} && git checkout -q --detach HEAD"))

    def test_an_untracked_file_does_not_make_a_restore_ask(self):
        tree = self.tree.as_posix()
        (self.tree / "new.log").write_text("x\n", encoding="utf-8")
        (self.tree / "c.txt").unlink()
        self.git(self.tree, "checkout", "--", "c.txt")
        for command, asks in [(f"cd {tree} && git restore .", False),
                              (f"cd {tree} && git checkout HEAD -- .", False),
                              (f"cd {tree} && git restore new.log", False),
                              (f"cd {tree} && git checkout HEAD -- a.txt new.log", False)]:
            with self.subTest(command):
                self.assertEqual(self.asks(command), asks)
        (self.tree / "b.txt").write_text("y\n", encoding="utf-8")
        for command in (f"cd {tree} && git restore .", f"cd {tree} && git checkout HEAD -- b.txt new.log"):
            with self.subTest(command):
                self.assertTrue(self.asks(command))

    def test_a_checkout_in_a_tree_made_in_the_same_command_or_clean_does_not_ask_and_one_with_changes_does(self):
        here, tree, new = self.here.as_posix(), self.tree.as_posix(), (self.here.parent / "parent").as_posix()
        (self.here / "b.txt").write_text("y\n", encoding="utf-8")
        whole = f"git -C {tree} checkout -q --detach HEAD && git -C {tree} checkout HEAD -- a.txt"
        self.assertFalse(self.asks(whole))
        (self.tree / "c.txt").write_text("y\n", encoding="utf-8")
        for command, asks in [
            (f"git worktree add --detach {new} HEAD~0 && git -C {new} checkout HEAD -- b.txt", False),
            (f"git worktree add --detach {new} HEAD && cd {new} && git checkout HEAD -- b.txt", False),
            (f"git worktree add -b x {new} HEAD && cd {new}/sub && git restore --source=HEAD b.txt", False),
            (f"git -C {here} worktree add --detach {new} && git -C {new} log -1 && git -C {new} restore b.txt", False),
            (f"git worktree add --detach {new} HEAD && git -C {new} checkout -q --detach HEAD && git -C {new} checkout HEAD -- b.txt", False),
            (f"git worktree add --detach {new} HEAD; git -C {new} checkout HEAD -- b.txt", True),
            (f"git worktree add --detach {new} HEAD; cd {new}; git checkout HEAD -- b.txt", True),
            (f"git worktree add --detach {new} HEAD && cd {new}; git checkout HEAD -- b.txt", True),
            (f"git worktree add --detach {new} HEAD && cd {new} && git checkout HEAD -- a.txt\ngit restore b.txt", True),
            (f"git worktree add --detach {tree} HEAD && git -C {tree} checkout HEAD -- c.txt", True),
            (f"git worktree add --detach {new} HEAD && echo y > {new}/b.txt && git -C {new} checkout HEAD -- b.txt", True),
            (f"git worktree add --detach {new} HEAD && git -C {new} apply p.diff && git -C {new} restore b.txt", True),
            (f"git worktree add --detach {new} HEAD && git -C {new} show HEAD:a.txt > {new}/b.txt && git -C {new} restore b.txt", True),
            (whole, True),
            ("git checkout HEAD -- b.txt", True),
        ]:
            with self.subTest(command):
                self.assertEqual(self.asks(command), asks)

    def test_a_tree_named_by_a_variable_the_command_sets_is_followed_and_a_tree_with_changes_still_asks(self):
        here, tree, new = self.here.as_posix(), self.tree.as_posix(), (self.here.parent / "parent").as_posix()
        (self.here / "b.txt").write_text("y\n", encoding="utf-8")
        (self.tree / "c.txt").write_text("y\n", encoding="utf-8")
        add = f"git -C {here} worktree add -q --detach"
        for command, asks in [
            (f"W={new}; {add} $W HEAD && git -C $W checkout -q HEAD -- b.txt && echo done; echo x", False),
            (f'cd {here} && P={new} && git worktree add -q --detach "$P" HEAD && git -C "$P" checkout HEAD -- b.txt; ls', False),
            (f"cd {here} && W={new} && git worktree add --detach $W HEAD && cd ${{W}} && git checkout HEAD -- b.txt", False),
            (f'T={tree}; git -C "$T" checkout HEAD -- a.txt', False),
            (f"{add} {new} HEAD && git -C {new} checkout HEAD -- b.txt; echo done", False),
            (f'T={tree}; git -C "$T" checkout HEAD -- c.txt', True),
            (f"W={tree}; {add} {new} HEAD && git -C $W checkout HEAD -- c.txt", True),
            (f"W={new}; {add} $W HEAD; git -C $W checkout HEAD -- b.txt", True),
            (f'true && W={new}; {add} {new} HEAD && git -C "$W" checkout HEAD -- b.txt', True),
            (f"W={new} | true; {add} {new} HEAD && git -C $W checkout HEAD -- b.txt", True),
            (f"false || W={new}; {add} {new} HEAD && git -C $W checkout HEAD -- b.txt", True),
            (f"W={new}; read W; {add} {new} HEAD && git -C $W checkout HEAD -- b.txt", True),
            (f"W={new}; {add} $W HEAD && git -C '$W' checkout HEAD -- b.txt", True),
            (f"W={new}; true && W={tree}; {add} {new} HEAD && git -C $W checkout HEAD -- c.txt", True),
            (f"W={new}; {add} {new} HEAD && git -C $Wx checkout HEAD -- b.txt", True),
            (f"W=; {add} {new} HEAD && git -C \"$W\" checkout HEAD -- b.txt", True),
            (f"{add} {new} HEAD; git -C {new} checkout HEAD -- b.txt", True),
        ]:
            with self.subTest(command):
                self.assertEqual(self.asks(command), asks)

    def test_a_variable_the_shell_owns_or_a_powershell_line_is_not_followed_and_ifs_or_cdpath_set_asks(self):
        here, tree = self.here.as_posix(), self.tree.as_posix()
        (self.here / "a.txt").write_text("y\n", encoding="utf-8")
        (self.tree / "here").mkdir()
        for command, asks in [
            (f"T={tree}; git -C $T checkout HEAD -- a.txt", False),
            (f"PWD={tree}; cd {here}; git -C $PWD checkout HEAD -- a.txt", True),
            (f"PWD={tree}; git -C $PWD checkout HEAD -- a.txt", True),
            (f"OLDPWD={tree}; cd {here}; cd {tree}; git -C $OLDPWD checkout HEAD -- a.txt", True),
            (f"_={tree}; git -C {tree} status -s {here}; git -C $_ checkout HEAD -- a.txt", True),
            (f"RANDOM={tree}; git -C $RANDOM checkout HEAD -- a.txt", True),
            (f"CDPATH={tree}; git -C $CDPATH checkout HEAD -- a.txt", True),
            (f"IFS=,; F=b.txt,a.txt; git -C {tree} checkout HEAD -- $F", True),
            (f"IFS=,; git -C {tree} checkout HEAD -- b.txt", True),
            (f"CDPATH={self.here.parent.as_posix()}; cd here && git checkout HEAD -- a.txt", True),
            (f"CDPATH={self.here.parent.as_posix()}; cd ./here && git checkout HEAD -- ../a.txt", False),
        ]:
            with self.subTest(command):
                self.assertEqual(self.asks(command, cwd=self.tree), asks)
        self.assertFalse(self.asks("cd here && git checkout HEAD -- ../a.txt", cwd=self.tree))
        for command, asks in [(f"git -C {tree} checkout HEAD -- a.txt", False),
                              (f"T={tree}; git -C $T checkout HEAD -- a.txt", True),
                              (f"PWD={tree}; git -C $PWD checkout HEAD -- a.txt", True),
                              ("F=x; git checkout HEAD -- .$F", True)]:
            with self.subTest(command, tool="PowerShell"):
                self.assertEqual(self.asks(command, tool="PowerShell"), asks)
        with mock.patch.dict(os.environ, {"CDPATH": self.here.parent.as_posix()}):
            self.assertTrue(self.asks("cd here && git checkout HEAD -- a.txt", cwd=self.tree))

    def test_a_conflicted_path_in_a_merge_or_rebase_does_not_ask(self):
        for rebase in (False, True):
            with self.subTest(rebase=rebase):
                self.conflict(rebase)
                tree = self.tree.as_posix()
                for command in (f"cd {tree} && git checkout --ours -- a.txt b.txt", f"cd {tree} && git checkout --theirs -- a.txt",
                                f"cd {tree} && git restore --ours a.txt", f"cd {tree} && git restore --theirs b.txt",
                                f"cd {tree} && git restore -m a.txt"):
                    self.assertFalse(self.asks(command), command)
                (self.tree / "c.txt").write_text("y\n", encoding="utf-8")
                self.assertTrue(self.asks(f"cd {tree} && git checkout -- c.txt"))
                self.assertTrue(self.asks(f"cd {tree} && git checkout --ours -- a.txt c.txt"))
                self.git(self.tree, "rebase" if rebase else "merge", "--abort")
                self.git(self.tree, "checkout", "-q", "main")
                self.git(self.tree, "reset", "-q", "--hard")
                self.git(self.tree, "branch", "-qD", "side")


class HavneDenyFileTests(unittest.TestCase):
    ROOT = "/work/repo"
    WT = ROOT + CLIENT + "/worktrees/x"

    def setUp(self):
        self.rules = deny_rules.load_rules(Path(__file__).resolve().parent.parent / "profiles" / "havne"
                                              / "coordination-deny.json")

    def ids(self, tool, cwd=None, **ti):
        return [r.id for r in deny_rules.hits(self.rules, {"tool_name": tool, "tool_input": ti, "cwd": cwd or self.WT})]

    def test_the_havne_set_denies_what_its_own_hook_denied(self):
        for tool, ti, rule in [
            ("Bash", {"command": "bash scripts/verify.sh --build-only"}, "verify-and-ctest"),
            ("Bash", {"command": "./scripts/verify.sh"}, "verify-and-ctest"),
            ("Bash", {"command": "cd build && ctest -R Foo"}, "verify-and-ctest"),
            ("Bash", {"command": "ctest --test-dir build"}, "verify-and-ctest"),
            ("Bash", {"command": "ctest -N && ctest -R Foo"}, "verify-and-ctest"),
            ("Bash", {"command": "ctest -R Foo -N; ./scripts/verify.sh"}, "verify-and-ctest"),
            ("Bash", {"command": "cd x; wsl.exe -d Ubuntu -- ls /mnt/e/x"}, "wsl-mnt-paths"),
            ("Bash", {"command": "git push --force origin feat/x"}, "force-push"),
            ("Bash", {"command": "git push -f origin feat/x"}, "force-push"),
            ("Bash", {"command": "git push origin +feat/x"}, "force-push"),
            ("Bash", {"command": "git push origin main"}, "push-main-or-tags"),
            ("Bash", {"command": "git push --tags"}, "push-main-or-tags"),
            ("Bash", {"command": "git push origin --delete main"}, "push-main-or-tags"),
            ("Bash", {"command": "git push origin :main"}, "push-main-or-tags"),
            ("Bash", {"command": "git push origin HEAD:refs/heads/main"}, "push-main-or-tags"),
            ("Bash", {"command": "git push origin dispatch/x"}, "push-dispatch-branch"),
            ("Bash", {"command": "git push origin HEAD:dispatch/x"}, "push-dispatch-branch"),
            ("Bash", {"command": "git push origin HEAD:refs/heads/dispatch/x"}, "push-dispatch-branch"),
            ("Bash", {"command": "git push origin refs/heads/dispatch/x"}, "push-dispatch-branch"),
            ("Bash", {"command": "git push -u origin dispatch/x"}, "push-dispatch-branch"),
            ("Bash", {"command": "git push origin --delete dispatch/x"}, "push-dispatch-branch"),
            ("Bash", {"command": "git push origin :dispatch/x"}, "push-dispatch-branch"),
            ("Bash", {"command": "git commit --no-verify -m x"}, "no-verify"),
            ("PowerShell", {"command": "Stop-Process -Name havne -Force"}, "stop-havne-by-name"),
            ("PowerShell", {"command": "taskkill /IM havne.exe /F"}, "stop-havne-by-name"),
            ("Bash", {"command": "sed -i 's/a/b/' core/x.cpp"}, "sed-in-place"),
            ("Bash", {"command": "wsl.exe -d Ubuntu -- ls /mnt/e/x"}, "wsl-mnt-paths"),
            ("Edit", {"file_path": "/work/repo/core/src/dtc_titles_table.h"}, "generated-files"),
            ("Write", {"file_path": "/work/repo/python/havne/_ecuio.py"}, "generated-files"),
            ("Write", {"file_path": "/work/repo/app/icons/a.ico"}, "generated-files"),
            ("Bash", {"command": "gh run watch 123 --exit-status"}, "watchers"),
            ("Bash", {"command": "gh pr checks 5 --watch"}, "watchers"),
            ("Bash", {"command": "watch -n 30 gh pr view 5"}, "watchers"),
            ("Edit", {"file_path": "/work/repo" + CLIENT + "/rules/core.md"}, "rules-folder-from-a-worktree"),
            ("Bash", {"command": "gh pr merge 5 --auto --merge"}, "arm-auto-merge"),
            ("Bash", {"command": "git restore --staged --worktree b.txt"}, "restore-by-checkout"),
            ("Bash", {"command": "git restore -S -W b.txt"}, "restore-by-checkout"),
            ("PowerShell", {"command": "Get-Process havne | Stop-Process"}, "stop-havne-by-name"),
            ("PowerShell", {"command": "(Get-Process -Name havne).Kill()"}, "stop-havne-by-name"),
            ("Bash", {"command": "kill $(pgrep havne)"}, "stop-havne-by-name"),
            ("Bash", {"command": "pgrep -f havne | xargs kill -9"}, "stop-havne-by-name"),
            ("Bash", {"command": "gh.exe pr merge 3 --auto"}, "arm-auto-merge"),
            ("Bash", {"command": "timeout 600 ctest -j4"}, "verify-and-ctest"),
            ("Bash", {"command": "env ctest"}, "verify-and-ctest"),
            ("Bash", {"command": "CTEST_OUTPUT_ON_FAILURE=1 nice -n 5 ctest -R Foo"}, "verify-and-ctest"),
            ("Bash", {"command": "bash -x scripts/verify.sh"}, "verify-and-ctest"),
            ("Bash", {"command": "time ./scripts/verify.sh"}, "verify-and-ctest"),
            ("Bash", {"command": "bash scripts\\verify.sh"}, "verify-and-ctest"),
            ("Bash", {"command": "gh pr checks 3 -w"}, "watchers"),
            ("Bash", {"command": "git push --mirror origin"}, "push-main-or-tags"),
            ("Bash", {"command": "git push --all origin"}, "push-main-or-tags"),
            ("Bash", {"command": "git push --prune origin"}, "push-main-or-tags"),
            ("Bash", {"command": '"C:/Program Files/GitHub CLI/gh.exe" pr merge 5 --auto'}, "arm-auto-merge"),
            ("Bash", {"command": "gh -R o/r pr merge 5 --auto"}, "arm-auto-merge"),
            ("Bash", {"command": "sudo ctest"}, "verify-and-ctest"),
            ("Bash", {"command": "ls | xargs ctest"}, "verify-and-ctest"),
            ("Bash", {"command": "{ ctest; }"}, "verify-and-ctest"),
            ("Bash", {"command": "if true; then ctest; fi"}, "verify-and-ctest"),
            ("Bash", {"command": "timeout -s KILL 5 ctest"}, "verify-and-ctest"),
            ("Bash", {"command": 'FOO="a b" bash scripts/verify.sh'}, "verify-and-ctest"),
            ("Bash", {"command": "zsh scripts/verify.sh"}, "verify-and-ctest"),
            ("Bash", {"command": "wsl bash scripts/verify.sh"}, "verify-and-ctest"),
            ("Bash", {"command": "cmd /c verify.sh"}, "verify-and-ctest"),
            ("PowerShell", {"command": "Start-Process ctest"}, "verify-and-ctest"),
            ("PowerShell", {"command": "Get-Process havne | kill"}, "stop-havne-by-name"),
            ("PowerShell", {"command": "spps -n havne"}, "stop-havne-by-name"),
        ]:
            with self.subTest(tool=tool, **ti):
                self.assertIn(rule, self.ids(tool, **ti))

    def test_the_havne_set_allows_what_its_own_hook_allowed(self):
        for tool, ti in [
            ("Bash", {"command": "bash scripts/verify-turn.sh --tests-only -R '^BridgeTest[.]'"}),
            ("Bash", {"command": "git push origin feat/x"}), ("Bash", {"command": "git push origin fix/main"}),
            ("Bash", {"command": "git push origin HEAD:fix/main"}), ("Bash", {"command": "cat scripts/verify.sh"}),
            ("Bash", {"command": "ctest --help"}), ("Bash", {"command": "ctest -N"}),
            ("Bash", {"command": "cd build && ctest --test-dir build --show-only"}),
            ("Bash", {"command": "ctest --show-only=json-v1 -R Foo"}), ("Bash", {"command": "bash scripts/verify.sh --help"}),
            ("Bash", {"command": "grep -r /mnt/e notes; wsl.exe -- ls"}), ("Bash", {"command": "ls /mnt/e && wsl.exe --list"}),
            ("Bash", {"command": "git push origin dev"}), ("Bash", {"command": "git push origin not-dispatch/x"}),
            ("Bash", {"command": "git push origin HEAD:not-dispatch/x"}), ("Bash", {"command": "git fetch origin dispatch/x"}),
            ("Bash", {"command": "git log origin/dispatch/x"}),
            ("Bash", {"command": "grep -n tests scripts/verify.sh"}),
            ("Bash", {"command": "git push -u origin chore/v091-e-hooks"}), ("Bash", {"command": "git log --oneline"}),
            ("PowerShell", {"command": "Stop-Process -Id 1234"}), ("PowerShell", {"command": "Get-Process havne-cli"}),
            ("Bash", {"command": "sed -n '1,5p' x"}),
            ("Bash", {"command": "MSYS_NO_PATHCONV=1 wsl.exe -- ls /mnt/e"}),
            ("Edit", {"file_path": "/work/repo/core/src/dtc_titles.cpp"}),
            ("Bash", {"command": "grep -n watch notes.md"}), ("Bash", {"command": "gh run view 123 --log-failed"}),
            ("Bash", {"command": "GH_TOKEN=$LLMORC_GH_TOKEN gh pr merge 5 --auto --merge"}),
            ("Bash", {"command": "git restore --staged b.txt"}), ("Bash", {"command": "pgrep -f havne"}),
            ("PowerShell", {"command": "Get-Process havne | Select-Object Id"}), ("Bash", {"command": ".\\verify.sh --help"}),
            ("Bash", {"command": "timeout 600 ctest --help"}), ("Bash", {"command": "gh pr checks 3"}),
            ("Bash", {"command": "git push origin feat/all"}),
        ]:
            with self.subTest(tool=tool, **ti):
                self.assertEqual(self.ids(tool, **ti), [])

    def test_a_people_only_rule_skips_a_dispatcher_job_session(self):
        push = {"command": "git push origin HEAD:refs/heads/dispatch/x"}
        with mock.patch.dict(os.environ, {"LLMORCH_JOB_DENY_FILE": ""}):
            self.assertEqual(self.ids("Bash", **push), ["push-dispatch-branch"])
        with mock.patch.dict(os.environ, {"LLMORCH_JOB_DENY_FILE": "job-deny.json"}):
            self.assertEqual(self.ids("Bash", **push), [])
            self.assertEqual(self.ids("Bash", command="git push origin main"), ["push-main-or-tags"])

    def test_the_rules_folder_is_closed_to_a_lane_and_open_to_the_main_checkout(self):
        rules = {"file_path": "/work/repo" + CLIENT + "/rules/core.md"}
        self.assertEqual(self.ids("Edit", **rules), ["rules-folder-from-a-worktree"])
        self.assertEqual(self.ids("Edit", cwd="/work/repo", **rules), [])
        self.assertEqual(self.ids("Edit", cwd="/work/repo", file_path=self.WT + CLIENT + "/rules/core.md"),
                         ["rules-folder-in-a-worktree-path"])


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
            ("a bad unless_whole", {"rules": [{**good, "unless_whole": "("}]}, "unless_whole is not a regular expression"),
            ("ask as text", {"rules": [{**good, "ask": "yes"}]}, "people_only and live_branch take true or false"),
            ("people_only as text", {"rules": [{**good, "people_only": "yes"}]}, "people_only and live_branch take true or false"),
        ]
        for label, body, fragment in cases:
            with self.subTest(label):
                path = self.tmp / "deny.json" if body is None else self.write(body)
                with self.assertRaises(deny_rules.DenyFileError) as cm:
                    deny_rules.load_rules(path)
                self.assertIn(fragment, str(cm.exception))
                self.assertIn("deny.json", str(cm.exception))

    def call(self, tool, **ti):
        return run_hook(deny_rules, self.argv(), {"tool_name": tool, "tool_input": ti})

    def test_the_hook_denies_with_the_rules_messages_and_exits_zero_otherwise(self):
        self.write(json.loads(EXAMPLE_DENY.read_text(encoding="utf-8")))
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "deny_file": "deny.json"})
        code, _, err = self.call("Bash", command="git push --force origin x")
        self.assertEqual((code, err), (2, "denied: no force push; rebase or merge instead\n"))
        self.assertEqual(self.call("Bash", command="git push origin x")[0], 0)
        self.assertEqual(self.call("Read", file_path="x")[0], 0)
        code, out, _ = self.call("Edit", file_path="/a/generated/x")
        self.assertEqual(code, 2)

    def test_the_gate_and_script_rules_refuse_in_every_shipped_set(self):
        self.write(json.loads(EXAMPLE_DENY.read_text(encoding="utf-8")))
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "deny_file": "deny.json"})
        for command in ("gate.sh | tail -3 && git push origin feat/x", "python - <<EOF\nprint(1)\nEOF"):
            self.assertEqual(self.call("Bash", command=command)[0], 2)

    def test_an_ask_rule_refuses_at_once_with_its_message_and_prompts_no_one(self):
        for extra in ({"ask": True}, {"ask": True, "unless_clean": True}, {"unless_clean": True}, {}):
            self.write({"rules": [{"id": "a", "tools": ["shell"], "match": "rm", "message": "keep a copy first", **extra},
                                  {"id": "b", "tools": ["shell"], "match": "rm -rf", "message": "never"}]})
            self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "deny_file": "deny.json"},
                           notify={"inbox_file": str(self.tmp / "box.json")})
            with self.subTest(extra), mock.patch("tasks.pipe_inbox.send_texts", return_value="") as send:
                self.assertEqual(self.call("Bash", command="rm x"), (2, "", "denied: keep a copy first\n"))
                self.assertEqual(self.call("Bash", command="rm -rf x"), (2, "", "denied: keep a copy first; never\n"))
                self.assertEqual(send.call_count, 0)

    def test_no_hook_leaves_a_call_waiting_on_a_person(self):
        hooks = ROOT / "plugin" / "hooks"
        asking = [p.name for p in sorted(hooks.glob("*.py")) if '"ask"' in p.read_text(encoding="utf-8")
                  and "permissionDecision" in p.read_text(encoding="utf-8")]
        self.assertEqual(asking, [], "a hook refuses with exit 2 and names the safe way; it never prints an ask decision")

    def test_a_dispatcher_jobs_extra_rules_hold_with_or_without_the_projects_own(self):
        job = self.tmp / "job-deny.json"
        job.write_text(json.dumps({"rules": [{"id": "hw", "tools": ["shell"], "match": "j2534://", "message": "no real hardware"}]}),
                       encoding="utf-8")
        self.configure()
        with mock.patch.dict(os.environ, {"LLMORCH_JOB_DENY_FILE": str(job)}):
            self.assertEqual(self.call("Bash", command="run j2534://dev")[2], "denied: no real hardware" + chr(10))
            self.assertEqual(self.call("Bash", command="run mock://dev")[0], 0)
            job.write_text("{", encoding="utf-8")
            self.assertEqual(self.call("Bash", command="make")[0], 2)
        self.assertEqual(self.call("Bash", command="run j2534://dev")[0], 0)

    def test_a_project_without_a_deny_file_denies_nothing(self):
        self.configure()
        self.assertEqual(self.call("Bash", command="git push --force")[0], 0)

    def test_a_broken_config_denies_every_call_except_an_edit_of_the_config_files(self):
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "deny_file": "deny.json"})
        code, _, err = self.call("Bash", command="make")
        self.assertEqual(code, 2)
        self.assertIn("cannot read its rules", err)
        self.assertIn("copy plugin/hooks/deny.example.json", err)
        self.assertEqual(self.call("Edit", file_path=str(self.tmp / "deny.json"))[0], 0)
        self.assertEqual(self.call("Edit", file_path=str(self.projects))[0], 0)
        self.assertEqual(self.call("Edit", file_path=str(self.tmp / "other.py"))[0], 2)
        self.assertEqual(self.call("Bash", command=f"echo x > {self.tmp / 'deny.json'}")[0], 2)
        self.assertEqual(self.call("Read", file_path="x")[0], 0)


class LastGoodTests(CoordCase):
    """A projects.json that stops loading falls back to the deny file of the last one that loaded, for deny rules alone."""

    COORD = {"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "deny_file": "deny.json"}
    RULE = {"id": "a", "tools": ["shell"], "match": "git push --force", "message": "no force push"}

    def write(self, body):
        path = self.tmp / "deny.json"
        path.write_text(json.dumps(body), encoding="utf-8")
        return path

    def call(self, tool, **ti):
        return run_hook(deny_rules, self.argv(), {"tool_name": tool, "tool_input": ti})

    def record(self):
        return last_good.path_for(argparse.Namespace(project="demo", projects_file=self.projects))

    def loaded(self):
        self.write({"rules": [self.RULE]})
        self.configure(self.COORD)
        self.assertEqual(self.call("Bash", command="make")[0], 0)

    def break_config(self, how="key"):
        if how == "key":
            self.configure({**self.COORD, "key_only_a_later_code_knows": 1})
        else:
            self.projects.write_text("{", encoding="utf-8")

    def test_a_config_that_no_longer_loads_keeps_the_last_deny_rules_and_says_so(self):
        for how in ("key", "syntax"):
            with self.subTest(how):
                self.loaded()
                self.break_config(how)
                code, _, err = self.call("Bash", command="git push --force origin x")
                self.assertEqual(code, 2)
                self.assertIn("no force push", err)
                self.assertIn("last config that loaded", err)
                code, out, _ = self.call("Bash", command="make")
                self.assertEqual(code, 0)
                self.assertIn("last config that loaded", json.loads(out)["hookSpecificOutput"]["additionalContext"])

    def test_the_fallback_reads_the_deny_file_as_it_is_now_so_a_tightened_rule_holds(self):
        self.loaded()
        self.write({"rules": [self.RULE, {"id": "b", "tools": ["shell"], "match": "make", "message": "no make"}]})
        self.break_config()
        self.assertEqual(self.call("Bash", command="make")[0], 2)

    def test_a_config_that_named_no_deny_file_falls_back_to_no_rules_and_the_one_the_broken_config_names_holds(self):
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state"})
        self.assertEqual(self.call("Bash", command="make")[0], 0)
        self.write({"rules": [self.RULE]})
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "later_key": 1})
        self.assertEqual(self.call("Bash", command="git push --force")[0], 0)
        self.break_config()
        self.assertEqual(self.call("Bash", command="git push --force")[0], 2)

    def test_the_fallback_applies_the_rules_of_both_the_recorded_and_the_named_deny_file(self):
        self.loaded()
        (self.tmp / "deny2.json").write_text(json.dumps({"rules": [{"id": "b", "tools": ["shell"], "match": "rm -rf",
                                                                    "message": "no rm -rf"}]}), encoding="utf-8")
        self.configure({**self.COORD, "deny_file": "deny2.json", "later_key": 1})
        for command, message in (("rm -rf build", "no rm -rf"), ("git push --force origin x", "no force push")):
            with self.subTest(command):
                code, _, err = self.call("Bash", command=command)
                self.assertEqual(code, 2)
                self.assertIn(message, err)
                self.assertIn("last config that loaded", err)
        self.assertEqual(self.call("Bash", command="make")[0], 0)

    def test_a_deny_file_renamed_in_the_edit_that_broke_the_config_refuses_until_the_config_loads_naming_it(self):
        self.loaded()
        os.replace(self.tmp / "deny.json", self.tmp / "deny-new.json")
        self.configure({**self.COORD, "deny_file": "deny-new.json", "later_key": 1})
        code, _, err = self.call("Bash", command="make")
        self.assertEqual(code, 2)
        self.assertIn("cannot read its rules", err)
        self.assertIn("projects.json does not load", err)
        self.assertIn("so restore or fix it", err)
        self.assertEqual(self.call("Bash", command="git status")[0], 0)
        self.assertEqual(self.call("Edit", file_path=str(self.projects))[0], 0)
        self.assertEqual(self.call("Write", file_path=str(self.tmp / "deny.json"))[0], 0)
        self.configure({**self.COORD, "deny_file": "deny-new.json"})
        self.assertEqual(self.call("Bash", command="make")[0], 0)
        self.assertEqual(self.call("Bash", command="git push --force origin x")[0], 2)

    def test_without_a_record_or_a_named_deny_file_a_broken_config_still_refuses_naming_projects_json(self):
        self.write({"rules": [self.RULE]})
        self.break_config("syntax")
        code, _, err = self.call("Bash", command="make")
        self.assertEqual(code, 2)
        self.assertIn("cannot read its rules", err)
        self.assertIn("projects.json does not load", err)
        self.assertIn("config-check", err)
        self.break_config()
        self.assertEqual(self.call("Bash", command="git push --force origin x")[0], 2)
        self.assertEqual(self.call("Bash", command="make")[0], 0)
        self.loaded()
        record = self.record()
        for body in ("{", json.dumps({"project": "other", "deny_file": None}), json.dumps({"project": "demo"}),
                     json.dumps({"project": "demo", "deny_file": 7})):
            with self.subTest(body):
                record.write_text(body, encoding="utf-8")
                self.break_config("syntax")
                self.assertEqual(self.call("Bash", command="make")[0], 2)

    def test_a_record_or_project_name_the_disk_rejects_never_crashes_the_hook(self):
        self.loaded()
        record = self.record()
        record.write_bytes(b"\xff")
        self.break_config("syntax")
        self.assertEqual(self.call("Bash", command="make")[0], 2)
        record.write_bytes(b"\xff")
        self.configure(self.COORD)
        self.assertEqual(self.call("Bash", command="git push --force origin x")[0], 2)
        self.assertEqual(self.call("Bash", command="make")[0], 0)
        self.assertIn(b"deny.json", record.read_bytes())
        for name in ("a/b", "a\\b", "a:b"):
            with self.subTest(name):
                self.projects.write_text(json.dumps({"projects": {name: {"root": ".", "coordination": self.COORD}}}),
                                         encoding="utf-8")
                argv = ["--project", name, "--projects-file", str(self.projects)]
                data = {"tool_name": "Bash", "tool_input": {"command": "git push --force origin x"}}
                self.assertEqual(run_hook(deny_rules, argv, data)[0], 2)
                self.assertEqual(run_hook(deny_rules, argv, {**data, "tool_input": {"command": "make"}})[0], 0)

    def test_a_record_that_cannot_be_replaced_leaves_no_scratch_file(self):
        with mock.patch("os.replace", side_effect=PermissionError("held")):
            self.loaded()
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir() if p.name.endswith(".tmp")), [])

    def test_an_unexpected_error_in_the_hook_refuses_the_call_with_the_error(self):
        self.loaded()
        with mock.patch.object(deny_rules, "hits", side_effect=RuntimeError("boom")):
            code, _, err = self.call("Bash", command="make")
        self.assertEqual(code, 2)
        self.assertIn("boom", err)

    def test_a_broken_deny_file_still_refuses_under_the_fallback_and_its_edit_goes_through(self):
        self.loaded()
        self.break_config()
        (self.tmp / "deny.json").write_text("{", encoding="utf-8")
        self.assertEqual(self.call("Bash", command="make")[0], 2)
        self.assertEqual(self.call("Edit", file_path=str(self.tmp / "deny.json"))[0], 0)

    def test_the_fallback_gives_the_config_files_no_exemption_from_the_deny_rules(self):
        self.write({"rules": [{"id": "e", "tools": ["edit"], "match": "projects[.]json", "message": "owner edits it"}]})
        self.configure(self.COORD)
        self.assertEqual(self.call("Edit", file_path=str(self.projects))[0], 2)
        self.break_config()
        self.assertEqual(self.call("Edit", file_path=str(self.projects))[0], 2)

    def test_a_job_deny_file_holds_under_the_fallback(self):
        self.loaded()
        self.break_config()
        job = self.tmp / "job-deny.json"
        job.write_text(json.dumps({"rules": [{"id": "hw", "tools": ["shell"], "match": "j2534://", "message": "no hardware"}]}),
                       encoding="utf-8")
        with mock.patch.dict(os.environ, {"LLMORCH_JOB_DENY_FILE": str(job)}):
            self.assertEqual(self.call("Bash", command="run j2534://dev")[0], 2)

    def test_the_record_is_rewritten_only_when_it_changes(self):
        self.loaded()
        record = self.record()
        first = record.stat().st_mtime_ns
        self.assertEqual(self.call("Bash", command="make")[0], 0)
        self.assertEqual(record.stat().st_mtime_ns, first)
        self.assertEqual(json.loads(record.read_text(encoding="utf-8"))["deny_file"], str((self.tmp / "deny.json").resolve()))


class ScriptTests(CoordCase):

    def test_a_hook_runs_as_a_script_from_another_directory(self):
        self.configure()
        self.board(("lane2", "cleared"))
        script = ROOT / "plugin" / "hooks" / "start_gate.py"
        for text, code in (("You are lane2.", 0), ("You are lane3.", 2)):
            done = subprocess.run([sys.executable, str(script), *self.argv()], input=json.dumps(send(text)),
                                  capture_output=True, text=True, cwd=self.tmp, env={**os.environ, "PYTHONPATH": "", "LLMORCH_NO_AUTOPRUNE": "1"})
            self.assertEqual(done.returncode, code, done.stderr)


if __name__ == "__main__":
    unittest.main()
