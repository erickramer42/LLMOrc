"""Webhook events from gh webhook forward (ADR-0085): signature, delivery dedupe, the routing of each event to its hook, and no second message beside the ci-watch poll; payloads are the committed fixtures."""

import clean_env  # noqa: F401  # isort: skip
import hashlib
import hmac
import json
import socket
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import __main__ as cli  # noqa: E402
from tasks import gh_webhook, main_ci, main_conflicts, main_precheck, pr_ci, pr_notify, pr_review, pr_service, pr_watch  # noqa: E402
from tasks.board import TaskError  # noqa: E402
from tasks.pr_github import GitHub  # noqa: E402
from test_main_ci import T0, A, B, C, MainCiTestCase, run  # noqa: E402

FIXTURES = TESTS.parent / "docs" / "fixtures" / "webhook"
EVENT_OF = {"workflow_run": "workflow_run", "check_suite": "check_suite",
            "pull_request_review": "pull_request_review", "pull_request": "pull_request", "push": "push"}
MAIN_SHA = "a" * 40


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def event_of(name: str) -> str:
    return next(e for e in sorted(EVENT_OF, key=len, reverse=True) if name.startswith(e))


def headers(name: str, delivery: str = "d-1", secret: str = "", body: bytes = b"") -> dict:
    out = {"X-GitHub-Event": event_of(name), "X-GitHub-Delivery": delivery}
    if secret:
        out["X-Hub-Signature-256"] = gh_webhook.signature(secret, body)
    return out


def body_of(name: str) -> bytes:
    return (FIXTURES / f"{name}.json").read_bytes()


class RouteTests(unittest.TestCase):

    def test_each_event_asks_for_its_hooks(self):
        main, ci, pre, watch, fill = gh_webhook.MAIN_CI, gh_webhook.PR_CI, gh_webhook.PRECHECK, gh_webhook.WATCH, gh_webhook.FILL
        cases = [
            ("a main push run, any action", "workflow_run_main_completed", [(main, None)]),
            ("a main push run starting", "workflow_run_main_requested", [(main, None)]),
            ("a branch run finished", "workflow_run_branch_completed", [(ci, None)]),
            ("a branch run still going", "workflow_run_branch_in_progress", []),
            ("a main check suite", "check_suite_main_completed", [(main, None)]),
            ("a branch check suite", "check_suite_branch_completed", [(ci, None)]),
            ("a review submitted", "pull_request_review_submitted", [(watch, 256)]),
            ("a review dismissed", "pull_request_review_dismissed", [(watch, 256)]),
            ("a merge", "pull_request_closed_merged",
             [(watch, 256), (gh_webhook.MERGED_AT, (256, "", "feat/x")), (main, None), (fill, None)]),
            ("a close without a merge", "pull_request_closed_unmerged", [(watch, 257), (fill, None)]),
            ("a new head", "pull_request_synchronize", [(pre, MAIN_SHA)]),
            ("a pull request GitHub calls dirty", "pull_request_dirty", [(pre, MAIN_SHA)]),
            ("an opened pull request", "pull_request_opened", []),
        ]
        for what, name, want in cases:
            with self.subTest(what):
                self.assertEqual(gh_webhook.route(event_of(name), fixture(name)), want)

    def test_a_pull_request_not_on_main_or_not_open_gets_no_precheck(self):
        for what, edit in [("a stacked base", lambda p: p["base"].update(ref="dev")),
                           ("a closed pull request", lambda p: p.update(state="closed")),
                           ("a base with no commit", lambda p: p["base"].update(sha="main"))]:
            with self.subTest(what):
                payload = fixture("pull_request_synchronize")
                edit(payload["pull_request"])
                self.assertEqual(gh_webhook.route("pull_request", payload), [])

    def test_a_merge_asks_for_one_line_naming_its_merge_commit_and_its_branch(self):
        payload = fixture("pull_request_closed_merged")
        payload["pull_request"]["merge_commit_sha"] = MAIN_SHA
        got = gh_webhook.route("pull_request", payload)
        self.assertIn((gh_webhook.MERGED_AT, (256, MAIN_SHA, "feat/x")), got)
        self.assertNotIn(gh_webhook.MERGED_AT, [n for n, _ in gh_webhook.route("pull_request", fixture("pull_request_closed_unmerged"))])

    def test_an_event_no_hook_reads_asks_for_nothing(self):
        self.assertEqual(gh_webhook.route("ping", {"zen": "x"}), [])
        self.assertEqual(gh_webhook.route("pull_request_review", {"action": "created"}), [])


class ReceiverCase(MainCiTestCase):

    def setUp(self):
        super().setUp()
        self.secret = ""

    def github(self):
        return GitHub("o/demo", "tok", run=self.gh)

    def receiver(self, secret: str = ""):
        self.secret = secret
        return gh_webhook.Receiver(self.board, "demo", self.github, secret)

    def deliver(self, receiver, name: str, delivery: str = "d-1"):
        body = json.dumps({**fixture(name), "repository": {"full_name": "o/demo"}}).encode("utf-8")
        return receiver.accept(headers(name, delivery, self.secret, body), body)


class AcceptTests(ReceiverCase):

    def test_a_secret_set_accepts_only_the_signed_body(self):
        receiver = self.receiver("s3cret")
        body = json.dumps({**fixture("workflow_run_main_completed"),
                           "repository": {"full_name": "o/demo"}}).encode("utf-8")
        good = headers("workflow_run_main_completed", "d-1", "s3cret", body)
        forged = {**good, "X-Hub-Signature-256": gh_webhook.signature("other", body)}
        unsigned = {k: v for k, v in good.items() if k != "X-Hub-Signature-256"}
        self.assertEqual(receiver.accept(forged, body)[0], 401)
        self.assertEqual(receiver.accept(unsigned, body)[0], 401)
        self.assertEqual(receiver.accept(good, body + b" ")[0], 401)
        self.assertEqual(receiver.accept(good, body), (202, "queued"))

    def test_no_secret_accepts_an_unsigned_body(self):
        self.assertEqual(self.deliver(self.receiver(), "workflow_run_main_completed"), (202, "queued"))

    def test_the_signature_is_the_body_hmac(self):
        want = "sha256=" + hmac.new(b"k", b"{}", hashlib.sha256).hexdigest()
        self.assertEqual(gh_webhook.signature("k", b"{}"), want)

    def test_a_delivery_that_cannot_be_read_is_refused(self):
        receiver = self.receiver()
        base = {"X-GitHub-Event": "workflow_run", "X-GitHub-Delivery": "d-9"}
        self.assertEqual(receiver.accept({"X-GitHub-Event": "ping"}, b"{}")[0], 400)
        self.assertEqual(receiver.accept(base, b"not json")[0], 400)
        self.assertEqual(receiver.accept(base, b"[1]")[0], 400)
        self.assertTrue(receiver.jobs.empty())

    def test_an_event_of_another_repository_is_ignored(self):
        receiver = self.receiver()
        body = body_of("workflow_run_main_completed")
        self.assertEqual(receiver.accept(headers("workflow_run_main_completed", "d-2"), body), (200, "ignored"))
        self.assertTrue(receiver.jobs.empty())

    def test_an_event_no_hook_reads_is_ignored(self):
        self.assertEqual(self.deliver(self.receiver(), "pull_request_opened"), (200, "ignored"))


class DedupeTests(ReceiverCase):

    def test_a_delivery_id_runs_once_queued_worked_or_after_a_restart(self):
        receiver = self.receiver()
        with mock.patch.object(main_ci, "poll", return_value=[]) as poll:
            self.assertEqual(self.deliver(receiver, "workflow_run_main_completed", "d-1")[0], 202)
            self.assertEqual(self.deliver(receiver, "workflow_run_main_completed", "d-1"), (200, "duplicate"))
            receiver.drain()
            self.assertEqual(self.deliver(receiver, "workflow_run_main_completed", "d-1"), (200, "duplicate"))
            again = self.receiver()
            self.assertEqual(self.deliver(again, "workflow_run_main_completed", "d-1"), (200, "duplicate"))
            self.assertEqual(self.deliver(again, "workflow_run_main_completed", "d-2")[0], 202)
            again.drain()
        self.assertEqual(poll.call_count, 2)

    def test_the_saved_ids_are_the_newest_few(self):
        receiver = self.receiver()
        with mock.patch.object(gh_webhook, "DELIVERIES_KEPT", 2), mock.patch.object(main_ci, "poll", return_value=[]):
            for n in range(3):
                self.deliver(receiver, "workflow_run_main_completed", f"d-{n}")
            receiver.drain()
        saved = json.loads(gh_webhook.state_path(self.board, "demo").read_text(encoding="utf-8"))
        self.assertEqual(saved["delivered"], ["d-1", "d-2"])


class BusyTests(ReceiverCase):

    def test_the_busy_file_stands_from_the_queued_delivery_to_the_end_of_its_work_and_a_new_listener_clears_a_stale_one(self):
        where = gh_webhook.busy_path(self.board, "demo")
        receiver = self.receiver()
        self.assertFalse(where.exists())
        with mock.patch.object(main_ci, "poll", return_value=[]):
            self.assertEqual(self.deliver(receiver, "workflow_run_main_completed", "d-1")[0], 202)
            self.assertTrue(where.exists())
            receiver.drain()
        self.assertFalse(where.exists())
        self.assertEqual(self.deliver(receiver, "workflow_run_main_completed", "d-2")[0], 202)
        self.assertTrue(where.exists())
        self.receiver()
        self.assertFalse(where.exists())


class DispatchTests(ReceiverCase):

    def run_event(self, name: str):
        receiver = self.receiver()
        self.assertEqual(self.deliver(receiver, name, f"d-{name}")[0], 202)
        return receiver, receiver.drain()

    def test_each_event_runs_its_hook_with_its_argument(self):
        cases = [
            ("workflow_run_main_completed", main_ci, "poll", None),
            ("workflow_run_branch_completed", pr_ci, "poll", None),
            ("pull_request_synchronize", main_ci, "precheck", (3, MAIN_SHA)),
            ("pull_request_review_submitted", pr_watch, "watch_pull", (2, 256)),
        ]
        for name, owner, hook, arg in cases:
            with self.subTest(name), mock.patch.object(owner, hook, return_value=[f"{hook} ran"]) as hooked:
                _, lines = self.run_event(name)
                self.assertEqual(lines, [f"{hook} ran"])
                self.assertEqual(hooked.call_args.args[:2], (self.board, "demo"))
                if arg:
                    self.assertEqual(hooked.call_args.args[arg[0]], arg[1])

    def test_a_merge_steps_the_pull_request_tells_its_merge_and_polls_main(self):
        with mock.patch.object(pr_watch, "watch_pull", return_value=["#256 merged"]) as watch, \
                mock.patch.object(pr_notify, "note", return_value="noted: #256 merged") as note, \
                mock.patch.object(main_ci, "poll", return_value=["polled"]) as poll:
            _, lines = self.run_event("pull_request_closed_merged")
        self.assertEqual(lines, ["#256 merged", "noted: #256 merged", "polled"])
        self.assertEqual(watch.call_args.args[2], 256)
        self.assertEqual(note.call_args.args[1:], ("demo", "merged-line pr 256", "#256 merged"))
        poll.assert_called_once()

    def test_a_hook_another_pass_holds_is_one_line_and_the_rest_still_run(self):
        with mock.patch.object(pr_watch, "watch_pull", side_effect=pr_service.Busy("another pass holds x.lock")), \
                mock.patch.object(pr_notify, "note", return_value=""), \
                mock.patch.object(main_ci, "poll", return_value=["polled"]):
            _, lines = self.run_event("pull_request_closed_merged")
        self.assertEqual(lines, ["skipped: watch 256, another pass holds x.lock", "polled"])

    def test_a_hook_that_cannot_read_github_is_an_error_line_and_the_id_is_kept(self):
        with mock.patch.object(pr_ci, "poll", side_effect=TaskError("gh down")):
            receiver, lines = self.run_event("workflow_run_branch_completed")
        self.assertEqual(lines, ["error: webhook pr_ci: gh down"])
        self.assertEqual(self.deliver(receiver, "workflow_run_branch_completed", "d-workflow_run_branch_completed"),
                         (200, "duplicate"))

    def test_the_lines_go_to_the_ci_log_named_for_the_event_and_delivery(self):
        with mock.patch.object(main_ci, "poll", return_value=["sent: main green at aaaa"]):
            self.run_event("workflow_run_main_completed")
        text = pr_ci.log_path(self.board, "demo").read_text(encoding="utf-8")
        self.assertIn("webhook workflow_run d-workfl: sent: main green at aaaa", text)


class PrecheckBesideTests(ReceiverCase):

    def setUp(self):
        super().setUp()
        self.gate, self.started, self.seen = threading.Event(), threading.Event(), []

        def checks(board, project, main, *args, **kwargs):
            self.seen.append(("start", main))
            self.started.set()
            self.gate.wait(5)
            self.seen.append(("end", main))
            return [f"prechecked {main[:4]}"]
        self.prechecks.side_effect = checks
        self.addCleanup(self.gate.set)

    def test_a_precheck_that_blocks_keeps_no_later_event_waiting_and_its_delivery_pending(self):
        receiver = self.receiver()
        with mock.patch.object(pr_ci, "poll", return_value=["pr ci ran"]):
            self.deliver(receiver, "pull_request_synchronize", "d-1")
            self.deliver(receiver, "workflow_run_branch_completed", "d-2")
            self.assertEqual(receiver.work(), [])
            self.assertTrue(self.started.wait(5))
            self.assertEqual(receiver.work(), ["pr ci ran"])
            self.assertEqual(self.seen, [("start", MAIN_SHA)])
            self.assertEqual(self.deliver(receiver, "pull_request_synchronize", "d-1"), (200, "duplicate"))
            self.assertTrue(gh_webhook.busy_path(self.board, "demo").exists())
            self.gate.set()
            self.assertEqual(receiver.drain(), ["prechecked aaaa"])
        self.assertEqual(receiver.done, ["d-2", "d-1"])
        self.assertFalse(gh_webhook.busy_path(self.board, "demo").exists())
        self.assertIn("webhook pull_request d-1: prechecked aaaa", pr_ci.log_path(self.board, "demo").read_text(encoding="utf-8"))

    def test_merges_behind_a_running_precheck_check_only_the_newest_main(self):
        receiver = self.receiver()
        with mock.patch.object(pr_watch, "watch_pull", return_value=[]), \
                mock.patch.object(pr_notify, "note", return_value=""), \
                mock.patch.object(gh_webhook.dispatch_event, "start_fill", return_value=[]), \
                mock.patch.object(pr_notify, "send", side_effect=self.send):
            for n, runs in enumerate([[run(1, A, 0)], [run(2, B, 5), run(1, A, 0)],
                                      [run(3, C, 10), run(2, B, 5), run(1, A, 0)]]):
                self.gh.runs = runs
                self.deliver(receiver, "pull_request_closed_merged", f"d-{n}")
                receiver.work()
                self.assertTrue(self.started.wait(5))
            self.gate.set()
            receiver.drain()
        self.assertEqual(self.seen, [("start", A), ("end", A), ("start", C), ("end", C)])
        self.assertEqual(receiver.done, ["d-1", "d-0", "d-2"])
        self.assertIn(f"webhook pull_request d-1: precheck of main {B[:12]} dropped for the newer {C[:12]}",
                      pr_ci.log_path(self.board, "demo").read_text(encoding="utf-8"))

    def test_a_precheck_that_dies_is_one_error_line_and_the_next_still_runs(self):
        receiver = self.receiver()
        self.gate.set()
        self.prechecks.side_effect = [RuntimeError("index.lock"), ["prechecked"]]
        for n in range(2):
            self.deliver(receiver, "pull_request_synchronize", f"d-{n}")
            lines = receiver.drain()
        self.assertEqual(lines, ["prechecked"])
        self.assertIn(f"webhook pull_request d-0: error: webhook precheck {MAIN_SHA}: RuntimeError: index.lock",
                      pr_ci.log_path(self.board, "demo").read_text(encoding="utf-8"))


class HooksTests(ReceiverCase):

    def prechecked(self):
        return pr_ci.read_json(main_ci.state_path(self.board, "demo")).get("prechecked")

    def test_precheck_runs_the_pull_requests_against_the_event_main_with_the_conflict_hook(self):
        main_ci_run = self.prechecks
        self.assertEqual(main_ci.precheck(self.board, "demo", self.github, MAIN_SHA), [])
        args, kwargs = main_ci_run.call_args
        self.assertEqual(args[:3], (self.board, "demo", MAIN_SHA))
        self.assertIs(kwargs["conflict"], main_conflicts.handle)
        self.assertEqual(args[4], pr_notify.inbox_file(self.board, "demo"))
        self.assertEqual(self.prechecked(), MAIN_SHA)

    def test_precheck_waits_for_another_precheck_but_not_for_a_pass_holding_the_main_lock(self):
        with pr_service.lock(main_ci._file(self.board, "demo", main_ci.PRECHECK_LOCK)):
            with self.assertRaises(pr_service.Busy):
                main_ci.precheck(self.board, "demo", self.github, MAIN_SHA)
        with pr_service.lock(main_ci._file(self.board, "demo", "main_ci.lock")):
            self.assertEqual(main_ci.precheck(self.board, "demo", self.github, MAIN_SHA), [])
        self.assertEqual(self.prechecks.call_count, 1)
        self.assertIsNone(self.prechecked())

    def test_a_precheck_that_cannot_run_is_an_error_line(self):
        self.prechecks.side_effect = main_precheck.ProjectError("no clone")
        self.assertEqual(main_ci.precheck(self.board, "demo", self.github, MAIN_SHA),
                         ["error: main precheck: no clone"])
        self.assertIsNone(self.prechecked())

    def test_watch_pull_steps_only_the_named_pull_request_and_withdraws_the_ended(self):
        pulls = [{"number": 255, "head": B, "base": A, "draft": False},
                 {"number": 256, "head": C, "base": A, "draft": False}]
        fake = mock.Mock(pulls=mock.Mock(return_value=pulls))
        with mock.patch.object(pr_watch, "_step", return_value="waiting on a read") as step, \
                mock.patch.object(pr_watch, "_withdraw_ended", return_value=["#254 merged at aaaa"]) as ended, \
                mock.patch.object(pr_review, "fetch", return_value=[]) as fetched:
            lines = pr_watch.watch_pull(self.board, "demo", 256, fake)
        self.assertEqual(lines, ["#256 waiting on a read", "#254 merged at aaaa"])
        self.assertEqual([c.args[3]["number"] for c in step.call_args_list], [256])
        self.assertEqual(ended.call_args.args[3], {255, 256})
        self.assertEqual(fetched.call_args.args[1], [pulls[1]])

    def merged_at(self, arg, lane):
        """Runs the merged-at hook with the lane inbox given (None: no lane holds the branch); returns the lines and (address, text) sent."""
        told = []
        with mock.patch.object(gh_webhook.lane_route, "inbox_of", return_value=lambda branch: lane), \
                mock.patch.object(pr_notify, "send",
                                  side_effect=lambda a, d: told.append((a, json.loads(d.splitlines()[1])["message"]["content"]))):
            return gh_webhook._hook(self.board, "demo", self.github, gh_webhook.MERGED_AT, arg), told

    def test_the_merged_at_line_goes_to_the_lane_and_once_to_the_project_inbox(self):
        lane = self.tmp / "lane.inbox.json"
        pr_notify.write_inbox(lane, {pr_notify.SOCKET_VAR: "pipe-lane", pr_notify.TOKEN_VAR: "tok"}, T0)
        text = f"#256 merged at {MAIN_SHA[:12]}"
        lines, told = self.merged_at((256, MAIN_SHA, "feat/x"), lane)
        self.assertEqual(told, [("pipe-lane", text), ("pipe-havne1", text)])
        self.assertEqual(lines, [f"noted: {text}"] * 2)
        self.assertEqual(self.merged_at((256, MAIN_SHA, "feat/x"), lane), ([], []))

    def test_a_merge_pr_watch_told_is_not_told_again_by_the_webhook_and_the_other_way_round(self):
        lane = self.tmp / "lane.inbox.json"
        pr_notify.write_inbox(lane, {pr_notify.SOCKET_VAR: "pipe-lane", pr_notify.TOKEN_VAR: "tok"}, T0)
        mark = pr_notify.merged_key(256, MAIN_SHA)
        pr_notify.tell(self.board, "demo", mark)
        pr_notify.tell(self.board, "demo", mark + pr_notify.LANE_COPY)
        self.assertEqual(self.merged_at((256, MAIN_SHA, "feat/x"), lane), ([], []))
        lines, told = self.merged_at((257, MAIN_SHA, "feat/x"), lane)
        self.assertEqual(len(told), 2)
        self.assertTrue(pr_notify.told(self.board, "demo", pr_notify.merged_key(257, MAIN_SHA)))
        self.assertEqual(pr_notify.note(self.board, "demo", pr_notify.merged_key(257, MAIN_SHA), "again"), "")

    def test_the_merged_at_line_goes_to_the_lane_holding_the_branch_else_the_project_inbox(self):
        text = f"#257 merged at {MAIN_SHA[:12]}"
        for what, lane, number in [("a lane without a file", self.tmp / "missing.json", 257), ("no lane", None, 258)]:
            with self.subTest(what):
                lines, told = self.merged_at((number, MAIN_SHA, "gone/y"), lane)
                self.assertEqual(told, [("pipe-havne1", text.replace("257", str(number)))])
                self.assertEqual(self.merged_at((number, MAIN_SHA, "gone/y"), lane), ([], []))

    def test_a_lane_that_cannot_be_written_does_not_keep_the_coordinator_from_hearing(self):
        lane = self.tmp / "lane.inbox.json"
        pr_notify.write_inbox(lane, {pr_notify.SOCKET_VAR: "pipe-lane", pr_notify.TOKEN_VAR: "tok"}, T0)
        text = f"#256 merged at {MAIN_SHA[:12]}"
        told = []

        def send(address, data):
            if address == "pipe-lane":
                raise FileNotFoundError(2, "gone")
            told.append(address)
        with mock.patch.object(gh_webhook.lane_route, "inbox_of", return_value=lambda branch: lane), \
                mock.patch.object(pr_notify, "send", side_effect=send):
            lines = gh_webhook._hook(self.board, "demo", self.github, gh_webhook.MERGED_AT, (256, MAIN_SHA, "feat/x"))
        self.assertEqual(told, ["pipe-havne1"])
        self.assertEqual(len(lines), 2)
        self.assertIn("unsent", lines[0])
        self.assertEqual(lines[1], f"noted: {text}")

    def test_watch_pull_of_a_pull_request_no_longer_open_only_withdraws(self):
        fake = mock.Mock(pulls=mock.Mock(return_value=[]))
        with mock.patch.object(pr_watch, "_step") as step, \
                mock.patch.object(pr_watch, "_withdraw_ended", return_value=["#256 merged at cccc"]):
            self.assertEqual(pr_watch.watch_pull(self.board, "demo", 256, fake), ["#256 merged at cccc"])
        step.assert_not_called()


class WithThePollTests(ReceiverCase):

    def test_an_event_then_the_poll_tells_the_inbox_one_line(self):
        self.gh.runs = [run(1, A, 0)]
        receiver = self.receiver()
        self.deliver(receiver, "workflow_run_main_completed")
        with mock.patch.object(pr_notify, "send", side_effect=self.send):
            receiver.drain()
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.sent, [f"main green at {A[:12]}"])

    def test_the_poll_then_an_event_tells_the_inbox_one_line(self):
        self.gh.runs = [run(1, A, 0)]
        self.assertEqual(self.poll(), [f"sent: main green at {A[:12]}"])
        receiver = self.receiver()
        self.deliver(receiver, "workflow_run_main_completed")
        with mock.patch.object(pr_notify, "send", side_effect=self.send):
            self.assertEqual(receiver.drain(), [])
        self.assertEqual(self.sent, [f"main green at {A[:12]}"])


class ServerTests(ReceiverCase):

    def post(self, port: int, name: str, secret: str = "", delivery: str = "d-1", data=None):
        body = data if data is not None else json.dumps({**fixture(name), "repository": {"full_name": "o/demo"}}).encode("utf-8")
        req = urllib.request.Request(f"http://127.0.0.1:{port}/", data=body, headers=headers(name, delivery, secret, body))
        try:
            with urllib.request.urlopen(req, timeout=5) as got:
                return got.status, got.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")

    def test_the_listener_answers_each_delivery_over_loopback(self):
        receiver = self.receiver("s3cret")
        http = gh_webhook.server(receiver, 0)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        port = http.server_address[1]
        self.assertEqual(http.server_address[0], "127.0.0.1")
        self.assertEqual(self.post(port, "workflow_run_main_completed", "s3cret"), (202, "queued"))
        self.assertEqual(self.post(port, "workflow_run_main_completed", "s3cret"), (200, "duplicate"))
        self.assertEqual(self.post(port, "workflow_run_main_completed", "wrong", "d-2")[0], 401)
        with self.assertRaises(urllib.error.HTTPError) as got:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5)
        self.assertEqual(got.exception.code, 405)
        self.assertEqual(receiver.jobs.qsize(), 1)

    def test_a_body_over_the_cap_is_refused_unread(self):
        receiver = self.receiver()
        http = gh_webhook.server(receiver, 0)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        with mock.patch.object(gh_webhook, "MAX_BODY", 10):
            self.assertEqual(self.post(http.server_address[1], "workflow_run_main_completed")[0], 413)


class PortTests(ReceiverCase):

    def test_a_port_in_use_stops_the_listener_with_a_message_naming_port(self):
        taken = socket.socket()
        self.addCleanup(taken.close)
        taken.bind((gh_webhook.HOST, 0))
        taken.listen()
        with self.assertRaises(OSError) as got:
            gh_webhook.server(self.receiver(), taken.getsockname()[1])
        self.assertIn(f"cannot listen on 127.0.0.1:{taken.getsockname()[1]}", str(got.exception))
        self.assertIn("--port", str(got.exception))

    def test_the_default_port_is_not_the_mcp_servers(self):
        self.assertEqual(gh_webhook.PORT, 8775)


class CommandTests(unittest.TestCase):

    def test_gh_webhook_listens_for_the_project_on_the_given_port(self):
        with mock.patch.object(gh_webhook, "serve", return_value=0) as serve, mock.patch.object(cli, "Board"):
            self.assertEqual(cli.main(["gh-webhook", "--project", "demo", "--port", "9001"]), 0)
        self.assertEqual(serve.call_args.args[1:], ("demo", 9001, "GH_WEBHOOK_SECRET"))


if __name__ == "__main__":
    unittest.main()
