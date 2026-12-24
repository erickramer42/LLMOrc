import clean_env  # noqa: F401  # isort: skip
import time
import unittest

from plugin.hooks import deny_commands, shell_text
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
    ("gh pr create --body 'see --body-file'", "pr-body-inline"),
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
]
ALLOWED_POWERSHELL = [
    "git commit -m 'fix sed -i handling'",
    "Write-Output \"git push --force `\"quoted`\"\"",
    "Write-Output @'\ndon't git push -f\n'@",
    "<# don't git push -f #> git status",
]
UNREAD = [("Bash", "echo 'x"), ("Bash", 'echo "x'), ("Bash", "eval $(echo x"), ("Bash", "echo $'x"), ("Bash", "eval `echo x"),
          ("Bash", "git commit -m \"$(echo 'x)\""), ("PowerShell", "echo 'x"), ("PowerShell", "Write-Output @'\nx"),
          ("PowerShell", "<# x")]
LONG = [" ".join(["'a b'"] * 3000), "echo " + " ".join(['"ab"'] * 3000), "echo " + "''" * 3000 + "x",
        "git commit -m " + " ".join(['"x y"'] * 3000), "cat <<A " * 2000 + "\n"]


class ShellTextTests(CoordCase):

    def setUp(self):
        super().setUp()
        self.rules = deny_commands.load_rules(EXAMPLE_DENY)

    def hit(self, tool, command):
        return [r.id for r in deny_commands.hits(self.rules, {"tool_name": tool, "tool_input": {"command": command}})]

    def test_quoted_text_comments_and_non_shell_heredocs_trip_no_rule(self):
        for tool, commands in (("Bash", ALLOWED + ALLOWED_BASH), ("PowerShell", ALLOWED + ALLOWED_POWERSHELL)):
            for command in commands:
                with self.subTest(command, tool=tool):
                    self.assertEqual(self.hit(tool, command), [])

    def test_code_that_runs_is_still_denied_wherever_it_hides(self):
        for tool, cases in (("Bash", DENIED + DENIED_BASH), ("PowerShell", DENIED + DENIED_POWERSHELL)):
            for command, rule in cases:
                with self.subTest(command, tool=tool):
                    self.assertIn(rule, self.hit(tool, command))

    def test_a_command_left_open_is_refused_naming_the_fix(self):
        for tool, command in UNREAD:
            with self.subTest(command, tool=tool):
                self.assertEqual(self.hit(tool, command)[-1], deny_commands.UNREAD.id)
        self.assertIn("close it", deny_commands.UNREAD.message)
        self.assertEqual(deny_commands.hits([], {"tool_name": "Bash", "tool_input": {"command": "echo 'x"}}), [])

    def test_a_long_command_reads_in_linear_time(self):
        for command in LONG:
            with self.subTest(command[:20]):
                start = time.perf_counter()
                self.hit("Bash", command)
                self.assertLess(time.perf_counter() - start, 1.0)


class TargetsStayLive(unittest.TestCase):

    def test_a_quoted_word_with_a_space_after_wsl_stays_for_the_path_rules(self):
        for command in ("wsl.exe -d Ubuntu -- ls '/mnt/e/my dir'", 'wsl ls "/mnt/e/my dir"'):
            with self.subTest(command):
                self.assertIn("/mnt/e/my dir", shell_text.live(command))
        self.assertNotIn("a b", shell_text.live("git commit -m 'a b'"))


class ReadOnlyTests(CoordCase):

    def test_only_commands_that_read_pass_a_broken_config(self):
        for command, expected in [
            ("git status", True), ("git log --oneline -n 3", True), ("git -C ../wt diff HEAD", True),
            ("git show HEAD:README.md", True), ("cat docs/x.md", True), ("ls -la | head -5", True),
            ("git status; git diff", True), ("cat $(ls)", True), ("git log --oneline -O order", True),
            ("git push origin x", False), ("git commit -m x", False), ("cat a > b", False), ("ls; rm x", False),
            ("git diff --output=x", False), ("git -c core.pager=x log", False), ("git status && make", False),
            ("cat $(rm x)", False), ("rm x", False), ("", False), ("git log | tee out", False), ("head < f", False),
            ("git", False), ("cat `rm x`", False), ("grep -rn 'a;b' docs", False), ("git status 2>&1", False),
            ("git log > /dev/null", False), ('git diff --out"put"=x', False), ("git diff --out'put'=x", False),
            ("git diff --out\\put=x", False), ("git diff $'--outp\\x75t=x'", False), ("git diff --out=x", False),
            ("git diff -ox", False), ("git log -p --ext", False), ("git show --textconv", False), ("cat a >&2x", False),
            ("cat a > /dev/nullx", False), ("cat a 2>/dev/null", False),
        ]:
            with self.subTest(command):
                self.assertEqual(deny_commands.read_only(command), expected)
        for command, expected in [("cat C:\\x", True), ("cat a > /dev/null/../../x", False), ("git diff --out`put=x", False),
                                  ("git diff '--out'put=x", False), ("cat a >$null", False)]:
            with self.subTest(command, tool="PowerShell"):
                self.assertEqual(deny_commands.read_only(command, True), expected)

    def run_hook(self, tool, command):
        return run_hook(deny_commands, self.argv(), {"tool_name": tool, "tool_input": {"command": command}})

    def test_a_projects_file_or_deny_file_that_cannot_load_still_lets_reads_through(self):
        self.projects.write_text("{", encoding="utf-8")
        for broken in ("projects", "deny"):
            if broken == "deny":
                self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "deny_file": "deny.json"})
            for tool, command, code in [("Bash", "git status", 0), ("Bash", "git log --oneline | head -3", 0),
                                        ("PowerShell", "ls", 0), ("Bash", "make", 2), ("Bash", "git push origin x", 2),
                                        ("Bash", "cat a > b", 2), ("PowerShell", "git commit -m x", 2)]:
                with self.subTest(broken=broken, tool=tool, command=command):
                    self.assertEqual(self.run_hook(tool, command)[0], code)


if __name__ == "__main__":
    unittest.main()
