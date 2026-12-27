"""The command reader's lines, wrappers, keywords and slots, and that the lines only add refusals."""

import clean_env  # noqa: F401  # isort: skip
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from plugin.hooks import deny_rules, shell_commands, shell_text
from tests import test_deny_spellings, test_shell_text
from tests.coord_support import EXAMPLE_DENY

ROOT = Path(__file__).resolve().parent.parent
HAVNE = ROOT / "profiles" / "havne"

WRAPPER_ROWS = {
    "sudo": "sudo -u root -E pkill x",
    "doas": "doas -u root pkill x",
    "env": "env -i -u HOME A=1 pkill x",
    "timeout": "timeout -s KILL 5 pkill x",
    "stdbuf": "stdbuf -o L -eL pkill x",
    "nice": "nice -n 5 pkill x",
    "nohup": "nohup pkill x",
    "xargs": "echo x | xargs -n 1 -I {} pkill x",
    "time": "time -f %e pkill x",
    "command": "command -p pkill x",
    "exec": "exec -a name pkill x",
    "setsid": "setsid -f pkill x",
    "ionice": "ionice -c 3 pkill x",
    "flock": "flock -w 5 /tmp/lock pkill x",
    "winpty": "winpty pkill x",
    "unbuffer": "unbuffer -p pkill x",
}
KEYWORD_ROWS = {
    "if": "if pkill x; then :; fi",
    "then": "if true; then pkill x; fi",
    "else": "if false; then :; else pkill x; fi",
    "elif": "if false; then :; elif pkill x; then :; fi",
    "do": "for i in 1; do pkill x; done",
    "while": "while pkill x; do :; done",
    "until": "until pkill x; do :; done",
    "!": "! pkill x",
    "{": "{ pkill x; }",
}
PEELED = [
    "X=1 pkill x", 'X="a b" Y=2 pkill x', "X='a b' pkill x", "/usr/bin/pkill x", '"pkill" x', "'/usr/bin/pkill' x",
    "PKILL.EXE x", "2>/dev/null pkill x", "> log pkill x", "sudo env A=1 timeout 5 nice -n 3 stdbuf -oL pkill x",
    "true && sudo pkill x", "(sudo pkill x)", "echo $(sudo pkill x)", 'echo "$(sudo pkill x)"', "echo `sudo pkill x`",
    'bash -c "sudo pkill x"', "echo \\\\; sudo pkill x", "find . -exec pkill {} \\;", "find . -name a -execdir sudo pkill {} +",
    "find . -exec true {} \\; -exec pkill {} \\;", "case a in a) sudo pkill x;; esac", "time pkill x",
    "taskkill.exe /im x", "C:\\Windows\\System32\\taskkill.exe /IM x", "sudo killall x",
]
NOT_PEELED = [
    "grep -rn pkill docs", 'git commit -m "fix pkill now"', "git commit -m pkill", "echo pkill", "sudo -l pkill",
    "command -v pkill", "cat <<EOF\npkill x\nEOF", "man pkill", "grep -E '(a|pkill x)' f", 'grep -n "x\\|^pkill()" f',
    "find . -name pkill", "echo 'sudo pkill x'",
]
POWERSHELL_PEELED = ["spps -Name x", "kill -Name x", "& 'C:\\x\\taskkill.exe' /im x",
                     "Get-Process | ForEach-Object { spps -Name x }", "if ($true) { Stop-Process -Name x }"]


def _rules(folder: Path):
    files = [EXAMPLE_DENY, HAVNE / "coordination-deny.json", HAVNE / "dispatch-deny.json"]
    return [r for f in files for r in deny_rules.load_rules(f)] + test_deny_spellings.job_rules(folder)


def _ids(rules, command, tool="Bash"):
    return sorted({r.id for r in deny_rules.hits(rules, {"tool_name": tool, "tool_input": {"command": command}})})


class CommandLineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.example = deny_rules.load_rules(EXAMPLE_DENY)

    def lines(self, command, powershell=False):
        return shell_commands.lines(shell_text.read(command, powershell).texts, powershell)

    def test_every_wrapper_has_a_row_and_is_peeled(self):
        self.assertEqual(set(WRAPPER_ROWS), set(shell_commands.WRAPPERS))
        for name, command in WRAPPER_ROWS.items():
            with self.subTest(name):
                self.assertIn("pkill x", self.lines(command))
                self.assertEqual(_ids(self.example, command), ["kill-by-name"])

    def test_every_keyword_has_a_row_and_is_peeled(self):
        self.assertEqual(set(KEYWORD_ROWS), set(shell_commands.KEYWORDS))
        for keyword, command in KEYWORD_ROWS.items():
            with self.subTest(keyword):
                self.assertIn("pkill x", self.lines(command))
                self.assertEqual(_ids(self.example, command), ["kill-by-name"])

    def test_the_four_reported_spellings_are_refused(self):
        for command in ("if true; then pkill x; fi", "sudo pkill x", "X=1 pkill x", "/usr/bin/pkill x"):
            with self.subTest(command):
                self.assertEqual(_ids(self.example, command), ["kill-by-name"])

    def test_prefixes_paths_quotes_and_nesting_are_peeled(self):
        for command in PEELED:
            with self.subTest(command):
                self.assertEqual(_ids(self.example, command), ["kill-by-name"])

    def test_a_command_that_only_names_the_word_is_not_refused(self):
        for command in NOT_PEELED:
            with self.subTest(command):
                self.assertEqual(_ids(self.example, command), [])

    def test_powershell_aliases_read_as_their_full_names(self):
        self.assertTrue(all("-" in name for name in shell_commands.POWERSHELL_ALIASES.values()))
        self.assertEqual(self.lines("spps -Name x", True), ("stop-process -Name x",))
        for command in POWERSHELL_PEELED:
            with self.subTest(command):
                self.assertEqual(_ids(self.example, command, "PowerShell"), ["kill-by-name"])
        self.assertEqual(_ids(self.example, "Get-Process -Name x", "PowerShell"), [])

    def test_the_command_word_is_canonical(self):
        cases = {"/usr/bin/PKILL.EXE": "pkill", "'C:\\x\\Taskkill.exe'": "taskkill", 'p"k"ill': "pkill", "\\pkill": "pkill",
                 '"pkill': '"pkill', "'": "'"}
        for word, name in cases.items():
            with self.subTest(word):
                self.assertEqual(shell_commands.canonical(word), name)
        self.assertEqual(shell_commands.canonical("SPPS", True), "stop-process")
        self.assertEqual(shell_commands.canonical("kill"), "kill")

    def test_find_gives_its_own_line_and_each_exec_line(self):
        lines = self.lines("find . -name a -exec rm {} \\; -execdir sudo pkill {} +")
        self.assertIn("find . -name a -exec rm {} \\; -execdir sudo pkill {} +", lines)
        self.assertIn("rm {}", lines)
        self.assertIn("pkill {}", lines)

    def test_only_anchored_rules_read_the_lines(self):
        self.assertTrue(shell_commands.anchored(re.compile(r"(?:^|[;&|]\s*)pkill\b")))
        self.assertTrue(shell_commands.anchored(re.compile(r"\Apkill")))
        self.assertFalse(shell_commands.anchored(re.compile(r"[^;&|]*\bpkill\b")))
        loose = deny_rules.Rule("loose", ("Bash",), re.compile(r"(?<![\w/])pkill x\Z"), "no")
        self.assertEqual(_ids([loose], "/usr/bin/pkill x"), [])
        anchored = loose._replace(id="anchored", match=re.compile(r"(?:^|;\s*)pkill x\Z"))
        self.assertEqual(_ids([anchored], "/usr/bin/pkill x"), ["anchored"])


class SlotsTests(unittest.TestCase):
    def test_git_globals_are_skipped(self):
        found = shell_commands.slots("git -C x -c a=b --no-pager push -u origin HEAD")
        self.assertEqual(found, shell_commands.Slots("git", "push", ("-u",), ("origin", "HEAD")))

    def test_gh_reads_its_group_and_command(self):
        found = shell_commands.slots("gh -R o/r pr create --draft --title 't'")
        self.assertEqual(found, shell_commands.Slots("gh", "pr create", ("--draft", "--title"), ("t",)))
        self.assertEqual(shell_commands.slots("gh api repos/o/r -X POST").subcommand, "api")

    def test_other_commands_have_no_slots(self):
        self.assertIsNone(shell_commands.slots("pkill x"))
        self.assertIsNone(shell_commands.slots(""))
        self.assertEqual(shell_commands.slots("git --version"), shell_commands.Slots("git", "", ("--version",), ()))


class UnionTests(unittest.TestCase):
    """The lines only add texts: every call refused without them is refused with them, by the same rules or more, and
    the corpora today's readings pass stay passing."""

    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            cls.rules = _rules(Path(tmp))

    def both(self, tool, command):
        new = _ids(self.rules, command, tool)
        with mock.patch.object(shell_commands, "lines", return_value=()):
            old = _ids(self.rules, command, tool)
        return old, new

    def corpus(self):
        st, sp = test_shell_text, test_deny_spellings
        bash = [c for c, _ in st.DENIED + st.DENIED_BASH + sp.DENIED] + st.ALLOWED + st.ALLOWED_BASH + sp.ALLOWED
        bash += PEELED + NOT_PEELED + list(WRAPPER_ROWS.values()) + list(KEYWORD_ROWS.values())
        powershell = [c for c, _ in st.DENIED + st.DENIED_POWERSHELL + sp.DENIED_POWERSHELL]
        powershell += st.ALLOWED + st.ALLOWED_POWERSHELL + sp.ALLOWED_POWERSHELL + POWERSHELL_PEELED
        return [("Bash", c) for c in bash] + [("PowerShell", c) for c in powershell]

    def test_every_current_refusal_is_kept(self):
        for tool, command in self.corpus():
            with self.subTest(tool=tool, command=command):
                old, new = self.both(tool, command)
                self.assertLessEqual(set(old), set(new))

    def test_allowed_corpora_stay_allowed(self):
        st, sp = test_shell_text, test_deny_spellings
        allowed = [("Bash", c) for c in st.ALLOWED + st.ALLOWED_BASH + sp.ALLOWED + NOT_PEELED]
        allowed += [("PowerShell", c) for c in st.ALLOWED_POWERSHELL + sp.ALLOWED_POWERSHELL]
        for tool, command in allowed:
            with self.subTest(tool=tool, command=command):
                old, new = self.both(tool, command)
                self.assertEqual(old, new)


if __name__ == "__main__":
    unittest.main()
