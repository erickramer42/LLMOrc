"""Tests of the text check before a post: held text never reaches gh, and the fixed texts pr-watch posts pass it."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import prose_tells  # noqa: E402
from tasks import dispatch_drop, post_text, pr_armed_approval, pr_dismiss, pr_escalate, pr_labels  # noqa: E402
from tasks.board import Board, TaskError  # noqa: E402
from tasks.dispatch_config import DispatchError  # noqa: E402
from tasks.dispatch_hub import Hub, HubError, TextHeld  # noqa: E402
from tests.dispatch_fakes import completed  # noqa: E402

DIRTY = "A robust fix " + chr(0x2014) + " see it."
CLEAN = "fix(x): keep the counter\n"


class FakeGitHub:
    def __init__(self):
        self.comments, self.removed = [], []

    def comment(self, number, text):
        self.comments.append((number, text))

    def remove_label(self, number, name):
        self.removed.append((number, name))


class HubWrites(unittest.TestCase):
    def setUp(self):
        self.run = mock.Mock(return_value=completed("https://github.com/o/r/pull/7\n"))
        acts = tempfile.TemporaryDirectory()
        self.addCleanup(acts.cleanup)
        self.hub = Hub("o/r", run=self.run, acts=Path(acts.name))
        patch = mock.patch("tasks.dispatch_hub.stop_writes.check")
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_title_body_or_comment_the_rules_hit_is_held_and_gh_never_runs(self):
        cases = [("a body", lambda: self.hub.create("b", "fix(x): keep it", DIRTY, "dev", [])),
                 ("a title", lambda: self.hub.create("b", "fix(x): a robust counter", "Keeps it.\n", "dev", [])),
                 ("an edited body", lambda: self.hub.edit_body(7, DIRTY)),
                 ("an edited body and title", lambda: self.hub.edit_text(7, "fix(x): keep it", DIRTY)),
                 ("an edited title", lambda: self.hub.edit_text(7, "fix(x): a robust counter", "Keeps it.\n")),
                 ("a closing comment", lambda: self.hub.close(7, DIRTY))]
        for name, write in cases:
            with self.subTest(name), self.assertRaises(TextHeld) as held:
                write()
            self.assertIsInstance(held.exception, HubError)
            self.assertIn("held for a person, nothing posted", str(held.exception))
        self.run.assert_not_called()

    def test_clean_text_posts(self):
        self.assertEqual(self.hub.create("b", "a batch title, not a subject", "Keeps the counter.\n", "dev", []), 7)
        self.hub.edit_body(7, "Design intent: keep the counter.\n\nKeeps it.\n")
        self.hub.close(7, "superseded by the batch")
        self.hub.edit_text(7, "fix(x): keep the counter", "Keeps it.\n")
        self.assertEqual(self.run.call_count, 4)
        self.assertEqual(self.run.call_args.args[0][:5], ["gh", "pr", "edit", "7", "--repo"])
        self.assertIn("--title", self.run.call_args.args[0])

    def test_a_held_closing_comment_leaves_the_drop_undone(self):
        hub = mock.Mock()
        hub.close.side_effect = TextHeld("the comment closing #7", [("comment", prose_tells.check_review(DIRTY)[0])])
        rec = {"item": "i", "round": 0, "state": "blocked", "pr": 7}
        with mock.patch("tasks.dispatch_drop.dispatch_state.latest", return_value=rec), \
                mock.patch("tasks.dispatch_drop.dispatch_state.read_all", return_value=[]), \
                mock.patch("tasks.dispatch_drop.dispatch_state.start_lock", return_value=contextlib.nullcontext()), \
                mock.patch("tasks.dispatch_drop._pull_open", return_value=True), \
                self.assertRaisesRegex(DispatchError, "not closed, record unchanged: .*held for a person"):
            dispatch_drop.drop(SimpleNamespace(state_dir=Path(".")), "i", DIRTY, lambda s: None, hub, close=True)
        self.assertEqual(rec["state"], "blocked")


class PrWatchText(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.board = Board(Path(tmp.name) / "tasks")
        self.proj = SimpleNamespace(name="demo")

    def test_a_label_answer_the_rules_hit_is_not_commented_and_the_label_stays(self):
        gh = FakeGitHub()
        with self.assertRaises(post_text.TextHeld) as held:
            pr_labels._answer(self.board, self.proj, gh, 5, "hold", "hold-me", "a" * 40, lambda: DIRTY)
        self.assertNotIsInstance(held.exception, TaskError)
        self.assertEqual((gh.comments, gh.removed), ([], []))

    def test_a_held_label_comment_on_a_closed_pull_request_is_recorded(self):
        gh = FakeGitHub()
        gh.closed_labeled = lambda name: [9]
        proj = SimpleNamespace(name="demo", pr_labels=[("hold", "hold-me")])
        with mock.patch.object(pr_labels, "CLOSED_TEXT", DIRTY):
            line, = pr_labels.closed(self.board, proj, gh)
        self.assertTrue(line.startswith("#9 text check: the comment answering label hold-me held"), line)
        kept = json.loads(post_text.path(self.board.dir.parent).read_text(encoding="utf-8"))["demo"]["9"]
        self.assertEqual((kept["head"], gh.comments, gh.removed), (pr_labels.CLOSED, [], []))

    def test_the_fixed_texts_pr_watch_posts_pass_the_rules(self):
        texts = [pr_armed_approval.BODY.format(head="a" * 12, owner="someone", passed="every check passed"),
                 pr_dismiss.MESSAGE.format(id=12, event="APPROVE", head="a" * 12),
                 pr_escalate.HOLD, "Concerns decided by hand after the review:",
                 "decided by hand (C1): kept as it is", pr_labels.CLOSED_TEXT, post_text.fixed(5)]
        for text in texts:
            with self.subTest(text):
                self.assertEqual(prose_tells.check_review(text), [])

    def test_the_fixed_request_for_changes_carries_only_the_number(self):
        self.assertEqual(post_text.fixed(5),
                         "Pull request #5: a review is held for a person; see the project's text holds.")


if __name__ == "__main__":
    unittest.main()
