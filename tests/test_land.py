"""Tests of the land step (ADR-0144): the queue's order, each landing path and each refusal, with git, gh and the inboxes faked."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
_spec = importlib.util.spec_from_file_location("land", ROOT / "scripts" / "land.py")
land = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(land)
from tasks import gh_webhook, infra_rerun, land_event, land_queue, pr_ci  # noqa: E402
from tasks.board import Board  # noqa: E402

D0, D1, A, B, C = "d" * 39 + "0", "d" * 39 + "1", "a" * 40, "b" * 40, "c" * 40
SUMMARY = "pulled d000..a000 (3 files, CI run 7 passed); restart the MCP servers for tasks/router.py"
DEV_FILE = "refs/heads/dev"


def done(rc=0, out="", err=""):
    return subprocess.CompletedProcess([], rc, out, err)


def row(rid, conclusion, status="completed", sha=A):
    return {"databaseId": rid, "status": status, "conclusion": conclusion, "headSha": sha}


class FakeGit:
    """git and gh over a tiny model: each commit knows which dev commits it contains."""

    def __init__(self):
        self.dev, self.contains, self.heads, self.runs, self.log = D0, {D0: {D0}}, {}, {}, []
        self.moves, self.race, self.conflict, self.push_error, self.merges, self.landed = [], [], None, None, 0, []

    def branch(self, name, sha, on=D0):
        self.heads[name] = sha
        self.contains[sha] = {on}

    def move_dev(self, sha):
        self.contains[sha] = self.contains[self.dev] | {sha}
        self.dev = sha

    def pushes(self, ref=DEV_FILE):
        return [sha for sha, to in self.landed if to == ref]

    def __call__(self, args, env=None):
        self.log.append(tuple(args))
        if args[0] == "gh":
            return done(out=json.dumps(self.runs.get((args[args.index("--branch") + 1], args[args.index("--commit") + 1]), [])))
        cmd = args[1]
        if cmd == "ls-remote":
            name = args[3].split("refs/heads/")[1]
            return done(out=f"{self.heads[name]}\trefs/heads/{name}" if name in self.heads else "")
        if cmd == "fetch":
            if self.moves:
                self.move_dev(self.moves.pop(0))
            return done()
        if cmd == "rev-parse":
            return done(out=self.dev)
        if cmd == "merge-base":
            return done(rc=0 if args[3] in self.contains[args[4]] else 1)
        if cmd == "merge-tree":
            return done(rc=1, out="t" * 40 + "\n" + "\n".join(self.conflict)) if self.conflict else done(out="t" * 40)
        if cmd == "commit-tree":
            self.merges += 1
            made = f"e{self.merges}".ljust(40, "e")
            self.contains[made] = self.contains[args[4]] | self.contains[args[6]]
            return done(out=made)
        if cmd == "push":
            sha, ref = args[3].split(":")
            if self.push_error:
                return done(rc=1, err=self.push_error)
            if ref == DEV_FILE:
                if self.race:
                    self.move_dev(self.race.pop(0))
                if self.dev not in self.contains[sha]:
                    return done(rc=1, err="! [rejected] (non-fast-forward)")
                self.move_dev(sha)
            else:
                self.heads[ref.split("refs/heads/")[1]] = sha
            self.landed.append((sha, ref))
            return done()
        raise AssertionError(f"unexpected {args}")


class LandCase(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        projects = self.tmp / "projects.json"
        projects.write_text(json.dumps({"projects": {"demo": {
            "root": ".", "github": "o/demo", "notify": {"inbox_file": "coord.json"}}}}), encoding="utf-8")
        self.board = Board(self.tmp / "records" / "tasks", projects)
        self.git, self.sent, self.pulled, self.pull_error, self.send_why = FakeGit(), [], [], None, ""
        self.git.branch("feat/a", A)
        self.git.branch("feat/b", B)

    def pull(self):
        if self.pull_error:
            raise land.Refused(self.pull_error)
        self.pulled.append(self.git.dev)
        return SUMMARY

    def send(self, inbox, text):
        self.sent.append((inbox, text))
        return self.send_why

    def main(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = land.main(["%s" % a for a in argv], self.git, self.pull, self.send, self.board, self.tmp)
        return rc, out.getvalue()

    def check(self, branch="feat/a", sha=A, lane="llmorc4", inbox="lane4.json"):
        args = ["check", "--project", "demo", "--lane", lane, branch, sha]
        return self.main(*(args + (["--lane-inbox", inbox] if inbox else [])))

    def event(self, branch, sha, conclusion="success", line="CI 1 x: green"):
        return self.main("event", "--project", "demo", "--conclusion", conclusion, "--line", line, branch, sha)

    def queue(self):
        return land_queue.read(land_queue.folder(self.board, "demo"))["queue"]

    def texts(self):
        return [(i, t) for i, t in self.sent]

    def assert_nothing_landed(self):
        self.assertEqual(self.git.pushes(), [])


class OrderTests(LandCase):

    def test_checks_queue_in_order_and_a_second_check_moves_the_branch_to_the_tail(self):
        self.check("feat/a", A)
        self.check("feat/b", B, "llmorc3", "lane3.json")
        self.assertEqual([r["branch"] for r in self.queue()], ["feat/a", "feat/b"])
        self.git.branch("feat/a", C)
        self.check("feat/a", C)
        self.assertEqual([(r["branch"], r["sha"]) for r in self.queue()], [("feat/b", B), ("feat/a", C)])
        self.assertIn("feat/b@" + B[:12], self.main("status", "--project", "demo")[1])

    def test_an_unreadable_queue_is_refused_and_left_as_it_is(self):
        self.check("feat/a", A)
        self.check("feat/b", B, "llmorc3", "lane3.json")
        where = land_queue.folder(self.board, "demo") / "queue.json"
        whole = where.read_bytes()
        for name, body in (("truncated", whole[:-5]), ("not a queue", b'{"queue": {}, "lanes": {}}'),
                           ("a row without its fields", b'{"queue": [{"branch": "feat/a"}], "lanes": {}}')):
            with self.subTest(name):
                where.write_bytes(body)
                for args in (("event", "--project", "demo", "--conclusion", "success", "feat/other", C),
                             ("drop", "--project", "demo", "feat/a"), ("status", "--project", "demo")):
                    rc, out = self.main(*args)
                    self.assertEqual((rc, "refused:" in out, "unreadable" in out or "does not hold" in out),
                                     (1, True, True), args)
                    self.assertEqual(where.read_bytes(), body)
                self.assertTrue(land_queue.waiting(self.board, "demo"))
        where.unlink()
        self.assertEqual((self.queue(), land_queue.waiting(self.board, "demo")), ([], False))

    def test_only_the_head_is_worked_and_the_next_begins_when_it_ends(self):
        self.git.runs[("feat/b", B)] = [row(9, "success", sha=B)]
        self.check("feat/a", A)
        self.check("feat/b", B, "llmorc3", "lane3.json")
        self.assertEqual(self.git.pushes(), [])
        self.event("feat/a", A)
        self.event("dev", A)
        self.assertEqual(self.git.pushes(), [A])
        self.assertEqual([r["branch"] for r in self.queue()], ["feat/b"])
        self.assertEqual(self.queue()[0]["want"], "e1".ljust(40, "e"))
        self.assertEqual(self.git.pushes("refs/heads/feat/b"), ["e1".ljust(40, "e")])


class LandTests(LandCase):

    def test_a_green_line_fast_forwards_dev_then_the_dev_line_pulls_and_tells_both(self):
        self.check()
        self.event("feat/a", A)
        self.assertEqual(self.git.pushes(), [A])
        self.assertEqual(self.pulled, [])
        self.event("dev", A)
        self.assertEqual(self.pulled, [A])
        self.assertEqual(self.queue(), [])
        self.assertEqual(self.sent, [
            ("lane4.json", f"land: feat/a@{A[:12]} landed on dev, main checkout pulled"),
            ("coord.json", f"land: llmorc4 feat/a@{A[:12]} landed on dev: {SUMMARY}")])

    def test_a_check_after_the_green_line_lands_without_another_line(self):
        self.git.runs[("feat/a", A)] = [row(3, "failure"), row(5, "success")]
        self.check()
        self.assertEqual(self.git.pushes(), [A])

    def test_a_moved_dev_is_merged_in_cleanly_and_lands_only_after_its_own_green_line(self):
        self.git.move_dev(D1)
        self.check()
        self.event("feat/a", A)
        merged = "e1".ljust(40, "e")
        self.assertEqual(self.git.pushes(), [])
        self.assertEqual(self.git.pushes("refs/heads/feat/a"), [merged])
        self.assertIn(("git", "commit-tree", "t" * 40, "-p", A, "-p", D1), [a[:7] for a in self.git.log])
        self.assertEqual(self.sent, [("lane4.json", f"land: feat/a now at {merged[:12]} (dev merged in), waiting for its CI; pull before you push")])
        self.event("feat/a", A)
        self.assertEqual(self.git.pushes(), [])
        self.event("feat/a", merged)
        self.assertEqual(self.git.pushes(), [merged])
        self.event("dev", merged)
        self.assertEqual(self.pulled, [merged])

    def test_dev_moving_during_the_push_merges_the_new_dev_in_instead(self):
        self.git.race = [D1]
        self.git.runs[("feat/a", A)] = [row(3, "success")]
        self.check()
        self.assertEqual(self.git.pushes(), [])
        self.assertEqual(self.git.pushes("refs/heads/feat/a"), ["e1".ljust(40, "e")])

    def test_a_missed_ci_line_is_healed_by_the_next_event_of_any_branch(self):
        self.git.runs[("feat/a", A)] = [row(1, None, "in_progress")]
        self.check()
        self.event("feat/other", C)
        self.assert_nothing_landed()
        self.git.runs[("feat/a", A)] = [row(1, "success")]
        self.event("feat/other", C)
        self.assertEqual(self.git.pushes(), [A])
        self.assertEqual(self.queue()[0]["stage"], "dev")
        self.event("feat/other", C)
        self.assertEqual(self.pulled, [])
        self.git.runs[("dev", A)] = [row(2, "success")]
        self.event("feat/other", C)
        self.assertEqual(self.pulled, [A])
        self.assertEqual(self.queue(), [])

    def test_a_missed_red_dev_run_is_reported_by_the_next_event_and_a_check_reads_it_too(self):
        self.check()
        self.event("feat/a", A)
        self.git.runs[("dev", A)] = [row(2, "failure")]
        self.check("feat/b", B, "llmorc3", "lane3.json")
        self.assertEqual(self.pulled, [])
        self.assertIn("dev CI is red", self.sent[0][1])
        self.assertEqual([r["branch"] for r in self.queue()], ["feat/b"])

    def test_lane_inbox_is_remembered_and_a_lane_without_one_is_refused_naming_the_flag(self):
        rc, out = self.check(inbox=None)
        self.assertEqual(rc, 1)
        self.assertIn("--lane-inbox", out)
        self.assertEqual(self.queue(), [])
        self.check(inbox="lane4.json")
        self.git.branch("feat/b", B)
        self.check("feat/b", B, inbox=None)
        self.assertEqual([r["branch"] for r in self.queue()], ["feat/a", "feat/b"])

    def test_a_lane_with_no_given_inbox_is_told_at_the_file_its_session_saved_and_a_given_one_overrides_it(self):
        saved = self.tmp / ".claude" / "demo-inbox" / "llmorc4.json"
        rc, out = self.check(inbox=None)
        self.assertEqual((rc, self.queue()), (1, []))
        self.assertIn(str(saved), out)
        saved.parent.mkdir(parents=True)
        saved.write_text("{}", encoding="utf-8")
        self.assertEqual(self.check(inbox=None)[0], 0)
        self.event("feat/a", A, "failure")
        self.assertIn(str(saved), {i for i, _ in self.sent})
        self.sent.clear()
        self.git.branch("feat/b", B)
        self.check("feat/b", B, inbox="given.json")
        self.event("feat/b", B, "failure")
        self.assertIn("given.json", {i for i, _ in self.sent})
        self.assertNotIn(str(saved), {i for i, _ in self.sent})

    def test_the_queue_is_written_before_any_line_is_sent(self):
        seen = []
        self.check()
        self.event("feat/a", A)
        original = self.send

        def send(inbox, text):
            seen.append(self.queue())
            return original(inbox, text)
        self.send = send
        self.event("dev", A)
        self.assertEqual(seen, [[], []])

    def test_an_unsent_line_is_printed_and_never_stops_the_step(self):
        self.send_why = "pipe closed"
        self.check()
        self.event("feat/a", A)
        rc, out = self.event("dev", A)
        self.assertEqual(rc, 0)
        self.assertIn("not sent to lane llmorc4: pipe closed", out)
        self.assertEqual(self.queue(), [])


class RefusalTests(LandCase):

    def test_nothing_lands_without_a_recorded_check(self):
        self.event("feat/a", A)
        self.event("dev", A)
        self.main("event", "--project", "demo", "--conclusion", "success", "feat/b", B)
        self.assertEqual(self.git.pushes(), [])
        self.assertEqual(self.pulled, [])

    def test_only_the_line_the_head_waits_for_moves_it(self):
        self.check()
        for branch, sha in (("feat/a", B), ("feat/b", A), ("dev", A)):
            with self.subTest(branch=branch, sha=sha[:3]):
                self.event(branch, sha)
                self.assert_nothing_landed()
        self.assertEqual(self.queue()[0]["stage"], "ci")

    def test_a_pending_or_missing_run_waits(self):
        for rows in ([], [row(2, None, "in_progress")]):
            self.git.runs[("feat/a", A)] = rows
            self.check()
            self.assert_nothing_landed()
            self.assertEqual(len(self.queue()), 1)

    def test_each_ending_that_is_not_a_landing_is_reported_to_both_and_lands_nothing(self):
        def red():
            self.event("feat/a", A, "failure", "CI 1 feat/a@x: red (failure): tests, step unit")

        def conflict():
            self.git.move_dev(D1)
            self.git.conflict = ["core/a.cpp", "core/b.cpp"]
            self.event("feat/a", A)

        def moved():
            self.git.heads["feat/a"] = C
            self.event("feat/a", A)

        def pushed():
            self.git.push_error = "remote: permission denied"
            self.event("feat/a", A)

        def at_dev():
            self.git.move_dev(A)
            self.event("feat/a", A)

        cases = [("red", red, "not landed: CI is red at " + A[:12] + ": CI 1 feat/a@x: red (failure): tests, step unit"),
                 ("conflict", conflict, "not landed: merging dev into feat/a conflicts in core/a.cpp, core/b.cpp"),
                 ("branch moved", moved, f"not landed: feat/a is at {C[:12]}, not the checked {A[:12]}: check it again"),
                 ("push failed", pushed, "not landed: push to dev failed: remote: permission denied"),
                 ("already on dev", at_dev, "not landed: dev is already at " + A[:12])]
        for name, act, text in cases:
            with self.subTest(name):
                self.setUp()
                self.git.runs[("feat/a", A)] = [row(1, None, "in_progress")]
                self.check()
                act()
                self.assertEqual(self.git.pushes(), [])
                self.assertEqual(self.queue(), [])
                self.assertEqual([i for i, _ in self.sent], ["lane4.json", "coord.json"])
                self.assertIn(text, self.sent[0][1])

    def test_a_failed_main_pull_is_reported_as_on_dev_but_not_pulled_and_the_queue_goes_on(self):
        self.git.runs[("feat/b", B)] = [row(9, "success", sha=B)]
        self.check()
        self.check("feat/b", B, "llmorc3", "lane3.json")
        self.event("feat/a", A)
        self.pull_error = "the checkout is on feat/x, not dev"
        self.event("dev", A)
        self.assertEqual(self.pulled, [])
        self.assertIn(f"land: feat/a@{A[:12]} is on dev but the main checkout was not pulled: the checkout is on feat/x, not dev",
                      [t for _, t in self.sent])
        self.assertEqual([r["branch"] for r in self.queue()], ["feat/b"])

    def test_a_red_dev_run_is_reported_and_pulls_nothing(self):
        self.check()
        self.event("feat/a", A)
        self.event("dev", A, "failure", "CI 2 dev@x: red (failure): lint")
        self.assertEqual(self.pulled, [])
        self.assertIn("dev CI is red (CI 2 dev@x: red (failure): lint)", self.sent[0][1])
        self.assertEqual(self.queue(), [])

    def test_a_check_refuses_what_cannot_be_landed(self):
        cases = [("dev", D0, "never landed"), ("main", A, "never landed"), ("feat/a", "abc", "not a full commit sha"),
                 ("feat/a", C, "is pushed at " + A[:12]), ("feat/none", A, "is pushed at nothing")]
        for branch, sha, text in cases:
            with self.subTest(branch=branch, sha=sha[:3]):
                self.git.heads.setdefault("dev", D0)
                rc, out = self.check(branch, sha)
                self.assertEqual((rc, text in out, self.queue()), (1, True, []))


class HookTests(LandCase):

    def run_of(self, branch="feat/a", sha=A, conclusion="success", name="CI", path=land_event.WORKFLOW_PATH):
        return (5, branch, sha, conclusion, 1, name, (), path)

    def log(self):
        where = land_queue.log_path(self.board, "demo")
        return where.read_text(encoding="utf-8") if where.exists() else ""

    def test_an_empty_queue_starts_nothing(self):
        calls = []
        self.assertEqual(land_event.fire(self.board, "demo", None, self.run_of(), lambda *a: calls.append(a)), [])
        self.assertEqual(calls, [])

    def test_any_line_while_the_queue_has_an_entry_starts_the_step_and_never_waits_for_it(self):
        self.check()
        started = mock.Mock()
        for name in ("wait", "communicate", "poll"):
            getattr(started, name).side_effect = AssertionError(f"fire called {name}")
        calls = []

        def spawn(args, log):
            calls.append((args, log))
            return started
        for run in (self.run_of(), self.run_of("feat/other", B)):
            with self.subTest(run=run[1]):
                self.assertEqual(land_event.fire(self.board, "demo", None, run, spawn), [])
        self.assertEqual([c[0][2:4] for c in calls], [["event", "--project"]] * 2)
        self.assertEqual(calls[0][0][-2:], ["feat/a", A])
        self.assertEqual(calls[1][0][-2:], ["feat/other", B])
        self.assertEqual(calls[0][1], land_queue.log_path(self.board, "demo"))
        self.assertEqual(started.method_calls, [])

    def test_a_run_of_another_workflow_file_starts_nothing_and_never_lands_the_head(self):
        self.check()
        calls = []
        other = ".github/workflows/pr-text.yml"
        for conclusion in ("success", "failure"):
            for name, run in (("another file named CI", self.run_of(conclusion=conclusion, path=other)),
                              ("a run with no file path", self.run_of(conclusion=conclusion)[:6])):
                with self.subTest(name, conclusion=conclusion):
                    got = land_event.fire(self.board, "demo", lambda: mock.Mock(red_jobs=lambda _: []), run,
                                          lambda *a: calls.append(a))
                    self.assertEqual((got, calls), ([], []))
        self.assertEqual((self.git.pushes(), [r["stage"] for r in self.queue()]), ([], [land_queue.CI]))
        self.projects_with(ci_workflow="Tests")
        land_event.fire(self.board, "demo", None, self.run_of(name="Tests", path=other), lambda *a: calls.append(a))
        land_event.fire(self.board, "demo", None, self.run_of(name="Tests"), lambda *a: calls.append(a))
        self.assertEqual([c[0][-2:] for c in calls], [["feat/a", A]])
        self.assertEqual(land_event.WORKFLOW_FILE, land.main_pull.WORKFLOW)

    def projects_with(self, **notify):
        projects = self.tmp / "projects.json"
        projects.write_text(json.dumps({"projects": {"demo": {
            "root": ".", "github": "o/demo", "notify": {"inbox_file": "coord.json", **notify}}}}), encoding="utf-8")

    def test_a_start_that_fails_is_returned_and_recorded_in_the_land_log(self):
        self.check()

        def spawn(args, log):
            raise FileNotFoundError(2, "python gone")
        got = land_event.fire(self.board, "demo", None, self.run_of(), spawn)
        self.assertEqual(len(got), 1)
        self.assertIn(f"land event feat/a@{A[:12]} did not start", got[0])
        self.assertIn("did not start", self.log())

    def test_the_real_start_is_detached_and_appends_the_output_to_the_log(self):
        self.check()
        with mock.patch.object(land_event.subprocess, "Popen") as popen:
            self.assertEqual(land_event.fire(self.board, "demo", None, self.run_of()), [])
        kwargs = popen.call_args.kwargs
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stderr"], subprocess.STDOUT)
        self.assertTrue("start_new_session" in kwargs or "creationflags" in kwargs)
        self.assertEqual(popen.call_args.args[0][2], "event")
        self.assertIn(f"event feat/a@{A[:12]} success", self.log())

    def test_a_red_attempt_whose_infra_rerun_started_starts_nothing_and_any_other_run_does(self):
        self.check()
        reran = infra_rerun.Reran(pr_ci._file(self.board, "demo", "reran.json"))
        self.assertTrue(reran.claim([{"id": 5, "run_attempt": 1}]))
        calls, path = [], land_event.WORKFLOW_PATH
        cases = [("the red attempt being rerun", self.run_of(conclusion="failure"), 0),
                 ("its red attempt after the rerun", (5, "feat/a", A, "failure", 2, "CI", (), path), 1),
                 ("its green attempt after the rerun", (5, "feat/a", A, "success", 2, "CI", (), path), 1),
                 ("a red run no rerun was started for", (6, "feat/a", A, "failure", 1, "CI", (), path), 1)]
        for name, run, starts in cases:
            with self.subTest(name):
                calls.clear()
                got = land_event.fire(self.board, "demo", lambda: mock.Mock(red_jobs=lambda _: []), run,
                                      lambda *a: calls.append(a))
                self.assertEqual((got, len(calls)), ([], starts))

    def test_the_webhook_runs_the_land_event_after_the_ci_line(self):
        self.check()
        with mock.patch.object(land_event, "fire", return_value=["land: y"]) as fire, \
                mock.patch.object(gh_webhook.ci_line, "announce", return_value=["noted"]):
            got = gh_webhook._hook(self.board, "demo", lambda: None, gh_webhook.CI_LINE, self.run_of())
        self.assertEqual(got, ["noted", "land: y"])
        self.assertEqual(fire.call_args.args[3], self.run_of())


class HandoffTests(LandCase):
    """A plain git project is never landed here: a person's change-handoff, or change-land under a lease, is its only way out."""

    def handoff_mode(self, land: str = "handoff"):
        host = {"kind": "git", "remote": "ssh://git.example/r.git", "server_guard": "hook", "land": land,
                **({"review_host": "Gerrit"} if land == "handoff" else {})}
        (self.tmp / "projects.json").write_text(json.dumps({"projects": {"demo": {
            "root": ".", "host": host, "notify": {"inbox_file": "coord.json"}}}}), encoding="utf-8")

    def ff_mode(self):
        self.handoff_mode("ff")

    def unreadable(self):
        (self.tmp / "projects.json").write_text("{not json", encoding="utf-8")

    def test_a_check_is_refused_and_a_head_queued_before_the_switch_is_not_pushed(self):
        for name, before, switch, want in (("a check", False, self.handoff_mode, "lands by handoff"),
                                           ("a head queued before", True, self.handoff_mode, "lands by handoff"),
                                           ("a check of an ff project", False, self.ff_mode, "with change-land"),
                                           ("a head queued before the project lands by ff", True, self.ff_mode,
                                            "with change-land"),
                                           ("a head queued before an unreadable projects file", True,
                                            self.unreadable, "{projects} cannot be read")):
            with self.subTest(name):
                self.setUp()
                if before:
                    self.check()
                switch()
                rc, out = self.event("feat/a", A) if before else self.check()
                self.assertEqual(self.git.pushes(), [])
                self.assertEqual(self.git.pushes("refs/heads/feat/a"), [])
                self.assertEqual(self.queue(), [])
                text = out if not before else "\n".join(t for _, t in self.sent)
                self.assertIn(want.format(projects=self.tmp / "projects.json"), text)
                if not before:
                    self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
