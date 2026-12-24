"""pr-decide: an owner decision joins the project's decided rules and its review item stops holding, on Havne pull request #126's fixtures."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from agent_tools import brief_pr, review  # noqa: E402
from llmorch import decisions  # noqa: E402
from tasks import dispatch_end, dispatch_hub, pr_decide  # noqa: E402
from tests.dispatch_fakes import make_config, raw_pull  # noqa: E402
from tests.test_agent_review import GITHUB, LAST, clone, head_files, records  # noqa: E402

BOARD = "# Coordination\r\n\r\n## Owner\r\n\r\n- Decided 12-20: older rule. Decided 12-19: x.\r\n- Safety: keep it.\r\n## Open\r\n- item\r\n"


class DecideTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / "clone").mkdir()
        self.sha = clone(self.tmp / "clone", head_files())
        records(self.tmp / "records", lambda name, record: None if name == LAST else record | {"head": self.sha})
        self.board = self.tmp / "coordination.md"
        self.board.write_bytes(BOARD.encode("utf-8"))
        self.projects = self.tmp / "projects.json"
        self.log = self.tmp / "decided.md"
        self.projects.write_text(json.dumps({"projects": {"havne": {
            "root": str(self.tmp / "clone"), "github": GITHUB,
            "decisions": {"source": str(self.board), "kind": "board", "log": "decided.md"}}}}),
            encoding="utf-8")
        patcher = mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.projects),
                                               "LLMORCH_RECORDS_DIR": str(self.tmp / "records")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def decide(self, item=1, why="Keep it: the flow is bounded elsewhere."):
        return pr_decide.decide("havne", 126, item, why, head=self.sha, today="12-20")

    def report(self):
        return review.report(GITHUB, 126, "open", review.repo_at(review.project("havne"), self.sha))

    def holding(self):
        return [i for i in self.report().items if i.state == review.HOLDS]

    def test_a_decision_is_kept_in_the_record_never_on_the_board_and_the_item_stops_holding(self):
        held = self.holding()[0]
        number = self.report().items.index(held) + 1
        out = self.decide(number)
        self.assertEqual(self.board.read_bytes().decode("utf-8"), BOARD)
        self.assertTrue(self.log.read_text(encoding="utf-8").startswith(f"## {out['decision']}\nPR #126"))
        section = decisions.load(review.project("havne").decisions)
        self.assertRegex(section.text, rf"\[{out['decision']}\] PR #126 .*Decided: Keep it")
        self.assertLess(section.text.index("Keep it"), section.text.index("older rule"))
        self.assertEqual(section.report["total"], 3)
        self.assertEqual(self.holding(), [])
        item = next(i for i in self.report().items if i.decision)
        self.assertEqual((item.state, item.decision), (review.DECIDED, out["decision"]))
        self.assertIn(f"decided {out['decision']} app/operationflow.cpp:3", "\n".join(review.describe(self.report())))
        as_json = review.as_json(self.report())["items"]
        self.assertEqual([i["decision"] for i in as_json].count(out["decision"]), 1)

    def test_a_decision_attaches_to_its_item_whatever_its_quote_state(self):
        """A person decides an item whose quote is gone at the head (pr-decide keys the decision by file and quote):
        the review shows it decided under that id, never as open, and a second decision on it is refused."""
        items = self.report().items
        gone = next(i for i in items if i.state in (review.QUOTE_GONE, review.FILE_GONE))
        number = items.index(gone) + 1
        out = self.decide(number)
        item = self.report().items[number - 1]
        self.assertEqual((item.state, item.decision, out["line"]), (review.DECIDED, out["decision"], None))
        with self.assertRaisesRegex(pr_decide.DecideError, "already decided"):
            self.decide(number, "again")

    def test_a_decided_item_is_skipped_by_the_brief_and_the_held_items_of_a_job(self):
        number = self.report().items.index(self.holding()[0]) + 1
        pull = dispatch_hub._pull(raw_pull(number=126, head=self.sha))
        cfg = make_config(self.tmp, github=GITHUB, project="havne")
        answer = SimpleNamespace(pr=126, state="open", head=self.sha)
        proj = review.project("havne")
        self.assertEqual(len(dispatch_end.held_items(cfg, pull)), 1)
        self.assertIn("holding at the head (1)", " ".join(brief_pr.item_lines(proj, answer)))
        self.decide(number)
        self.assertEqual(dispatch_end.held_items(cfg, pull), [])
        self.assertEqual(brief_pr.item_lines(proj, answer), ["review items: none hold at the head"])

    def test_a_second_decision_on_the_same_item_a_missing_item_and_no_reason_are_refused(self):
        number = self.report().items.index(self.holding()[0]) + 1
        self.decide(number)
        for item, why, message in ((number, "again", "already decided"), (9, "x", "item 9 is not one"),
                                   (number, " ", "say why")):
            with self.subTest(item=item), self.assertRaisesRegex(pr_decide.DecideError, message):
                self.decide(item, why)
        self.assertEqual(self.board.read_bytes().decode("utf-8"), BOARD)

    def test_a_board_source_with_no_log_is_refused_and_nothing_is_written(self):
        self.projects.write_text(json.dumps({"projects": {"havne": {
            "root": str(self.tmp / "clone"), "github": GITHUB,
            "decisions": {"source": str(self.board), "kind": "board"}}}}), encoding="utf-8")
        with self.assertRaisesRegex(pr_decide.DecideError, "no decisions.log"):
            self.decide(self.report().items.index(self.holding()[0]) + 1)
        self.assertEqual(self.board.read_bytes().decode("utf-8"), BOARD)
        self.assertEqual(len(self.holding()), 1)

    def test_the_byte_cap_holds_across_the_log_and_the_source_with_the_truncation_line(self):
        self.log.write_text("".join(f"## l{n}\nlog decision {n} " + "x" * 120 + "\n\n" for n in range(6)),
                            encoding="utf-8")
        rule = review.project("havne").decisions._replace(max_bytes=decisions.MIN_MAX_BYTES)
        found = decisions.load(rule)
        self.assertEqual(found.report["total"], 8)
        self.assertLess(found.report["shown"], 8)
        self.assertLessEqual(found.report["bytes"], decisions.MIN_MAX_BYTES)
        self.assertIn("log decision 0", found.text)
        self.assertIn("[Truncated: the newest", found.text)

    def test_a_project_with_no_decisions_block_still_records_and_leaves_the_board_alone(self):
        self.projects.write_text(json.dumps({"projects": {"havne": {
            "root": str(self.tmp / "clone"), "github": GITHUB}}}), encoding="utf-8")
        number = self.report().items.index(self.holding()[0]) + 1
        self.decide(number)
        self.assertEqual(self.holding(), [])
        self.assertEqual(self.board.read_bytes().decode("utf-8"), BOARD)


class AddTest(unittest.TestCase):
    def rule(self, text, kind, log=False):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        source = tmp / "d.md"
        source.write_bytes(text.encode("utf-8"))
        return decisions.Rule(source, kind, log=tmp / "log.md" if log else None)

    def test_each_source_kind_shows_the_added_decision_first_under_the_returned_id(self):
        cases = [("board", "## Owner\n- Decided 12-01: old one.\n", True),
                 ("file", "# Rules\n- old one\n", False),
                 ("file", "## r1\nold one\n", False),
                 ("file", "## r1\nold one\n", True)]
        for kind, text, log in cases:
            with self.subTest(kind=kind, text=text, log=log):
                rule = self.rule(text, kind, log)
                before = rule.source.read_bytes()
                ident = decisions.add(rule, "new  one\nhere", "12-20")
                found = decisions.load(rule)
                self.assertEqual(found.report["total"], 2)
                self.assertRegex(found.text, rf"\[{ident}\] .*new one here")
                self.assertLess(found.text.index("new one here"), found.text.index("old one"))
                self.assertEqual(rule.source.read_bytes() != before, not log)

    def test_a_board_with_no_log_is_refused_and_left_alone(self):
        rule = self.rule("## Owner\n- Decided 12-01: x.\n", "board")
        with self.assertRaisesRegex(ValueError, "no decisions.log"):
            decisions.add(rule, "x", "12-20")
        self.assertEqual(rule.source.read_text(encoding="utf-8"), "## Owner\n- Decided 12-01: x.\n")


if __name__ == "__main__":
    unittest.main()
