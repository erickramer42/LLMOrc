"""tasks/json_edit.py: one value of a JSON text set, made or removed with every other byte of the text kept, and the edit parsing to what the same change of the parsed data gives."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import json_edit  # noqa: E402
from tasks.json_edit import DELETE  # noqa: E402

TWO = '{\n  "a": 1,\n  "b": {\n    "c": [\n      "x",\n      "y"\n    ],\n    "d": ["p", "q"],\n    "e": true\n  },\n  "f": {}\n}\n'


class Edit(unittest.TestCase):
    def test_a_change_leaves_every_other_byte_of_the_text(self):
        four = TWO.replace("  ", "    ")
        cases = [
            ("a scalar", TWO, ["a"], 2, TWO.replace('"a": 1', '"a": 2')),
            ("a nested scalar, four-space file", four, ["b", "e"], False, four.replace("true", "false")),
            ("an inline list stays inline", TWO, ["b", "d"], ["z"], TWO.replace('["p", "q"]', '["z"]')),
            ("a list over lines stays over lines", TWO, ["b", "c"], ["z"],
             TWO.replace('[\n      "x",\n      "y"\n    ]', '[\n      "z"\n    ]')),
            ("a key made in a multi-line object", TWO, ["b", "g"], 3, TWO.replace('"e": true', '"e": true,\n    "g": 3')),
            ("a key made in the root", TWO, ["h"], "s", TWO.replace('  "f": {}', '  "f": {},\n  "h": "s"')),
            ("a key made in an empty object", TWO, ["f", "k"], 1, TWO.replace('"f": {}', '"f": {\n    "k": 1\n  }')),
            ("a nested path made", TWO, ["m", "n", "o"], True,
             TWO.replace('  "f": {}', '  "f": {},\n  "m": {\n    "n": {\n      "o": true\n    }\n  }')),
            ("the first of several removed", TWO, ["a"], DELETE, TWO.replace('  "a": 1,\n', "")),
            ("the last of several removed", TWO, ["b", "e"], DELETE, TWO.replace(',\n    "e": true', "")),
            ("a member removed that is not there", TWO, ["b", "zz"], DELETE, TWO),
            ("a path through a missing object removed", TWO, ["zz", "y"], DELETE, TWO),
            ("a line end of CRLF kept", TWO.replace("\n", "\r\n"), ["a"], 2, TWO.replace("\n", "\r\n").replace('"a": 1', '"a": 2')),
            ("no space after the colon kept", '{"a":1,"b":{"c":2}}', ["b", "d"], 3, '{"a":1,"b":{"c":2,"d":3}}'),
            ("an inline root", '{"a": 1, "b": 2}', ["a"], DELETE, '{"b": 2}'),
        ]
        for name, text, path, value, want in cases:
            with self.subTest(name):
                got = json_edit.edit(text, path, value)
                self.assertEqual(got, want)
                self.assertEqual(json.loads(got), json_edit.put(json.loads(text), path, value))

    def test_an_object_the_removal_leaves_empty_goes_with_it_and_one_that_was_empty_stays(self):
        text = '{\n  "a": {\n    "b": {\n      "c": 1\n    }\n  },\n  "z": {}\n}\n'
        self.assertEqual(json_edit.edit(text, ["a", "b", "c"], DELETE), '{\n  "z": {}\n}\n')
        self.assertEqual(json_edit.edit(text, ["z", "q"], DELETE), text)
        self.assertEqual(json_edit.put({"a": {"b": {"c": 1}}, "z": {}}, ["a", "b", "c"], DELETE), {"z": {}})

    def test_the_value_at_a_path_and_a_root_that_is_no_object(self):
        self.assertEqual(json_edit.get({"a": {"b": 0}}, ["a", "b"]), 0)
        self.assertIs(json_edit.get({"a": {"b": 0}}, ["a", "x"]), DELETE)
        self.assertIs(json_edit.get({"a": 1}, ["a", "x"]), DELETE)
        with self.assertRaisesRegex(ValueError, "not a JSON object"):
            json_edit.edit("[1]", ["a"], 1)


if __name__ == "__main__":
    unittest.main()
