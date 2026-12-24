"""No function in llmorch is longer than 80 lines (docstring included)."""

import clean_env  # noqa: F401  # isort: skip
import ast
import unittest
from pathlib import Path

MAX_LINES = 80
ROOT = Path(__file__).resolve().parent.parent / "llmorch"


class FunctionLengthTest(unittest.TestCase):
    def test_no_function_over_limit(self):
        over = []
        for path in sorted(ROOT.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    length = node.end_lineno - node.lineno + 1
                    if length > MAX_LINES:
                        over.append(f"{path.name}:{node.lineno} {node.name} {length}")
        self.assertEqual(over, [])


if __name__ == "__main__":
    unittest.main()
