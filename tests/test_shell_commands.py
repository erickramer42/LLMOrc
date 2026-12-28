"""The command reader's lines and slots, the rules that read them, and that the lines only add refusals."""

import clean_env  # noqa: F401  # isort: skip
import re
import subprocess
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
    "chrt": "chrt -f -T 5 99 pkill x",
    "taskset": "taskset -c 0 pkill x",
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
    "sudo -k pkill x", "sudo -k -u root pkill x", "env - pkill x", "env - A=1 pkill x", "chrt 5 pkill x",
    "chrt -b pkill x", "chrt -b 0 pkill x",
    "taskset 1 pkill x", "taskset -a 0x3 pkill x",
]
NOT_PEELED = [
    "grep -rn pkill docs", 'git commit -m "fix pkill now"', "git commit -m pkill", "echo pkill", "sudo -l pkill",
    "sudo -K pkill", "chrt -p 5 pkill", "taskset -p 1 pkill", "env -",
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

    def test_every_rule_reads_the_lines(self):
        loose = deny_rules.Rule("loose", ("Bash",), re.compile(r"(?<![\w/])pkill x\Z"), "no")
        self.assertEqual(_ids([loose], "/usr/bin/pkill x"), ["loose"])
        anchored = loose._replace(id="anchored", match=re.compile(r"(?:^|;\s*)pkill x\Z"))
        self.assertEqual(_ids([anchored], "/usr/bin/pkill x"), ["anchored"])

    def test_rules_match_the_canonical_names(self):
        self.assertEqual(_ids(self.example, "GH pr create --body x"), ["pr-body-inline"])
        self.assertEqual(_ids(self.example, "/usr/bin/GH.exe pr create --body x"), ["pr-body-inline"])
        self.assertEqual(_ids(self.example, "GH pr create --body-file f"), [])
        self.assertEqual(_ids(self.example, "spps -Name x", "PowerShell"), ["kill-by-name"])
        havne = deny_rules.load_rules(HAVNE / "coordination-deny.json")
        self.assertEqual(_ids(havne, "stdbuf -o0 ctest"), ["verify-and-ctest"])
        self.assertEqual(_ids(havne, "GH pr create --body x"), ["pr-body-inline"])

    def test_an_unless_on_a_peeled_prefix_still_clears_the_line(self):
        rule = deny_rules.Rule("arm", ("Bash",), re.compile(r"\bgh\s+pr\s+merge\b"), "no", unless=re.compile(r"TOKEN="))
        self.assertEqual(_ids([rule], "TOKEN=1 GH pr merge 1"), [])
        self.assertEqual(_ids([rule], "GH pr merge 1"), ["arm"])

    def test_a_version_tag_push_is_refused(self):
        for command in ("git push origin v1.2.3", "git push origin tag v0.4", "git -C w push origin refs/tags/v1.2",
                        "sudo GIT push origin v2.0.0-rc1"):
            with self.subTest(command):
                self.assertIn("push-version-tag", _ids(self.example, command))
        for command in ("git push -u origin HEAD", "git push origin dev", "git push origin dispatch/v1.2-notes",
                        "git tag -l v1.2.3"):
            with self.subTest(command):
                self.assertNotIn("push-version-tag", _ids(self.example, command))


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


BUILT_WORDS = [
    ("Bash", "git $SUB x"), ("Bash", 'git "$SUB" x'), ("Bash", "git $(echo status)"), ("Bash", "git `echo status`"),
    ("Bash", "git {status,log}"), ("Bash", "git log --for${X}mat"), ("Bash", 'git commit --no-ver"$X"'),
    ("Bash", "git -$N log"), ("Bash", "git -C w $SUB"), ("Bash", "gh pr $C 1"), ("Bash", "gh $G list"),
    ("Bash", "GH pr $C 1"), ("Bash", "sudo git $SUB"), ("PowerShell", "git $cmd"), ("PowerShell", "git @args"),
]
WRITTEN_OUT = [
    ("Bash", 'git commit -m "$(cat msg.txt)"'), ("Bash", 'git push origin "$B"'), ("Bash", 'git commit --message="$M"'),
    ("Bash", 'git -C "$W" status'), ("Bash", 'git log -S"$n" -- t'), ("Bash", "git log -n $N"),
    ("Bash", "git show HEAD@{1}"), ("Bash", 'git commit -m "see `gh pr view`"'), ("Bash", "echo $X git"),
    ("Bash", "git grep -n 'x\\${' -- f"), ("Bash", "gh -R $R pr view 1"), ("PowerShell", "git log -n $n"),
]


class BuiltWordTests(unittest.TestCase):
    """A git or gh subcommand or option the shell builds at run time is refused; an expansion in an argument passes."""

    @classmethod
    def setUpClass(cls):
        cls.example = deny_rules.load_rules(EXAMPLE_DENY)

    def test_a_built_subcommand_or_option_is_refused(self):
        for tool, command in BUILT_WORDS:
            with self.subTest(command, tool=tool):
                self.assertIn("git-word-expansion", _ids(self.example, command, tool))

    def test_an_expansion_in_an_argument_passes(self):
        for tool, command in WRITTEN_OUT:
            with self.subTest(command, tool=tool):
                self.assertNotIn("git-word-expansion", _ids(self.example, command, tool))

    def test_the_refusal_names_the_fix(self):
        self.assertIn("write the word out", deny_rules.BUILT.message)
        self.assertEqual(shell_commands.expanded_slot("git push --for${X}ce"), "--for${X}ce")
        self.assertIsNone(shell_commands.expanded_slot("pkill $X"))


DISCARD_FORMS = {
    "git reset --hard": "a.txt", "git checkout .": "a.txt", "git checkout -f": "a.txt",
    "git checkout HEAD a.txt": "a.txt", "git checkout -- a.txt": "a.txt", "git restore a.txt": "a.txt",
    "git clean -fd": "u.txt", "git switch -f main": "a.txt", "git switch --force main": "a.txt",
    "git switch --discard-changes main": "a.txt",
}
STASH_FORMS = ["git stash drop", "git stash clear"]


class DiscardFormTests(unittest.TestCase):
    """Each discarding git form in DISCARDS is refused over uncommitted work and passes on a clean tree; a stash drop or
    clear is refused whatever the tree, naming apply it first."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        for args in (["init", "-q"], ["config", "user.email", "a@b"], ["config", "user.name", "n"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)
        (self.repo / "a.txt").write_text("x\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=self.repo, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-qm", "c"], cwd=self.repo, check=True, capture_output=True)
        self.example = deny_rules.load_rules(EXAMPLE_DENY)

    def ids(self, command):
        data = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(self.repo)}
        return sorted({r.id for r in deny_rules.hits(self.example, data)})

    def test_every_tree_form_has_a_row(self):
        self.assertEqual(set(deny_rules.DISCARDS), {c.split()[1] for c in DISCARD_FORMS} | {"stash"})

    def test_each_form_passes_on_a_clean_tree(self):
        for command in DISCARD_FORMS:
            with self.subTest(command):
                self.assertEqual(self.ids(command), [])

    def test_each_form_is_refused_over_uncommitted_work(self):
        for command, dirty in DISCARD_FORMS.items():
            with self.subTest(command):
                (self.repo / dirty).write_text("y\n", encoding="utf-8")
                self.assertEqual(self.ids(command), ["restore-by-checkout"])
                if dirty == "u.txt":
                    (self.repo / dirty).unlink()
                else:
                    subprocess.run(["git", "checkout", "--", dirty], cwd=self.repo, check=True, capture_output=True)

    def test_a_stash_drop_or_clear_is_refused_on_a_clean_tree(self):
        for command in STASH_FORMS:
            with self.subTest(command):
                self.assertEqual(self.ids(command), ["stash-drop"])
        rule = next(r for r in self.example if r.id == "stash-drop")
        self.assertIn("apply it first", rule.message)

    def test_forms_that_discard_nothing_pass_over_uncommitted_work(self):
        (self.repo / "a.txt").write_text("y\n", encoding="utf-8")
        for command in ("git checkout -b x", "git reset --soft HEAD", "git clean -n", "git stash list",
                        "git checkout main 2>/dev/null", "git stash push -m t -- a.txt", "git switch main"):
            with self.subTest(command):
                self.assertEqual(self.ids(command), [])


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
