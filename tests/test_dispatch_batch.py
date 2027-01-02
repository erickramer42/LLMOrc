"""Batches: the jobs of one area on one batch branch, the one pull request at the batch's close, and what never batches."""

import clean_env  # noqa: F401  # isort: skip
import json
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
    dispatch_batch_run,
    dispatch_config,
    dispatch_deny,
    dispatch_fill_holds,
    dispatch_hold_text,
    dispatch_job,
    dispatch_m68,
    dispatch_push,
    dispatch_queue,
    dispatch_retry,
    dispatch_run,
    dispatch_state,
)
from tests import dispatch_fakes  # noqa: E402
from tests.dispatch_fakes import FakeHub, completed, make_config, raw_pull  # noqa: E402

HEAD, OTHER = "a" * 40, "b" * 40
BRANCH = "dispatch/batch-x-1"
QUEUE = ["- one [ready: sonnet low area=x]", "- two [ready: sonnet low area=x]", "- three [ready: sonnet low]",
         "- four [ready: sonnet low area=x safety slug=four] Design intent: keep it", "- five [ready: sonnet low area=x after=one]"]


def member(item, state="batched", minute=0, batch="x-1", area="x", **kw):
    rec = dispatch_state.new_record(item, kw.pop("kind", "task"), f"do {item}", "sonnet", "high", False, area, kw.pop("round", 0))
    rec.update(state=state, batch=batch, started=f"2026-12-22T10:{minute:02d}:00+00:00", lane="dispatch1", head=HEAD, **kw)
    return rec


def queue(*ids):
    return [i for i in dispatch_queue.parse(QUEUE)[0] if not ids or i.id in ids]


class Plan(unittest.TestCase):
    def plan(self, records, ids=(), **kw):
        args = dict(max_jobs=3, max_open=4, batch_max=3)
        args.update(kw)
        entries, _ = dispatch_queue.plan(queue(*ids), records, **args)
        return {e.item.id: (e.blocker, e.batch) for e in entries}

    def test_the_first_job_of_an_area_starts_a_batch_and_the_rest_of_the_area_waits(self):
        got = self.plan([])
        self.assertEqual((got["one"], got["three"]), ((None, "x-1"), (None, None)))
        for held in ("two", "four"):
            self.assertIn("area x has a job running", got[held][0])
        self.assertIn("waits for one", got["five"][0])
        self.assertEqual(self.plan([], batch_max=1)["one"], (None, None))

    def test_a_job_joins_a_batch_whose_members_all_ended_batched(self):
        cases = [
            ("joins", [member("a")], {}, "two", (None, "x-1")),
            ("joins past max_open", [member("a")], {"max_open": 1}, "two", (None, "x-1")),
            ("its after is met by a member", [member("one")], {}, "five", (None, "x-1")),
            ("a member is running", [member("a", "running", runner_pid=1)], {}, "two", "batch x-1 has a job running"),
            ("a member waits to leave", [member("a"), member("b", "question", 1)], {}, "two", "batch x-1"),
            ("the batch is full", [member("a"), member("b", minute=1)], {"batch_max": 2}, "two", "batch x-1"),
            ("a safety line never joins", [member("a")], {}, "four", "batch x-1"),
            ("the batch has its pull request", [member("a", pr=9)], {}, "two", "area x has a job running or an open pull request"),
        ]
        for name, records, kw, item, want in cases:
            with self.subTest(name):
                got = self.plan(records, (item,), **kw)[item]
                if isinstance(want, tuple):
                    self.assertEqual(got, want)
                else:
                    self.assertIn(want, got[0])
                    self.assertIsNone(got[1])

    def test_max_open_counts_a_batch_as_one_and_a_job_from_its_start(self):
        solo = dict(member("r1", "running", batch=None, area=None), runner_pid=1)
        cases = [
            ("a batch with no pull request", [member("a"), member("b", minute=1)], 1, True),
            ("a batch with its pull request", [member("a", pr=9), member("b", "draft", 1, pr=9)], 1, True),
            ("a running job with no pull request yet", [solo], 1, True),
            ("a batch and a running job", [member("a"), solo], 2, True),
            ("room for one more", [member("a"), member("b", minute=1)], 2, False),
        ]
        for name, records, cap, full in cases:
            with self.subTest(name):
                blocker = self.plan(records, ("three",), max_open=cap)["three"][0]
                self.assertEqual(bool(blocker and f"max_open {cap}" in blocker), full)
        self.assertIn("max_open 1", self.plan([], ("one", "three"), max_open=1)["three"][0])

    def test_a_new_batch_takes_a_number_no_batch_of_the_area_had(self):
        records = [member("a", "merged", pr=3), dict(member("b", "blocked", 1, batch=None), left_batch="x-2")]
        self.assertEqual(self.plan(records, ("one",))["one"], (None, "x-3"))

    def test_a_joining_record_starts_from_the_batch_branch_and_is_offered_the_newest_tree(self):
        records = [member("a", worktree="/t/a"), member("b", minute=1, worktree="/t/b")]
        new = dispatch_batch.enter(member("c", "running", 2, batch=None), "x-1", records)
        self.assertEqual((new["batch"], new["base"], new["batch_with"], new["prev_worktree"]), ("x-1", BRANCH, ["a", "b"], "/t/b"))
        first = dispatch_batch.enter(member("c", "running", batch=None), "y-1", records)
        self.assertEqual((first["batch"], first["base"], first["prev_worktree"]), ("y-1", None, None))


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = make_config(self.root, batch_max=3, batch_age_h=10 ** 6)
        self.said, self.sent = [], []
        stop = mock.patch("tasks.stop_writes.reason", return_value=None)
        self.stopped = stop.start()
        self.addCleanup(stop.stop)
        files = mock.patch("tasks.dispatch_fold.changed", return_value=0)
        self.files = files.start()
        self.addCleanup(files.stop)

    def notify(self, key, text):
        self.sent.append(text)
        return text

    def disk(self):
        return {r["item"]: r for r in dispatch_state.read_all(self.cfg.state_dir)}


class Close(Base):
    def settle(self, records, hub, ids=("none",), waits=(), batch_max=3, run=subprocess.run):
        self.cfg = self.cfg._replace(batch_max=batch_max)
        dispatch_batch_run.settle(self.cfg, records, queue(*ids), hub, self.notify, self.said.append, waits, run=run)

    def audit_records(self):
        """The text of Havne's core-1: the roadmap line's model name quoted in the item's title and body."""
        return [member("a", body="Fable audit of the core module\n\nThe Fable audit found two gaps in core."),
                member("b", minute=1, base=BRANCH, body="Close the second gap; " + "Op" + "us 5.5 reviewed it.")]

    def test_a_batch_text_the_check_refuses_posts_with_the_model_names_out_and_a_title_from_the_commits(self):
        hub = FakeHub()
        hub.text_check = True
        log = []

        def git(cmd, **kw):
            log.append(cmd)
            return completed("\nfeat(core): close the audit gaps\n") if "log" in cmd else completed()

        self.settle(self.audit_records(), hub, run=git)
        self.assertEqual(hub.calls, [f"branch {BRANCH}", f"create {BRANCH}", f"create {BRANCH}"])
        self.assertEqual(hub.titles, ["feat(core): close the audit gaps (+1 more)"])
        text = hub.pulls[1]["body"]
        self.assertEqual(text, "## a\n\naudit of the core module\n\nThe audit found two gaps in core.\n\n## b\n\n"
                               "Close the second gap; reviewed it.\n")
        self.assertEqual((self.disk()["b"]["state"], self.disk()["b"]["pr"]), ("draft", 1))
        self.assertEqual((self.sent, dispatch_fill_holds.read(self.cfg)), (["batch x-1 #1 draft: a, b"], {}))
        self.assertEqual([c[-1] for c in log if "log" in c], [f"origin/main..{HEAD}"])

    def test_a_text_the_check_still_refuses_is_a_fill_hold_told_once_and_ends_when_the_pull_request_opens(self):
        hub = FakeHub()
        hub.text_check = True
        records = [member("a", body="feat(core): close it\n\nWe read the review (owner decision) and went on.")]
        no_commit = mock.Mock(return_value=completed("", 1))
        for _ in range(2):
            self.settle(records, hub, run=no_commit)
        self.assertEqual(hub.pulls, {})
        self.assertEqual(len(self.sent), 1)
        self.assertIn("fills never close batch x-1", self.sent[0])
        self.assertIn("held for a person, nothing posted", self.sent[0])
        holds = dispatch_fill_holds.read(self.cfg)
        self.assertEqual(list(holds), ["batch:x-1"])
        lines = dispatch_fill_holds.lines(self.cfg)
        self.assertEqual(len(lines), 1)
        self.assertIn("text findings", lines[0])
        records[0]["body"] = "feat(core): close it\n\nClosed the gap."
        self.settle(records, hub, run=no_commit)
        self.assertEqual((len(hub.pulls), dispatch_fill_holds.read(self.cfg)), (1, {}))

    def held_batch(self, hub):
        records = [member("a", body="feat(core): close it\n\nWe read the review (owner decision) and went on.")]
        no_commit = mock.Mock(return_value=completed("", 1))
        self.settle(records, hub, run=no_commit)
        self.assertEqual(list(dispatch_fill_holds.read(self.cfg)), ["batch:x-1"])
        return records, no_commit

    def give(self, body, title=None):
        file = self.root / "body.md"
        file.write_text(body, encoding="utf-8")
        dispatch_hold_text.command(self.cfg, "x-1", str(file), title, self.said.append)

    def test_a_given_body_opens_the_pull_request_names_in_status_and_is_dropped_once_open(self):
        hub = FakeHub()
        hub.text_check = True
        records, no_commit = self.held_batch(hub)
        self.give("Closed the gap by hand.\n", "feat(core): close the gap")
        lines = []
        dispatch.status(self.cfg, lines.append)
        self.assertTrue(any(s.startswith("fill hold text for batch x-1") for s in lines), lines)
        self.settle(records, hub, run=no_commit)
        self.assertEqual(hub.pulls[1]["body"], "Closed the gap by hand.\n")
        self.assertEqual(hub.titles, ["feat(core): close the gap"])
        self.assertEqual((dispatch_fill_holds.read(self.cfg), dispatch_hold_text.read(self.cfg)), ({}, {}))

    def test_a_refused_body_is_named_at_the_command_and_nothing_is_kept(self):
        hub = FakeHub()
        hub.text_check = True
        self.held_batch(hub)
        with self.assertRaisesRegex(dispatch_config.DispatchError, "text rules refuse this text, nothing kept: .* findings"):
            self.give("A robust fix " + chr(0x2014) + " see it.\n")
        self.assertEqual(dispatch_hold_text.read(self.cfg), {})
        with self.assertRaisesRegex(dispatch_config.DispatchError, "no pull request text held"):
            dispatch_hold_text.keep(self.cfg, "y-1", "Closed.\n", None, self.said.append)

    def test_a_hold_of_a_batch_that_no_longer_closes_goes(self):
        dispatch_fill_holds.put(self.cfg, "batch:gone-9", "held")
        dispatch_fill_holds.put(self.cfg, dispatch_fill_holds.CANARY, "the prepare canary failed")
        self.settle([member("a")], FakeHub())
        self.assertEqual(list(dispatch_fill_holds.read(self.cfg)), ["canary"])

    def test_one_draft_pull_request_opens_for_the_members_when_the_batch_closes(self):
        records = [member("a", body="feat(x): first thing\n\nWhat a did.", inputs=["X:/records/m1", "X:/records/m2"]),
                   member("b", minute=1, base=BRANCH, inputs=["X:/records/m2", "X:/records/m3"])]
        hub = FakeHub()
        self.settle(records, hub)
        self.assertEqual(hub.calls, [f"branch {BRANCH}", f"create {BRANCH}"])
        pull = hub.pulls[1]
        self.assertEqual((pull["isDraft"], pull["headRefName"]), (True, BRANCH))
        self.assertEqual(pull["body"], "## a\n\nfeat(x): first thing\n\nWhat a did.\n\n## b\n\ndo b\n")
        a, b = self.disk()["a"], self.disk()["b"]
        self.assertEqual((a["state"], a["pr"], a["branch"]), ("batched", 1, "dispatch/a"))
        self.assertEqual((b["state"], b["pr"], b["branch"], b["member_branch"], b["base"]), ("draft", 1, BRANCH, "dispatch/b", None))
        self.assertEqual((a["inputs"], b["inputs"]), (["X:/records/m1", "X:/records/m2"], ["X:/records/m1", "X:/records/m2", "X:/records/m3"]))
        self.assertEqual(self.sent, ["batch x-1 #1 draft: a, b"])
        self.assertEqual(dispatch_batch_run.title(records), "feat(x): first thing (+1 more)")
        self.assertIs(dispatch_state.for_pr(records, 1), records[1])

    def test_a_batch_stays_open_only_while_a_queued_item_of_its_area_can_join_or_a_job_is_at_work(self):
        lost = member("b", "lost", 1)
        cases = [
            ("a queued item can join", "batched", ("two",), 3, False),
            ("the batch is full", "batched", ("two",), 2, True),
            ("only a safety line is queued", "batched", ("four",), 3, True),
            ("the queued item waits on an item outside", "batched", ("five",), 3, True),
            ("the queued item waits on a member", "batched", ("five",), 3, False),
            ("a member is running", "running", ("none",), 3, False),
            ("a member waits for its retry", lost, ("none",), 3, False),
        ]
        for name, second, ids, cap, opens in cases:
            with self.subTest(name):
                first = "one" if name == "the queued item waits on a member" else "a"
                records = [member(first), second if second is lost else member("b", second, 1)]
                waits = (lost,) if second is lost else ()
                self.assertEqual(dispatch_batch.due(records, queue(*ids), cap, waits, lambda r: True), opens)
                hub = FakeHub()
                self.settle(records, hub, ids, waits, cap)
                self.assertEqual(any(c.startswith("create") for c in hub.calls), opens)

    def test_a_batch_closes_when_every_queued_item_of_its_area_is_blocked(self):
        items = dispatch_queue.parse(["- six [ready: sonnet low area=x slug=six] It needs nine first.", "- nine [ready: sonnet low area=y slug=nine]",
                                      "- two [ready: sonnet low area=x]"])[0]
        solo = member("solo", "draft", 2, batch=None, pr=5)
        claim = lambda item: "an open pull request claims its files"  # noqa: E731
        cases = [
            ("a queued item can start", ("two",), {}, False),
            ("its after waits outside", ("five",), {}, True),
            ("its line needs an unmerged item", ("six",), {}, True),
            ("the needed item has merged", ("six",), {"landed": frozenset({"nine"})}, False),
            ("an open pull request of the area fills per_area", ("two",), {"jobs": [solo]}, True),
            ("per_area leaves room", ("two",), {"jobs": [solo], "per_area": 2}, False),
            ("an open pull request claims its files", ("two",), {"admit": claim}, True),
            ("a pull request of another area", ("two",), {"jobs": [member("solo", "draft", 2, batch=None, pr=5, area="y")]}, False),
        ]
        for name, ids, kw, opens in cases:
            with self.subTest(name):
                chosen = [i for i in queue("five") + items if i.id in ids]
                records = [member("a"), member("b", minute=1)] + kw.get("jobs", [])
                got = dispatch_batch.due(records, chosen, 3, (), lambda r: True, kw.get("landed", frozenset()), None,
                                         known=frozenset({"nine"}), per_area=kw.get("per_area", 1), admit=kw.get("admit"))
                self.assertEqual(got, opens)
                hub = FakeHub()
                dispatch_batch_run.settle(self.cfg._replace(per_area=kw.get("per_area", 1)), records, chosen, hub, self.notify, self.said.append, (), kw.get("landed", frozenset()),
                                          frozenset({"nine"}), kw.get("admit"))
                self.assertEqual(any(c.startswith("create") for c in hub.calls), opens)

    def test_a_batch_closes_when_it_is_open_past_the_age_limit(self):
        records = [member("a"), member("b", minute=30)]
        began = datetime.fromisoformat(records[0]["started"])
        for name, hours, age_h, opens in (("before the limit", 3.9, 4, False), ("at the limit", 4, 4, True), ("long past it", 30, 4, True),
                                          ("no limit", 30, None, False)):
            with self.subTest(name):
                got = dispatch_batch.due(records, queue("two"), 3, (), lambda r: True, age_h=age_h, now=began + timedelta(hours=hours))
                self.assertEqual(got, opens)
        unread = [dict(member("a"), started="not a time")]
        self.assertFalse(dispatch_batch.due(unread, queue("two"), 3, (), lambda r: True, age_h=4, now=began + timedelta(hours=30)))
        self.cfg = self.cfg._replace(batch_age_h=4)
        hub = FakeHub()
        dispatch_batch_run.settle(self.cfg, [dict(r) for r in records], queue("two"), hub, self.notify, self.said.append)
        self.assertTrue(any(c.startswith("create") for c in hub.calls))

    def test_a_job_still_at_work_holds_an_aged_batch_open(self):
        records = [member("a"), member("b", "running", 1, runner_pid=1)]
        self.assertFalse(dispatch_batch.due(records, queue("none"), 3, (), lambda r: True, age_h=1))

    def test_the_queue_wait_for_a_batch_that_cannot_open_its_pull_request_names_its_fill_hold(self):
        records = [member("a"), member("b", minute=1), member("c", minute=2)]
        entries, _ = dispatch_queue.plan(queue("two"), records, 3, 4, batch_max=3, fill_holds=dispatch_fill_holds.read(self.cfg))
        self.assertIn("next fill", entries[0].blocker)
        dispatch_fill_holds.put(self.cfg, "batch:x-1", "6 text findings")
        entries, _ = dispatch_queue.plan(queue("two"), records, 3, 4, batch_max=3, fill_holds=dispatch_fill_holds.read(self.cfg))
        self.assertIn("cannot open its pull request, its text is held for a person: 6 text findings", entries[0].blocker)
        self.assertNotIn("next fill", entries[0].blocker)

    def test_a_member_that_ends_another_way_leaves_and_the_batch_closes_with_the_members_before_it(self):
        for state in ("question", "blocked", "stopped", "unfinished"):
            with self.subTest(state):
                records = [member("a"), member("b", state, 1)]
                hub = FakeHub()
                self.assertTrue(dispatch_batch.due(records, queue("two"), 3, (), lambda r: True))
                self.settle(records, hub, ("two",))
                b = self.disk()["b"]
                self.assertEqual((b["state"], b["batch"], b["left_batch"], b["pr"], b["branch"]), (state, None, "x-1", None, "dispatch/b"))
                self.assertEqual(b["left_from"], HEAD)
                self.assertEqual((records[0]["state"], records[0]["pr"]), ("draft", 1))
                self.assertIn("## a", hub.pulls[1]["body"])
                self.assertNotIn("## b", hub.pulls[1]["body"])
        alone = [member("a", "blocked")]
        hub = FakeHub()
        self.settle(alone, hub)
        self.assertEqual((hub.calls, alone[0]["batch"], alone[0]["left_batch"], alone[0]["left_from"]), ([], None, "x-1", None))

    def test_a_pull_request_that_cannot_open_changes_nothing_and_an_open_one_of_the_branch_is_taken(self):
        records = [member("a")]
        hub = FakeHub()
        hub.create_fails = True
        self.settle(records, hub)
        self.assertEqual((records[0]["state"], records[0]["pr"], self.sent), ("batched", None, []))
        self.assertIn("not open yet", self.said[0])
        hub = FakeHub(raw_pull(number=12, draft=True, branch=BRANCH))
        self.settle(records, hub)
        self.assertEqual((records[0]["state"], records[0]["pr"], hub.calls), ("draft", 12, [f"branch {BRANCH}"]))


class Finish(Base):
    def finish(self, pushed=HEAD, dirty="", count="2", push=(0, ""), back=HEAD, base=BRANCH, body="fix(x): b\n", hooks="/r/hooks", held=""):
        tree = self.root / "tree"
        tree.mkdir(exist_ok=True)
        if body:
            (tree / dispatch_job.BODY_FILE).write_text(body, encoding="utf-8")
        self.calls = []

        def run(cmd, **kw):
            self.calls.append(cmd)
            if "status" in cmd:
                return completed(dirty)
            if "rev-list" in cmd:
                return completed(count)
            if "--git-path" in cmd:
                return completed(hooks)
            if "ls-remote" in cmd:
                return completed(f"{held}\trefs/heads/{BRANCH}\n" if held else "")
            if "push" in cmd and isinstance(push, Exception):
                raise push
            return completed("", *push) if "push" in cmd else completed()

        rec = member("b", "running", worktree=str(tree), base=base)
        out = dispatch_run._finish(self.cfg, None, rec, pushed, run)
        self.assertFalse((tree / dispatch_job.BODY_FILE).exists())
        return out

    def pushes(self):
        return [c for c in self.calls if "push" in c]

    def test_a_member_ends_batched_once_the_batch_branch_fast_forwards_to_its_push(self):
        with mock.patch.object(dispatch_run, "_pushed", return_value=HEAD):
            out = self.finish()
        self.assertEqual((out["state"], out["head"], out["body"]), ("batched", HEAD, "fix(x): b"))
        self.assertEqual(self.pushes()[0][-5:], ["-c", "core.hooksPath=/r/hooks", "push", "origin", f"{HEAD}:refs/heads/{BRANCH}"])
        self.assertFalse(any("force" in part or part.startswith("+") for part in self.pushes()[0]))
        self.assertIn(f"origin/{BRANCH}..{HEAD}", next(c for c in self.calls if "rev-list" in c))
        with mock.patch.object(dispatch_run, "_pushed", return_value=HEAD):
            first = self.finish(base=None, body="")
        self.assertEqual(first["body"], "do b")
        self.assertIn(f"origin/main..{HEAD}", next(c for c in self.calls if "rev-list" in c))

    def test_a_push_that_timed_out_or_failed_counts_when_origin_holds_the_head(self):
        timeout = subprocess.TimeoutExpired(["git", "push"], 120)
        cases = [("timed out", timeout, HEAD, "batched"), ("failed", (1, "hook failed"), HEAD, "batched"),
                 ("timed out, origin behind", timeout, OTHER, "blocked"), ("timed out, unread", timeout, "", "blocked")]
        for name, push, held, state in cases:
            with self.subTest(name), mock.patch.object(dispatch_run, "_pushed", return_value=HEAD):
                out = self.finish(push=push, held=held)
            self.assertEqual((out["state"], out.get("transient")), (state, dispatch_push.BLOCK if state == "blocked" else None))
            self.assertEqual(len(self.pushes()), 1)

    def test_recheck_finishes_a_member_blocked_on_a_push_that_did_not_finish_without_a_new_push_or_agent(self):
        tree = self.root / "tree"
        tree.mkdir()
        note = f"the batch branch {BRANCH} did not fast-forward to aaaaaaa: git push did not finish (TimeoutExpired)"
        rec = member("b", "blocked", worktree=str(tree), base=BRANCH, note=note, transient=True, body="fix(x): kept")
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            if "ls-remote" in cmd:
                return completed(f"{self.held}\trefs/heads/{BRANCH}\n")
            if "--git-path" in cmd:
                return completed("/r/hooks")
            if "push" in cmd:
                raise subprocess.TimeoutExpired(cmd, 1)
            return completed("2" if "rev-list" in cmd else "")

        self.held = OTHER
        with mock.patch.object(dispatch_run, "_pushed", return_value=HEAD):
            line = dispatch_batch_run.recheck(self.cfg, dict(rec), run, dispatch_run._pushed)
        self.assertIn("still blocked", line)
        self.assertEqual(len([c for c in calls if "push" in c]), 1)
        self.assertNotIn("b", self.disk())
        calls.clear()
        self.held = HEAD
        with mock.patch.object(dispatch_run, "_pushed", return_value=HEAD):
            dispatch_batch_run.recheck(self.cfg, rec, run, dispatch_run._pushed)
        self.assertFalse([c for c in calls if "push" in c])
        got = self.disk()["b"]
        self.assertEqual((got["state"], got["body"], got["transient"], bool(got["rechecked"])), ("batched", "fix(x): kept", None, True))
        other = member("c", "blocked", worktree=str(tree), note="the batch job pushed no branch")
        self.assertIn("no recheck", dispatch_batch_run.recheck(self.cfg, other, run, dispatch_run._pushed))
        self.assertEqual(dispatch_m68.record_steps("b", [got])[0].kind, "recheck")

    def test_recheck_takes_the_blocked_round_under_an_ended_retry_and_settles_the_retry(self):
        tree, retry_tree = self.root / "tree", self.root / "retry"
        tree.mkdir()
        retry_tree.mkdir()
        note = f"the batch branch {BRANCH} did not fast-forward to aaaaaaa: git push did not finish (TimeoutExpired)"
        ahead = {"n": "0"}

        def run(cmd, **kw):
            if "ls-remote" in cmd:
                return completed(f"{HEAD}\trefs/heads/{BRANCH}\n")
            if "rev-list" in cmd:
                return completed(ahead["n"] if cmd[-1].endswith("..HEAD") else "2")
            return completed("")

        cases = [
            ("a person's stop", {}, "batched"),
            ("failed", dict(state="failed"), "batched"),
            ("a tool stop", dict(stop="tool"), "batched"),
            ("still running", dict(state="running"), "not ended"),
            ("another head", dict(moved=OTHER), "pushed or committed"),
            ("a commit past the head", dict(ahead="3"), "pushed or committed"),
        ]
        for name, change, want in cases:
            with self.subTest(name):
                ahead["n"] = change.pop("ahead", "0")
                first = member("b", "blocked", worktree=str(tree), base=BRANCH, note=note, transient=True, body="fix(x): kept")
                second = member("b", "stopped", round=1, worktree=str(retry_tree), base=BRANCH, retry="resume",
                                note="stopped by a person: retry of a push that landed: why", minute=5, batch=None)
                second.update(stop="person", head=HEAD)
                second.update({k: v for k, v in change.items() if k != "moved"}, **({"head": change["moved"]} if "moved" in change else {}))
                for rec in (first, second):
                    dispatch_state.write(self.cfg.state_dir, rec)
                with mock.patch.object(dispatch_run, "_pushed", return_value=HEAD):
                    line = dispatch_batch_run.recheck(self.cfg, dict(second), run, dispatch_run._pushed, [first, second])
                round_one = json.loads(dispatch_state.record_path(self.cfg.state_dir, second).read_text(encoding="utf-8"))
                if want == "batched":
                    self.assertIn("batched at", line)
                    self.assertEqual((self.disk()["b"]["state"], self.disk()["b"]["round"]), ("batched", 0))
                    self.assertEqual((round_one["state"], round_one["settled_under"]), ("dropped", 0))
                    self.assertEqual([r["item"] for r in dispatch_batch.forming(dispatch_state.read_all(self.cfg.state_dir))["x-1"]], ["b"])
                else:
                    self.assertIn(want, line)
                    self.assertEqual((self.disk()["b"]["state"], round_one["state"]), (change.get("state", "stopped"), change.get("state", "stopped")))

    def test_the_batch_branch_is_not_moved_when_the_member_did_not_end_well(self):
        cases = [
            ("nothing pushed", dict(pushed=None), "pushed no branch", None, 0),
            ("uncommitted work", dict(dirty=" M a.py"), "was not moved", None, 0),
            ("no commit of its own", dict(count="0"), "no commit of its own", None, 0),
            ("writes are stopped", dict(), "STOP_WRITES", None, 0),
            ("not a fast-forward", dict(push=(1, "! [rejected] a -> b (non-fast-forward)")), "did not fast-forward", False, 1),
            ("the network is down", dict(push=(128, "could not resolve host")), "did not fast-forward", True, 1),
            ("the branch reads back elsewhere", dict(back=OTHER), "moved:", None, 1),
            ("the repository's hooks folder is unread", dict(hooks=""), "cannot read the hooks folder", True, 0),
        ]
        for name, kw, word, transient, pushes in cases:
            with self.subTest(name):
                self.stopped.return_value = "STOP_WRITES is set" if name == "writes are stopped" else None
                with mock.patch.object(dispatch_run, "_pushed", return_value=kw.pop("back", HEAD)):
                    out = self.finish(**kw)
                self.assertEqual((out["state"], out.get("transient")), ("blocked", transient))
                self.assertIn(word, out["note"])
                self.assertEqual(len(self.pushes()), pushes)


def git(tree, *args):
    return subprocess.run(["git", "-C", str(tree), *args], capture_output=True, text=True, encoding="utf-8",
                          check=True).stdout.strip()


class Amended(Base):
    """A member that amended the batch head: its commits replayed onto the batch head with a tree check (real git)."""

    def setUp(self):
        super().setUp()
        origin, self.tree = self.root / "origin.git", self.root / "tree"
        subprocess.run(["git", "init", "--quiet", "--bare", str(origin)], check=True)
        subprocess.run(["git", "clone", "--quiet", str(origin), str(self.tree)], check=True, capture_output=True)
        for key, value in (("user.name", "t"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            git(self.tree, "config", key, value)
        self.commit("p.txt", "p", "chore: start")
        git(self.tree, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        self.fork = git(self.tree, "rev-parse", "HEAD")
        self.commit("a.txt", "batch head", "feat(x): a")
        self.batch_head = git(self.tree, "rev-parse", "HEAD")
        git(self.tree, "push", "--quiet", "origin", f"HEAD:refs/heads/{BRANCH}")
        git(self.tree, "fetch", "--quiet", "origin")
        hooks = self.root / "hooks"
        hooks.mkdir()
        own = mock.patch("tasks.dispatch_push_guard.own_hooks", return_value=hooks)
        own.start()
        self.addCleanup(own.stop)

    def commit(self, name, text, message, *flags):
        (self.tree / name).write_text(text + "\n", encoding="utf-8")
        git(self.tree, "add", name)
        git(self.tree, "commit", "--quiet", "-m", message, *flags)

    def finish(self):
        pushed = git(self.tree, "rev-parse", "HEAD")
        rec = member("b", "running", worktree=str(self.tree), base=BRANCH)
        return pushed, dispatch_batch_run.finish(self.cfg, rec, pushed, subprocess.run, dispatch_run._pushed)

    def test_an_amended_batch_head_is_replayed_onto_it_and_the_batch_branch_fast_forwards(self):
        self.commit("b.txt", "member", "feat(x): b", "--amend")
        pushed, out = self.finish()
        self.assertEqual((out["state"], out["replayed_from"]), ("batched", pushed))
        self.assertNotEqual(out["head"], pushed)
        self.assertEqual(git(self.tree, "ls-remote", "origin", f"refs/heads/{BRANCH}").split()[0], out["head"])
        self.assertEqual(git(self.tree, "rev-parse", f"{out['head']}^"), self.batch_head)
        self.assertEqual(git(self.tree, "rev-parse", f"{out['head']}^{{tree}}"), git(self.tree, "rev-parse", f"{pushed}^{{tree}}"))
        self.assertEqual(git(self.tree, "log", "-1", "--format=%an %s", out["head"]), "t feat(x): b")

    def test_a_member_that_dropped_the_batch_heads_work_is_blocked_and_the_branch_stays(self):
        git(self.tree, "reset", "--quiet", "--hard", self.fork)
        self.commit("b.txt", "member", "feat(x): b")
        pushed, out = self.finish()
        self.assertEqual((out["state"], out["head"]), ("blocked", pushed))
        self.assertIn("do not give its tree", out["note"])
        self.assertEqual(git(self.tree, "ls-remote", "origin", f"refs/heads/{BRANCH}").split()[0], self.batch_head)

    def test_a_member_on_top_of_the_batch_head_is_pushed_as_it_is(self):
        self.commit("b.txt", "member", "feat(x): b")
        pushed, out = self.finish()
        self.assertEqual((out["state"], out["head"], "replayed_from" in out), ("batched", pushed, False))


class Records(Base):
    def test_the_newest_record_of_a_shared_pull_request_is_its_record_not_the_highest_round(self):
        early = [member("a", "batched", minute=n, round=n, pr=5) for n in range(3)]
        lead = member("b", "draft", 10, pr=5)
        self.assertIs(dispatch_state.for_pr([lead, *early], 5), lead)
        self.assertEqual(dispatch_state.latest_per_pr([lead, *early]), [lead])
        fix = member("b", "running", 20, kind="fix", round=1, pr=5)
        self.assertIs(dispatch_state.for_pr([fix, lead, *early], 5), fix)

    def test_a_fix_round_and_a_retry_stay_on_the_branch_and_in_the_batch(self):
        popen = mock.Mock(return_value=SimpleNamespace(pid=4242))
        lead = member("b", "held", pr=7, branch=BRANCH, member_branch="dispatch/b", base=BRANCH)
        out = dispatch_run.start_fix(self.cfg, FakeHub(raw_pull(branch=BRANCH)), lead, [lead], "red", self.notify, popen)
        self.assertIn("fix job 1 for #7 started", out)
        fix = next(r for r in dispatch_state.read_all(self.cfg.state_dir) if r["kind"] == "fix")
        self.assertEqual((fix["branch"], fix["batch"], fix["item"]), (BRANCH, "x-1", "b"))
        lost = member("c", "lost", fault="lost", base=BRANCH)
        calls = []
        said = dispatch_retry.start(self.cfg, FakeHub(), lost, [lost], self.notify, popen,
                                    lambda cmd, **kw: calls.append(cmd) or completed("0"))
        self.assertIn("(task, fresh)", said)
        self.assertEqual(calls[0][-1], f"origin/{BRANCH}..dispatch/c")
        again = dispatch_state.latest(dispatch_state.read_all(self.cfg.state_dir), "c")
        self.assertEqual((again["round"], again["batch"], again["base"], again["branch"]), (1, "x-1", BRANCH, "dispatch/c"))

    def test_a_taken_worktree_belongs_to_the_new_member_only(self):
        a, b = member("a", worktree="/t/a"), member("b", "running", 1, worktree="/t/a")
        dispatch_state.hand_over(self.cfg.state_dir, [a, b], "/t/a", b)
        self.assertEqual((self.disk()["a"]["worktree"], b["worktree"]), (None, "/t/a"))

    def test_a_merged_batch_settles_every_member_with_one_read(self):
        records = [member("a", pr=5), member("b", "draft", 1, pr=5, branch=BRANCH)]
        hub = FakeHub(raw_pull(number=5, state="MERGED", branch=BRANCH))
        dispatch.sweep(self.cfg, records, hub, self.notify, self.said.append, run=lambda *a, **k: completed())
        self.assertEqual([r["state"] for r in records], ["merged", "merged"])
        self.assertEqual(hub.calls, ["view 5"])
        self.assertEqual(self.sent, ["a #5 merged: drop its line from the roadmap", "b #5 merged: drop its line from the roadmap"])

    def test_the_config_key_and_the_status_line(self):
        self.assertEqual((make_config(self.root).batch_max, dispatch_config.Config._field_defaults["batch_age_h"]), (1, 4))
        self.assertIn("batch_age_h", dispatch_config.parse.__code__.co_consts)
        self.assertIn("batch_max", dispatch_config.parse.__code__.co_consts)
        self.assertEqual(dispatch_batch.lines([member("a"), member("b", "running", 1)], 3),
                         ["batch x-1: 2 of 3 jobs, no pull request yet: a batched, b running"])
        self.assertEqual(dispatch_m68.Row("a", None, "batched", [], False).line(), "a - batched open")

    def test_the_runner_ends_a_member_batched_in_the_tree_it_took_and_tells_no_one(self):
        tree = self.root / "tree"
        before = member("a", worktree=str(tree))
        dispatch_state.write(self.cfg.state_dir, before)
        rec = member("b", "running", 1, base=BRANCH, prev_worktree=str(tree))
        filled = []
        with mock.patch("tasks.dispatch_run.dispatch_env.build", return_value=mock.Mock()), \
                mock.patch("tasks.dispatch_run.dispatch_job.make_worktree", return_value=tree), \
                mock.patch("tasks.dispatch_run.dispatch_job.footer", return_value="You are dispatch1."), \
                mock.patch("tasks.dispatch_run.dispatch_job.run_client", return_value=dispatch_job.Client(0, None, 5)), \
                mock.patch("tasks.dispatch_run.dispatch_job.dirty", return_value=False), \
                mock.patch("tasks.dispatch_run.dispatch_job.free_gb", return_value=None), \
                mock.patch.object(dispatch_run, "_pushed", return_value=HEAD):
            out = dispatch_run.run_job(self.cfg, mock.Mock(), rec, mock.Mock(), self.notify, run=lambda cmd, **kw: completed("1"),
                                       fill=lambda: filled.append(1))
        self.assertEqual((out["state"], out["head"], out["pr"], out["body"]), ("batched", HEAD, None, "do b"))
        self.assertEqual((self.disk()["a"]["worktree"], self.disk()["b"]["worktree"]), (None, str(tree)))
        self.assertEqual((self.sent, filled), ([], [1]))


class Job(Base):
    def test_a_batch_job_is_told_to_push_and_write_its_body_part_and_cannot_open_a_pull_request(self):
        rec = member("b", "running", base=BRANCH, batch_with=["a"])
        text = dispatch_job.task_with_land("do b", note=dispatch_job.batch_note(rec), batch_body=Path("/t/b") / dispatch_job.BODY_FILE)
        self.assertTrue(text.endswith(dispatch_job.BATCH_LAND.format(body=Path("/t/b") / dispatch_job.BODY_FILE)))
        self.assertIn(f"starts from {BRANCH}", text)
        self.assertIn("earlier items of this batch: a.", text)
        self.assertIn("QUESTION: X or Y? lean X", text)
        self.assertEqual(dispatch_job.batch_note(member("a", "running")), "")
        files = SimpleNamespace(settings="s.json", mcp=None, deny="d.json")
        self.assertIn("Bash(gh pr create:*)", dispatch_job.argv(self.cfg, rec, files))
        self.assertNotIn("Bash(gh pr create:*)", dispatch_job.argv(self.cfg, dict(rec, batch=None), files))
        ids = lambda **kw: {r["id"] for r in dispatch_deny.merged(self.cfg, **kw)["rules"]}  # noqa: E731
        self.assertEqual(ids(batch=True) - ids(), {"job-no-pr-create"})

    def worktree(self, rec, heads=(HEAD, HEAD), dirty=""):
        self.calls = []

        def run(cmd, **kw):
            self.calls.append(cmd)
            if "status" in cmd:
                return completed(dirty)
            if cmd[-2:] == ["rev-parse", "HEAD"]:
                return completed(heads[0])
            return completed(heads[1]) if cmd[-1] == f"origin/{BRANCH}" and "rev-parse" in cmd else completed()

        return dispatch_job.make_worktree(self.cfg, rec, run)

    def test_a_later_member_is_cut_from_the_batch_branch_and_takes_the_clean_tree_at_its_head(self):
        old = self.root / "old"
        old.mkdir()
        new = self.cfg.worktree_root / "dispatch-b-0"
        cases = [
            ("the tree at the batch head is taken", str(old), (HEAD, HEAD), "", old),
            ("a tree at another head is left", str(old), (OTHER, HEAD), "", new),
            ("a tree with work is left", str(old), (HEAD, HEAD), " M a.py", new),
            ("no earlier tree", None, (HEAD, HEAD), "", new),
        ]
        for name, before, heads, dirty, want in cases:
            with self.subTest(name):
                rec = member("b", "running", base=BRANCH, prev_worktree=before)
                self.assertEqual(self.worktree(rec, heads, dirty), want)
                self.assertFalse(any("remove" in c for c in self.calls))
                self.assertIn(["fetch", "--quiet", "origin", BRANCH], [c[-4:] for c in self.calls])
                last = self.calls[-1]
                if want == old:
                    self.assertEqual(last[-3:], ["checkout", "-b", "dispatch/b"])
                else:
                    self.assertEqual(last[-5:], ["add", "-b", "dispatch/b", str(new), f"origin/{BRANCH}"])
        retry = member("b", "running", base=BRANCH, retry="fresh", round=1)
        self.worktree(retry)
        self.assertEqual(self.calls[-1][-1], f"origin/{BRANCH}")
        fix = member("b", "running", kind="fix", round=1, branch=BRANCH, prev_worktree=str(old))
        self.assertEqual(self.worktree(fix), old)
        self.assertIn(["checkout", "-B", BRANCH, f"origin/{BRANCH}"], [c[-4:] for c in self.calls])
        self.assertEqual(self.worktree(dict(fix, batch=None)), self.cfg.worktree_root / "dispatch-b-1")


class Fill(Base):
    def fill(self, hub, scheduled=False):
        with mock.patch("tasks.dispatch.lines_of", return_value=QUEUE[:2]), \
                mock.patch("tasks.dispatch_state.runner_alive", return_value=True):
            return dispatch.fill(self.cfg, self.said.append, popen=self.popen, run=lambda *a, **k: completed(), free=lambda: 64.0,
                                 hub=hub, notify=self.notify, scheduled=scheduled)

    def end(self, item, tree):
        rec = self.disk()[item]
        rec.update(state="batched", head=HEAD, worktree=tree, ended=dispatch_state.stamp())
        dispatch_state.write(self.cfg.state_dir, rec)

    def test_two_jobs_of_an_area_run_one_after_the_other_and_open_one_pull_request(self):
        self.cfg = self.cfg._replace(batch_max=2, max_jobs=2, max_open=1)
        self.popen = mock.Mock(side_effect=lambda *a, **k: SimpleNamespace(pid=101))
        hub = FakeHub()
        self.assertEqual(self.fill(hub), 1)
        one = self.disk()["one"]
        self.assertEqual((one["batch"], one["base"], one["branch"], set(self.disk())), ("x-1", None, "dispatch/one", {"one"}))
        self.assertIn("one: sonnet low area=x -> starts in batch x-1", self.said)
        self.end("one", "/t/one")
        self.assertEqual(self.fill(hub), 1)
        two = self.disk()["two"]
        self.assertEqual((two["batch"], two["base"], two["prev_worktree"], two["batch_with"]), ("x-1", BRANCH, "/t/one", ["one"]))
        self.assertEqual(hub.calls, [])
        self.end("two", "/t/one")
        self.assertEqual(self.fill(hub, scheduled=True), 0)
        self.assertEqual(hub.calls, [f"branch {BRANCH}", f"create {BRANCH}"])
        self.assertEqual([(r["state"], r["pr"]) for r in (self.disk()["one"], self.disk()["two"])], [("batched", 1), ("draft", 1)])


def setUpModule():
    dispatch_fakes.unguarded()


if __name__ == "__main__":
    unittest.main()
