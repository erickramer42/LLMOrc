"""The dispatcher's safety jobs: Design intent in the queue, the runner's labeled draft, the cold read counted from pr-watch's record, the body lines, the owner's arm and the wait."""

import clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from plugin.hooks import deny_rules  # noqa: E402
from tasks import (  # noqa: E402
    dispatch_acts,
    dispatch_cold,
    dispatch_deny,
    dispatch_end,
    dispatch_hub,
    dispatch_job,
    dispatch_pause,
    dispatch_queue,
    dispatch_run,
    dispatch_state,
)
from tasks.stop_writes import WritesStopped  # noqa: E402
from tests.dispatch_fakes import FakeHub, completed, good_evidence, make_config, raw_pull  # noqa: E402

HEAD = "a" * 40
INTENT = "keep the gate closed."
SAFE = ("src/safe/x.py",)


def job(**kw):
    rec = dispatch_state.new_record("x", "task", "do x", "lane-model", "high", kw.pop("safety", True), None, intent=INTENT)
    rec.update({"pr": 7, "head": HEAD, "lane": "dispatch1", "state": "draft", **kw})
    return rec


def pull_of(hub, number=7):
    return hub.view(number)


class Queue(unittest.TestCase):
    def test_a_safety_line_needs_its_design_intent_and_keeps_it_verbatim(self):
        item, problem = dispatch_queue.parse_line(1, "- Rework x [ready: opus high safety]")
        self.assertIsNone(item)
        self.assertIn("Design intent", problem.fix)
        item, problem = dispatch_queue.parse_line(1, "- Rework x. Design intent: keep the gate closed, it guards data. Cost: low [ready: opus high safety]")
        self.assertIsNone(problem)
        self.assertEqual(item.intent, "keep the gate closed, it guards data.")
        item, problem = dispatch_queue.parse_line(1, "- Rework x [ready: opus high]")
        self.assertEqual((problem, item.intent), (None, None))


class Run(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.cfg = make_config(self.root)

    def test_a_safety_job_cannot_open_its_own_pull_request(self):
        files = mock.Mock(settings=Path("s"), mcp=None)
        for safety in (True, False):
            argv = dispatch_job.argv(self.cfg, {"model": "sonnet", "effort": "high", "safety": safety}, files)
            self.assertEqual("Bash(gh pr create:*)" in argv, safety)
            path = dispatch_deny.write(self.cfg, self.root / f"d{safety}.json", safety)
            hit = deny_rules.hits(deny_rules.load_rules(path), {"tool_name": "Bash", "tool_input": {"command": "gh pr create --draft"}})
            self.assertEqual(bool(hit), safety)

    def test_the_safety_land_line_names_the_body_file_and_the_intent(self):
        text = dispatch_job.task_with_land("do x", self.root / dispatch_job.BODY_FILE)
        self.assertIn(dispatch_job.BODY_FILE, text)
        self.assertIn("Design intent", text)
        self.assertNotIn(dispatch_job.LAND, text)

    def finish(self, hub, rec, pushed="a" * 40, body="# Gate\n\nHow it keeps the intent.", **kw):
        tree = self.tree = Path(tempfile.mkdtemp(dir=self.root))
        if body is not None:
            (tree / dispatch_job.BODY_FILE).write_text(body, encoding="utf-8")
        rec["worktree"] = str(tree)
        return dispatch_run._finish(self.cfg, hub, rec, pushed, **kw)

    def test_the_runner_opens_the_labeled_draft_with_the_intent_first_and_reads_it_back(self):
        hub = FakeHub()
        out = self.finish(hub, job(pr=None, state="running"))
        pull = hub.view(out["pr"])
        self.assertEqual(out["state"], "draft")
        self.assertTrue(pull["draft"])
        self.assertIn("safety", pull["labels"])
        self.assertTrue(pull["body"].startswith(f"Design intent: {INTENT}\n"))
        self.assertIn("How it keeps the intent.", pull["body"])
        self.assertFalse((self.tree / dispatch_job.BODY_FILE).exists())

    def test_a_record_written_with_model_and_effort_words_after_its_intent_opens_a_draft_with_the_intent_alone(self):
        hub = FakeHub()
        old = job(pr=None, state="running")
        old["intent"] = f"{INTENT} opus high"
        out = self.finish(hub, old)
        pull = hub.view(out["pr"])
        self.assertEqual(out["state"], "draft")
        self.assertTrue(pull["body"].startswith(f"Design intent: {INTENT}\n"))
        self.assertNotIn("opus high", pull["body"])

    def test_a_safety_job_told_on_cost_that_ends_on_its_resume_line_has_its_draft_opened_from_its_body_file(self):
        left = "write the test for b"
        cases = (("cost, body file", "cost", {}, False, "stopped", True), ("wall, body file: told to open none", "wall", {}, False, "stopped", False),
                 ("cost, no body file", "cost", {"body": None}, False, "stopped", False),
                 ("cost, no push", "cost", {"pushed": None}, False, "stopped", False),
                 ("cost, the draft refused", "cost", {}, True, "blocked", False))
        for name, kind, kw, refuse, state, opens in cases:
            hub = FakeHub()
            hub.create_fails = refuse
            rec = job(pr=None, state="running")
            tree = Path(tempfile.mkdtemp(dir=self.root))
            body = kw.get("body", "# Gate\n\nHow it keeps the intent.")
            if body is not None:
                (tree / dispatch_job.BODY_FILE).write_text(body, encoding="utf-8")
            rec["worktree"] = str(tree)
            with self.subTest(name):
                out = dispatch_pause.ended(hub, rec, kind, left, kw.get("pushed", HEAD), self.cfg)
                self.assertEqual((out["state"], out["resume_note"], bool(hub.pulls)), (state, left, opens))
                if opens:
                    pull = hub.view(out["pr"])
                    self.assertEqual((pull["draft"], "safety" in pull["labels"], pull["body"].startswith(f"Design intent: {INTENT}\n")),
                                     (True, True, True))

    def test_the_draft_is_titled_from_the_first_fix_or_feat_subject_else_the_first_subject_else_the_item_id(self):
        fix, feat = "fix(dispatch): keep the gate closed", "feat!: open a gate"
        cases = (("one subject", completed(fix + "\n"), fix),
                 ("a trailing docs commit", completed(f"{fix}\ndocs(deny): note it\n"), fix),
                 ("a trailing refactor", completed(f"{fix}\nrefactor(mcp): split it\n"), fix),
                 ("the first of two changes", completed(f"docs: a\n{feat}\n{fix}\n"), feat),
                 ("no fix or feat", completed("refactor: a\ndocs: b\n"), "refactor: a"),
                 ("no commits", completed(""), "x"), ("git fails", completed("", code=128), "x"))
        for name, out, want in cases:
            hub = FakeHub()
            with self.subTest(name):
                self.finish(hub, job(pr=None, state="running"), run=lambda *a, out=out, **k: out)
                self.assertEqual(hub.titles, [want])

    def test_no_commits_a_missing_body_file_and_a_refused_create_are_blocked(self):
        cases = (("no commits", FakeHub(), {"pushed": None}, "no pull request"),
                 ("no body file", FakeHub(), {"body": None}, "no pull request body"),
                 ("refused", FakeHub(), {}, "could not be opened"))
        cases[2][1].create_fails = True
        for name, hub, kw, why in cases:
            with self.subTest(name):
                out = self.finish(hub, job(pr=None, state="running"), **kw)
                self.assertEqual(out["state"], "blocked")
                self.assertIn(why, out["note"])
                self.assertEqual(hub.pulls, {})

    def test_the_runners_body_file_alone_is_no_uncommitted_work_and_an_unread_status_still_is(self):
        body = dispatch_job.BODY_FILE
        cases = (("a clean tree", 0, "", False), ("the body file only", 0, f"?? {body}\n", False),
                 ("the body file and a stray file", 0, f"?? {body}\n?? stray.txt\n", True), ("a changed file", 0, " M a.py\n", True),
                 ("a body file in a folder", 0, f"?? sub/{body}\n", True), ("another scratch file", 0, "?? .dispatch-commit.txt\n", False),
                 ("a name before the body file's", 0, f"?? x{body}\n", True),
                 ("a changed body file", 0, f" M {body}\n", True), ("a staged body file", 0, f"A  {body}\n", True),
                 ("a deleted body file", 0, f"D  {body}\n", True), ("a staged and changed body file", 0, f"AM {body}\n", True),
                 ("a status git cannot read", 128, "", True), ("an unread status naming the body file", 128, f"?? {body}\n", True))
        for name, code, status, want in cases:
            out = completed(status, code=code)
            with self.subTest(name):
                self.assertEqual(dispatch_job.dirty(self.root, lambda *a, out=out, **k: out), want)

    def test_nothing_is_created_under_the_stop_writes_switch(self):
        ran = []
        hub = dispatch_hub.Hub("o/demo", run=lambda *a, **k: ran.append(a) or completed("[]"))
        rec = job(pr=None, state="running")
        (self.root / dispatch_job.BODY_FILE).write_text("body", encoding="utf-8")
        rec["worktree"] = str(self.root)
        with mock.patch.object(dispatch_hub.stop_writes, "check", side_effect=WritesStopped("stopped")):
            out = dispatch_end.open_safety(self.cfg, hub, rec)
        self.assertEqual(out["state"], "blocked")
        self.assertEqual([c for c in ran if "create" in c[0]], [])


class HubWrites(unittest.TestCase):
    def test_create_label_and_edit_run_gh_and_read_the_number_from_the_url(self):
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            return completed("https://github.com/o/demo/pull/41\n")

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        hub = dispatch_hub.Hub("o/demo", run=run, acts=Path(tmp.name))
        self.assertEqual(hub.create("dispatch/x", "t", "body", "main", ["safety"]), 41)
        hub.label(41, "safety")
        hub.edit_body(41, "new")
        self.assertEqual([c[1:3] for c in calls], [["pr", "create"], ["pr", "edit"], ["pr", "edit"]])
        self.assertIn("--draft", calls[0])
        self.assertEqual(calls[0][calls[0].index("--label") + 1], "safety")
        self.assertIn("--add-label", calls[1])
        self.assertIn("--body-file", calls[2])


class Label(unittest.TestCase):
    def test_a_job_pull_request_on_safety_files_gets_the_label_added_and_read_back(self):
        cfg = make_config(Path(tempfile.gettempdir()))
        hub = FakeHub(raw_pull(files=SAFE))
        pull, fail = dispatch_end.labeled(cfg, hub, pull_of(hub))
        self.assertEqual((fail, pull["labels"]), (None, ["safety"]))
        hub = FakeHub(raw_pull(files=SAFE))
        hub.label_works = False
        self.assertIn("did not read back", dispatch_end.labeled(cfg, hub, pull_of(hub))[1])
        hub = FakeHub(raw_pull())
        self.assertEqual(dispatch_end.labeled(cfg, hub, pull_of(hub))[0]["labels"], [])


class ColdRead(unittest.TestCase):
    def setUp(self):
        self.cfg = make_config(Path(tempfile.gettempdir()))
        self.pull = dispatch_hub._pull(raw_pull(files=SAFE, labels=("safety",)))

    def judge(self, **kw):
        return dispatch_cold.judge(self.cfg, job(), self.pull, good_evidence(**kw))

    def test_the_written_line_names_no_model_and_passes_the_body_text_check(self):
        verdict = self.judge()
        self.assertNotIn("pool-model-1", verdict.line)
        self.assertNotIn("lane-model", verdict.line)
        self.assertEqual(verdict.reader, "havne-sub-pool-1/pool-model-1")
        dispatch_hub._pull_text("test", None, verdict.line)

    def test_each_missing_condition_is_a_named_gap_and_all_present_counts(self):
        cases = (("older head", {"head": "b" * 40}, "no pr-watch read", True),
                 ("unlabeled", {"labels": []}, "not a labeled read", False),
                 ("delta", {"read": "delta"}, "not a full read", False),
                 ("part", {"in_part": ["src/safe/x.py"]}, "unread in full", False),
                 ("lumo", {"worker": "stdio-lumo"}, "not a pool reader", False),
                 ("tribunal", {"worker": "havne-sub-pool-tribunal", "shadow": ["*tribunal*"]}, "shadow reader", False),
                 ("no review", {"event": None}, "no pr-watch review posted", True),
                 ("changes", {"event": "REQUEST_CHANGES"}, "requested changes", False),
                 ("comment", {"event": "COMMENT", "for_owner": 2}, "2 concerns to the owner", True),
                 ("no model", {"model": None}, "no pool ledger row", False))
        for name, kw, why, waiting in cases:
            with self.subTest(name):
                got = self.judge(**kw)
                self.assertIn(why, got.gap)
                self.assertEqual((got.line, got.waiting), (None, waiting))
        none = dispatch_cold.judge(self.cfg, job(), self.pull, None)
        self.assertTrue(none.waiting)
        ok = self.judge()
        self.assertIsNone(ok.gap)
        self.assertIn("pr-watch havne-sub-pool-1, full read of every changed file at " + HEAD[:12], ok.line)
        self.assertIn("written by dispatch1", ok.line)

    def test_a_draft_counts_a_clean_comment_and_a_ready_pull_request_an_approval(self):
        draft = dispatch_hub._pull(raw_pull(files=SAFE, labels=("safety",), draft=True))
        clean = good_evidence(event="COMMENT", clean_draft=True)
        self.assertIsNone(dispatch_cold.judge(self.cfg, job(), draft, clean).gap)
        self.assertTrue(dispatch_cold.judge(self.cfg, job(), self.pull, clean).waiting)
        self.assertTrue(dispatch_cold.judge(self.cfg, job(), draft, good_evidence()).waiting)


class Body(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_config(Path(self.tmp.name), owner="owner1")
        self.addCleanup(self.tmp.cleanup)

    def settle(self, hub, rec=None, evidence=None):
        with mock.patch.object(dispatch_cold, "evidence", return_value=evidence):
            return dispatch_end.settle(self.cfg, hub, rec or job(), hub.view(7), [])

    def test_a_job_written_cold_read_line_passes_nothing_without_a_record(self):
        hub = FakeHub(raw_pull(files=SAFE, labels=("safety",), body=f"Design intent: {INTENT}\n\nCold read: me, did not write the diff"))
        out = self.settle(hub)
        self.assertEqual(out["state"], "ready")
        self.assertNotIn("Cold read", hub.pulls[7]["body"])

    def test_the_handler_writes_the_line_with_the_head_and_rewrites_a_stale_one(self):
        stale = f"Design intent: {INTENT}\n\nwhy\n\nCold read: pr-watch w (a-model), full read of every changed file at {'b' * 12}, no blocker; written by dispatch1 (lane-model)"
        hub = FakeHub(raw_pull(files=SAFE, labels=("safety",), body=stale))
        out = self.settle(hub, evidence=good_evidence())
        self.assertEqual(out["state"], "merge-ready")
        self.assertIn(HEAD[:12], hub.pulls[7]["body"])
        self.assertNotIn("b" * 12, hub.pulls[7]["body"])
        self.assertEqual(hub.pulls[7]["body"].count("Cold read:"), 1)

    def test_a_body_intent_that_differs_from_the_record_is_rewritten_to_it(self):
        hub = FakeHub(raw_pull(files=SAFE, labels=("safety",), body="Design intent: something else\n\nwhy"))
        self.settle(hub, evidence=good_evidence())
        self.assertTrue(hub.pulls[7]["body"].startswith(f"Design intent: {INTENT}"))
        self.assertNotIn("something else", hub.pulls[7]["body"])

    def test_a_record_with_no_intent_or_a_body_that_does_not_read_back_is_blocked(self):
        cases = (("no Design intent", {"intent": None}, True, "the job record has no Design intent"),
                 ("the body edit does not stick", {}, False, "did not read back as written"))
        for name, kw, sticks, note in cases:
            with self.subTest(name):
                hub = FakeHub(raw_pull(files=SAFE, labels=("safety",), body="why"))
                if not sticks:
                    hub.edit_body = lambda number, body, hub=hub: hub.calls.append(f"body {number}")
                out = self.settle(hub, job(**kw), evidence=good_evidence())
                self.assertEqual(out["state"], "blocked")
                self.assertIn(note, out["note"])

    def test_merge_ready_needs_an_approval_at_the_head_not_an_older_decision(self):
        hub = FakeHub(raw_pull(files=SAFE, labels=("safety",), review="APPROVED"))
        for ev in (good_evidence(head="b" * 40), good_evidence(event=None), good_evidence(event="COMMENT", clean_draft=True)):
            self.assertEqual(self.settle(hub, evidence=ev)["state"], "ready")
        self.assertEqual(self.settle(hub, evidence=good_evidence())["state"], "merge-ready")


class OwnerArm(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_config(Path(self.tmp.name), owner="owner1")
        self.addCleanup(self.tmp.cleanup)

    def settle(self, hub, evidence, head=HEAD):
        with mock.patch.object(dispatch_cold, "evidence", return_value=evidence):
            return dispatch_end.settle(self.cfg, hub, job(head=head), hub.view(7), [])

    def test_the_owners_arm_sticks_and_another_login_is_disarmed_and_held(self):
        body = f"Design intent: {INTENT}"
        hub = FakeHub(raw_pull(files=SAFE, labels=("safety",), body=body, armed="owner1"))
        out = self.settle(hub, good_evidence())
        self.assertEqual((out["state"], out["owner_armed"]), ("merge-ready", True))
        self.assertNotIn("disarm 7", hub.calls)
        hub = FakeHub(raw_pull(files=SAFE, labels=("safety",), body=body, armed="someone"))
        out = self.settle(hub, good_evidence())
        self.assertEqual(out["state"], "held")
        self.assertIn("disarm 7", hub.calls)

    def test_the_dispatchers_own_arm_under_the_owners_login_is_disarmed_and_held_never_read_as_the_owners(self):
        hub = FakeHub(raw_pull(files=SAFE, labels=("safety",), body=f"Design intent: {INTENT}", armed="owner1"))
        hub._note(7, "arm")
        out = self.settle(hub, good_evidence())
        self.assertEqual((out["state"], out.get("owner_armed")), ("held", None))
        self.assertIn("armed by the dispatcher", out["note"])
        self.assertIn("disarm 7", hub.calls)
        again = FakeHub(raw_pull(files=SAFE, labels=("safety",), body=f"Design intent: {INTENT}", armed="owner1"))
        again.own = mock.Mock(side_effect=dispatch_hub.HubError("unreadable"))
        out = self.settle(again, good_evidence())
        self.assertEqual(out["state"], "blocked")
        self.assertNotIn("disarm 7", again.calls)

    def test_by_githubs_arm_time_an_owner_arm_after_the_dispatchers_stands_and_one_the_record_cannot_cover_is_held(self):
        ours = "2026-12-24T00:01:00Z"
        cases = (("the dispatcher's arm", ours, ours, False, [], "held"),
                 ("the dispatcher's arm GitHub stamps 301 s after its line", "2026-12-24T00:06:01Z", "2026-12-24T00:06:01Z",
                  False, [], "held"),
                 ("the owner's arm two hours after the dispatcher's disarm", ours, "2026-12-24T02:00:00Z", True, [], "merge-ready"),
                 ("an arm time unlike a standing dispatcher arm's", ours, "2026-12-24T02:00:00Z", False, [], "blocked"),
                 ("an owner arm after a live arm with no read-back time", None, "2026-12-24T02:00:00Z", False, [], "blocked"),
                 ("an arm from before the record began", ours, "2026-12-23T20:00:00Z", True, [], "blocked"),
                 ("an unreadable line that may be this one", ours, "2026-12-24T02:00:00Z", True, [7], "blocked"),
                 ("an unreadable line of another", ours, "2026-12-24T02:00:00Z", True, [8], "merge-ready"))
        for name, confirm, at, ended, bad, state in cases:
            with self.subTest(name):
                hub = FakeHub(raw_pull(files=SAFE, labels=("safety",), body=f"Design intent: {INTENT}", armed="owner1"))
                hub.pulls[7]["autoMergeRequest"]["enabledAt"] = confirm
                hub._note(7, "arm")
                if ended:
                    hub._note(7, "disarm", hub.acts[0]["id"])
                hub.pulls[7]["autoMergeRequest"]["enabledAt"] = at
                hub.bad = bad
                hub.own = lambda h=hub: dispatch_acts.Acts(h.acts, h.bad, since=dispatch_acts._at("2026-12-24T00:00:00Z"))
                out = self.settle(hub, good_evidence())
                self.assertEqual(out["state"], state)
                self.assertEqual("disarm 7" in hub.calls, state == "held")

    def test_a_bot_login_arm_of_a_safety_pull_request_is_disarmed_and_held(self):
        hub = FakeHub(raw_pull(files=SAFE, labels=("safety",), body=f"Design intent: {INTENT}", armed="bot-login"))
        out = self.settle(hub, good_evidence())
        self.assertEqual(out["state"], "held")
        self.assertNotIn("owner_armed", out)
        self.assertIn("disarm 7", hub.calls)

    def test_an_owner_arm_without_a_counted_read_or_at_a_moved_head_is_disarmed(self):
        hub = FakeHub(raw_pull(files=SAFE, labels=("safety",), armed="owner1"))
        self.assertEqual(self.settle(hub, None)["state"], "ready")
        self.assertIn("disarm 7", hub.calls)
        hub = FakeHub(raw_pull(files=SAFE, labels=("safety",), armed="owner1", head="b" * 40))
        self.assertEqual(self.settle(hub, good_evidence(head="b" * 40))["state"], "blocked")
        self.assertIn("disarm 7", hub.calls)


class Wait(unittest.TestCase):
    def test_no_counted_read_in_time_is_reported_once_stays_draft_and_is_never_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_config(Path(tmp), cold_wait_min=60)
            hub = FakeHub(raw_pull(files=SAFE, draft=True))
            old = (datetime.now().astimezone() - timedelta(minutes=90)).isoformat()
            rec = job(ended=old)
            with mock.patch.object(dispatch_cold, "evidence", return_value=None):
                first = dispatch_end.handle(cfg, hub, rec, [])
                self.assertTrue(first["cold_wait"])
                self.assertIn("no cold read at aaaaaaa after 60 min", first["note"])
                dispatch_end.update(Path(tmp), rec, first)
                self.assertEqual(dispatch_end.handle(cfg, hub, rec, []), {})
                young = job(ended=datetime.now().astimezone().isoformat())
                self.assertEqual(dispatch_end.handle(cfg, hub, young, []), {})
            self.assertNotIn("ready", json.dumps(rec["state"]))


if __name__ == "__main__":
    unittest.main()
