"""A job pull request marked folded or held for merge order is not counted against max_open."""

import clean_env  # noqa: F401  # isort: skip
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch, dispatch_mark, dispatch_queue, dispatch_state  # noqa: E402
from tasks.dispatch_config import DispatchError  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402


def job(item, pr, rnd=0, **kw):
    rec = dispatch_state.new_record(item, "task" if rnd == 0 else "fix", f"do {item}", "opus", "medium", False, None, rnd)
    rec.update(state="draft", pr=pr, **kw)
    return rec


class Mark(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_config(Path(self.tmp.name))
        self.item = dispatch_queue.Item("next", "do next", "sonnet", "low", False, None, 1)

    def blocker(self, records, max_open=2):
        entries, _ = dispatch_queue.plan([self.item], records, 9, max_open)
        return entries[0].blocker

    def test_a_marked_pull_request_is_not_counted_and_the_others_still_are(self):
        full = [job("a", 11), job("b", 12)]
        self.assertIn("2 job pull requests are open", self.blocker(full))
        for kind in dispatch_state.CAP_SKIPS:
            with self.subTest(kind):
                self.assertIsNone(self.blocker([job("a", 11, cap_skip=kind), job("b", 12)]))
        self.assertIn("2 job pull requests", self.blocker([job("a", 11, cap_skip="folded"), job("b", 12), job("c", 13)]))
        self.assertIn("job pull requests", self.blocker([job("a", 11, cap_skip="other"), job("b", 12)]))

    def test_a_fix_round_of_a_marked_pull_request_stays_uncounted(self):
        records = [job("a", 11, cap_skip="held"), job("a", 11, 1), job("b", 12)]
        self.assertIsNone(self.blocker(records))

    def test_the_command_marks_every_record_of_the_pull_request_by_number_or_item_and_clears_it(self):
        for rec in (job("a", 11), job("a", 11, 1), job("b", 12)):
            dispatch_state.write(self.cfg.state_dir, rec)
        said = []
        dispatch_mark.mark(self.cfg, "11", "folded", " into #12 ", False, said.append)
        marked = {(r["item"], r["round"]): r.get("cap_skip") for r in dispatch_state.read_all(self.cfg.state_dir)}
        self.assertEqual(marked, {("a", 0): "folded", ("a", 1): "folded", ("b", 0): None})
        self.assertEqual(said, ["#11 (a) marked folded: max_open no longer counts it (into #12)"])
        lines = []
        dispatch.status(self.cfg, lines.append, every=True)
        self.assertEqual(sum("folded: max_open does not count it" in x for x in lines), 2)
        dispatch_mark.mark(self.cfg, "a", None, "", True, said.append)
        self.assertEqual({r.get("cap_skip") for r in dispatch_state.read_all(self.cfg.state_dir)}, {None})
        self.assertEqual(said[-1], "#11 (a) counts against max_open again")

    def test_the_command_refuses_an_unknown_pull_request_a_job_without_one_and_a_bad_choice(self):
        dispatch_state.write(self.cfg.state_dir, job("a", None))
        for target, kind, clear, why in (("99", "held", False, "not a dispatcher job's pull request"), ("a", "held", False, "no pull request number"),
                                         ("11", None, False, "not both or neither"), ("11", "held", True, "not both or neither")):
            with self.subTest(target=target, kind=kind, clear=clear), self.assertRaisesRegex(DispatchError, why):
                dispatch_mark.mark(self.cfg, target, kind, "", clear, lambda text: None)


if __name__ == "__main__":
    unittest.main()
