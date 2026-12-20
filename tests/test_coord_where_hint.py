import clean_env  # noqa: F401  # isort: skip
import json
import unittest

from plugin.hooks import where_hint
from tests.coord_support import CoordCase, run_hook


class WhereHintTests(CoordCase):
    def setUp(self):
        super().setUp()
        self.configure()

    def call(self, command, session="s1", tool="Bash"):
        data = {"tool_name": tool, "tool_input": {"command": command}}
        if session:
            data["session_id"] = session
        code, out, err = run_hook(where_hint, self.argv(), data, home=self.tmp)
        self.assertEqual((code, err), (0, ""))
        return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""

    def test_a_symbol_search_or_a_read_chain_names_the_where_call_for_that_symbol(self):
        for command, symbol in (("grep -rn FooBar src", "FooBar"),
                                ("rg parse_header", "parse_header"),
                                ('rg -n "def parse_header" --type py', "parse_header"),
                                (r'rg "class\s+Widget\b" -g "*.cpp"', "Widget"),
                                (r'rg -n "Widget::paint\(" src', "Widget::paint"),
                                ("git grep -n make_thing", "make_thing"),
                                ("grep -A3 -rn make_thing src", "make_thing"),
                                ("grep -e make_thing -r .", "make_thing"),
                                ("grep -rnw make_thing --include=*.py .", "make_thing"),
                                ("grep -n Widget::paint src/widget.cpp; sed -n 100,140p src/widget.cpp", "Widget::paint"),
                                ("cat src/a.py | grep -n make_thing", "make_thing"),
                                ("sed -n '/def make_thing/,/^def /p' src/a.py", "make_thing"),
                                (r"Select-String -Pattern make_thing -Path src\*.cpp", "make_thing")):
            with self.subTest(command=command):
                line = self.call(command, session=command)
                self.assertTrue(line.startswith("where_hint: `python "), line)
                self.assertIn(f'agent_tools" where {symbol}`', line)
                self.assertNotIn("\n", line)

    def test_a_search_where_cannot_answer_or_that_names_its_file_stays_quiet(self):
        for command in ("grep -n Widget::paint src/widget.cpp",
                        "sed -n 1,20p src/a.py",
                        "sed -n '/def make_thing/,/^def /p' notes.md",
                        "rg Ab src",
                        "cat src/a.py",
                        "grep -rn make_thing README.md",
                        "grep make_thing notes.txt",
                        "rg make_thing docs -g '*.md'",
                        "rg make_thing --type md",
                        "grep -rn make_thing --include=*.json .",
                        "grep -rn error src",
                        "grep -rn TODO .",
                        'rg "Failed to open" src',
                        'rg "foo|bar_baz" src',
                        "git log | grep make_thing",
                        "ls src | grep make_thing",
                        "python -m unittest discover",
                        "grep 'unbalanced"):
            with self.subTest(command=command):
                self.assertEqual(self.call(command, session=command), "")

    def test_a_symbol_is_hinted_once_per_session(self):
        self.assertIn("where make_thing", self.call("rg make_thing"))
        self.assertEqual(self.call("grep -rn make_thing src"), "")
        self.assertIn("where other_thing", self.call("rg other_thing"))
        self.assertIn("where make_thing", self.call("rg make_thing", session="s2"))

    def test_a_call_without_a_session_or_a_shell_is_quiet(self):
        self.assertEqual(self.call("rg make_thing", session=""), "")
        self.assertEqual(self.call("rg make_thing", tool="Read"), "")

    def test_a_search_for_a_symbol_never_blocks_the_call(self):
        blocked = self.tmp / "file"
        blocked.write_text("x", encoding="utf-8")
        data = {"tool_name": "Bash", "session_id": "s", "tool_input": {"command": "rg make_thing"}}
        self.assertEqual(run_hook(where_hint, self.argv(), data, home=blocked), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
