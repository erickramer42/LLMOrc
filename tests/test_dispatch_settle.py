"""A fix round that is not due: a merged or closed pull request settles the record, review items that no longer hold settle it, and the brief carries what a person wrote."""

import clean_env  # noqa: F401  # isort: skip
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

from agent_tools import brief_pr, owner, review  # noqa: E402
from tasks import dispatch_end, dispatch_run, dispatch_state, pr_hand_check  # noqa: E402
from tasks.board import Board  # noqa: E402
from tasks.dispatch_hub import Hub, HubError  # noqa: E402
from tests import dispatch_fakes  # noqa: E402
from tests.dispatch_fakes import FakeClient, FakeHub, completed, make_config, raw_pull  # noqa: E402

HEAD = "a" * 40
HELD = ["blocker a.py:1: first"]


def fix_rec(**kw):
    rec = dispatch_state.new_record("x", "fix", "do x", "sonnet", "high", False, None, 1)
    rec.update({"pr": 7, "head": HEAD, "lane": "dispatch1", "state": "held", **kw})
    return rec


class Setup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root, state_dir=self.root / "state")
        self.cfg.repo.mkdir(parents=True)
        self.sent = []


class NotDue(Setup):
    def start(self, hub, problem, items):
        popen = mock.Mock(return_value=SimpleNamespace(pid=4242))
        rec = fix_rec()
        with mock.patch.object(dispatch_end, "held_items", return_value=items):
            out = dispatch_run.start_fix(self.cfg, hub, rec, [rec], problem, lambda key, text: text, popen)
        return out, rec, popen

    def test_a_pull_request_that_needs_nothing_settles_even_at_the_rounds_cap(self):
        held = "held: 1 review items hold at the head: blocker a.py:1: first"
        cases = [
            ("merged", raw_pull(state="MERGED"), "red", [], "merged"),
            ("nothing holds", raw_pull(review="APPROVED"), held, [], "armed"),
            ("an item still holds", raw_pull(review="APPROVED"), held, HELD, "blocked"),
        ]
        for name, pull, problem, items, state in cases:
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / f"cap-{name.replace(' ', '-')}")
                prior = [fix_rec(round=n) for n in (1, 2)]
                rec = fix_rec()
                popen = mock.Mock()
                with mock.patch.object(dispatch_end, "held_items", return_value=items):
                    out = dispatch_run.start_fix(self.cfg, FakeHub(pull), rec, [rec, *prior], problem, lambda key, text: text, popen)
                self.assertEqual((rec["state"], popen.called), (state, False), out)

    def test_a_fix_round_starts_only_when_something_still_needs_fixing(self):
        held = "held: 1 review items hold at the head: blocker a.py:1: first"
        cases = [
            ("merged", raw_pull(state="MERGED"), "red", [], "merged", False),
            ("closed", raw_pull(state="CLOSED"), "held", HELD, "closed", False),
            ("nothing holds", raw_pull(review="APPROVED"), held, [], "armed", False),
            ("an item still holds", raw_pull(review="APPROVED"), held, HELD, "held", True),
            ("the head moved", raw_pull(head="b" * 40, review="APPROVED"), held, [], "held", True),
            ("red is not a review item", raw_pull(review="APPROVED"), "red", [], "held", True),
            ("the review still asks for changes", raw_pull(review="CHANGES_REQUESTED"), held, [], "held", True),
        ]
        for name, pull, problem, items, state, launched in cases:
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / f"state-{name.replace(' ', '-')}")
                out, rec, popen = self.start(FakeHub(pull), problem, items)
                self.assertEqual((rec["state"], popen.called), (state, launched), out)


class StaleDecision(Setup):
    start = NotDue.start

    def test_a_request_for_changes_made_at_an_earlier_head_does_not_start_a_model_round_with_nothing_to_fix(self):
        held = "held"
        cases = [
            ("an earlier head", {7: ["b" * 40]}, "armed", False),
            ("this head", {7: [HEAD]}, "held", True),
            ("one reviewer at an earlier head and one at this head", {7: ["b" * 40, HEAD]}, "held", True),
            ("heads unknown", {}, "held", True),
        ]
        for name, heads, state, launched in cases:
            with self.subTest(name):
                self.cfg = make_config(self.root, state_dir=self.root / f"stale-{name.replace(' ', '-')}")
                hub = FakeHub(raw_pull(review="CHANGES_REQUESTED"))
                hub.changes = heads
                out, rec, popen = self.start(hub, held, [])
                self.assertEqual((rec["state"], popen.called), (state, launched), out)

    def test_an_unreadable_review_list_leaves_the_decision_as_trouble(self):
        hub = FakeHub(raw_pull(review="CHANGES_REQUESTED"))
        hub.changes = {7: ["b" * 40]}
        pull = hub.view(7)
        self.assertIsNone(dispatch_end.trouble_now(hub, pull))
        hub.down = True
        self.assertEqual(dispatch_end.trouble_now(hub, pull), "held")


class ChangeHeads(unittest.TestCase):
    def test_a_reviewers_newest_approval_request_or_dismissal_decides_and_a_comment_does_not(self):
        rows = [
            {"user": {"login": "ann"}, "state": "CHANGES_REQUESTED", "commit_id": "c1"},
            {"user": {"login": "ann"}, "state": "COMMENTED", "commit_id": "c2"},
            {"user": {"login": "bob"}, "state": "CHANGES_REQUESTED", "commit_id": "c1"},
            {"user": {"login": "bob"}, "state": "DISMISSED", "commit_id": "c1"},
            {"user": {"login": "cy"}, "state": "CHANGES_REQUESTED", "commit_id": "c1"},
            {"user": {"login": "cy"}, "state": "APPROVED", "commit_id": "c2"},
            {"user": {"login": "di"}, "state": "CHANGES_REQUESTED", "commit_id": "c3"},
        ]
        run = mock.Mock(return_value=completed(json.dumps(rows)))
        self.assertEqual(Hub("o/r", run=run).change_heads(7), ["c1", "c3"])
        self.assertIn("repos/o/r/pulls/7/reviews?per_page=100&page=1", run.call_args[0][0])
        with self.assertRaises(HubError):
            Hub("o/r", run=mock.Mock(return_value=completed("[1]"))).change_heads(7)


class Runner(Setup):
    def run_fix(self, hub, code=0):
        rec = fix_rec(state="running")
        created = []

        def git(args, **kw):
            if "rev-parse" in args and "--git-common-dir" not in args:
                return completed(HEAD + "\n")
            if "worktree" in args and "add" in args:
                Path(args[args.index("add") + 3]).mkdir(parents=True, exist_ok=True)
            return completed("")

        def popen(argv, **kw):
            created.append(argv)
            return FakeClient([], code)

        with mock.patch("tasks.dispatch_job.footer", return_value="You are dispatch1.\n\nTask: x"):
            out = dispatch_run.run_job(self.cfg, mock.Mock(), rec, hub, lambda key, text: self.sent.append(text) or text,
                                       run=git, popen=popen, fill=lambda: self.sent.append("fill"))
        return out, created

    def test_a_pull_request_merged_before_the_start_runs_no_client(self):
        out, created = self.run_fix(FakeHub(raw_pull(state="MERGED")))
        self.assertEqual((out["state"], out["note"], created, self.sent), ("merged", None, [], ["fill"]))

    def test_a_pull_request_merged_during_the_round_settles_instead_of_failing(self):
        class Flips(FakeHub):
            def view(self, number):
                pull = super().view(number)
                self.pulls[number]["state"] = "MERGED"
                return pull

        out, created = self.run_fix(Flips(raw_pull()), code=3)
        self.assertEqual((out["state"], len(created)), ("merged", 1))
        self.assertIsNone(out["note"])


class Said(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict("os.environ", {"LLMORCH_RECORDS_DIR": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.board = Board(Path(self.tmp.name) / "tasks")
        self.proj = SimpleNamespace(github="o/demo")
        self.answer = SimpleNamespace(pr=7, head=HEAD)

    def posted(self, *records):
        patch = mock.patch.object(review, "posted", return_value=list(records))
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_brief_carries_the_latest_changes_requested_body_and_the_hand_check_body(self):
        self.posted({"review": {"event": "REQUEST_CHANGES", "body": "older text"}},
                    {"review": {"event": "REQUEST_CHANGES", "body": "fix the\nbounds   first"}},
                    {"review": {"event": "COMMENT", "body": "a later comment"}})
        pr_hand_check.record(self.board, "o/demo", 7, HEAD, "the owner wrote this", [])
        self.assertEqual(brief_pr.said_lines(self.proj, self.answer), [
            "latest review asked for changes:", "  fix the bounds first",
            "hand check at the head:", "  the owner wrote this"])

    def test_nothing_is_said_when_no_person_wrote_anything_at_the_head(self):
        self.posted({"review": {"event": "APPROVE", "body": "ok"}})
        pr_hand_check.record(self.board, "o/demo", 7, "b" * 40, "another head", [])
        self.assertEqual(brief_pr.said_lines(self.proj, self.answer), [])

    def test_a_long_body_is_cut_to_its_lines_and_scoped_briefs_leave_it_out(self):
        self.posted({"review": {"event": "REQUEST_CHANGES", "body": "word " * 400}})
        said = brief_pr.said_lines(self.proj, self.answer)
        self.assertEqual(len(said), brief_pr.SAID_LINES + 1)
        self.assertTrue(said[-1].endswith("..."))
        answer = SimpleNamespace(pr=7, state="open", head=HEAD, title="t", branch="b", holders=[], cross_repo=False)
        with mock.patch.object(review, "report", return_value=SimpleNamespace(items=[])), \
                mock.patch.object(review, "repo_at"), mock.patch.object(owner, "find", return_value=answer), \
                mock.patch.object(owner, "where", return_value="tree"), \
                mock.patch.object(brief_pr, "ci_lines", return_value=[]):
            plain = brief_pr.task(self.proj, 7)
            scoped = brief_pr.task(self.proj, 7, None, ["x.py:1"], "")
        self.assertIn("latest review asked for changes:", plain)
        self.assertNotIn("asked for changes", scoped)


def setUpModule():
    dispatch_fakes.unguarded()


if __name__ == "__main__":
    unittest.main()
