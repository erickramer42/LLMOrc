"""Tests of the one inbox line per finished workflow run (ADR-0134): route, dispatch, dedupe and the forwarder's events."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import (  # noqa: E402
    ci_line,
    ci_read,
    gh_webhook,
    gh_webhook_service,
    land_event,
    lane_route,
    main_ci,
    pr_actions,
    pr_notify,
)
from tasks.board import TaskError  # noqa: E402
from tasks.pr_github import GitHub  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402
from test_main_ci import INFRA_LOG, LOG, A, B, MainCiTestCase, job  # noqa: E402
from test_main_ci import run as main_run  # noqa: E402

REPO = "o/demo"


CI_PATH = ".github/workflows/ci.yml"


def payload(rid=11, conclusion="failure", branch="feat/x", sha=A, attempt=1, action="completed", repo=REPO,
            name="CI"):
    return {"action": action, "repository": {"full_name": repo},
            "workflow_run": {"id": rid, "head_branch": branch, "head_sha": sha, "conclusion": conclusion,
                             "run_attempt": attempt, "event": "push", "name": name, "path": CI_PATH}}


class LineCase(MainCiTestCase):

    def setUp(self):
        super().setUp()
        self.projects.write_text(json.dumps({"projects": {"demo": {
            "root": ".", "github": REPO, "notify": {"inbox_file": str(self.inbox), "ci_line": True}}}}),
            encoding="utf-8")
        self.gh.jobs = {11: [job(1, "tests"), job(2, "lint", "success")]}
        self.gh.logs = {1: LOG, 3: LOG}
        self.n = 0
        self.finished, self.others = True, []

    def github(self):
        return GitHub(REPO, "tok", run=self.gh)

    def deliver(self, body, event="workflow_run"):
        self.n += 1
        receiver = self.receiver
        data = json.dumps(body).encode("utf-8")
        if self.finished:
            run = body["workflow_run"]
            self.gh.sha_runs = [{"id": run["id"], "name": run["name"], "status": "completed",
                                 "conclusion": run["conclusion"]}] + self.others
        if self.finished and event == "workflow_run":
            self.gh.heads.setdefault(body["workflow_run"]["head_branch"], body["workflow_run"]["head_sha"])
        got = receiver.accept({"X-GitHub-Event": event, "X-GitHub-Delivery": f"d-{self.n}"}, data)
        with mock.patch.object(pr_notify, "send", side_effect=self.send):
            receiver.drain()
        return got

    @property
    def receiver(self):
        if not hasattr(self, "_receiver"):
            self._receiver = gh_webhook.Receiver(self.board, "demo", self.github)
        return self._receiver


class RouteTests(unittest.TestCase):

    def test_a_finished_run_asks_for_a_line_and_the_rest_for_nothing(self):
        cases = [
            ("a red run", "workflow_run", payload(),
             [(gh_webhook.CI_LINE, (11, "feat/x", A, "failure", 1, "CI", (), CI_PATH))]),
            ("a green run on main", "workflow_run", payload(conclusion="success", branch="main"),
             [(gh_webhook.CI_LINE, (11, "main", A, "success", 1, "CI", (), CI_PATH))]),
            ("a pull request's run", "workflow_run",
             {**payload(), "workflow_run": {**payload()["workflow_run"], "pull_requests": [{"number": 7}, {"x": 1}]}},
             [(gh_webhook.CI_LINE, (11, "feat/x", A, "failure", 1, "CI", (7,), CI_PATH))]),
            ("a cancelled run", "workflow_run", payload(conclusion="cancelled"), []),
            ("a run still going", "workflow_run", payload(action="in_progress", conclusion=None), []),
            ("a run with no commit", "workflow_run", payload(sha="x"), []),
            ("a push", "push", {"ref": "refs/heads/feat/x", "after": A}, []),
            ("a closed unmerged pull request", "pull_request",
             {"action": "closed", "pull_request": {"number": 3, "merged": False}}, [(gh_webhook.FILL, None)]),
            ("a merged pull request", "pull_request",
             {"action": "closed", "pull_request": {"number": 3, "merged": True, "title": "feat(x):  add\ty",
                                                 "merged_by": {"login": "owner"}}},
             [(gh_webhook.WATCH, 3), (gh_webhook.MERGED_LINE, (3, "feat(x): add y", "owner")), (gh_webhook.FILL, None)]),
            ("a merged pull request with no merger", "pull_request",
             {"action": "closed", "pull_request": {"number": 3, "merged": True, "title": "t"}},
             [(gh_webhook.WATCH, 3), (gh_webhook.MERGED_LINE, (3, "t", "")), (gh_webhook.FILL, None)]),
            ("an opened pull request", "pull_request",
             {"action": "opened", "pull_request": {"number": 3, "merged": False}}, []),
        ]
        for name, event, body, want in cases:
            with self.subTest(name):
                self.assertEqual(gh_webhook.route(event, body, True), want)

    def test_the_merged_line_hook_tells_the_inbox_once_per_pull_request(self):
        for arg, text in (((3, "feat", "owner"), "merged #3 feat by owner"), ((3, "feat", ""), "merged #3 feat")):
            with mock.patch.object(gh_webhook.pr_notify, "note", return_value="noted: " + text) as note:
                out = gh_webhook._hook(mock.Mock(), "demo", mock.Mock(), gh_webhook.MERGED_LINE, arg)
            self.assertEqual(out, ["noted: " + text])
            self.assertEqual(note.call_args.args[2:], ("merged-line pr 3", text))
        with mock.patch.object(gh_webhook.pr_notify, "note", return_value=""):
            self.assertEqual(gh_webhook._hook(mock.Mock(), "demo", mock.Mock(), gh_webhook.MERGED_LINE, (3, "", "")), [])

    def test_a_project_without_the_flag_keeps_its_routes(self):
        self.assertEqual(gh_webhook.route("workflow_run", payload()), [(gh_webhook.PR_CI, None)])


class DispatchTests(LineCase):

    def test_each_finished_run_tells_the_inbox_one_line(self):
        cases = [
            ("green", payload(conclusion="success"), f"CI 11 feat/x@{A[:12]}: green"),
            ("red", payload(), f"CI 11 feat/x@{A[:12]}: red (failure): tests, step Run ./fuzz.sh"),
            ("timed out", payload(conclusion="timed_out"),
             f"CI 11 feat/x@{A[:12]}: red (timed_out): tests, step Run ./fuzz.sh"),
        ]
        for name, body, want in cases:
            with self.subTest(name):
                pr_notify.noted_path(self.board, "demo").unlink(missing_ok=True)
                self.sent.clear()
                self.assertEqual(self.deliver(body), (202, "queued"))
                self.assertEqual(self.sent, [want])

    def test_one_line_per_sha_from_the_test_workflow_and_green_only_when_all_its_runs_finished(self):
        self.deliver(payload(rid=21, conclusion="success", name="PR text"))
        self.assertEqual(self.sent, [])
        self.others = [{"id": 31, "name": "CI", "status": "in_progress", "conclusion": None}]
        self.deliver(payload(rid=22, conclusion="success"))
        self.assertEqual(self.sent, [])
        self.others = [{"id": 31, "name": "CI", "status": "completed", "conclusion": "success"}]
        self.deliver(payload(rid=31, conclusion="success"))
        self.deliver(payload(rid=22, conclusion="success"))
        self.assertEqual(self.sent, [f"CI 31 feat/x@{A[:12]}: green"])

    def test_a_red_test_run_and_a_red_pr_text_run_each_tell_and_a_sha_is_red_once(self):
        self.gh.jobs.update({41: [job(1, "tests")], 42: [job(1, "tests")], 43: [job(1, "tests")]})
        self.deliver(payload(rid=41, name="PR text"))
        self.deliver(payload(rid=42))
        self.deliver(payload(rid=43))
        self.assertEqual(len(self.sent), 2)
        self.assertTrue(self.sent[0].startswith("CI 41 ") and self.sent[1].startswith("CI 42 "))

    def test_the_project_names_its_test_workflow(self):
        self.projects.write_text(json.dumps({"projects": {"demo": {
            "root": ".", "github": REPO, "notify": {"inbox_file": str(self.inbox), "ci_line": True,
                                                     "ci_workflow": "Tests"}}}}), encoding="utf-8")
        self.deliver(payload(rid=51, conclusion="success"))
        self.deliver(payload(rid=52, conclusion="success", name="Tests"))
        self.assertEqual(self.sent, [f"CI 52 feat/x@{A[:12]}: green"])

    def test_a_cancelled_run_and_a_foreign_repository_tell_nothing(self):
        self.assertEqual(self.deliver(payload(conclusion="cancelled")), (200, "ignored"))
        self.assertEqual(self.deliver(payload(repo="o/other")), (200, "ignored"))
        self.assertEqual(self.sent, [])
        self.assertEqual(self.gh.calls, [])

    def test_a_run_is_told_once_whatever_the_delivery_and_again_for_a_rerun(self):
        self.deliver(payload())
        reads = len(self.gh.calls)
        self.deliver(payload())
        self.assertEqual((len(self.sent), len(self.gh.calls)), (1, reads))
        self.deliver(payload(attempt=2, conclusion="success"))
        self.assertEqual(len(self.sent), 2)
        self.assertTrue(self.sent[1].endswith(": green"))

    def test_a_red_second_attempt_nobody_infra_reran_is_not_called_an_infra_rerun(self):
        self.gh.jobs[12] = [job(1, "tests")]
        self.deliver(payload(rid=12, attempt=2))
        self.assertEqual(self.sent, [f"CI 12 feat/x@{A[:12]}: red (failure): tests, step Run ./fuzz.sh"])
        self.assertNotIn("infra rerun", self.sent[0])

    def test_a_run_red_on_infrastructure_alone_is_rerun_once_and_told_only_when_the_rerun_is_red(self):
        self.gh.jobs, self.gh.logs = {11: [job(1, "tests")]}, {1: INFRA_LOG}
        self.deliver(payload())
        self.deliver(payload())
        self.assertEqual((self.gh.reruns, self.sent), ([11], []))
        self.deliver(payload(attempt=2))
        self.assertEqual(self.sent, [f"CI 11 feat/x@{A[:12]}: red (failure, after one infra rerun): tests, step Run ./fuzz.sh"])
        self.assertEqual(self.gh.reruns, [11])
        self.deliver(payload(rid=12, attempt=2, conclusion="success"))
        self.assertEqual(self.sent[1:], [f"CI 12 feat/x@{A[:12]}: green"])

    def test_a_delivery_whose_line_was_unsent_is_not_kept_as_done_so_a_redelivery_tells_it(self):
        receiver = self.receiver
        data = json.dumps(payload(conclusion="success")).encode("utf-8")
        self.gh.sha_runs = [{"id": 11, "name": "CI", "status": "completed", "conclusion": "success"}]
        head = {"X-GitHub-Event": "workflow_run", "X-GitHub-Delivery": "d-lost"}
        with mock.patch.object(pr_notify, "send", side_effect=OSError("pipe closed")):
            self.assertEqual(receiver.accept(head, data), (202, "queued"))
            lines = receiver.drain()
        self.assertTrue(any(pr_notify.unsent(x) for x in lines), lines)
        self.assertEqual(self.sent, [])
        self.assertEqual(receiver.accept(head, data), (202, "queued"))
        with mock.patch.object(pr_notify, "send", side_effect=self.send):
            receiver.drain()
        self.assertEqual(self.sent, [f"CI 11 feat/x@{A[:12]}: green"])
        self.assertEqual(receiver.accept(head, data), (200, "duplicate"))

    def test_an_infra_red_run_of_a_commit_its_branch_has_moved_past_is_not_rerun(self):
        self.gh.jobs, self.gh.logs = {11: [job(1, "tests")]}, {1: INFRA_LOG}
        self.gh.heads["feat/x"] = B
        self.deliver(payload())
        self.assertEqual(self.gh.reruns, [])
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0].startswith(f"CI 11 feat/x@{A[:12]}: red (failure): "))

    def test_an_infra_red_run_whose_branch_head_is_unreadable_is_not_rerun(self):
        self.gh.jobs, self.gh.logs = {11: [job(1, "tests")]}, {1: INFRA_LOG}
        self.gh.head_refused = True
        self.deliver(payload())
        self.assertEqual(self.gh.reruns, [])

    def test_a_run_with_a_real_job_or_a_refused_rerun_is_told_red_and_never_rerun_twice(self):
        cases = [("a real job beside infra", [job(1, "tests"), job(3, "lint")], {1: INFRA_LOG, 3: LOG}, False, []),
                 ("a real job alone", [job(1, "tests")], {1: LOG}, False, []),
                 ("a refused rerun", [job(1, "tests")], {1: INFRA_LOG}, True, [])]
        for name, jobs, logs, refused, reruns in cases:
            with self.subTest(name):
                self.setUp()
                self.__dict__.pop("_receiver", None)
                self.gh.jobs, self.gh.logs, self.gh.rerun_refused = {11: jobs}, logs, refused
                self.deliver(payload())
                self.assertEqual((self.gh.reruns, len(self.sent)), (reruns, 1))
                self.assertTrue(self.sent[0].startswith(f"CI 11 feat/x@{A[:12]}: red (failure): "))
                self.deliver(payload())
                self.assertEqual((self.gh.reruns, len(self.sent)), (reruns, 1))

    def test_a_run_whose_failed_jobs_no_runner_took_is_not_judged_on_any_attempt(self):
        stuck = {"id": 501, "name": "core-macos", "status": "completed", "conclusion": "failure", "runner_id": 0,
                 "steps": []}
        gate = job(502, "ci-ok")
        said = f"CI 11 feat/x@{A[:12]}: not judged, no runner took core-macos: gh run rerun 11 --failed"
        red = f"CI 11 feat/x@{A[:12]}: red (failure): tests, step Run ./fuzz.sh"
        cases = [
            ("one attempt", [stuck], 1, said),
            ("two attempts", [stuck], 2, said),
            ("beside the gate", [stuck, gate], 2, said),
            ("a canceled job", [{**stuck, "conclusion": "cancelled"}, gate], 2, said),
            ("a mixed run", [stuck, job(3, "tests")], 1, red),
            ("a mixed run, the real failure second attempt", [stuck, gate, job(3, "tests")], 2, red),
            ("a real failure alone", [job(3, "tests")], 2, red),
        ]
        for name, jobs, attempt, want in cases:
            with self.subTest(name):
                self.setUp()
                self.__dict__.pop("_receiver", None)
                self.gh.jobs, self.gh.logs, self.gh.rerun_refused = {11: jobs}, {501: LOG, 502: LOG, 3: LOG}, True
                self.deliver(payload(attempt=attempt))
                self.assertEqual((self.sent, self.gh.reruns), ([want], []))

    def test_a_not_judged_attempt_does_not_hide_a_later_attempt_that_fails_for_real(self):
        stuck = {"id": 501, "name": "core-macos", "status": "completed", "conclusion": "failure", "runner_id": 0,
                 "steps": []}
        self.gh.rerun_refused = True
        self.gh.logs.update({3: LOG, 501: LOG, 502: LOG})
        self.gh.jobs = {11: [stuck, job(502, "ci-ok")]}
        self.deliver(payload(attempt=1))
        self.deliver(payload(attempt=1))
        self.gh.jobs = {11: [job(3, "tests")]}
        self.deliver(payload(attempt=2))
        self.deliver(payload(attempt=2))
        self.assertEqual(self.sent, [
            f"CI 11 feat/x@{A[:12]}: not judged, no runner took core-macos: gh run rerun 11 --failed",
            f"CI 11 feat/x@{A[:12]}: red (failure): tests, step Run ./fuzz.sh"])

    def test_a_run_one_watcher_reran_is_not_rerun_by_another(self):
        self.gh.logs[501] = INFRA_LOG

        def main_pass():
            with mock.patch.object(pr_notify, "send", side_effect=self.send):
                return main_ci.poll(self.board, "demo", self.github)

        for first in ("the line hook", "the main pass"):
            with self.subTest(first):
                self.setUp()
                self.__dict__.pop("_receiver", None)
                self.gh.logs[501] = INFRA_LOG
                self.gh.jobs[12] = [job(501, "android")]
                self.gh.runs = [main_run(11, A, 1), main_run(12, B, 2, "failure")]
                for step in (("the line hook", "the main pass") if first == "the line hook"
                             else ("the main pass", "the line hook")) * 2:
                    if step == "the line hook":
                        self.deliver(payload(rid=12, branch="main", sha=B))
                    else:
                        self.assertEqual(main_pass(), [])
                    self.assertEqual((self.gh.reruns, self.sent), ([12], []))

    def test_a_red_whose_log_is_not_yet_readable_is_told_by_the_line_hook_and_not_rerun(self):
        done = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.gh.jobs = {11: [dict(job(1, "tests"), completed_at=done), job(3, "docs", "cancelled")]}
        self.gh.logs = {}
        self.gh.not_ready = 99
        self.deliver(payload())
        self.assertEqual((self.gh.reruns, len(self.sent)), ([], 1))
        self.assertTrue(self.sent[0].startswith(f"CI 11 feat/x@{A[:12]}: red (failure): "))

    def test_the_land_step_hears_of_a_red_only_when_it_is_told_and_of_an_unreadable_one_always(self):
        done = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        unread = [dict(job(1, "tests"), completed_at=done), job(3, "docs", "cancelled")]
        cases = [("an infra red being rerun", payload(), [job(1, "tests")], {1: INFRA_LOG}, 0, 0),
                 ("its red attempt after the rerun", payload(attempt=2), None, None, 0, 1),
                 ("a real red", payload(rid=13), [job(1, "tests")], {1: LOG}, 0, 1),
                 ("a red whose classes cannot be read", payload(rid=14), unread, {}, 99, 1)]
        with mock.patch.object(land_event.land_queue, "waiting", return_value=True),                 mock.patch.object(land_event, "_spawn") as spawn, mock.patch.object(land_event, "_note"):
            for name, body, jobs, logs, not_ready, starts in cases:
                with self.subTest(name):
                    spawn.reset_mock()
                    if jobs:
                        self.gh.jobs, self.gh.logs, self.gh.not_ready = {body["workflow_run"]["id"]: jobs}, logs, not_ready
                    self.deliver(body)
                    self.assertEqual(spawn.call_count, starts)

    def test_a_red_run_whose_jobs_cannot_be_read_still_tells_the_inbox(self):
        with mock.patch.object(GitHub, "red_jobs", side_effect=TaskError("gh api failed")):
            self.deliver(payload(rid=12))
        self.assertEqual(self.sent, [f"CI 12 feat/x@{A[:12]}: red (failure): jobs unread"])

    def test_a_run_with_no_job_is_silent_when_superseded_and_says_no_job_ran_at_the_head(self):
        """Two runs of a head long superseded closed as failure at a merge with no job (#531): no line; at the head, a line."""
        red = f"CI 11 feat/x@{A[:12]}: red (failure): tests, step Run ./fuzz.sh"
        cases = [("no job, head moved on", [], B, False, []),
                 ("no job, at the head", [], A, False, [f"CI 11 feat/x@{A[:12]}: no job ran (failure)"]),
                 ("no job, head read failed", [], A, True, [f"CI 11 feat/x@{A[:12]}: no job ran (failure)"]),
                 ("no job, branch deleted", [], A, "gh: Not Found (HTTP 404)", []),
                 ("a failed job, head moved on", [job(1, "tests")], B, False, [red]),
                 ("a failed job, at the head", [job(1, "tests")], A, False, [red]),
                 ("a failed job, branch deleted", [job(1, "tests")], A, "gh: Not Found (HTTP 404)", [red])]
        for name, jobs, head, refused, want in cases:
            with self.subTest(name):
                self.setUp()
                self.__dict__.pop("_receiver", None)
                self.gh.jobs, self.gh.heads["feat/x"], self.gh.head_refused = {11: jobs}, head, refused
                self.deliver(payload())
                self.assertEqual(self.sent, want)

    def test_the_first_failed_job_and_step_are_named(self):
        ci_read._reads.clear()
        self.addCleanup(ci_read._reads.clear)
        self.gh.jobs = {11: [job(3, "docs", "cancelled"), job(1, "tests")]}
        self.gh.jobs[11][1]["steps"] = [{"name": "Checkout", "conclusion": "success"},
                                        {"name": "Unit tests", "conclusion": "failure"}]
        self.deliver(payload())
        self.assertEqual(self.sent, [f"CI 11 feat/x@{A[:12]}: red (failure): tests, step Unit tests"])
        self.assertEqual(ci_read.steps(A), {"tests": "Unit tests"})


class LaneRouteTests(LineCase):

    def setUp(self):
        super().setUp()
        self.lane = self.tmp / "llmorc4.json"
        pr_notify.write_inbox(self.lane, {pr_notify.SOCKET_VAR: "pipe-lane", pr_notify.TOKEN_VAR: "t"}, datetime.now())
        self.where = []
        patch = mock.patch.object(lane_route, "inbox_of", return_value=lambda b: self.lane if b != "fix/y" else None)
        patch.start()
        self.addCleanup(patch.stop)

    def send(self, address, data):
        self.where.append(address)
        super().send(address, data)

    def test_a_lane_branch_line_reaches_its_lane_and_not_the_coordinator(self):
        self.deliver(payload(conclusion="success"))
        self.assertEqual((self.where, len(self.sent)), (["pipe-lane"], 1))

    def test_trunk_and_unheld_branch_lines_reach_the_coordinator(self):
        self.deliver(payload(conclusion="success", branch="dev"))
        self.deliver(payload(rid=12, conclusion="success", branch="fix/y"))
        self.assertEqual(self.where, ["pipe-havne1"] * 2)
        self.assertTrue(all("for " not in s for s in self.sent))

    def test_a_gone_lane_inbox_falls_back_headed_with_the_lane(self):
        self.lane.unlink()
        self.deliver(payload(conclusion="success"))
        self.assertEqual(self.where, ["pipe-havne1"])
        self.assertEqual(self.sent, [f"for llmorc4 (its inbox is gone): CI 11 feat/x@{A[:12]}: green"])

    def test_a_closed_lane_pipe_falls_back_too(self):
        def pick(address, data):
            if address == "pipe-lane":
                raise FileNotFoundError(2, "gone")
            self.send(address, data)
        with mock.patch.object(pr_notify, "send", side_effect=pick):
            got = ci_line.to_lane(self.board, "demo", (11, "feat/x", A, "success", 1), "L")
        self.assertEqual((got, self.where), ("noted: for llmorc4 (its inbox is gone): L", ["pipe-havne1"]))

    def test_a_failed_lane_lookup_falls_back_to_the_project_inbox(self):
        for exc in (ProjectError("x"), OSError("x"), TypeError("x"), ValueError("x")):
            self.where.clear()
            with mock.patch.object(lane_route, "inbox_of", side_effect=exc):
                self.deliver(payload(rid=20 + len(self.sent), conclusion="success", sha=f"{len(self.sent) + 1:040x}"))
            self.assertEqual(self.where, ["pipe-havne1"], repr(exc))

    def test_a_merge_ready_item_still_reaches_the_coordinator(self):
        item = {"pr": 5, "head": A, "need": pr_actions.MERGE_IT, "state": "s", "move": pr_actions.OWNER, "what": "pull"}
        pr_notify.sent_path(self.board, "demo").parent.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(pr_notify, "send", side_effect=self.send):
            pr_notify.notify(self.board, "demo", {"items": [item]})
        self.assertEqual(self.where, ["pipe-havne1"])


class ServiceTests(LineCase):

    def test_the_forwarder_of_a_line_project_takes_workflow_runs_and_pull_requests(self):
        argv = gh_webhook_service.children(self.board, "demo", REPO, 8776, "k", "gh")[1].argv
        self.assertIn("--events=workflow_run,pull_request", argv)

    def test_the_forwarder_of_another_project_takes_every_event(self):
        self.projects.write_text(json.dumps({"projects": {"demo": {
            "root": ".", "github": REPO, "notify": {"inbox_file": str(self.inbox)}}}}), encoding="utf-8")
        argv = gh_webhook_service.children(self.board, "demo", REPO, 8775, "k", "gh")[1].argv
        self.assertIn(f"--events={gh_webhook_service.EVENTS}", argv)


if __name__ == "__main__":
    unittest.main()
