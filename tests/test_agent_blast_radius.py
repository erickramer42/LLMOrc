"""precheck's blast-radius note: the features a range touches, from the stored index, never a gate."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import blast_radius, features, precheck  # noqa: E402


def rows(n):
    return [{"id": f"f{i:02d}", "entry": f"e{i}", "files": [f"src/{i}.cpp"], "core": []} for i in range(n)]


class BlastRadiusTest(unittest.TestCase):
    def block(self, text, changed):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "p.json")
            if text is not None:
                path.write_text(text, encoding="utf-8")
            with mock.patch.object(features, "default_path", return_value=path):
                return blast_radius.block("p", changed, precheck.Result)

    def test_lists_touched_features_and_caps(self):
        report = json.dumps({"features": rows(13)})
        got = self.block(report, [f"src/{i}.cpp" for i in range(13)])
        self.assertEqual(got.status, "note")
        self.assertEqual(got.detail[0], "13 features touch 13 paths")
        self.assertEqual(len(got.detail), 12)
        self.assertEqual(got.detail[-1], "+3 more")
        self.assertEqual(self.block(report, ["src/1.cpp"]).detail[1], "f01: e1 (own)")

    def test_skips_without_index_or_touch(self):
        self.assertIsNone(self.block(None, ["src/1.cpp"]))
        self.assertIsNone(self.block(json.dumps({"features": rows(2)}), ["docs/x.md"]))

    def test_unreadable_index_names_the_fix(self):
        got = self.block("{not json", ["src/1.cpp"])
        self.assertIn("features --project p --write", got.detail[0])
        self.assertFalse(precheck.failed([got]))


if __name__ == "__main__":
    unittest.main()
