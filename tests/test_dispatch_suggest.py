"""The plan's model and effort suggestion from past merged jobs; the tag always stands."""

import clean_env  # noqa: F401  # isort: skip
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_queue, dispatch_suggest  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

SHORT = "fix the thing"


def past(model="sonnet", effort="low", area="ui", text=SHORT, state="merged", wall=10.0, **kw):
    return {"item": "p", "round": 0, "state": state, "kind": "task", "area": area, "text": text, "model": model, "effort": effort,
            "wall_min": wall, **kw}


def item(model="opus", effort="high", area="ui", text=SHORT):
    return dispatch_queue.Item("x", text, model, effort, False, area, 1)


class Suggest(unittest.TestCase):
    def test_the_common_pair_of_merged_jobs_in_the_same_area_and_size_is_offered(self):
        records = [past(wall=8), past(wall=12), past(model="opus", effort="high")]
        self.assertEqual(dispatch_suggest.suggest(item(), records),
                         "sonnet low: 2 of 3 merged short jobs in area ui, median 10 min")

    def test_nothing_is_offered_without_enough_matching_history(self):
        cases = {
            "one job": [past()],
            "another area": [past(area="db"), past(area="db")],
            "another size": [past(text="x" * 300), past(text="x" * 300)],
            "not merged": [past(state="blocked"), past(state="closed")],
            "a fix job": [past(kind="fix"), past(kind="fix")],
            "the tag already matches": [past(), past()],
        }
        for name, records in cases.items():
            with self.subTest(name):
                self.assertIsNone(dispatch_suggest.suggest(item(model="sonnet", effort="low") if name.endswith("matches") else item(), records))
        self.assertIsNone(dispatch_suggest.suggest(item(area=None), [past(area=None), past(area=None)]))

    def test_plan_prints_the_suggestion_under_the_item_and_leaves_the_tag(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_config(Path(tmp))
            said = []
            lines = [f"- {SHORT} [ready: opus high area=ui]"]
            with mock.patch.object(dispatch, "lines_of", return_value=lines):
                dispatch.show_plan(cfg, [past(), past()], said.append, None)
            self.assertIn(": opus high area=ui -> starts", said[0])
            self.assertEqual(said[1], "  suggestion (the tag stands): sonnet low: 2 of 2 merged short jobs in area ui, median 10 min")


if __name__ == "__main__":
    unittest.main()
