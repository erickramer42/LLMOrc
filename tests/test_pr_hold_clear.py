"""pr-hold-clear: a coordinator's hand refutation clears a holding review item at one head, never a safety pull request's, on Havne pull request #126's fixtures."""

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

from agent_tools import brief_pr, review, review_cleared  # noqa: E402
from tasks import dispatch_end, dispatch_hub, pr_hold_clear  # noqa: E402
from tests.dispatch_fakes import make_config, raw_pull  # noqa: E402
from tests.test_agent_review import GITHUB, LAST, clone, git, head_files, records  # noqa: E402

REASON = "the flow is bounded by the caller"
PLAIN = {"labels": [], "files": ["docs/a.md"]}


class ClearTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / "clone").mkdir()
        self.sha = clone(self.tmp / "clone", head_files())
        records(self.tmp / "records", lambda name, record: None if name == LAST else record | {"head": self.sha})
        self.projects = self.tmp / "projects.json"
        self.projects.write_text(json.dumps({"projects": {"havne": {
            "root": str(self.tmp / "clone"), "github": GITHUB,
            "coordination": {"lane_prefix": "lane", "coordinator": "lane1", "state_dir": str(self.tmp),
                             "safety_globs": ["app/**"], "safety_label": "safety"}}}}), encoding="utf-8")
        patcher = mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.projects),
                                               "LLMORCH_RECORDS_DIR": str(self.tmp / "records")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def report(self, at=None):
        return review.report(GITHUB, 126, "open", review.repo_at(review.project("havne"), at or self.sha))

    def holding(self):
        held = [i for i in self.report().items if i.state == review.HOLDS]
        return held, self.report().items.index(held[0]) + 1

    def clear(self, number, pull=None, quote=None, **kw):
        item = self.report().items[number - 1]
        return pr_hold_clear.clear("havne", 126, number, kw.pop("reason", REASON), quote or item.quote,
                                   head=self.sha, pull=pull or PLAIN, **kw)

    def test_a_cleared_hold_stops_holding_at_its_head_and_keeps_the_quote_and_head_it_was_read_at(self):
        held, number = self.holding()
        out = self.clear(number)
        self.assertEqual((out["head"], out["file"]), (self.sha, held[0].file))
        self.assertEqual([i for i in self.report().items if i.state == review.HOLDS], [])
        row = review_cleared.load(GITHUB, 126)[(held[0].file, held[0].quote)]
        self.assertEqual((row["head"], row["by_quote"], row["reason"]), (self.sha, held[0].quote, REASON))
        self.assertIn(f"cleared {held[0].file}", "\n".join(review.describe(self.report())))
        pull = dispatch_hub._pull(raw_pull(number=126, head=self.sha))
        cfg = make_config(self.tmp, github=GITHUB, project="havne")
        self.assertEqual(dispatch_end.held_items(cfg, pull), [])
        answer = SimpleNamespace(pr=126, state="open", head=self.sha)
        self.assertEqual(brief_pr.item_lines(review.project("havne"), answer), ["review items: none hold at the head"])

    def test_a_new_head_reopens_the_hold(self):
        held, number = self.holding()
        self.clear(number)
        self.assertEqual([i for i in self.report().items if i.state == review.HOLDS], [])
        root = self.tmp / "clone"
        git(root, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "next")
        newer = git(root, "rev-parse", "HEAD")
        self.assertNotEqual(newer, self.sha)
        reopened = [i for i in self.report(newer).items if i.state == review.HOLDS]
        self.assertEqual([i.quote for i in reopened], [i.quote for i in held])

    def test_a_blocker_pr_watch_posted_is_refused_and_points_to_the_hand_check_command(self):
        _, number = self.holding()
        rep = self.report()
        rep.items[number - 1].severity = "blocker"
        with mock.patch.object(review, "report", return_value=rep), \
                self.assertRaisesRegex(pr_hold_clear.ClearError, "pr-hand-check-blocker"):
            self.clear(number)
        self.assertEqual(review_cleared.load(GITHUB, 126), {})

    def test_a_safety_pull_request_a_quote_not_in_the_file_and_a_second_line_reason_are_refused(self):
        held, number = self.holding()
        for kw, message in (({"pull": {"labels": ["safety"], "files": []}}, "safety pull request"),
                            ({"pull": {"labels": [], "files": ["app/x.cpp"]}}, "safety pull request"), ({"quote": "not in the file"}, "not verbatim"),
                            ({"reason": "a\nb"}, "one line"), ({"reason": " "}, "one line")):
            with self.subTest(message=message), self.assertRaisesRegex(pr_hold_clear.ClearError, message):
                self.clear(number, **kw)
        self.assertEqual(review_cleared.load(GITHUB, 126), {})
        self.assertEqual(len([i for i in self.report().items if i.state == review.HOLDS]), len(held))

    def test_an_item_that_does_not_hold_and_a_missing_item_are_refused(self):
        _, number = self.holding()
        self.clear(number)
        for item, message in ((number, "does not hold"), (99, "item 99 is not one")):
            with self.subTest(item=item), self.assertRaisesRegex(pr_hold_clear.ClearError, message):
                pr_hold_clear.clear("havne", 126, item, REASON, "q", head=self.sha, pull=PLAIN)

    def test_an_unreadable_label_list_clears_nothing(self):
        _, number = self.holding()
        failing = mock.Mock(side_effect=dispatch_hub.HubError("gh down"))
        with mock.patch.object(pr_hold_clear.Hub, "view", failing), \
                self.assertRaisesRegex(pr_hold_clear.ClearError, "could not be read, nothing cleared"):
            pr_hold_clear.clear("havne", 126, number, REASON, "q", head=self.sha)
        self.assertEqual(review_cleared.load(GITHUB, 126), {})


if __name__ == "__main__":
    unittest.main()
