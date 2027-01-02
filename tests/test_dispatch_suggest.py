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

    def test_the_cheapest_pair_with_three_clean_merges_is_offered_and_else_todays_answer(self):
        def merges(name, pair, costs, fix=None):
            """One merged item per cost; fix is the start_cause of a fix round the first of them ran."""
            rows = []
            for n, cost in enumerate(costs):
                task = dict(past(*pair), item=f"{name}{n}", cost=cost)
                rows.append(task)
                if fix and n == 0:
                    task["state"] = "ended"
                    rows.append(dict(task, state="merged", kind="fix", round=1, cost=0.5, start_cause=fix))
            return rows

        cheap, dear, usual = ("sonnet", "low"), ("opus", "medium"), ("fable", "max")
        unpriced = merges("u", usual, [0.0] * 5)
        priced = unpriced + merges("d", dear, [2.0] * 4)
        cases = {
            "cheaper with 3 clean merges, one after a conflict round": (priced + merges("c", cheap, [0.25] * 3, "conflict"), False, cheap, "$0.25"),
            "a conflict round counts in the cost": (priced + merges("c", cheap, [1.8, 1.8, 2.5], "conflict"), False, dear, "$2.00"),
            "cheaper with 2": (unpriced + merges("c", cheap, [0.25] * 2), False, usual, None),
            "cheaper with a fix round": (unpriced + merges("c", cheap, [0.25] * 3, "red CI"), False, usual, None),
            "a missing cost": (unpriced + merges("c", cheap, [0.25, 0.25, 0.0]), False, usual, None),
            "a safety item": (priced + merges("c", cheap, [0.25] * 3), True, usual, None),
            "no history": ([], False, None, None),
        }
        for name, (records, safety, pair, cost) in cases.items():
            with self.subTest(name):
                queued = item()._replace(safety=safety)
                said = dispatch_suggest.suggest(queued, records)
                applied = dispatch_suggest.basis("ui", SHORT, records, safety)
                if pair is None:
                    self.assertEqual((said, applied), (None, None))
                    continue
                self.assertEqual((said.split(":")[0], applied[:2]), (" ".join(pair), pair))
                for line in (said, applied[2]):
                    if cost:
                        self.assertRegex(line, rf"cheapest clean pair .*: \d clean merges, median \{cost}$")
                    else:
                        self.assertNotIn("cheapest", line)

    def test_plan_prints_the_suggestion_under_the_item_and_leaves_the_tag(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_config(Path(tmp))
            said = []
            lines = [f"- {SHORT} [ready: opus high area=ui]"]
            with mock.patch.object(dispatch, "lines_of", return_value=lines):
                dispatch.show_plan(cfg, [past(), past()], said.append, None)
            self.assertIn(": opus high area=ui -> starts", said[0])
            self.assertEqual(said[1], "  suggestion (the tag stands): sonnet low: 2 of 2 merged short jobs in area ui, median 10 min")

    def test_the_has_a_job_line_counts_the_items_and_names_them_only_when_asked(self):
        done = [past(item=f"job-{n}") for n in range(300)]
        lines = [f"- {SHORT} [ready: opus high area=ui]"]
        for label, names, want in (("plan names them", True, f"has a job: 300 ({', '.join(sorted(r['item'] for r in done))})"),
                                   ("fill counts them", False, "has a job: 300")):
            for route in ("show_plan", "fill"):
                with self.subTest(label, route=route), tempfile.TemporaryDirectory() as tmp:
                    cfg = make_config(Path(tmp))
                    said = []
                    with mock.patch.object(dispatch, "lines_of", return_value=lines):
                        if route == "show_plan":
                            dispatch.show_plan(cfg, done, said.append, None, names=names)
                        else:
                            (cfg.state_dir).mkdir(parents=True)
                            with mock.patch.object(dispatch.dispatch_state, "read_all", return_value=done):
                                dispatch.fill(cfg, said.append, True, free=lambda: 64.0, verbose=names)
                    self.assertEqual([s for s in said if s.startswith("has a job")], [want])


if __name__ == "__main__":
    unittest.main()
