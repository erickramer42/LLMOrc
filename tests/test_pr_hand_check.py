"""Tests of the hand check of each blocker pr-watch holds at a head (ADR-0013), against a fake gh."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tasks import pr_actions, pr_hand_check, pr_notify, pr_review, pr_watch, stop_writes  # noqa: E402
from tasks.__main__ import main as tasks_main  # noqa: E402
from tasks.board import TaskError  # noqa: E402
from tasks.pr_hand_check import CONFIRMED, REFUTED  # noqa: E402
from tasks.projects import ProjectError, load_project  # noqa: E402
from test_pr_review import NEW_LINE, PullTestCase, blocker  # noqa: E402

CAUSE = "int count = 0;"
SECOND = blocker(finding=1, quote=CAUSE, claim="count starts at zero and is never reset.")


class HandCheckTests(PullTestCase):

    def setUp(self):
        super().setUp()
        self.configure(hand_check_blockers=True)

    def watch(self):
        line, = pr_watch.watch_once(self.board, "demo", self.gh)
        return line

    def held(self, items, head=None):
        """Reads the pull request at its head, answered with the items, and
        returns the pass's line after the answer."""
        if head:
            self.fake.pull["head"]["sha"] = head
        read = self.watch()
        self.answer(read.split()[3], items)
        return self.watch()

    def check(self, finding, verdict, quote=CAUSE, head=None, **kw):
        proj = load_project("demo", self.projects)
        return pr_hand_check.check_blocker(self.board, proj, 5, head or self.head, finding,
                                           verdict, "count is bounded by the guard", quote, **kw)

    def waiting(self, n, findings, head=None):
        return (f"#5 waiting: hand check of {n} blockers at {(head or self.head)[:12]} "
                f"(findings {findings})")

    def test_a_blocker_waits_for_its_hand_check_and_then_posts_by_its_verdict(self):
        cases = [
            ("confirmed", [blocker()], [(0, CONFIRMED)], pr_review.REQUEST_CHANGES,
             "holds: confirmed by hand"),
            ("refuted", [blocker()], [(0, REFUTED)], pr_review.APPROVE,
             "kept as a concern: refuted by hand"),
            ("one of two refuted", [blocker(), SECOND], [(0, REFUTED), (1, CONFIRMED)],
             pr_review.REQUEST_CHANGES, "kept as a concern: refuted by hand"),
        ]
        for name, items, checks, event, said in cases:
            with self.subTest(name):
                self.tearDown()
                self.setUp()
                findings = ", ".join(str(i["finding"]) for i in items)
                self.assertEqual(self.held(items), self.waiting(len(items), findings))
                for finding, verdict in checks[:-1]:
                    self.check(finding, verdict)
                left = checks[-1][0]
                if len(checks) > 1:
                    self.assertEqual(self.watch(), self.waiting(1, left))
                self.assertEqual(self.fake.posted, [])
                self.check(*checks[-1])
                self.assertEqual(self.watch(), f"#5 posted: {event} at {self.head[:12]}")
                [posted] = self.fake.posted
                self.assertEqual(posted["event"], event)
                self.assertIn(said, posted["body"])
                self.assertIn("count is bounded by the guard", posted["body"])

    def test_a_refuted_blocker_is_listed_as_a_follow_up(self):
        self.held([blocker()])
        self.check(0, REFUTED)
        self.watch()
        body = self.fake.posted[0]["body"]
        self.assertNotIn("Blockers:\n", body)
        self.assertIn("Follow-ups (these do not hold this review):\n\n- `core/a.cpp:2`: tick() stops at 10", body)
        record = json.loads(pr_review.record_path(self.board, "owner/demo", 5, self.head)
                            .read_text(encoding="utf-8"))
        self.assertEqual([(c["finding"], c["verdict"]) for c in record["review"]["hand_checks"]],
                         [(0, REFUTED)])

    def test_held_blockers_are_told_to_the_hand_check_inbox_once_per_blocker_and_head(self):
        sent, inboxes = [], {}
        for name in ("lane", "coordinator"):
            inboxes[name] = self.tmp / f"{name}.json"
            pr_notify.write_inbox(inboxes[name], {pr_notify.SOCKET_VAR: name,
                                                  pr_notify.TOKEN_VAR: "t"}, datetime.now())
        self.configure(notify={"inbox_file": str(inboxes["lane"]),
                               "hand_check_inbox": str(inboxes["coordinator"])})

        def told():
            return [data for pipe, data in sent if pipe == "coordinator"]
        refused = stop_writes.WritesStopped("notify send refused: STOP_WRITES is set")
        with mock.patch.object(pr_notify, "send", side_effect=refused):
            line = self.held([blocker(), SECOND])
        self.assertIn("; notify: the line for hand-check #5 " + self.head + " finding 0 is "
                      "unsent, notify send refused: STOP_WRITES is set;", line)
        with mock.patch.object(pr_notify, "send", lambda pipe, data: sent.append((pipe, data))):
            line = self.watch()
            self.assertTrue(line.startswith(self.waiting(2, "0, 1") + "; noted: pr-watch demo: "))
            self.watch()
            self.assertEqual(len(told()), 1)
            self.assertIn(b"#5 " + self.head[:8].encode() + b" waits on a hand check of "
                          b"findings 0, 1", told()[0])
            later = self.commit_on(self.head, "core/a.cpp", "int later = 2;\n")
            self.held([blocker()], head=later)
            self.watch()
        self.assertEqual(len(told()), 2)
        self.assertIn(b"#5 " + later[:8].encode(), told()[1])
        self.configure(notify={"inbox_file": str(inboxes["lane"])})
        self.assertEqual(pr_notify.hand_check_inbox(self.board, "demo"), inboxes["lane"])
        self.configure(notify={"inbox_file": str(inboxes["lane"]), "hand_check_inbox": " "})
        with self.assertRaisesRegex(ProjectError, "hand_check_inbox takes a path"):
            pr_notify.hand_check_inbox(self.board, "demo")

    def test_a_split_read_s_reason_is_shown_beside_its_blocker_to_the_hand_check(self):
        inbox, sent = self.tmp / "coordinator.json", []
        pr_notify.write_inbox(inbox, {pr_notify.SOCKET_VAR: "coordinator",
                                      pr_notify.TOKEN_VAR: "t"}, datetime.now())
        self.configure(notify={"inbox_file": str(inbox)})
        why = "the claim says c_limit is missing from the change, but part 2's core/c.cpp has it"
        notes = [{"finding": 0, "file": "core/a.cpp", "quote": NEW_LINE, "why": why},
                 {"finding": 1, "file": "core/other.cpp", "quote": CAUSE, "why": "wrong place"}]
        record = {"pr": 5, "head": self.head}
        view = {"state": "done", "result": {"blockers": [blocker(), SECOND], "concerns": []}}
        for _ in range(2):
            _, _, waits = pr_hand_check.gate(self.board, "owner/demo", record, view,
                                             {"split_notes": notes}, True)
        self.assertEqual([w.get("split_note") for w in waits], [why, None])
        actions = {"items": [{"what": "pull", "pr": 5, "head": self.head,
                              "state": pr_hand_check.WAITING + "2 blockers"}]}
        listed = pr_hand_check.waiting(self.board, "owner/demo", actions)
        self.assertEqual([w.get("split_note") for w in listed], [why, None])
        with mock.patch.object(pr_notify, "send", lambda pipe, data: sent.append(data)):
            pr_notify.hand_waiting(self.board, "demo", 5, self.head, waits)
        [data] = sent
        self.assertIn(f"findings 0, 1 (pr-hand-check-waiting); finding 0 (split read): {why}".encode(),
                      data)
        self.assertNotIn(b"wrong place", data)
        self.assertEqual(data.count(b"split read"), 1)

    def test_negative_controls(self):
        def moved():
            self.held([blocker()])
            self.check(0, CONFIRMED)
            self.watch()
            later = self.commit_on(self.head, "core/a.cpp", "int later = 2;\n")
            line = self.held([blocker()], head=later)
            with self.assertRaisesRegex(TaskError, "not a blocker pr-watch holds"):
                self.check(0, CONFIRMED, head=self.head[::-1])
            return line, self.waiting(2, "0, 100", later), ["REQUEST_CHANGES"]

        def concerns_only():
            line = self.held([blocker(severity="concern")])
            self.assertFalse(pr_hand_check.path(self.board, "owner/demo", 5, self.head).exists())
            return line, f"#5 posted: APPROVE at {self.head[:12]}", ["APPROVE"]

        def switched_off():
            self.configure(hand_check_blockers=False)
            return (self.held([blocker()]), f"#5 posted: REQUEST_CHANGES at {self.head[:12]}",
                    ["REQUEST_CHANGES"])

        def another_blocker_under_its_number():
            self.held([blocker()])
            self.check(0, REFUTED)
            path = pr_hand_check.path(self.board, "owner/demo", 5, self.head)
            check = json.loads(path.read_text(encoding="utf-8"))
            check["held"][0]["quote"] = "void other();"
            path.write_text(json.dumps(check), encoding="utf-8")
            return self.watch(), self.waiting(1, 0), []

        def a_refuted_row_with_no_source_or_settled_entry(source):
            self.held([blocker()])
            self.check(0, REFUTED)
            path = pr_hand_check.path(self.board, "owner/demo", 5, self.head)
            check = json.loads(path.read_text(encoding="utf-8"))
            check["findings"][0].pop("source")
            check["findings"][0].update({"source": source} if source else {})
            path.write_text(json.dumps(check), encoding="utf-8")
            return self.watch(), f"#5 posted: REQUEST_CHANGES at {self.head[:12]}", ["REQUEST_CHANGES"]

        for case in (moved, concerns_only, switched_off, another_blocker_under_its_number,
                     lambda: a_refuted_row_with_no_source_or_settled_entry(None),
                     lambda: a_refuted_row_with_no_source_or_settled_entry(pr_hand_check.SETTLED)):
            with self.subTest(getattr(case, "__name__", "")):
                self.tearDown()
                self.setUp()
                line, wanted, events = case()
                self.assertEqual(line, wanted)
                self.assertEqual([p["event"] for p in self.fake.posted], events)

    def test_a_hand_check_needs_a_held_blocker_one_line_and_a_verbatim_quote(self):
        self.held([blocker()])
        cases = {
            "a short head": (dict(head=self.head[:12]), "full 40-character"),
            "a verdict": (dict(verdict="maybe"), "confirmed or refuted"),
            "an empty reason": (dict(reason=" "), "one line"),
            "two lines": (dict(reason="bounded\nby the guard"), "one line"),
            "a finding not held": (dict(finding=3), "finding 3 is not a blocker"),
            "a quote not in the file": (dict(quote="int count = 1;"), "not verbatim"),
            "an empty quote": (dict(quote=""), "not verbatim"),
            "a file not at the head": (dict(file="core/none.cpp"), "could not be read"),
        }
        proj = load_project("demo", self.projects)
        for name, (change, said) in cases.items():
            with self.subTest(name):
                args = {"head": self.head, "finding": 0, "verdict": CONFIRMED,
                        "reason": "bounded", "quote": CAUSE, **change}
                with self.assertRaisesRegex(TaskError, said):
                    pr_hand_check.check_blocker(self.board, proj, 5, **args)
        self.assertEqual(self.check(0, CONFIRMED, quote=NEW_LINE)["row"]["file"],
                         "core/a.cpp")

    def test_the_commands_list_what_waits_and_record_a_check(self):
        self.held([blocker(), SECOND])
        steps = {5: {"head": self.head, "draft": False, "step": self.watch()[3:]}}
        actions = pr_actions.build(self.board, "demo", steps, [], None,
                                   pr_actions._utc("2026-12-13T00:00:00Z"))
        self.assertEqual(actions["items"][0]["move"], pr_actions.REVIEWER)
        self.assertIn("pr-hand-check-blocker", actions["items"][0]["need"])
        pr_actions.path(self.board, "demo").parent.mkdir(parents=True, exist_ok=True)
        pr_actions.path(self.board, "demo").write_text(json.dumps(actions), encoding="utf-8")
        env = {"LLMORCH_RECORDS_DIR": str(self.board.dir.parent),
               "LLMORCH_PROJECTS_FILE": str(self.projects)}

        def run(*argv):
            out = io.StringIO()
            with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
                code = tasks_main(list(argv))
            return code, json.loads(out.getvalue())

        code, out = run("pr-hand-check-waiting", "--project", "demo")
        self.assertEqual((code, [(w["pr"], w["finding"]) for w in out["waiting"]]),
                         (0, [(5, 0), (5, 1)]))
        code, _ = run("pr-hand-check-blocker", "--project", "demo", "--pr", "5", "--head",
                      self.head, "--finding", "1", "--refute", "--reason", "reset in tick",
                      "--quote", CAUSE)
        self.assertEqual(code, 0)
        code, out = run("pr-hand-check-waiting", "--project", "demo")
        self.assertEqual([w["finding"] for w in out["waiting"]], [0])
        other = {**actions, "items": [{**actions["items"][0], "state": "reviewed: x"}]}
        self.assertEqual(pr_hand_check.waiting(self.board, "owner/demo", other), [])

    def test_the_approval_body_record_keeps_the_held_blockers_and_their_checks(self):
        self.held([blocker()])
        self.check(0, CONFIRMED)
        pr_hand_check.record(self.board, "owner/demo", 5, self.head, "Hand-checked.", [])
        check = pr_hand_check.read(self.board, "owner/demo", 5, self.head)
        self.assertEqual((check["body"], pr_hand_check.unsettled(check)), ("Hand-checked.", [0]))
        self.check(0, REFUTED)
        self.assertEqual(pr_hand_check.unsettled(pr_hand_check.read(
            self.board, "owner/demo", 5, self.head)), [])

    def test_a_hand_check_refuses_held_blockers_with_no_row_unless_named(self):
        self.held([blocker(), SECOND])
        with self.assertRaises(TaskError) as ctx:
            pr_hand_check.record(self.board, "owner/demo", 5, self.head, "ok", [])
        said = str(ctx.exception)
        for part in ("finding 0", "finding 1", CAUSE, "pr-hand-check-blocker", "--finding 1"):
            self.assertIn(part, said)
        self.assertIsNone(pr_hand_check.read(self.board, "owner/demo", 5, self.head).get("body"))
        out = self.check(1, REFUTED)
        self.assertEqual((out["row"]["finding"], [b["finding"] for b in out["unsettled"]],
                          sorted(out)), (1, [0], ["row", "unsettled"]))
        with self.assertRaisesRegex(TaskError, "finding 0"):
            pr_hand_check.record(self.board, "owner/demo", 5, self.head, "ok", [])
        done = pr_hand_check.record(self.board, "owner/demo", 5, self.head, "ok", [], (0,))
        self.assertEqual(done["body"], "ok")


if __name__ == "__main__":
    unittest.main()
