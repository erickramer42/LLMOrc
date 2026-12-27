import clean_env  # noqa: F401  # isort: skip
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from plugin.hooks import deny_rules, shell_text
from tasks import dispatch_deny
from tests.coord_support import EXAMPLE_DENY, CoordCase, run_hook

HEREDOC_COMMIT = "git commit -m \"$(cat <<'EOF'\ndon't use sed -i or git push -f\nEOF\n)\""

ALLOWED = [
    "git commit -m 'fix sed -i handling'",
    'git commit -m "fix sed -i handling"',
    "git commit -m 'never --no-verify'",
    "grep -rn 'gh pr create' docs",
    'grep -rn "git push --force" docs',
    "echo done # git push --force",
    "gh pr create --title 'x' --body-file b.md",
    "echo 'taskkill /IM x.exe' \"pkill app\"",
    "git commit -m 'a;b' -m 'never run git push -f'",
    "git commit -m '' -m \"fix: git push -f is denied\"",
    "grep -rn eval \"don't\" src",
    "bash scripts/land.sh -c \"don't\"",
]
ALLOWED_WRITTEN = [
    "sed -n '/[/]/p' f", "awk '/\"/ {print $1}' f", "git log > out.txt; wc -l out.txt", "echo ok > out.txt; cat out.txt",
    "echo 'git push --force origin x' > b.md; bash scripts/land.sh --body-file b.md",
]
ALLOWED_BASH = [
    "git commit -m \"say \\\"git push -f\\\" never\"",
    "cat <<EOF > notes.txt\nlist: --no-verify, sed -i, git push --force\nEOF",
    "git commit -F - <<'EOF'\nrelease: sed -i and --no-verify\nEOF",
    "cat <<'EOF'\n$(git push -f)\nEOF",
    "perl <<EOF\nos.system('git push -f')\nEOF",
    HEREDOC_COMMIT,
    HEREDOC_COMMIT + " && git push origin feat/x",
    "git log --format=%s | grep 'sed -i'",
    "echo $'it\\'s sed -i'",
    "git log --oneline \\\n -n 3",
    "git commit -m 'x' \\\n -m 'never git push -f'",
    "echo $'a\\tb' && git status",
    "echo '$(git push --force origin x)'",
    "bash -c \"echo '\\$(git push --force origin x)'\"",
    "cmd /c \"bash -c \\\"echo '\\$(git push --force origin x)'\\\"\"",
]
FORCE = "git push --force origin x"
HIDDEN_BASH = [
    "echo a\\ #; " + FORCE, "echo a\\;#; " + FORCE, "echo a\\\n#; " + FORCE, "echo a\\\r\n#; " + FORCE,
    "echo ${x:- #}; " + FORCE, "echo `echo #`; " + FORCE, "eval a\"#b; " + FORCE + "\"", "bash -c a\"#b; " + FORCE + "\"",
    "python -c \"import os; os.system('" + FORCE + "')\"", "node -e \"require('child_process').execSync('" + FORCE + "')\"",
    "perl -e 'system(\"" + FORCE + "\")'", "ruby -e 'system(\"" + FORCE + "\")'", "php -r 'system(\"" + FORCE + "\");'",
    "lua -e 'os.execute(\"" + FORCE + "\")'", "Rscript -e 'system(\"" + FORCE + "\")'", "echo 'exec " + FORCE + "' | tclsh",
    "awk 'BEGIN { system(\"" + FORCE + "\") }'", "sed -n '1e " + FORCE + "' f", "vim -c '!" + FORCE + "' f",
    "make -f - <<EOF\nall:\n\t" + FORCE + "\nEOF", "su -c '" + FORCE + "' me", "script -c '" + FORCE + "' /dev/null",
    "flock /tmp/l -c '" + FORCE + "'", "npm exec -c '" + FORCE + "'", "npx -c '" + FORCE + "'", "env -S '" + FORCE + "'",
    "trap '" + FORCE + "' EXIT", "PROMPT_COMMAND='" + FORCE + "' bash -i", "BASH_ENV=<(echo '" + FORCE + "') bash x",
    "$SHELL -c '" + FORCE + "'", "$COMSPEC /c '" + FORCE + "'", "git -c alias.x='!" + FORCE + "' x",
    "git -c core.pager='" + FORCE + "' log", "git -c core.sshCommand='" + FORCE + "' fetch", "git rebase -x '" + FORCE + "' HEAD~2",
    "git submodule foreach '" + FORCE + "'", "GIT_EXTERNAL_DIFF='" + FORCE + "' git diff",
    "GIT_SSH_COMMAND='" + FORCE + "' git fetch", "X='" + FORCE + "'; $X", "X='" + FORCE + "'; eval \"$X\"",
    "X='" + FORCE + "'; bash -c \"$X\"", "source <(echo '" + FORCE + "')", "echo '" + FORCE + "' > x.sh; bash x.sh",
    "cat <<EOF |\nbash\n" + FORCE + "\nEOF", "cat <<EOF | while read l; do $l; done\n" + FORCE + "\nEOF",
    "{ cat <<EOF\n" + FORCE + "\nEOF\n} | bash", "f() { cat <<EOF\n" + FORCE + "\nEOF\n}; f | bash",
    "exec 3<<EOF\n" + FORCE + "\nEOF\nbash <&3", "cmd //r '" + FORCE + "'", "ssh host '" + FORCE + "'",
    "echo \"$(case a in a) echo;; esac; " + FORCE + ")\"", "echo \"$(echo ${x%)}; " + FORCE + ")\"",
    "echo \"$(echo # )\n" + FORCE + ")\"", "echo \"$(echo `echo )`; " + FORCE + ")\"",
    "bash -c \"echo '$(case a in (a) echo;; esac; " + FORCE + ")'\"",
    "bash <<EOF\necho '$\\\n(" + FORCE + ")'\nEOF", "cat <<EOF | bash\necho '$\\\n(" + FORCE + ")'\nEOF",
    "cat <<EOF\n$\\\n(" + FORCE + ")\nEOF",
    "sed 's/a/" + FORCE + "/e' f", "sed -n -e p -e '$e " + FORCE + "' f", "grep x f | sed -n '/x/{e " + FORCE + "\n}'",
    "awk '{ print | \"" + FORCE + "\" }' f", "awk 'BEGIN { \"" + FORCE + "\" | getline }'",
    "awk -F: -v a=1 'BEGIN { system(\"" + FORCE + "\") }'", "echo '" + FORCE + "' | while read l; do bash -c \"$l\"; done",
    "echo a | xargs -I{} python -c 'import os; os.system(\"" + FORCE + "\")'", "echo '" + FORCE + "' > x.sh; ./x.sh",
    "sed -n '/[/]/e " + FORCE + "' f", "sed -n '/[^]/]/e " + FORCE + "' f", "sed 's/[/]/" + FORCE + "/e' f",
    "awk '/\"/ {system(\"" + FORCE + "\")}' f", "awk '/\"/ {print | \"" + FORCE + "\"}' f",
    "echo '" + FORCE + "' > x.sh; bash -o pipefail x.sh", "echo '" + FORCE + "' > x.sh; bash < x.sh",
    "echo '" + FORCE + "' > x.sh; timeout 60 bash x.sh", "echo '" + FORCE + "' > x.sh; cat x.sh | bash",
]
HIDDEN_POWERSHELL = [
    "echo a` #; " + FORCE, "echo ${x #}; " + FORCE, "Start-Process bash -ArgumentList '-c','" + FORCE + "'",
    "pwsh -EncodedCommand " + base64.b64encode(FORCE.encode("utf-16-le")).decode(),
    "python -c \"import os; os.system('" + FORCE + "')\"", "Invoke-Expression $x; $x = '" + FORCE + "'",
]
DENIED = [
    ('git push "--force"', "force-push"),
    ("git push origin '+main'", "force-push"),
    ("git push origin '+main'", "push-main-or-tags"),
    ('git push origin "main"', "push-main-or-tags"),
    ("git push --'force'", "force-push"),
    ('git push origin ma"in"', "push-main-or-tags"),
    ('git commit -m "x" "--no-verify"', "no-verify"),
    ("git commit -m 'x' --no-ver'ify'", "no-verify"),
    ("git commit -m \"fix sed -i handling\" \"--no-verify\"", "no-verify"),
    ("git commit -m x && git push -f", "force-push"),
    ("echo 'a' ; git push --force", "force-push"),
    ("bash -c 'git push --force'", "force-push"),
    ("sh -c \"git push --force origin x\"", "force-push"),
    ("bash -lc 'git push -f'", "force-push"),
    ("sudo env X=1 bash -c 'git push -f'", "force-push"),
    ("eval 'git push --force'", "force-push"),
    ("eval \"git push -f\"", "force-push"),
    ("git commit -m \"$(git push -f)\"", "force-push"),
    ("echo $(git push --force)", "force-push"),
    ("git commit -m 'x' --no-verify", "no-verify"),
    ("git push -f 'x", "force-push"),
    ("gh pr create --body 'see `x` --body-file'", "pr-body-inline"),
    ("echo hi <<< x; git push -f", "force-push"),
    ("echo ok # c\ngit push -f", "force-push"),
    ('"C:/Program Files/Git/cmd/git.exe" push --force origin feat/x', "force-push"),
    ("echo 'git push --force origin feat/x' | sh", "force-push"),
    ("printf '%s\\n' 'git push origin main' | bash", "push-main-or-tags"),
    ("bash -c $'git push --force origin feat/x'", "force-push"),
    ("eval \"$(echo 'git push --force origin feat/x')\"", "force-push"),
    ("bash -c \"$(echo 'git push --force origin feat/x')\"", "force-push"),
    ("eval $(echo 'git push --force origin feat/x')", "force-push"),
    ("sh <<< 'git push --force origin feat/x'", "force-push"),
    ("git push --for''ce origin x", "force-push"),
    ('git push --for""ce origin x', "force-push"),
    ('git commit -m "fix;done" --no-verify', "no-verify"),
    ("git commit -m 'a&b|c' --no-verify", "no-verify"),
    ("echo 'git push -f' | /bin/bash", "force-push"),
    ("echo 'git push -f' | sudo bash", "force-push"),
    ("git push --forc origin x", "force-push"),
    ("git commit -n -m x", "no-verify"),
    ("git commit --no-veri -m x", "no-verify"),
]
DENIED_BASH = [
    ("echo it\\'s ; git push -f ; echo \\'", "force-push"),
    ("git commit -m \"x `git push --force`\"", "force-push"),
    ("sh <<EOF\ngit push --force\nEOF", "force-push"),
    ("bash <<'EOF'\ngit push -f\nEOF", "force-push"),
    ("cat <<EOF | sh\ngit push -f\nEOF", "force-push"),
    ("cat <<EOF\n$(git push -f)\nEOF", "force-push"),
    ("cat <<EOF\n`git push -f`\nEOF", "force-push"),
    (HEREDOC_COMMIT + " && git push -f", "force-push"),
    ("git commit -m \"$(cat <<'EOF'\nmsg\nEOF\n$(git push -f))\"", "force-push"),
    ("git commit -m 'x'\ncat <<EOF > a.txt\nbody\nEOF\ngit push -f", "force-push"),
    ("git commit -m \"it's\" && sed -i s/a/b/ f", "sed-in-place"),
    ("git push \\\n -f origin x", "force-push"),
    ("git commit \\\r\n --no-verify", "no-verify"),
    ("git push origin \\\n HEAD:main", "push-main-or-tags"),
    ("git pu\\\nsh -f origin x", "force-push"),
    ("bash -c 'git push \\\n -f'", "force-push"),
    ('git push "--for\\\nce" origin x', "force-push"),
    ("git push --for\\ce origin x", "force-push"),
    ("git commit -m x\\;y --no-verify", "no-verify"),
    ("git push --for$'\\x63'e origin x", "force-push"),
    ("git push --for$''ce origin x", "force-push"),
    ("bash -c $'git push \\x2d\\x2dforce'", "force-push"),
    ('git push origin $"main"', "push-main-or-tags"),
    ("git push origin $'\\155'ain", "push-main-or-tags"),
    ("bash -c $'true\\cJgit push --force'", "force-push"),
    ("bash -c \"echo '$(git push --force origin x)'\"", "force-push"),
    ("bash -c \"echo '`git push --force origin x`'\"", "force-push"),
    ("bash -c \"cat <<'EOF'\n$(git push --force origin x)\nEOF\"", "force-push"),
    ("eval \"echo '$(git push --force origin x)'\"", "force-push"),
    ("bash <<EOF\necho '$(git push --force origin x)'\nEOF", "force-push"),
    ("cat <<EOF | bash\n# `git push --force origin x`\nEOF", "force-push"),
]
DENIED_POWERSHELL = [
    ("pwsh -c \"git push --force\"", "force-push"),
    ("powershell -Command 'git push -f'", "force-push"),
    ("git commit -m 'x'; git push -f", "force-push"),
    ("Invoke-Expression 'git push --force'", "force-push"),
    ("git push `\n -f origin x", "force-push"),
    ("git push `\r\n -f origin x", "force-push"),
    ("git push --for`ce origin x", "force-push"),
    ('git push "--for`ce" origin x', "force-push"),
    ("iex @'\ngit push -f\n'@", "force-push"),
    ("& 'C:\\Program Files\\Git\\cmd\\git.exe' push -f origin x", "force-push"),
    (". 'C:\\Program Files\\Git\\cmd\\git.exe' push -f origin x", "force-push"),
    ("Write-Output x; . git.exe push --force origin x", "force-push"),
    ("bash -c \"echo '$(git push --force origin x)'\"", "force-push"),
]
ALLOWED_POWERSHELL = [
    "git commit -m 'fix sed -i handling'",
    "Write-Output \"git push --force `\"quoted`\"\"",
    "Write-Output @'\ndon't git push -f\n'@",
    "<# don't git push -f #> git status",
    "bash -c \"echo '`$(git push --force origin x)'\"",
]
UNREAD = [("Bash", "echo 'x"), ("Bash", 'echo "x'), ("Bash", "eval $(echo x"), ("Bash", "echo $'x"), ("Bash", "eval `echo x"),
          ("Bash", "git commit -m \"$(echo 'x)\""), ("PowerShell", "echo 'x"), ("PowerShell", "Write-Output @'\nx"),
          ("PowerShell", "<# x")]
LONG = [" ".join(["'a b'"] * 3000), "echo " + " ".join(['"ab"'] * 3000), "echo " + "''" * 3000 + "x",
        "git commit -m " + " ".join(['"x y"'] * 3000), "cat <<A " * 2000 + "\n",
        "; ".join(['eval "$(' + 'echo "$(' * 80 + "git status" + ')"' * 80 + ')"'] * 7), "(( " * 3200]
HOOK = Path(__file__).resolve().parent.parent / "plugin" / "hooks" / "deny_commands.py"
PROBES = Path(__file__).resolve().parent.parent / "docs" / "fixtures" / "shell_probes.json"


PROBE_RULES = ("plugin/hooks/deny.example.json", "profiles/havne/coordination-deny.json", "profiles/havne/dispatch-deny.json",
               "profiles/llmorch/dispatch-deny.json")


def nested(depth: int) -> str:
    text = "git push --force origin x"
    for _ in range(depth):
        text = 'eval "$(' + text + ')"'
    return text


def probe_rules(folder: Path) -> list:
    """The rules the review probes were read under on dev: the built-in job rules and the shipped deny files, first id wins."""
    built = folder / "builtin.json"
    built.write_text(json.dumps({"rules": dispatch_deny.builtin("dev")}), encoding="utf-8")
    rules, seen = [], set()
    for path in [built] + [PROBES.parent.parent.parent / name for name in PROBE_RULES]:
        for rule in deny_rules.load_rules(path):
            if rule.id not in seen:
                seen.add(rule.id)
                rules.append(rule)
    return rules


class ShellTextTests(CoordCase):

    def setUp(self):
        super().setUp()
        self.rules = deny_rules.load_rules(EXAMPLE_DENY)

    def hit(self, tool, command):
        return [r.id for r in deny_rules.hits(self.rules, {"tool_name": tool, "tool_input": {"command": command}})]

    def test_quoted_text_comments_and_non_shell_heredocs_trip_no_rule(self):
        for tool, commands in (("Bash", ALLOWED + ALLOWED_BASH + ALLOWED_WRITTEN), ("PowerShell", ALLOWED + ALLOWED_POWERSHELL)):
            for command in commands:
                with self.subTest(command, tool=tool):
                    self.assertEqual(self.hit(tool, command), [])

    def test_code_that_runs_is_still_denied_wherever_it_hides(self):
        for tool, cases in (("Bash", DENIED + DENIED_BASH), ("PowerShell", DENIED + DENIED_POWERSHELL)):
            for command, rule in cases:
                with self.subTest(command, tool=tool):
                    self.assertIn(rule, self.hit(tool, command))

    def test_code_handed_on_cut_short_or_split_by_a_continuation_is_still_refused(self):
        for tool, commands in (("Bash", HIDDEN_BASH), ("PowerShell", HIDDEN_POWERSHELL)):
            for command in commands:
                with self.subTest(command, tool=tool):
                    self.assertTrue({"force-push", deny_rules.UNREAD.id} & set(self.hit(tool, command)))

    def test_an_encoded_command_that_does_not_decode_is_left_unread(self):
        self.assertEqual(self.hit("PowerShell", "pwsh -EncodedCommand not-base64!"), [deny_rules.UNREAD.id])

    def test_ordinary_commands_near_a_wrapper_still_pass(self):
        for command in ("gh pr view 12", "git diff HEAD~1", "python -m pytest -q tests/x.py", "sed -n '1,5p' f",
                        "git commit -m 'fix sed -i handling'", "echo ${x:-a} # git push -f", "x=$(git rev-parse HEAD)",
                        "echo $(case a in a) echo b;; esac)", "git log --format='%h #%s'",
                        "grep -n \"" + FORCE + "\" notes.txt | sed -n 1p", "sed -n '/" + FORCE + "/p' notes.txt",
                        "grep -c '" + FORCE + "' f | sed -e 's/^/n=/g' -e '/x/d'", "awk '/" + FORCE + "/ { print $1 }' notes.txt",
                        "grep '" + FORCE + "' f | awk -F: '{ print $1 \"|\" $2 }'", "ls | xargs grep -l '" + FORCE + "'",
                        "echo '" + FORCE + "' | while read l; do echo \"$l\"; done", "python -m pip install -e '" + FORCE + "'",
                        "echo '" + FORCE + "' > notes.txt; cat notes.txt",
                        "printf '" + FORCE + "' > b.md; python tool.py pr-create --body-file b.md",
                        "grep -n \"^FAIL!\" \"$L\"/x.log | grep -v '" + FORCE + "'",
                        "cat > body.md <<'EOF'\n" + FORCE + "\nEOF\nbash scripts/x.sh; gh pr create --body-file body.md"):
            with self.subTest(command):
                self.assertEqual(self.hit("Bash", command), [])

    def test_a_command_left_open_is_refused_naming_the_fix(self):
        for tool, command in UNREAD:
            with self.subTest(command, tool=tool):
                self.assertEqual(self.hit(tool, command)[-1], deny_rules.UNREAD.id)
        self.assertIn("close it", deny_rules.UNREAD.message)
        self.assertEqual(deny_rules.hits([], {"tool_name": "Bash", "tool_input": {"command": "echo 'x"}}), [])

    def test_a_long_command_reads_in_linear_time(self):
        for command in LONG:
            with self.subTest(command[:20]):
                start = time.perf_counter()
                self.hit("Bash", command)
                self.assertLess(time.perf_counter() - start, 1.0)


class ExtraReadingTests(unittest.TestCase):

    def setUp(self):
        self.rules = deny_rules.load_rules(EXAMPLE_DENY)

    def test_every_review_probe_dev_refuses_is_still_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            rules = probe_rules(Path(tmp))
        for tool, command, on_dev in json.loads(PROBES.read_text(encoding="utf-8")):
            with self.subTest(command[:60], tool=tool):
                reading = shell_text.read(command, tool == "PowerShell")
                found = {r.id for r in rules if tool in r.tools and deny_rules._hit(r, reading.texts, command)}
                self.assertLessEqual(set(on_dev), found | ({"UNREAD"} if not reading.closed else set()))

    def test_a_substitution_another_one_quotes_is_still_read(self):
        command = "bash -c \"echo '$(git push --force origin x)' '$(echo \"git push --force origin x\")'\""
        found = deny_rules.hits(self.rules, {"tool_name": "Bash", "tool_input": {"command": command}})
        self.assertIn("force-push", [r.id for r in found])

    def test_a_dot_call_reads_its_quoted_command_word_as_an_and_call_does(self):
        for ps, path in ((True, "'C:\\Program Files\\Git\\cmd\\git.exe'"), (False, "'/c/Program Files/Git/cmd/git.exe'")):
            with self.subTest(ps=ps):
                dot, amp = (shell_text.read(f"{lead} {path} push -f origin x", ps).texts[0] for lead in (".", "&"))
                self.assertIn("Program Files", dot)
                self.assertEqual(dot[1:], amp[1:])
        self.assertNotIn("Program Files", shell_text.read(". ./x.ps1 'C:\\Program Files\\x'", True).texts[0])

    def test_a_heredoc_left_open_reads_its_body_once(self):
        text = shell_text.read("cat <<EOF\n$(git push --force origin x)").texts[0]
        self.assertEqual(text.count("git push --force"), 1)

    def test_substitutions_nested_past_the_cap_are_refused(self):
        self.assertTrue(shell_text.read(nested(shell_text.MAX_DEPTH)).closed)
        self.assertFalse(shell_text.read(nested(shell_text.MAX_DEPTH + 1)).closed)
        self.assertIn("git push --force origin x", "\n".join(shell_text.read(nested(shell_text.MAX_DEPTH)).texts))

    def test_quotes_and_substitutions_nested_past_the_cap_are_refused_naming_the_nesting(self):
        def quoted(depth):
            return 'echo "' + '$(echo "' * depth + "x" + '")' * depth + '"'
        for command in ("echo " + '"$(' * 1600, quoted(shell_text.MAX_DEPTH + 1), nested(shell_text.MAX_DEPTH + 1)):
            with self.subTest(command[:30]):
                reading = shell_text.read(command)
                self.assertEqual((reading.closed, reading.deep), (False, True))
                found = [r.id for r in deny_rules.hits(self.rules, {"tool_name": "Bash", "tool_input": {"command": command}})]
                self.assertEqual((found[-1], deny_rules.UNREAD.id in found), (deny_rules.DEEP.id, False))
        self.assertTrue(shell_text.read(quoted(shell_text.MAX_DEPTH)).closed)


    def test_the_cap_holds_at_the_cap_whatever_quotes_hold_the_levels(self):
        push = "git push --force origin x"
        shapes = {
            "double": ('eval "$({})"', ""),
            "single": ("eval '$({})'", ""),
            "bare": ("echo $({})", ""),
            "single word beside": ("echo 'a' $({}) 'b'", ""),
            "single, read wide": ("echo '$({})'", "python -c 1; "),
            "double, read wide": ('echo "$({})"', "python -c 1; "),
        }
        for name, (template, lead) in shapes.items():
            for depth, refused in ((shell_text.MAX_DEPTH, False), (shell_text.MAX_DEPTH + 1, True), (14, True)):
                with self.subTest(shape=name, depth=depth):
                    command = push
                    for _ in range(depth):
                        command = template.replace("{}", command)
                    reading = shell_text.read(lead + command)
                    self.assertEqual((reading.closed, reading.deep), (not refused, refused))
                    self.assertIn(push, "\n".join(reading.texts))


class HookDeadlineTests(CoordCase):

    def hook(self, rules, command):
        (self.tmp / "deny.json").write_text(json.dumps({"rules": rules}), encoding="utf-8")
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "deny_file": "deny.json"})
        env = {k: v for k, v in os.environ.items() if not k.startswith("LLMORCH_")}
        start = time.perf_counter()
        done = subprocess.run([sys.executable, "-I", str(HOOK), *self.argv()], capture_output=True, text=True, env=env,
                              input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}), timeout=40)
        return done, time.perf_counter() - start

    def test_a_command_too_long_to_match_or_a_rule_too_slow_is_refused_within_seconds_naming_the_fix(self):
        example = json.loads(EXAMPLE_DENY.read_text(encoding="utf-8"))["rules"]
        slow = [{"id": "slow", "tools": ["shell"], "match": "(a+)+$", "message": "m."}]
        for rules, command, said in [(example, "git push " * 800, "2,000 characters"), (slow, "a" * 40 + "b", "seconds")]:
            with self.subTest(said):
                done, took = self.hook(rules, command)
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertIn(said, done.stderr)
                self.assertIn("split", done.stderr)
                self.assertLess(took, 5)

    def test_a_slow_git_status_of_a_restored_tree_is_named_as_the_cause_not_the_command_length(self):
        from plugin.hooks import deny_commands
        self.assertIn("split", deny_commands._late())
        deny_rules.STATUS_READING[:] = ["X:/slow/tree"]
        self.addCleanup(deny_rules.STATUS_READING.clear)
        said = deny_commands._late()
        self.assertIn("git status in X:/slow/tree", said)
        self.assertIn("does not help", said)
        self.assertNotIn("split it into", said)


class TargetsStayLive(unittest.TestCase):

    def test_a_quoted_word_with_a_space_after_wsl_stays_for_the_path_rules(self):
        for command in ("wsl.exe -d Ubuntu -- ls '/mnt/e/my dir'", 'wsl ls "/mnt/e/my dir"'):
            with self.subTest(command):
                self.assertIn("/mnt/e/my dir", shell_text.live(command))
        self.assertNotIn("a b", shell_text.live("git commit -m 'a b'"))


class ReadOnlyTests(CoordCase):

    def test_only_commands_that_read_pass_a_broken_config(self):
        passes = ["git status", " git  status\t-s -b ", "git status -s --short -b src", "git diff", "git diff --stat --cached HEAD",
                  "git diff --name-only a..b", "git log --oneline -n 3", "git log -3 main", "git show --stat HEAD",
                  "git show HEAD:README.md", "git merge --abort", "cat docs/x.md", "cat", "ls", "ls src", "head -n 5 x", "head x",
                  "cat C:/x", "cat a,b", "cat ~/x"]
        refused = [
            "git -C ../wt diff HEAD", "ls -la", "ls -la | head -5", "git status; git diff", "cat $(ls)", "git push origin x",
            "git commit -m x", "cat a > b", "ls; rm x", "git diff --output=x", "git -c core.pager=x log", "git status && make",
            "cat $(rm x)", "rm x", "", " ", "git", "git log | tee out", "head < f", "cat `rm x`", "grep -rn x docs",
            "git status 2>&1", "git log > /dev/null", 'git diff --out"put"=x', "git diff --out'put'=x", "git diff --out\\put=x",
            "git diff $'--outp\\x75t=x'", "git diff --out=x", "git diff -ox", "git log -p --ext", "git show --textconv",
            "cat a >&2x", "cat a > /dev/nullx", "cat a 2>/dev/null", "git diff -$u-output=o1", "git diff ${u:--}-output=o2",
            "git diff -{-output=o3,-stat}", "git log -1 -$u-output=projects.json -$u-format=%x7b%x7d", "./cat x", "sub/ls",
            "git diff --no-index a b -$u-output=o6", "git diff $u--output=o", "git diff --out$u=o", "git -C . diff -$u-output=o",
            "cat a $u", "git diff -{-ext,-stat}", "git log -$u-format=%x41", "git diff -- --output=x", "git log -n x",
            "git log -n", "head -n", "head -c 5 x", "git.exe status", "/usr/bin/git status", "GIT status", "git status\nrm -rf x",
            "git status\rrm x", "git log x,--output=y", "cat x,-y", "git merge --abort x", "git merge", "git diff --ext-diff",
            "git log --format=x", "git log -p", "cat -n x", "git status --porcelain", "git log --oneline -O order",
            "git diff\u00a0x", "cat x\x0brm",
        ]
        powershell_refused = ["ls | cat -Path {ni o7.txt}", "ls | cat -Path {rm x}", "git diff HEAD,--ext", "git diff HEAD,--output=o8",
                              "git diff -$u-output=o9", "git diff HEAD,-$u-output=o10", "ls | ls -Path {ni o11.txt}",
                              "ls | cat -LiteralPath {ni o12.txt}", "cat a | cat -Path {ni o13.txt}", "git diff @u",
                              "ls -Path {ni o14.txt}", "git diff HEAD,--outpu=o15", "ls | cat {ni o16.txt}",
                              "git log -1 HEAD,--output=o17,--format=%x7b%x7d", "cat C:\\x", "cat a > /dev/null/../../x",
                              "git diff --out`put=x", "git diff '--out'put=x", "cat a >$null", "cat a -OutVariable x"]
        for powershell, command, expected in ([(False, c, True) for c in passes] + [(True, c, True) for c in passes]
                                              + [(False, c, False) for c in refused] + [(True, c, False) for c in refused]
                                              + [(True, c, False) for c in powershell_refused]):
            with self.subTest(command, powershell=powershell):
                self.assertEqual(deny_rules.plain_read(command, powershell), expected)

    def run_hook(self, tool, command):
        return run_hook(deny_rules, self.argv(), {"tool_name": tool, "tool_input": {"command": command}})

    def test_a_projects_file_or_deny_file_that_cannot_load_still_lets_reads_through(self):
        self.projects.write_text("{", encoding="utf-8")
        for broken in ("projects", "deny"):
            if broken == "deny":
                self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "deny_file": "deny.json"})
            for tool, command, code in [("Bash", "git status", 0), ("Bash", "git log --oneline -n 3", 0),
                                        ("Bash", "git log --oneline | head -3", 2), ("PowerShell", "ls", 0), ("Bash", "make", 2),
                                        ("Bash", "git push origin x", 2), ("Bash", "cat a > b", 2), ("PowerShell", "git commit -m x", 2)]:
                with self.subTest(broken=broken, tool=tool, command=command):
                    self.assertEqual(self.run_hook(tool, command)[0], code)


if __name__ == "__main__":
    unittest.main()
