"""Batches of different areas closed as one pull request: the fold, each refusal, the wait, the settle of every member, the fix round's member and a project without the setting (ADR-0189)."""

import clean_env  # noqa: F401  # isort: skip
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import (  # noqa: E402
    dispatch,
    dispatch_batch,
    dispatch_batch_areas,
    dispatch_batch_rebuild,
    dispatch_batch_run,
    dispatch_cap,
    dispatch_config,
    dispatch_drop,
    dispatch_fill_holds,
    dispatch_hc,
    dispatch_hold_text,
    dispatch_leave,
    dispatch_queue,
    dispatch_retry,
    dispatch_run,
    dispatch_state,
)
from tasks.dispatch_config import DispatchError, FoldAreas  # noqa: E402
from tests.dispatch_fakes import FakeHub, completed, make_config, raw_pull  # noqa: E402

FOLD = "dispatch/batch-fold-1"


def git(cwd, *args):
    out = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                          "-C", str(cwd), *args], capture_output=True, text=True, check=True)
    return out.stdout.strip()


def commit(cwd, name, text):
    (Path(cwd) / name).write_text(text, encoding="utf-8")
    git(cwd, "add", name)
    git(cwd, "commit", "-m", f"add {name}")
    return git(cwd, "rev-parse", "HEAD")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        origin, self.tree = self.root / "origin.git", self.root / "work"
        git(self.root, "init", "-q", "--bare", "-b", "main", str(origin))
        git(self.root, "clone", "-q", str(origin), str(self.tree))
        git(self.tree, "config", "user.name", "t")
        git(self.tree, "config", "user.email", "t@example.com")
        git(self.tree, "checkout", "-q", "-b", "main")
        commit(self.tree, "base.txt", "base\n")
        git(self.tree, "push", "-q", "origin", "main")
        self.cfg = make_config(self.root, repo=self.tree, batch_max=3, batch_age_h=10 ** 6, fold_areas=FoldAreas())
        self.say, self.sent, self.minute = [], [], 0
        patcher = mock.patch("tasks.stop_writes.reason", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def notify(self, key, text):
        self.sent.append(text)
        return text

    def batch(self, area, *items, files=None, state="batched", **kw):
        """A batch <area>-1 with one commit a member, pushed as its batch branch."""
        target = f"dispatch/batch-{area}-1"
        git(self.tree, "checkout", "-q", "-B", target, "origin/main")
        for item in items:
            head = commit(self.tree, (files or {}).get(item, f"{item}.txt"), f"job {item}\n")
            rec = dispatch_state.new_record(item, "task", f"do {item}", "sonnet", "high", False, area, 0)
            rec.update(state=state, batch=f"{area}-1", head=head, worktree=str(self.tree), lane="dispatch1",
                       started=f"2026-12-27T10:{self.minute:02d}:00+00:00", branch=f"dispatch/{item}", **kw)
            self.minute += 1
            dispatch_state.write(self.cfg.state_dir, rec)
        git(self.tree, "push", "-q", "origin", target)

    def records(self):
        return dispatch_state.read_all(self.cfg.state_dir)

    def one(self, item):
        return dispatch_state.latest(self.records(), item)

    def stamp(self, item, ago_min):
        rec = self.one(item)
        rec[dispatch_batch_areas.READY] = (datetime.now().astimezone() - timedelta(minutes=ago_min)).isoformat(timespec="seconds")
        dispatch_state.write(self.cfg.state_dir, rec)

    def settle(self, hub=None):
        hub = hub or FakeHub()
        dispatch_batch_run.settle(self.cfg, self.records(), [], hub, self.notify, self.say.append)
        return hub

    def heads(self, hub):
        return sorted(pull["headRefName"] for pull in hub.pulls.values())

    def log(self, branch=FOLD):
        git(self.tree, "fetch", "-q", "origin")
        return git(self.tree, "log", "--reverse", "--format=%s", f"origin/main..origin/{branch}").splitlines()


class Fold(Base):
    def test_ready_batches_of_different_areas_close_as_one_pull_request_with_each_members_commits(self):
        self.batch("x", "a")
        self.batch("y", "b", "c")
        hub = self.settle()
        self.assertEqual(self.heads(hub), [FOLD])
        self.assertEqual(hub.pulls[1]["body"], "## a\n\ndo a\n\n## b\n\ndo b\n\n## c\n\ndo c\n")
        self.assertEqual(self.log(), ["add a.txt", "add b.txt", "add c.txt"])
        a, b, c = self.one("a"), self.one("b"), self.one("c")
        self.assertEqual([(r["batch"], r["pr"], r["state"]) for r in (a, b, c)],
                         [("fold-1", 1, "batched"), ("fold-1", 1, "batched"), ("fold-1", 1, "draft")])
        self.assertEqual((c["branch"], c["member_branch"]), (FOLD, "dispatch/c"))
        self.assertEqual([r["fold"] for r in (a, b, c)], [{"from": "x-1", "seq": 0, "files": ["a.txt"]},
                                                           {"from": "y-1", "seq": 1, "files": ["b.txt"]},
                                                           {"from": "y-1", "seq": 2, "files": ["c.txt"]}])
        self.assertEqual((c["head"], b["head"]), (git(self.tree, "rev-parse", f"origin/{FOLD}"), git(self.tree, "rev-parse", f"origin/{FOLD}~1")))
        self.assertEqual(self.sent, ["batch fold-1 #1 draft: a, b, c"])
        records = self.records()
        self.assertEqual((len(dispatch_state.latest_per_pr(records)), dispatch_batch.forming(records)), (1, {}))
        self.assertEqual(dispatch_state.for_pr(records, 1)["item"], "c")
        self.assertEqual((dispatch_batch.next_id(records, "x"), dispatch_batch.next_id(records, "fold")), ("x-2", "fold-2"))
        self.assertEqual([r["item"] for r in dispatch_batch_rebuild._members(records, "fold-1")], ["a", "b", "c"])

    def test_the_batch_with_the_newest_member_goes_last_so_that_member_is_the_pull_requests_record(self):
        self.batch("y", "b")
        self.batch("x", "a")
        rec = self.one("b")
        rec["started"] = "2026-12-27T11:00:00+00:00"
        dispatch_state.write(self.cfg.state_dir, rec)
        self.settle()
        self.assertEqual(self.log(), ["add a.txt", "add b.txt"])
        self.assertEqual((self.one("b")["state"], self.one("b")["fold"]["seq"]), ("draft", 1))

    def test_a_merge_settles_every_member_with_one_read_and_frees_a_member_that_left_one_of_the_batches(self):
        self.batch("x", "a")
        self.batch("y", "b")
        self.settle()
        records = self.records()
        hub = FakeHub(raw_pull(number=1, state="MERGED", branch=FOLD))
        left = {"left_batch": "x-1", "left_from": "f" * 40}
        self.assertFalse(dispatch_leave.due(left, records))
        dispatch.sweep(self.cfg, records, hub, self.notify, self.say.append, run=lambda *a, **k: completed())
        self.assertEqual(([r["state"] for r in records], hub.calls), (["merged", "merged"], ["view 1"]))
        self.assertEqual(self.sent[1:], ["a #1 merged: drop its line from the roadmap", "b #1 merged: drop its line from the roadmap"])
        self.assertTrue(dispatch_leave.due(left, records))

    def test_a_set_whose_pull_request_did_not_open_takes_no_item_and_opens_at_the_next_fill(self):
        self.batch("x", "a")
        self.batch("y", "b")
        records = self.records()
        made = dispatch_batch_areas.plan(self.cfg, records, dispatch_batch.review(records, [], 3), self.say.append)
        self.assertEqual([name for name, _ in made], ["fold-1"])
        items = dispatch_queue.parse(["- one [ready: sonnet low area=x]", "- two [ready: sonnet low area=y]"])[0]
        entries, _ = dispatch_queue.plan(items, self.records(), max_jobs=3, max_open=4, batch_max=3)
        self.assertEqual([(e.batch, "batch fold-1" in str(e.blocker)) for e in entries], [(None, True), (None, True)])
        hub = self.settle()
        self.assertEqual((self.heads(hub), self.log()), ([FOLD], ["add a.txt", "add b.txt"]))

    def test_a_dropped_member_leaves_the_one_branch_and_the_batch_before_it_stays(self):
        self.batch("x", "a", "d")
        self.batch("y", "b")
        rec = self.one("d")
        rec["started"] = "2026-12-27T11:00:00+00:00"
        dispatch_state.write(self.cfg.state_dir, rec)
        hub = self.settle()
        self.assertEqual(self.log(), ["add b.txt", "add a.txt", "add d.txt"])
        dispatch_drop.drop(self.cfg, "a", "landed on main as #9", self.say.append, hub)
        self.assertEqual(self.one("a")[dispatch_batch.LANDED], "fold-1")
        self.settle(hub)
        self.assertEqual((self.log(), self.heads(hub)), (["add b.txt", "add d.txt"], [FOLD]))
        a, b, d = self.one("a"), self.one("b"), self.one("d")
        self.assertEqual((a["state"], a["batch"], a["left_batch"], a[dispatch_batch.LANDED]), ("dropped", None, "fold-1", None))
        self.assertEqual((d["head"], b["head"]), (git(self.tree, "rev-parse", f"origin/{FOLD}"), git(self.tree, "rev-parse", f"origin/{FOLD}~1")))
        self.assertEqual((d["state"], d["pr"], b["pr"]), ("draft", 1, 1))
        self.assertTrue(any("batch fold-1 rebuilt without a: 1 later commits replayed" in line for line in self.say), self.say)


class Refusal(Base):
    def alone(self, hub):
        self.assertEqual(self.heads(hub), ["dispatch/batch-x-1", "dispatch/batch-y-1"])
        self.assertEqual([(self.one(i)["batch"], self.one(i).get("fold")) for i in "ab"], [("x-1", None), ("y-1", None)])

    def test_batches_that_conflict_close_each_alone(self):
        self.batch("x", "a", files={"a": "shared.txt"})
        self.batch("y", "b", files={"b": "shared.txt"})
        self.alone(self.settle())
        self.assertTrue(any("close each alone" in line and "conflicts with the batches before it" in line for line in self.say))

    def test_a_batch_that_conflicts_with_the_trunk_closes_alone(self):
        self.batch("x", "a")
        self.batch("y", "b", files={"b": "base.txt"})
        git(self.tree, "checkout", "-q", "main")
        commit(self.tree, "base.txt", "the trunk moved\n")
        git(self.tree, "push", "-q", "origin", "main")
        self.alone(self.settle())
        self.assertTrue(any("dispatch/batch-y-1 conflicts with main" in line for line in self.say))

    def test_a_batch_with_a_safety_or_report_line_closes_alone(self):
        for flag in ("safety", "report"):
            with self.subTest(flag):
                self.setUp()
                self.batch("x", "a")
                self.batch("y", "b", **{flag: True})
                self.alone(self.settle())

    def test_a_batch_whose_text_is_held_or_given_by_a_person_closes_alone_and_keeps_its_hold_and_its_text(self):
        self.batch("x", "a", body="feat(x): close it\n\nWe read the review (owner decision) and went on.")
        hub = FakeHub()
        hub.text_check = True
        self.settle(hub)
        self.assertEqual((hub.pulls, list(dispatch_fill_holds.read(self.cfg))), ({}, ["batch:x-1"]))
        self.batch("y", "b", body="feat(y): add b\n\nAdded the file.")
        self.settle(hub)
        self.assertEqual((self.heads(hub), list(dispatch_fill_holds.read(self.cfg))), (["dispatch/batch-y-1"], ["batch:x-1"]))
        self.assertEqual((self.one("a")["batch"], self.one("a").get("fold"), self.one("b").get("fold")), ("x-1", None, None))
        file = self.root / "body.md"
        file.write_text("Closed the gap by hand.\n", encoding="utf-8")
        dispatch_hold_text.command(self.cfg, "x-1", str(file), "feat(x): close the gap", self.say.append)
        self.batch("z", "c", body="feat(z): add c\n\nAdded the file.")
        self.settle(hub)
        self.assertEqual(self.heads(hub), ["dispatch/batch-x-1", "dispatch/batch-y-1", "dispatch/batch-z-1"])
        self.assertEqual(next(p["body"] for p in hub.pulls.values() if p["headRefName"] == "dispatch/batch-x-1"), "Closed the gap by hand.\n")
        self.assertEqual((dispatch_fill_holds.read(self.cfg), dispatch_hold_text.read(self.cfg)), ({}, {}))
        self.assertEqual([self.one(i).get("fold") for i in "ac"], [None, None])

    def test_batches_over_the_file_cap_close_each_alone_and_a_batch_past_parts_waits_for_the_next_set(self):
        self.cfg = self.cfg._replace(fold_areas=FoldAreas(files=1))
        self.batch("x", "a")
        self.batch("y", "b")
        self.alone(self.settle())
        self.setUp()
        self.cfg = self.cfg._replace(fold_areas=FoldAreas(parts=2))
        for area, item in (("x", "a"), ("y", "b"), ("z", "c")):
            self.batch(area, item)
        self.assertEqual(self.heads(self.settle()), [FOLD, "dispatch/batch-z-1"])
        self.assertEqual(self.log(), ["add a.txt", "add b.txt"])

    def test_batches_ready_outside_the_window_of_each_other_close_each_alone(self):
        self.batch("x", "a")
        self.batch("y", "b")
        self.stamp("a", 180)
        self.stamp("b", 5)
        self.alone(self.settle())

    def test_a_ready_batch_waits_for_one_at_work_and_no_longer_than_the_window(self):
        self.batch("x", "a")
        self.batch("y", "b", state="running")
        hub = self.settle()
        self.assertEqual((hub.pulls, self.one("a").get("pr")), ({}, None))
        self.assertTrue(any("batch x-1 is ready to close and waits up to 60 min" in line for line in self.say))
        self.settle(hub)
        self.assertEqual((hub.pulls, len(self.say)), ({}, 1))
        self.stamp("a", 61)
        self.assertEqual(self.heads(self.settle(hub)), ["dispatch/batch-x-1"])

    def test_a_ready_batch_with_no_other_batch_closes_at_once(self):
        self.batch("x", "a")
        self.assertEqual(self.heads(self.settle()), ["dispatch/batch-x-1"])

    def test_a_project_without_the_setting_closes_each_batch_as_before(self):
        self.cfg = self.cfg._replace(fold_areas=None)
        self.batch("x", "a")
        self.batch("y", "b", state="running")
        hub = self.settle()
        self.assertEqual(self.heads(hub), ["dispatch/batch-x-1"])
        rec = self.one("b")
        rec["state"] = "batched"
        dispatch_state.write(self.cfg.state_dir, rec)
        self.alone(self.settle(hub))
        self.assertEqual((self.say, dispatch_batch_areas.READY in self.one("a")), (["batch x-1: #1 draft for a", "batch y-1: #2 draft for b"], False))


class FixRound(Base):
    def setUp(self):
        super().setUp()
        self.batch("x", "a")
        self.batch("y", "b")
        self.settle()
        self.lead = self.one("b")

    def test_a_fix_round_goes_to_the_member_whose_file_holds_the_finding(self):
        popen = mock.Mock(return_value=SimpleNamespace(pid=4242))
        hub = FakeHub(raw_pull(number=1, branch=FOLD, head=self.lead["head"]))
        with mock.patch("tasks.dispatch_end.held_items", return_value=["blocker a.txt:1: wrong"]):
            out = dispatch_run.start_fix(self.cfg, hub, self.lead, self.records(), "held: 1 blocker", self.notify, popen)
        self.assertIn("fix job 1 for #1 started as a, whose files hold what is held", out)
        fix = next(r for r in self.records() if r["kind"] == "fix")
        self.assertEqual((fix["item"], fix["round"], fix["area"], fix["text"], fix["branch"], fix["batch"], fix["pr"], fix["fold"]["seq"]),
                         ("a", 1, "x", "do a", FOLD, "fold-1", 1, 0))
        self.assertEqual(dispatch_state.for_pr(self.records(), 1)["kind"], "fix")
        self.assertTrue(dispatch_batch_areas.same(self.lead, fix))
        self.assertFalse(dispatch_batch_areas.same({"item": "b", "pr": 1}, fix))

    def test_a_members_fix_round_keeps_the_members_light_start_arm_not_the_pull_requests(self):
        member = {**self.one("a"), "light_start": True}
        dispatch_state.write(self.cfg.state_dir, member)
        lead = {**self.lead, "light_start": False}
        hub = FakeHub(raw_pull(number=1, branch=FOLD, head=lead["head"]))
        with mock.patch("tasks.dispatch_end.held_items", return_value=["blocker a.txt:1: wrong"]):
            dispatch_run.start_fix(self.cfg, hub, lead, self.records(), "held: 1 blocker", self.notify,
                                   mock.Mock(return_value=SimpleNamespace(pid=4242)))
        fix = next(r for r in self.records() if r["kind"] == "fix")
        self.assertEqual((fix["item"], fix["light_start"]), ("a", True))

    def test_a_finding_in_no_one_members_file_is_one_job_for_all(self):
        records = self.records()
        cases = [("two members", ["blocker a.txt:1: x", "note b.txt:2: y"], "b"), ("no file", ["blocker the body says more"], "b"),
                 ("a file of no member", ["blocker base.txt:1: x"], "b"), ("the lead's own", ["blocker b.txt:9: x"], "b"),
                 ("one member, two lines", ["blocker a.txt:1: x", "note a.txt:7: y"], "a")]
        for name, held, want in cases:
            with self.subTest(name):
                self.assertEqual(dispatch_batch_areas.owner(self.lead, records, held)["item"], want)
        plain = {k: v for k, v in self.lead.items() if k != "fold"}
        self.assertIs(dispatch_batch_areas.owner(plain, records, ["blocker a.txt:1: x"]), plain)
        popen = mock.Mock(return_value=SimpleNamespace(pid=4242))
        out = dispatch_run.start_fix(self.cfg, FakeHub(raw_pull(number=1, branch=FOLD, head=self.lead["head"])), self.lead, records, "red",
                                     self.notify, popen)
        self.assertIn("fix job 1 for #1 started: red", out)
        self.assertEqual(next(r for r in self.records() if r["kind"] == "fix")["item"], "b")

    def rounds(self, *items, **kw):
        """One spent fix round of the pull request for each named member, in that order."""
        for item in items:
            was = self.one(item)
            rec = dispatch_state.new_record(item, "fix", was["text"], "sonnet", "high", False, was["area"], was["round"] + 1)
            dispatch_state.carry(rec, was)
            rec.update(state="ready", pr=1, batch="fold-1", branch=FOLD, head=self.lead["head"], lane="dispatch1", due="red",
                       client_started=True, worktree=None, started=f"2026-12-27T12:{self.minute:02d}:00+00:00",
                       ended=f"2026-12-27T12:{self.minute:02d}:30+00:00", **kw)
            self.minute += 1
            dispatch_state.write(self.cfg.state_dir, rec)

    def test_the_round_cap_counts_the_pull_requests_rounds_whichever_member_each_went_to(self):
        self.rounds("a", "b")
        self.assertEqual([dispatch_cap.reached(self.cfg, self.records(), item) for item in "ab"], [False, False])
        self.rounds("a")
        records = self.records()
        self.assertEqual([dispatch_state.fix_rounds_run(records, item) for item in "ab"], [2, 1])
        self.assertEqual([dispatch_cap.reached(self.cfg, records, item) for item in "ab"], [True, True])
        plain = [{k: v for k, v in r.items() if k != "fold"} for r in records]
        self.assertEqual([dispatch_cap.reached(self.cfg, plain, item) for item in "ab"], [False, False])
        popen = mock.Mock(return_value=SimpleNamespace(pid=4242))
        hub = FakeHub(raw_pull(number=1, branch=FOLD, head=self.lead["head"]))
        rec = dispatch_state.for_pr(records, 1)
        self.assertEqual((rec["item"], rec["round"]), ("a", 2))
        with mock.patch("tasks.dispatch_cap.actions", return_value=None), mock.patch("tasks.dispatch_end.held_items", return_value=[]):
            fixed = dispatch_run.start_fix(self.cfg, hub, rec, records, "red", self.notify, popen)
            retried = dispatch_retry.start(self.cfg, hub, self.one("b"), self.records(), self.notify, popen)
        self.assertIn("a blocked: round cap reached: 3 fix rounds ran", fixed)
        self.assertIn("b blocked: round cap reached: 3 fix rounds ran", retried)
        self.assertEqual((popen.called, self.one("a")["stop"], self.one("b")["stop"]), (False, "round_cap", "round_cap"))
        self.assertEqual(len([r for r in self.records() if r["kind"] == "fix"]), 3)

    def test_a_hand_check_one_members_round_took_is_taken_for_the_pull_request(self):
        self.rounds("a", hand_reviews=[31])
        records = self.records()
        self.assertEqual(dispatch_hc.used(records, self.lead), {"31"})
        self.assertEqual(dispatch_hc.used(records, {"item": "b", "pr": 1}), set())


class Setting(unittest.TestCase):
    def test_the_setting_is_off_by_default_and_takes_an_object_of_whole_numbers(self):
        self.assertIsNone(dispatch_config.Config._field_defaults["fold_areas"])
        self.assertIn("fold_areas", dispatch_config.parse.__code__.co_consts)
        self.assertIsNone(dispatch_config._fold_areas(None, "demo"))
        self.assertEqual(dispatch_config._fold_areas({}, "demo"), FoldAreas(3, 20, 60))
        self.assertEqual(dispatch_config._fold_areas({"parts": 2, "window_min": 5}, "demo"), FoldAreas(2, 20, 5))
        for bad in (True, 3, [], {"parts": 0}, {"files": True}, {"window": 5}, {"window_min": "60"}):
            with self.subTest(bad=bad), self.assertRaisesRegex(DispatchError, "dispatch.fold_areas takes an object"):
                dispatch_config._fold_areas(bad, "demo")


if __name__ == "__main__":
    unittest.main()
