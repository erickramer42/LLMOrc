"""mutate_skip.comment_only: what a comment-only change to a C or C++ file is, read through its literals."""

import clean_env  # noqa: F401  # isort: skip
import re
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import mutate_skip  # noqa: E402


class CommentOnly(unittest.TestCase):
    def test_a_literal_is_read_as_code_and_a_splice_carries_a_comment_on(self):
        for name, old, new, says in (
                ("a digit separator opens no literal", "int n = 1'000;\n// a\n", "int n = 1'000;\n// b\n", ""),
                ("a quote in a character literal opens no string", "char c = '\"';\n// a\n", "char c = '\"';\n// b\n",
                 ""),
                ("a comment line inside a raw string", 'auto s = R"x(\n// a\n)x";\n', 'auto s = R"x(\n// b\n)x";\n',
                 "code outside comments changed"),
                ("a blank line added inside a raw string", 'auto s = R"x(\na\n)x";\n', 'auto s = R"x(\na\n\n)x";\n',
                 "line 3 is inside a literal"),
                ("a whitespace-only line removed from a raw string", 'auto s = R"x(\n  \n)x";\n',
                 'auto s = R"x(\n)x";\n', "line 2 is inside a literal"),
                ("a comment before code on its line", "/* a */ int x;\n", "/* b */ int x;\n",
                 "line 1 is not a comment line"),
                ("a comment that swallows the next line", "// a\nint x;\n", "// a \\\nint x;\n",
                 "code outside comments changed"),
                ("a line spliced onto a comment line", "#define X 1 \\\n  // a\n", "#define X 1 \\\n  // b\n",
                 "line 2 is spliced to another"),
                ("a string that does not end", "// a\nauto s = \"x;\n", "// b\nauto s = \"x;\n",
                 "a comment or literal does not end"),
                ("line endings only", "int x;\r\n// a\r\n", "int x;\n// a\n", "")):
            with self.subTest(name):
                self.assertEqual(mutate_skip.comment_only(old, new, [re.compile("Testing:")]), says)


if __name__ == "__main__":
    unittest.main()
