"""json_entries: which entries a change to a JSON file touches, and whether two changes share one."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import json_entries  # noqa: E402

BASE = {"limits": {"x": 1, "y": 2}, "tags": ["p", "q"], "models": [{"id": "a", "n": 1}, {"id": "b", "n": 2}]}


def change(**edits) -> tuple:
    return json.dumps(BASE), json.dumps({**BASE, **edits})


class SeparateTests(unittest.TestCase):

    def test_two_changes_share_an_entry_when_one_path_is_or_holds_the_other(self):
        models = BASE["models"]
        cases = [
            ("separate keys of one object", change(limits={"x": 5, "y": 2}), change(limits={"x": 1, "y": 6}), True),
            ("the same key added by both", change(limits={"x": 1, "y": 2, "z": 3}), change(limits={"x": 1, "y": 2, "z": 4}),
             False),
            ("a whole object replaced and a key in it changed", change(limits=[]), change(limits={"x": 5, "y": 2}), False),
            ("separate ids of a list of objects, one moved in the list", change(models=[models[1], {"id": "a", "n": 5}]),
             change(models=models + [{"id": "c", "n": 3}]), True),
            ("one id changed by both", change(models=[{"id": "a", "n": 5}, models[1]]),
             change(models=[{"id": "a", "n": 6}, models[1]]), False),
            ("separate items of a list with no ids, which is one entry", change(tags=["p", "r"]), change(tags=["o", "q"]),
             False),
            ("a list whose ids repeat, which is one entry", change(models=models + [{"id": "a"}]),
             change(models=[{"id": "a", "n": 1}, {"id": "b", "n": 7}]), False),
            ("a text that does not parse", change(limits={"x": 5, "y": 2}), (json.dumps(BASE), "{"), False),
        ]
        for name, earlier, later, separate in cases:
            with self.subTest(name):
                self.assertEqual(json_entries.separate(earlier, later), separate)
                self.assertEqual(json_entries.separate(later, earlier), separate)


if __name__ == "__main__":
    unittest.main()
