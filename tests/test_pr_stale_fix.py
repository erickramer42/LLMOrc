"""Tests of the fix round pr-watch starts for a pull request nobody works on after an hour: #595 (a hold whose reason names three steps), #601 (a wait on merge order) and a safety pull request."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import (  # noqa: E402
    dispatch_config,
    dispatch_m68,
    dispatch_state,
    pr_actions,
    pr_notify,
    pr_open_items,
    pr_stale,
    pr_stale_fix,
    pr_watch,
)
from tasks.board import TaskError  # noqa: E402
from tasks.dispatch_config import DispatchError  # noqa: E402
from test_pr_review import PullTestCase  # noqa: E402
from tests.dispatch_fakes import FakeHub, make_config, raw_pull  # noqa: E402

NOW = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
HEAD = "595" + "a" * 37
STEPS = "1. rebase on dev; 2. rerun the m68 replay; 3. update docs/usage.md"
FIX_HOLD = "fix: " + STEPS
RED = "checks failed: build=failure"
REQUESTED = "posted: REQUEST_CHANGES at " + HEAD[:12]
MERGE_ORDER = "reviewed: COMMENT at " + HEAD[:12] + "; not ready: waits for #600, open before it and changing src/a.py and 4 more"
OWNER_HOLD = "held: for the owner: decide whether the release waits"


def at(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def item(pr=595, state="held: " + FIX_HOLD, move="reviewer", since=13 * 60, head=HEAD, draft=False, need=None):
    return {"key": f"#{pr}", "what": "pull", "pr": pr, "head": head, "draft": draft, "move": move,
            "need": need or pr_actions.classify(state)[1], "state": state, "since": at(since)}


class Cases(PullTestCase):

    def setUp(self):
        super().setUp()
        self.session, self.sent, self.started = self.tmp / "session.json", [], []
        pr_notify.write_inbox(self.session, {pr_notify.SOCKET_VAR: "project-session", pr_notify.TOKEN_VAR: "t"}, NOW)
        self.configure(notify={"inbox_file": str(self.session)})
        self.cfg = make_config(self.tmp, fix_stale=True, owner="ana")
        self.busy, self.hub = False, None
        for target, new in (("tasks.pr_stale_fix.dispatch_event.load", lambda board, project: self.cfg),
                            ("tasks.dispatch_end.held_items", lambda cfg, pull: []),
                            ("tasks.stop_writes.reason", lambda **kw: None),
                            ("tasks.dispatch.notifier", lambda cfg, board=None: (lambda key, text: text)),
                            ("tasks.dispatch_orphan.lane_holding", lambda cfg, number, branch: None),
                            ("tasks.dispatch_run.launch", lambda cfg, rec, popen=None: self.started.append(rec) or True)):
            patch = mock.patch(target, new)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(pr_notify, "send", lambda pipe, data: self.sent.append(data))
        patch.start()
        self.addCleanup(patch.stop)

    def pulls(self, *numbers, head=HEAD, **kw):
        self.hub = FakeHub(*[raw_pull(number=n, head=head, branch=f"feat/{n}", **kw) for n in numbers])

    def step(self, *items, now=NOW, busy=None):
        return pr_stale_fix.step(self.board, "demo", {"items": list(items)}, now, {}, busy or (lambda n, b: self.busy), self.hub)

    def told(self):
        return [json.loads(data.decode("utf-8").splitlines()[1])["message"]["content"] for data in self.sent]

    def test_595_a_hold_naming_work_starts_one_round_on_the_hold_s_reason_and_the_hold_stays(self):
        pr_watch.hold(self.board, "demo", 595, FIX_HOLD)
        self.pulls(595)
        lines = self.step(item())
        round_, = self.started
        self.assertEqual((round_["kind"], round_["pr"], round_["branch"], round_["started_by"]), ("fix", 595, "feat/595", "stale-fix"))
        self.assertIn(STEPS, round_["owner_note"])
        self.assertTrue(any("fix job 1 for #595 started" in line for line in lines), lines)
        self.assertEqual(pr_watch.holds(self.board, "demo"), {595: FIX_HOLD})
        self.assertEqual((self.step(item(), busy=lambda n, b: True), len(self.started), self.told()), ([], 1, []))
        self.assertEqual(dispatch_m68.record_steps("pr-595", [round_]), [], "the dispatcher's round is no hand step in m68")

    def test_a_cause_one_job_can_fix_starts_a_round_on_it_and_a_new_head_is_a_new_cause(self):
        cases = [("red checks", RED, "author", "fix the failed checks and push: " + RED),
                 ("changes requested", REQUESTED, "author", "answer the REQUEST_CHANGES: fix what it names and push; " + REQUESTED)]
        for n, (why, state, move, note) in enumerate(cases):
            with self.subTest(why):
                head = f"{n:02d}" + "b" * 38
                self.pulls(700 + n, head=head)
                self.step(item(700 + n, state, move, head=head))
                self.assertEqual(self.started[-1]["owner_note"], note)
                self.assertEqual(self.started[-1]["pr"], 700 + n)
        self.assertEqual(len(self.started), 2)
        self.pulls(700, head="c" * 40)
        self.step(item(700, RED, "author", head="c" * 40))
        self.assertEqual([r["pr"] for r in self.started], [700, 701, 700])

    def test_a_comment_starts_a_round_only_when_an_item_holds_at_the_head_and_a_failed_read_starts_none(self):
        thread = pr_open_items.Item("thread", "src/a.py:3", "a review thread ana opened is not resolved")
        blocker = pr_open_items.Item("blocker", "hand check", "the cache is never cleared")
        cases = [("a non-draft with concerns alone", False, [], None, False, False),
                 ("a draft with concerns alone", True, [], None, False, False),
                 ("an unresolved thread", False, [thread], None, True, False),
                 ("a thread and a blocker", False, [thread, blocker], None, True, False),
                 ("a read that failed", False, [], TaskError("OSError: boom"), False, True)]
        for n, (why, draft, items, error, starts, unread) in enumerate(cases):
            with self.subTest(why):
                head = f"{n:02d}" + "c" * 38
                self.pulls(800 + n, head=head)
                comment = f"reviewed: COMMENT at {head[:12]}; concerns listed"
                before = len(self.started)
                with mock.patch.object(pr_stale_fix.pr_review, "github_project", return_value=SimpleNamespace(github="o/r", github_host="github.com")), \
                        mock.patch.object(pr_stale_fix, "GitHub"), \
                        mock.patch.object(pr_stale_fix.pr_open_items, "open_items", side_effect=error, return_value=items) as read:
                    lines = self.step(item(800 + n, comment, "author", head=head, draft=draft, since=300))
                self.assertEqual(read.called, not draft, "candidates() leaves a draft out, so the COMMENT gate never reads it")
                self.assertEqual(len(self.started) - before, int(starts), lines)
                self.assertEqual(self.told(), [])
                if starts:
                    note = self.started[-1]["owner_note"]
                    self.assertIn("answer the COMMENT", note)
                    self.assertIn("thread src/a.py:3: a review thread ana opened is not resolved", note)
                    self.assertEqual("blocker hand check" in note, blocker in items)
                self.assertEqual([line for line in lines if "could not be read: OSError: boom" in line and "no round" in line],
                                 lines if unread else [])
                self.assertEqual([line for line in lines if "started" not in line], lines if unread else [])

    def test_a_comment_with_concerns_alone_on_a_conflicting_branch_gets_the_conflict_round(self):
        self.pulls(801, mergeable="CONFLICTING")
        with mock.patch.object(pr_stale_fix.pr_review, "github_project", return_value=SimpleNamespace(github="o/r", github_host="github.com")), \
                mock.patch.object(pr_stale_fix, "GitHub"), mock.patch.object(pr_stale_fix.pr_open_items, "open_items", return_value=[]):
            self.step(item(801, "reviewed: COMMENT at " + HEAD[:12], "author"))
        self.assertEqual([r["owner_note"] for r in self.started], [pr_stale_fix.CONFLICT_NOTE])

    def test_a_conflict_is_added_to_the_note(self):
        self.pulls(701, mergeable="CONFLICTING")
        self.step(item(701, RED, "author"))
        self.assertTrue(self.started[0]["owner_note"].endswith("also conflicts with its base: merge or rebase it"), self.started)

    def test_601_a_wait_on_merge_order_says_what_it_waits_for_and_starts_no_job(self):
        need = pr_actions.classify(MERGE_ORDER)[1]
        self.assertEqual(need, "wait for #600 to merge first (it changes src/a.py and 4 more): merge order, nothing to fix on this one")
        self.pulls(601, 602)
        for number, draft in ((601, True), (602, False)):
            self.step(item(number, MERGE_ORDER, "author", draft=draft, since=300))
        self.assertEqual(self.started, [])
        self.assertEqual(len(self.told()), 2)
        first = self.told()[0]
        self.assertIn("#601", first)
        self.assertIn("wait for #600 to merge first", first)
        self.assertIn("wait for #600 to merge: nothing is to be run on #601", first)
        self.assertNotIn("pr-actions", first)

    def test_a_cause_no_job_fixes_is_told_once_naming_the_person_and_the_command_and_gets_no_job(self):
        cases = [("a hold for the owner", OWNER_HOLD, "owner",
                  "ana: run `python -m tasks pr-hold --project demo --pr 595 --release`"),
                 ("refused text", "blocked: refused text (the review's)", "author",
                  "its author: remove the refused text the review names and push"),
                 ("a held text", "held: text check: the review's; the text is in x.json", "reviewer",
                  "ana: run `python -m tasks pr-hold --project demo --pr 595 --release`"),
                 ("a hold on merge order", "held: merge order: after #600, which gives it the shared file", "reviewer",
                  "wait for #600 to merge: nothing is to be run on #595"),
                 ("a hold with a spend reason", "held: pool reads passed the 25 USD day line while the owner is away", "reviewer",
                  "ana: run `python -m tasks pr-hold --project demo --pr 595 --release` (a hold that starts a round opens its reason with `fix:`)"),
                 ("a hold on one lane", "held: waits on one lane: lane3", "reviewer",
                  "ana: run `python -m tasks pr-hold --project demo --pr 595 --release` (a hold that starts a round opens its reason with `fix:`)")]
        for n, (why, state, move, tail) in enumerate(cases):
            with self.subTest(why):
                head = f"{n:02d}" + "e" * 38
                self.pulls(595, head=head)
                before = len(self.told())
                self.step(item(595, state, move, head=head))
                self.assertEqual(len(self.told()), before + 1)
                self.assertIn(tail, self.told()[-1])
                if why == "refused text":
                    self.assertNotIn("pr-hold", self.told()[-1])
                self.step(item(595, state, move, head=head))
                self.assertEqual(len(self.told()), before + 1)
        self.assertEqual(self.started, [])

    def test_a_hold_stands_at_a_new_head_so_it_gets_one_round_and_the_owner_is_told_once_to_release_it(self):
        pr_watch.hold(self.board, "demo", 595, FIX_HOLD)
        self.pulls(595)
        self.step(item())
        self.record(kind="fix", round=1, started_by="stale-fix")
        self.assertEqual((self.step(item(), busy=lambda n, b: True), len(self.started), self.told()), ([], 1, []))
        for head in ("1" * 40, "2" * 40):
            self.pulls(595, head=head)
            self.step(item(head=head))
            self.step(item(head=head))
        text, = self.told()
        self.assertIn("ana: run `python -m tasks pr-hold --project demo --pr 595 --release`", text)
        self.assertIn("fix round on the hold's reason has run", text)
        self.assertEqual(len(self.started), 1)

    def test_a_hold_whose_round_never_ran_is_not_told_to_be_released(self):
        self.cfg = self.cfg._replace(round_cap=0)
        self.pulls(595)
        self.step(item())
        self.step(item())
        text, = self.told()
        self.assertNotIn("has run", text)

    def test_a_job_that_had_its_fix_rounds_is_told_to_the_owner_and_the_extra_round_stays_the_person_s(self):
        self.cfg = self.cfg._replace(fix_rounds=1)
        self.pulls(595)
        self.record()
        self.record(kind="fix", round=1)
        lines = self.step(item(595, RED, "author"))
        self.assertEqual(self.started, [])
        self.assertTrue(any("no round" in line and "extra round is a person's" in line for line in lines), lines)
        text, = self.told()
        self.assertIn("has had its 1 fix rounds", text)
        self.assertIn("ana: run `python -m tasks dispatch fix 595 --project demo", text)
        self.assertEqual((self.step(item(595, RED, "author")), len(self.told())), ([], 1))

    def test_a_pull_request_whose_only_problem_is_a_conflict_gets_a_round_on_it(self):
        self.pulls(701, mergeable="CONFLICTING")
        self.step(item(701, "skipped: no pool read", "author"))
        round_, = self.started
        self.assertEqual((round_["pr"], round_["owner_note"], round_.get("extra_round")), (701, pr_stale_fix.CONFLICT_NOTE, False))
        self.pulls(702)
        self.assertEqual(self.step(item(702, "skipped: no pool read", "author")), [])
        self.assertEqual((len(self.started), self.told()), (1, []))

    def record(self, safety=False, **fields):
        rec = dispatch_state.new_record("pr-595", "task", "t", "sonnet", "high", safety, None)
        rec.update({"pr": 595, "branch": "feat/595", "head": HEAD, "state": "ended", **fields})
        dispatch_state.write(self.cfg.state_dir, rec)

    def test_a_safety_pull_request_is_never_given_a_job_or_a_note(self):
        for why, kw, record in (("the label", {"labels": ("safety",)}, False), ("a safety glob over its files, no label, no record", {"files": ("src/safe/x.py",)}, False),
                                ("a safety job's record", {}, True)):
            with self.subTest(why):
                self.pulls(595, **kw)
                if record:
                    self.record(safety=True)
                for state, move in (("held: " + FIX_HOLD, "reviewer"), (RED, "author"), (OWNER_HOLD, "owner")):
                    self.assertEqual(self.step(item(595, state, move)), [])
        self.assertEqual((self.started, self.told()), ([], []))

    def test_a_job_a_person_stopped_or_blocked_at_fix_rounds_is_told_to_the_owner_and_gets_no_round(self):
        fix = "ana: run `python -m tasks dispatch fix 595 --project demo"
        status = "ana: decide what its job needs, see `python -m tasks dispatch status --project demo`"
        cases = [("stopped by a person", {"state": "stopped", "stop": "stop"}, "was stopped", fix),
                 ("blocked at fix_rounds", {"state": "blocked", "stop": "fix_rounds", "note": "red after 2 fix rounds"}, "blocked after", fix),
                 ("failed", {"state": "failed"}, "pr-595 is failed", status),
                 ("a question", {"state": "question", "question": "which base?"}, "pr-595 is question", status)]
        for n, (why, fields, words, command) in enumerate(cases):
            with self.subTest(why):
                head = f"{n:02d}" + "f" * 38
                self.pulls(595, head=head)
                self.record(head=head, **fields)
                self.step(item(595, RED, "author", head=head))
                text = self.told()[-1]
                self.assertIn(words, text)
                self.assertIn(command, text)
                self.assertEqual((self.started, len(self.told())), ([], n + 1))

    def test_a_read_that_failed_or_a_note_not_kept_spends_no_round_and_the_next_pass_tries_again(self):
        self.pulls(595)
        real = pr_stale_fix.dispatch.pre_fix
        for why in ("#595: not adopted, the pull request could not be read: boom",
                    "#595: the note was not kept: its job ended as the note came; run the command again"):
            with self.subTest(why):
                with mock.patch.object(pr_stale_fix.dispatch, "pre_fix", side_effect=DispatchError(why)):
                    lines = self.step(item())
                self.assertTrue(any(why in line for line in lines), lines)
                self.assertEqual((self.started, self.told()), ([], []))
        self.step(item())
        self.assertEqual(len(self.started), 1)
        self.assertIs(pr_stale_fix.dispatch.pre_fix, real)

    def test_a_pull_request_with_a_live_lane_or_job_a_running_check_or_a_new_head_is_left_alone(self):
        self.pulls(595)
        self.assertEqual(self.step(item(), busy=lambda n, b: True), [])
        self.pulls(595, rollup=[{"status": "IN_PROGRESS", "conclusion": None, "name": "build"}])
        self.assertEqual(self.step(item()), [])
        self.pulls(595, head="d" * 40)
        self.assertEqual(self.step(item()), [])
        self.pulls(595, state="MERGED")
        self.assertEqual(self.step(item()), [])
        self.assertEqual((self.started, self.told()), ([], []))

    def test_nothing_starts_before_the_hour_or_when_the_project_leaves_it_off(self):
        self.pulls(595)
        self.assertEqual(self.step(item(since=59)), [])
        self.cfg = self.cfg._replace(fix_stale=False)
        self.assertEqual(self.step(item()), [])
        self.cfg = None
        self.assertEqual(self.step(item()), [])
        self.assertEqual((self.started, self.told()), ([], []))

    def test_the_fill_hold_keeps_the_round_back_and_tells_once_then_the_round_starts_when_it_lifts(self):
        self.pulls(595)
        with mock.patch("tasks.pr_stale_fix.dispatch_hold.fill_paused", return_value="fills held by a person: release run"):
            self.step(item())
            self.step(item())
        self.assertEqual(self.started, [])
        text, = self.told()
        self.assertIn("fills held by a person: release run", text)
        self.step(item())
        self.assertEqual(len(self.started), 1)

    def test_the_round_cap_refuses_the_round_and_the_coordinator_is_told_once(self):
        self.cfg = self.cfg._replace(round_cap=0)
        self.pulls(595)
        lines = self.step(item())
        self.assertEqual(self.started, [])
        self.assertTrue(any("no round" in line for line in lines), lines)
        text, = self.told()
        self.assertIn("dispatch fix 595 --project demo", text)
        self.assertEqual((self.step(item()), len(self.told())), ([], 1))

    def test_the_start_gate_keeps_the_round_with_its_note_and_it_is_not_asked_again(self):
        self.pulls(595)
        with mock.patch("tasks.dispatch_run.start_gate", return_value="all 2 job slots are in use"):
            lines = self.step(item())
            self.assertEqual((self.step(item()), self.started), ([], []))
        self.assertTrue(any("job slots are in use" in line and "kept" in line for line in lines), lines)
        rec, = [r for r in dispatch_state.read_all(self.cfg.state_dir) if r["pr"] == 595]
        self.assertIn(STEPS, json.dumps(rec))


class WiringTests(PullTestCase):

    def test_the_stale_step_runs_the_fix_pass_first_with_a_busy_check_over_lanes_and_jobs(self):
        seen = []
        with mock.patch.object(pr_stale_fix, "step", lambda *a: seen.append(a) or ["stale fix: line"]), \
                mock.patch.object(pr_stale, "_told", lambda *a: ["told line"]):
            lines = pr_stale.step(self.board, "demo", {"items": []}, NOW, {1: "feat/x"})
        self.assertEqual(lines, ["stale fix: line", "told line"])
        busy = seen[0][5]
        with mock.patch.object(pr_stale.pr_review, "github_project", return_value=SimpleNamespace()), \
                mock.patch.object(pr_stale.lane_config, "load"), \
                mock.patch.object(pr_stale.dispatch_orphan, "holding", return_value="lane x holds feat/x"), \
                mock.patch.object(pr_stale, "_job", return_value=False):
            self.assertTrue(busy(1, "feat/x"))
        with mock.patch.object(pr_stale.pr_review, "github_project", return_value=SimpleNamespace()), \
                mock.patch.object(pr_stale.lane_config, "load"), \
                mock.patch.object(pr_stale.dispatch_orphan, "holding", return_value=None), \
                mock.patch.object(pr_stale, "_job", return_value=True):
            self.assertTrue(busy(1, "feat/x"))


class ConfigTests(unittest.TestCase):

    def test_fix_stale_is_off_unless_it_is_true(self):
        self.assertIs(dispatch_config._stale({}, "demo"), False)
        self.assertIs(dispatch_config._stale({"fix_stale": True}, "demo"), True)
        with self.assertRaisesRegex(DispatchError, "dispatch.fix_stale takes true"):
            dispatch_config._stale({"fix_stale": "yes"}, "demo")


class CandidateTests(unittest.TestCase):

    def test_only_a_pull_request_at_its_author_or_a_hold_for_an_hour_is_a_candidate_longest_first(self):
        got = pr_stale_fix.candidates({"items": [
            item(1, since=61), item(2, RED, "author", since=90), item(3, since=59), item(4, "waiting on checks", "checks", since=500),
            item(5, OWNER_HOLD, "owner", since=70), item(6, "ready: manual merge (auto-merge not set)", "owner", since=500),
            item(7, "skipped: a draft", "author", since=500, draft=True), item(8, MERGE_ORDER, "author", since=500, draft=True),
            item(9, "reviewed: COMMENT at x", "author", since=500, draft=True, need="answer the COMMENT: fix what it names and push")]}, NOW)
        self.assertEqual([i["pr"] for i in got], [8, 2, 5, 1])

    def test_a_clean_draft_waiting_on_merge_order_is_kept_at_the_low_notify_level_as_a_clean_comment(self):
        from tasks import notice_level
        waiting = item(601, MERGE_ORDER, "author", draft=True)
        self.assertEqual(notice_level.judge("#601 waits", [], "inbox", dict(waiting, clean=True))[:2],
                         ("clean-comment", notice_level.KEPT))

    def test_each_step_has_the_cause_the_round_or_the_note_takes(self):
        cases = [("held: " + FIX_HOLD, pr_stale_fix.HOLD), (OWNER_HOLD, pr_stale_fix.OWNER_HOLD),
                 ("held: " + STEPS, pr_stale_fix.FREE), ("held: fix:", pr_stale_fix.FREE),
                 ("held: merge order: after #600, which gives it the shared file", pr_stale_fix.ORDER),
                 ("held: pool reads passed the 25 USD day line while the owner is away", pr_stale_fix.FREE),
                 ("held: waits on one lane: lane3", pr_stale_fix.FREE),
                 ("held: text check: x; the text is in y.json", pr_stale_fix.TEXT), ("held: ", pr_stale_fix.TEXT),
                 (RED, pr_stale_fix.RED), (REQUESTED, pr_stale_fix.REVIEW), (REQUESTED + " (withdrew x)", pr_stale_fix.REVIEW),
                 ("blocked: refused text (x)", pr_stale_fix.REFUSED), (MERGE_ORDER, pr_stale_fix.ORDER),
                 ("skipped: no pool read", pr_stale_fix.OTHER)]
        for state, kind in cases:
            with self.subTest(state):
                self.assertEqual(pr_stale_fix.cause(item(1, state))[0], kind)


if __name__ == "__main__":
    unittest.main()
