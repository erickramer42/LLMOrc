"""Tests of the notice for a pull request waiting on its author with no lane or running job on it: the 2 h wait, the owner and the project's session told once per wait, a push starting a new wait."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from agent_tools import lane_status, lanes, owner  # noqa: E402
from tasks import dispatch_state, pr_notify, pr_service, pr_stale  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402
from test_pr_review import TOKEN, PullTestCase  # noqa: E402

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
HEAD = "0123456789abcdef0123456789abcdef01234567"
OTHER_HEAD = "fedcba9876543210fedcba9876543210fedcba98"


def at(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def item(pr=486, head=HEAD, since=18 * 60, move="author", draft=False, what="pull", state=None,
         need="answer the REQUEST_CHANGES: fix what it names and push"):
    return {"key": f"#{pr}", "what": what, "pr": pr, "head": head, "draft": draft, "move": move, "need": need,
            "state": state or "posted: REQUEST_CHANGES at " + head[:12], "since": at(since)}


def actions(*items):
    return {"project": "demo", "items": list(items)}


class DueTests(unittest.TestCase):

    def test_only_a_ready_pull_request_at_the_author_s_move_for_two_hours_is_due_longest_first(self):
        got = pr_stale.due(actions(
            item(1, since=119), item(2, since=120), item(3, since=300), item(4, since=500, move="owner"),
            item(5, since=500, draft=True, state="skipped: a draft"), item(6, since=500, what="read"),
            item(7, since=500, move="reviewer")), NOW)
        self.assertEqual([i["pr"] for i in got], [3, 2])
        self.assertEqual(pr_stale.due(None, NOW), [])

    def test_a_draft_a_must_fix_item_holds_is_due_and_a_draft_with_no_hold_is_not(self):
        held = [("posted: REQUEST_CHANGES at 0123456789ab", "answer the REQUEST_CHANGES: fix what it names and push"),
                ("checks failed: build=failure", "fix the failed checks and push"),
                ("blocked: refused text", "remove the refused text the review names")]
        got = pr_stale.due(actions(
            *[item(10 + n, since=300, draft=True, state=state, need=need) for n, (state, need) in enumerate(held)],
            item(20, since=500, draft=True, state="skipped: a draft", need="mark it ready for review"),
            item(21, since=500, draft=True, state="skipped: a draft (withdrew x)", need="mark it ready for review"),
            item(22, since=119, draft=True),
            item(23, since=450, draft=True, state="reviewed: COMMENT at 0123456789ab",
                 need="answer the COMMENT: fix what it names and push"),
            item(24, since=450, draft=True, state="reviewed: COMMENT at 0123456789ab; not ready: shares 5 files with #486",
                 need="answer the COMMENT: fix what it names and push"),
            item(25, since=200, draft=True, state="held: a blocker stands at this head", need="release the hold")),
            NOW)
        self.assertEqual([i["pr"] for i in got], [10, 11, 12, 25])

    def test_a_draft_held_only_by_merge_order_with_a_comment_is_not_due_and_one_with_an_open_blocker_is(self):
        comment = item(554, since=450, draft=True, state="reviewed: COMMENT at 0123456789ab",
                       need="answer the COMMENT: fix what it names and push")
        blocker = item(555, since=450, draft=True, state="posted: REQUEST_CHANGES at 0123456789ab (withdrew x)")
        self.assertEqual([i["pr"] for i in pr_stale.due(actions(comment, blocker), NOW)], [555])
        self.assertEqual([i["pr"] for i in pr_stale.due(actions(dict(comment, draft=False)), NOW)], [554])

    def test_a_push_starts_a_new_wait_with_its_own_key(self):
        self.assertNotEqual(pr_stale.key(item(), "owner"), pr_stale.key(item(head=OTHER_HEAD), "owner"))
        self.assertNotEqual(pr_stale.key(item(), "owner"), pr_stale.key(item(since=60), "owner"))
        self.assertNotEqual(pr_stale.key(item(), "owner"), pr_stale.key(item(), "session"))


class StepTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.session, self.owner, self.sent = self.tmp / "session.json", self.tmp / "owner.json", []
        for where, name in ((self.session, "project-session"), (self.owner, "owner-session")):
            pr_notify.write_inbox(where, {pr_notify.SOCKET_VAR: name, pr_notify.TOKEN_VAR: "t"}, NOW)
        self.configure(notify={"inbox_file": str(self.session), "owner_inbox": str(self.owner)})
        self.lanes, self.jobs = lanes.Lanes("demo"), []
        for target, new in (("tasks.pr_stale.lane_config.load", mock.Mock()),
                            ("tasks.dispatch_orphan.lanes.read", lambda proj, **kw: self.lanes),
                            ("tasks.dispatch_orphan.lane_config.status", lambda proj: {}),
                            ("tasks.dispatch_orphan.lane_status.trunk_name", lambda root: "origin/dev"),
                            ("tasks.pr_stale.dispatch_state.read_all", lambda state_dir: self.jobs),
                            ("tasks.pr_stale.dispatch_event.load", lambda board, project: self.cfg)):
            patch = mock.patch(target, new)
            patch.start()
            self.addCleanup(patch.stop)
        self.cfg = SimpleNamespace(state_dir=self.tmp / "state", fix_stale=False)
        patch = mock.patch.object(pr_notify, "send", lambda pipe, data: self.sent.append((pipe, data)))
        patch.start()
        self.addCleanup(patch.stop)

    def step(self, *items, branches=None):
        return pr_stale.step(self.board, "demo", actions(*items), NOW, branches)

    def told(self, name):
        return [json.loads(data.decode("utf-8").splitlines()[1])["message"]["content"]
                for pipe, data in self.sent if pipe == name]

    def test_a_pull_request_waiting_two_hours_with_no_owner_is_told_to_the_owner_and_the_session_once(self):
        lines = self.step(item())
        self.assertEqual(len(lines), 2)
        owner_text, = self.told("owner-session")
        session_text, = self.told("project-session")
        self.assertTrue(owner_text.startswith("push the owner: pr-watch demo: #486 01234567 has waited on its author "
                                              "18 h 0 min with no lane and no running job on it: answer the "
                                              "REQUEST_CHANGES"), owner_text)
        self.assertEqual(owner_text, "push the owner: " + session_text)
        self.assertEqual(self.step(item()), [])
        self.assertEqual(len(self.sent), 2)

    def test_a_stale_fix_round_or_note_at_the_head_does_not_keep_the_owner_s_note_back(self):
        from tasks import pr_stale_fix
        waiting = item()
        pr_notify.tell(self.board, "demo", pr_stale_fix.key(waiting, pr_stale_fix.cause(waiting)[0]))
        self.assertEqual(len(self.step(waiting)), 2)
        self.assertEqual(len(self.told("owner-session")), 1)

    def test_a_held_draft_is_told_and_a_draft_with_no_hold_is_not(self):
        idle = item(1, draft=True, state="skipped: a draft", need="mark it ready for review")
        self.assertEqual(self.step(idle), [])
        self.assertEqual(self.sent, [])
        self.assertEqual(len(self.step(item(2, draft=True))), 2)
        self.assertEqual(len(self.told("project-session")), 1)

    def test_a_push_resets_the_wait_so_the_new_head_is_told_after_its_own_two_hours(self):
        self.step(item())
        self.assertEqual(self.step(item(head=OTHER_HEAD, since=119)), [])
        self.assertEqual(len(self.step(item(head=OTHER_HEAD, since=121))), 2)
        self.assertEqual(len(self.sent), 4)

    def row(self, lane, task, branch=None, ago=0.0, pr=None):
        tree = owner.Tree("x/lane-tree", "b" * 40, branch, None, False) if branch is not None else None
        status = lane_status.Status(lane, task, tree=tree, committed=time.time() - ago)
        return lanes.Row(status, changes=0, pr=pr)

    def test_only_a_busy_lane_on_the_branch_or_naming_the_pull_request_holds_it(self):
        cases = [
            ("a busy lane on its branch", [self.row("havne2", "fix x", "feat/x")], False),
            ("a busy lane whose task names the pull request", [self.row("havne2", "review #486", pr={"number": 486})], False),
            ("a busy unnamed worktree on its branch", [self.row(lanes.NO_ROW, "", "feat/x")], False),
            ("a CLOSED row naming it, its worktree quiet", [self.row("havne4", "CLOSED 14:50. #486 held", "feat/x", ago=99 * 3600)], True),
            ("a cleared row naming the pull request, quiet", [self.row("havne4", "cleared #486", pr={"number": 486}, ago=99 * 3600)], True),
            ("a busy lane on another branch", [self.row("havne2", "fix y", "feat/y")], True),
            ("a busy lane on another branch whose row text names the number",
             [self.row("havne5", "#486 split by suite group; opened 14:30", "chore/prune-tests-2026-12-26")], False),
            ("a busy lane on another branch naming another number", [self.row("havne5", "#4860 split", "feat/y")], True),
            ("no lane", [], True),
        ]
        for n, (why, rows, told) in enumerate(cases):
            with self.subTest(why):
                self.lanes = lanes.Lanes("demo", rows=rows)
                lines = self.step(item(head=f"{n:040x}"), branches={486: "feat/x"})
                self.assertEqual(len(lines), 2 if told else 0, lines)

    def test_a_busy_detached_worktree_holds_a_pull_request_only_when_its_branch_is_known_to_match(self):
        self.lanes = lanes.Lanes("demo", rows=[self.row(lanes.NO_ROW, "", "")])
        self.assertEqual(len(self.step(item())), 2)
        self.assertEqual(len(self.step(item(head=OTHER_HEAD), branches={486: ""})), 2)
        self.lanes = lanes.Lanes("demo", rows=[self.row(lanes.NO_ROW, "", "feat/x")])
        self.assertEqual(self.step(item(head="1" * 40), branches={486: "feat/x"}), [])

    def test_a_pull_request_is_told_again_when_its_lane_goes_quiet(self):
        self.lanes = lanes.Lanes("demo", rows=[self.row("havne2", "fix x", "feat/x")])
        self.assertEqual(self.step(item(), branches={486: "feat/x"}), [])
        self.assertEqual(self.sent, [])
        self.lanes = lanes.Lanes("demo", rows=[self.row("havne2", "CLOSED #486", "feat/x", ago=99 * 3600)])
        self.assertEqual(len(self.step(item(), branches={486: "feat/x"})), 2)

    def test_a_running_dispatch_job_on_the_pull_request_or_the_branch_holds_it_but_a_dead_one_does_not(self):
        running = {"state": "running", "pr": 486, "branch": "dispatch/a", "runner_pid": 1}
        on_branch = {"state": "running", "pr": None, "branch": "dispatch/b", "runner_pid": 1}
        with mock.patch.object(dispatch_state, "live", side_effect=lambda rec: rec["runner_pid"] == 1):
            for rec in (running, on_branch):
                self.jobs = [rec]
                self.assertEqual(self.step(item(), branches={486: "dispatch/b"}), [])
            self.jobs = [dict(running, runner_pid=2), {"state": "running", "pr": 7, "branch": "x", "runner_pid": 1}]
            self.assertEqual(len(self.step(item(), branches={486: "dispatch/b"})), 2)

    def test_a_project_with_no_dispatcher_has_no_job(self):
        self.cfg = None
        self.assertEqual(len(self.step(item())), 2)

    def test_the_owner_s_line_goes_to_the_session_inbox_when_no_owner_inbox_is_set(self):
        self.configure(notify={"inbox_file": str(self.session)})
        self.assertEqual(len(self.step(item())), 2)
        self.assertEqual(len(self.told("project-session")), 2)
        self.assertEqual(self.told("owner-session"), [])

    def test_a_failed_send_is_tried_again_alone_next_pass(self):
        def closed(pipe, data):
            if pipe == "owner-session":
                raise FileNotFoundError(2, "gone")
            self.sent.append((pipe, data))
        with mock.patch.object(pr_notify, "send", closed):
            lines = self.step(item())
        self.assertEqual(len(lines), 2)
        self.assertTrue(pr_notify.unsent(lines[0]), lines)
        self.assertEqual(len(self.told("project-session")), 1)
        self.assertEqual(len(self.step(item())), 1)
        self.assertEqual((len(self.told("owner-session")), len(self.told("project-session"))), (1, 1))
        self.assertEqual(self.step(item()), [])

    def test_lanes_that_cannot_be_read_tell_no_one_and_name_why(self):
        with mock.patch("tasks.dispatch_orphan.lanes.read", side_effect=OSError("no coordination file")):
            lines = self.step(item())
        self.assertEqual(lines, ["stale: #486 not told, lanes or jobs not read: no coordination file"])
        self.assertEqual(self.sent, [])
        self.assertEqual(len(self.step(item())), 2)

    def test_a_project_with_no_lanes_config_tells_no_one_and_says_so_once_per_pass(self):
        from agent_tools import lane_config
        with mock.patch("tasks.pr_stale.lane_config.load", side_effect=lane_config.LaneConfigError("no lanes.json")):
            lines = self.step(item())
        self.assertEqual(lines, ["stale: no pull request told, lanes not read: no lanes.json"])
        self.assertEqual(self.sent, [])

    def test_a_project_with_no_notify_entry_is_left_alone_and_a_malformed_one_is_named(self):
        data = json.loads(self.projects.read_text(encoding="utf-8"))
        del data["projects"]["demo"]["notify"]
        self.projects.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(self.step(item()), [])
        self.configure(notify={"inbox_file": str(self.session), "owner_inbox": " "})
        lines = self.step(item())
        self.assertEqual(len(lines), 2)
        self.assertIn("owner_inbox takes a path", lines[0])
        self.assertEqual(len(self.told("project-session")), 1)

    def test_the_owner_inbox_is_the_notify_entry_s_else_the_session_s(self):
        self.assertEqual(pr_notify.owner_inbox(self.board, "demo"), self.owner)
        self.configure(notify={"inbox_file": str(self.session), "owner_inbox": ""})
        with self.assertRaisesRegex(ProjectError, "owner_inbox takes a path"):
            pr_notify.owner_inbox(self.board, "demo")
        self.configure(notify={"inbox_file": str(self.session)})
        self.assertEqual(pr_notify.owner_inbox(self.board, "demo"), self.session)


class PassTests(PullTestCase):

    def test_a_pass_hands_the_action_list_and_each_branch_to_the_stale_step(self):
        seen = []
        with mock.patch.object(pr_stale, "step", lambda board, project, acts, now, branches: seen.append(
                (project, [i["pr"] for i in acts["items"]], branches)) or ["stale line"]):
            health = pr_service.run_pass(self.board, "demo", gh=self.gh, secret=TOKEN, now=lambda: NOW)
        self.assertEqual(len(seen), 1)
        project, prs, branches = seen[0]
        self.assertEqual((project, 5 in prs), ("demo", True))
        self.assertIn(5, branches)
        self.assertEqual(health["last_pass"]["result"], "ok")
        self.assertIn("stale line", pr_service.paths(self.board, "demo").log.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
