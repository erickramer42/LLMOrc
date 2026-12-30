"""The dispatcher on a roadmap file: the queue, the take at a job's start and each end's settle."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import roadmap  # noqa: E402
from tasks import (  # noqa: E402
    dispatch,
    dispatch_batch,
    dispatch_batch_run,
    dispatch_drop,
    dispatch_queue,
    dispatch_retry,
    dispatch_run,
    dispatch_source,
    dispatch_stale,
    dispatch_state,
)
from tasks.dispatch_hub import Hub, HubError  # noqa: E402
from tasks.projects import load_project  # noqa: E402
from tests.dispatch_fakes import FakeHub, completed, make_config  # noqa: E402
from tests.test_agent_roadmap import GIT, item  # noqa: E402
from tests.test_dispatch_batch import member, queue  # noqa: E402


class SourceCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = make_config(self.root)
        self.git("init", "-q")
        self.landed = self.commit("landed.txt")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.unlanded = self.commit("unlanded.txt")
        (self.root / "projects.json").write_text(json.dumps({"projects": {"demo": {
            "root": "repo", "roadmap": {"file": "state/roadmap.json", "trunk": "origin/main"}}}}), encoding="utf-8")
        for patch in (mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.root / "projects.json")}),
                      mock.patch("tasks.dispatch_source.from_roadmap", return_value=True),
                      mock.patch("tasks.stop_writes.reason", return_value=None)):
            patch.start()
            self.addCleanup(patch.stop)
        self.rcfg = roadmap.config(load_project("demo"))
        self.save([item("a", 2, ready="sonnet low"), item("b", 3), item("c", 4, state="doing", lane="L1", ready="sonnet low"),
                   item("d", 5, state="done", sha="a" * 40), item("e", 1, detail="More about e.", ready="sonnet low slug=e2"),
                   item("f", 6, ready="sonnet low slug=a")])

    def git(self, *args) -> str:
        repo = self.root / "repo"
        repo.mkdir(exist_ok=True)
        return subprocess.run([*GIT, "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, name: str) -> str:
        (self.root / "repo" / name).write_text(name, encoding="utf-8")
        self.git("add", name)
        self.git("commit", "-q", "-m", name)
        return self.git("rev-parse", "HEAD")

    def save(self, items: list) -> None:
        self.rcfg.file.parent.mkdir(parents=True, exist_ok=True)
        self.rcfg.file.write_text(json.dumps({"version": 1, "items": items}), encoding="utf-8")
        roadmap.snapshot(self.rcfg)

    def by_id(self) -> dict:
        return {i["id"]: i for i in roadmap.read(self.rcfg.file)}

    def record(self, key: str, state: str, lane: str = "dispatch1", **kw) -> dict:
        rec = dispatch_state.new_record(key, "task", "do it", "sonnet", "low", False, None)
        rec.update(state=state, lane=lane, roadmap=key, **kw)
        return rec


class Queue(SourceCase):
    def test_the_queue_is_each_open_tagged_item_by_rank_with_every_id_known_and_the_done_ones_landed(self):
        queue = dispatch_source.read("demo")
        self.assertEqual([(i.id, i.key, i.text) for i in queue.items], [("e2", "e", "Title e More about e."), ("a", "a", "Title a")])
        self.assertEqual([(p.line, p.text, p.fix) for p in queue.problems], [(6, "f", "the id 'a' is already queued: give the tag a new slug=<word>")])
        self.assertEqual((queue.known, queue.landed, queue.roadmap), (frozenset("abcdef"), frozenset("d"), True))
        rows = roadmap.read(self.rcfg.file)
        rows[0]["ready"] = "nope low"
        self.rcfg.file.write_text(json.dumps({"version": 1, "items": rows}), encoding="utf-8")
        with self.assertRaisesRegex(dispatch.followups.FollowupsError, "a: the ready tag queues nothing .unknown model 'nope'"):
            dispatch_source.read("demo")

    def test_after_and_needs_wait_for_a_roadmap_item_and_a_done_one_counts_as_merged(self):
        queue = dispatch_source.read("demo")
        cases = [("after done", "sonnet low after=d", "", None), ("after open", "sonnet low after=b", "", "waits for b"),
                 ("after unknown", "sonnet low after=zz", "", "plan error: after=zz"),
                 ("needs open", "sonnet low", " It needs b first.", "waits for b"),
                 ("needs done", "sonnet low", " It needs d first.", None)]
        for name, tag, more, want in cases:
            with self.subTest(name):
                one, _ = dispatch_queue.tagged(1, "x", "Do x." + more, tag)
                entries, _ = dispatch_queue.plan([one], [], 2, 2, known=queue.known, landed=queue.landed)
                if want is None:
                    self.assertIsNone(entries[0].blocker)
                else:
                    self.assertIn(want, entries[0].blocker or "")


class Batch(unittest.TestCase):
    def test_a_batch_stays_open_for_a_queued_item_whose_after_is_a_done_roadmap_item(self):
        records = [member("a"), member("b", minute=1)]
        for landed, opens in ((frozenset(), True), (frozenset({"one"}), False)):
            with self.subTest(landed=sorted(landed)):
                self.assertEqual(dispatch_batch.due(records, queue("five"), 3, (), lambda r: True, landed), opens)
                with tempfile.TemporaryDirectory() as tmp, mock.patch("tasks.stop_writes.reason", return_value=None), \
                        mock.patch("tasks.dispatch_fold.changed", return_value=0):
                    hub = FakeHub()
                    dispatch_batch_run.settle(make_config(Path(tmp), batch_max=3, batch_age_h=10 ** 6), [dict(r) for r in records], queue("five"),
                                              hub, lambda key, text: text, lambda text: None, (), landed)
                    self.assertEqual(any(c.startswith("create") for c in hub.calls), opens)


class Start(SourceCase):
    def fill(self) -> list:
        said = []
        popen = mock.Mock(side_effect=lambda *a, **k: SimpleNamespace(pid=101))
        dispatch.fill(self.cfg, said.append, popen=popen, run=lambda cmd, **kw: completed(), free=lambda: 64.0,
                      notify=lambda key, text: text)
        return said

    def test_a_started_job_takes_its_item_for_its_lane(self):
        self.fill()
        rows, records = self.by_id(), {r["item"]: r for r in dispatch_state.read_all(self.cfg.state_dir)}
        self.assertEqual(sorted(records), ["a", "e2"])
        for job, key in (("e2", "e"), ("a", "a")):
            self.assertEqual((rows[key]["state"], rows[key]["lane"], records[job]["roadmap"]), ("doing", records[job]["lane"], key))

    def test_a_take_the_roadmap_refuses_starts_nothing(self):
        rows = roadmap.read(self.rcfg.file)
        rows[1]["title"] = "Reworded by hand"
        self.rcfg.file.write_text(json.dumps({"version": 1, "items": rows}), encoding="utf-8")
        said = self.fill()
        self.assertEqual(dispatch_state.read_all(self.cfg.state_dir), [])
        self.assertEqual([s.split(":")[0] for s in said if "not started" in s], ["e2 not started", "a not started"])
        self.assertIn("the roadmap did not take e: the file has problems", " ".join(said))


class FakeMerges:
    def __init__(self, sha):
        self.sha = sha

    def merge_sha(self, number):
        if self.sha is None:
            raise HubError("down")
        return self.sha


class Settle(SourceCase):
    def test_each_end_settles_the_item_and_keeps_what_it_did_in_the_record(self):
        cases = [("merged", self.landed, "doing by dispatch1", "done", f"is done at {self.landed[:10]}"),
                 ("merged", self.unlanded, "doing by dispatch1", "doing", "is not settled"),
                 ("merged", None, "doing by dispatch1", "doing", "is not settled (down)"),
                 ("closed", None, "doing by dispatch1", "open", "is open again"),
                 ("dropped", None, "doing by dispatch1", "open", "is open again"),
                 ("done", None, "doing by dispatch1", "open", "is open again"),
                 ("reported", None, "doing by dispatch1", "open", "is open again"),
                 ("closed", None, "doing by L7", "doing", "is not settled (b is doing by L7, not held by dispatch1: "),
                 ("stale", None, "open", "open", "stays open")]
        for state, sha, held, want_state, want in cases:
            with self.subTest(state=state, sha=sha, held=held):
                lane = held.rsplit(" ", 1)[-1] if held != "open" else None
                self.save([item("b", 1, state="doing" if lane else "open", lane=lane, taken_utc="2026-12-01T00:00:00Z" if lane else None)])
                rec = self.record("b", state, pr=7)
                said = dispatch_source.settle(self.cfg, rec, state, hub=FakeMerges(sha), run=lambda cmd, **kw: completed())
                self.assertIn(want, said)
                self.assertEqual((rec["settled"], self.by_id()["b"]["state"]), (said, want_state))

    def test_an_item_already_done_is_settled_not_refused_and_keeps_its_own_sha(self):
        mine = "b" * 40
        want = f"its roadmap item b is already done at {mine[:10]}"
        for state in ("merged", "dropped"):
            with self.subTest(state=state):
                self.save([item("b", 1, state="done", lane="dispatch1", sha=mine, taken_utc="2026-12-01T00:00:00Z", done_utc="2026-12-02T00:00:00Z")])
                rec = self.record("b", state, pr=7)
                said = dispatch_source.settle(self.cfg, rec, state, hub=FakeMerges(self.landed), run=lambda cmd, **kw: completed())
                self.assertEqual((said, self.by_id()["b"]["state"], self.by_id()["b"]["sha"]), (want, "done", mine))
                again = dispatch_source.settle(self.cfg, rec, state, hub=FakeMerges(self.landed), run=lambda cmd, **kw: completed())
                self.assertEqual(again, want)

    def test_a_later_round_without_the_key_settles_through_the_first_record_and_its_lane(self):
        self.save([item("b", 1, state="doing", lane="dispatch1", taken_utc="2026-12-01T00:00:00Z")])
        dispatch_state.write(self.cfg.state_dir, self.record("b", "blocked"))
        later = dispatch_state.new_record("b", "task", "do it", "sonnet", "low", False, None, rnd=1)
        later.update(state="dropped", lane="dispatch2")
        self.assertIn("is open again", dispatch_source.settle(self.cfg, later, "dropped"))
        self.assertEqual(self.by_id()["b"]["state"], "open")

    def test_an_item_held_by_an_earlier_round_of_its_job_under_another_name_is_settled_by_the_later_round(self):
        cases = [("merged", 9, self.landed, "done", f"is done at {self.landed[:10]}, merged as #9 by its job b-2"),
                 ("closed", 9, None, "open", "is open again"),
                 ("merged", None, self.landed, "doing", "not held by dispatch3"),
                 ("running", 9, self.landed, "doing", "not held by dispatch3"),
                 ("blocked", 9, self.landed, "doing", "not held by dispatch3")]
        for peer_state, number, sha, want_state, want in cases:
            with self.subTest(peer=peer_state, pr=number):
                self.save([item("b", 1, state="doing", lane="dispatch2", taken_utc="2026-12-01T00:00:00Z")])
                peer = self.record("b", peer_state, lane="dispatch2", pr=number, started="2026-12-10T00:00:00+00:00",
                                   ended="2026-12-10T01:00:00+00:00")
                peer["item"] = "b-2"
                dispatch_state.write(self.cfg.state_dir, peer)
                rec = self.record("b", "closed", lane="dispatch3", pr=8)
                said = dispatch_source.settle(self.cfg, rec, "closed", hub=FakeMerges(sha), run=lambda cmd, **kw: completed())
                self.assertIn(want, said)
                self.assertEqual(self.by_id()["b"]["state"], want_state)

    def test_a_peer_on_a_reused_lane_is_the_latest_ended_one_from_the_take_and_never_one_beside_a_live_holder(self):
        merged = f"is done at {self.landed[:10]}, merged as #"
        cases = [("a live job of the lane keeps the item", [("b-2", "merged", 9, "2026-12-10", "2026-12-10"), ("b-3", "running", None, "2026-12-12", None)],
                  "doing", "not held by dispatch3"),
                 ("a blocked job of the lane keeps the item", [("b-2", "closed", 9, "2026-12-10", "2026-12-10"), ("b-3", "blocked", 10, "2026-12-12", "2026-12-12")],
                  "doing", "not held by dispatch3"),
                 ("the latest ended job settles it", [("b-2", "closed", 9, "2026-12-10", "2026-12-10"), ("b-3", "merged", 10, "2026-12-12", "2026-12-12")],
                  "done", f"{merged}10 by its job b-3"),
                 ("the order of the records does not pick it", [("b-3", "closed", 10, "2026-12-12", "2026-12-12"), ("b-2", "merged", 9, "2026-12-10", "2026-12-10")],
                  "open", "is open again"),
                 ("a job that ended before the take is no holder", [("b-2", "merged", 9, "2026-11-20", "2026-11-20")], "doing", "not held by dispatch3"),
                 ("a job that started a second before the take holds it", [("b-2", "merged", 9, "2026-11-30T23:59:59", "2026-12-01T00:10:00")],
                  "done", f"{merged}9 by its job b-2")]
        stamp = lambda text: f"{text if 'T' in text else text + 'T00:00:00'}+00:00"  # noqa: E731
        for name, peers, want_state, want in cases:
            with self.subTest(name):
                shutil.rmtree(dispatch_state.jobs_dir(self.cfg.state_dir), ignore_errors=True)
                self.save([item("b", 1, state="doing", lane="dispatch2", taken_utc="2026-12-01T00:00:00Z")])
                for job, state, number, began, over in peers:
                    peer = self.record("b", state, lane="dispatch2", pr=number, started=stamp(began), ended=over and stamp(over))
                    peer["item"] = job
                    dispatch_state.write(self.cfg.state_dir, peer)
                rec = self.record("b", "closed", lane="dispatch3", pr=8)
                said = dispatch_source.settle(self.cfg, rec, "closed", hub=FakeMerges(self.landed), run=lambda cmd, **kw: completed())
                self.assertIn(want, said)
                self.assertEqual(self.by_id()["b"]["state"], want_state)

    def test_the_nightly_retry_settles_each_record_left_unsettled_after_a_merge_and_only_on_its_own_merged_pull_request(self):
        self.save([item("b", 1, state="doing", lane="dispatch1", taken_utc="2026-12-01T00:00:00Z"),
                   item("x", 2, detail="The work is in #5.")])
        stuck = "its roadmap item b is not settled (down): settle it by hand"
        for rec in (self.record("b", "merged", pr=7, settled=stuck), self.record("b", "closed", round=1, settled=stuck),
                    self.record("y", "merged", pr=5, lane="dispatch4", settled="its roadmap item y is done at abc")):
            dispatch_state.write(self.cfg.state_dir, rec)
        run = lambda cmd, **kw: completed()  # noqa: E731
        records = lambda: dispatch_state.read_all(self.cfg.state_dir)  # noqa: E731
        settled = lambda: [r["settled"] for r in sorted(records(), key=lambda r: r["round"]) if r["item"] == "b"]  # noqa: E731
        self.assertEqual(dispatch_source.retry(self.cfg, records(), FakeMerges(None), run), [])
        self.assertEqual((self.by_id()["b"]["state"], settled()), ("doing", [stuck, stuck]))
        said = dispatch_source.retry(self.cfg, records(), FakeMerges(self.landed), run)
        self.assertEqual(said, [f"b round 0: its roadmap item b is done at {self.landed[:10]}",
                                f"b round 1: its roadmap item b is already done at {self.landed[:10]}"])
        self.assertEqual(settled(), [s.split(": ", 1)[1] for s in said])
        self.assertEqual(dispatch_source.retry(self.cfg, records(), FakeMerges(None), run), [])
        self.assertEqual(self.by_id()["x"]["state"], "open")

    def test_the_nightly_retry_leaves_a_record_whose_item_another_job_holds_now_and_retries_a_stale_one(self):
        stuck = "its roadmap item b is not settled (down): settle it by hand"
        ended = "2026-12-05T00:00:00+00:00"
        cases = [("a job that has not ended holds the lane", "2026-12-01T00:00:00Z", "running", "closed", "doing"),
                 ("the item was taken after the record ended", "2026-12-08T00:00:00Z", "closed", "closed", "doing"),
                 ("no other job holds it", "2026-12-01T00:00:00Z", "closed", "closed", "open"),
                 ("a stale record is retried", "2026-12-01T00:00:00Z", "closed", "stale", "doing")]
        for name, taken, other, state, want_state in cases:
            with self.subTest(name):
                shutil.rmtree(dispatch_state.jobs_dir(self.cfg.state_dir), ignore_errors=True)
                self.save([item("b", 1, state="doing", lane="dispatch1", taken_utc=taken)])
                old = self.record("b", state, pr=7, settled=stuck, ended=ended)
                newer = self.record("b", other, started="2026-12-09T00:00:00+00:00")
                newer["item"] = "b-2"
                for rec in (old, newer):
                    dispatch_state.write(self.cfg.state_dir, rec)
                said = dispatch_source.retry(self.cfg, dispatch_state.read_all(self.cfg.state_dir), FakeMerges(self.landed),
                                             lambda cmd, **kw: completed())
                self.assertEqual(self.by_id()["b"]["state"], want_state)
                self.assertEqual(bool(said), name in ("no other job holds it", "a stale record is retried"))
                if state == "stale":
                    self.assertEqual(said, ["b round 0: its roadmap item b stays open: retag it with a new slug= to run it, or clear its tag"])

    def test_an_item_only_a_merged_pull_request_cites_stays_open_and_is_reported_stale(self):
        from agent_tools import roadmap_stale
        self.save([item("x", 1, detail="The work is in #5.")])
        done = self.record("y", "merged", pr=5, lane="dispatch4", settled="its roadmap item y is done at abc")
        dispatch_state.write(self.cfg.state_dir, done)
        self.assertEqual(dispatch_source.retry(self.cfg, [done], FakeMerges(self.landed)), [])
        self.assertEqual(self.by_id()["x"]["state"], "open")
        found = roadmap_stale.json_items("demo", lambda n: "merged", set(), [])
        self.assertEqual([(s.where, s.why) for s in found], [("roadmap item x", "cites merged #5")])

    def test_a_markdown_project_or_a_job_with_no_item_settles_nothing(self):
        plain = dispatch_state.new_record("b", "task", "do it", "sonnet", "low", False, None)
        self.assertIsNone(dispatch_source.settle(self.cfg, plain, "dropped"))
        with mock.patch("tasks.dispatch_source.from_roadmap", return_value=False):
            rec = self.record("c", "dropped", lane="L1")
            self.assertIsNone(dispatch_source.settle(self.cfg, rec, "dropped"))
        self.assertEqual("settled" in rec or "settled" in plain, False)
        self.assertEqual(self.by_id()["c"]["state"], "doing")


class Ends(SourceCase):
    def held(self, key: str = "b") -> dict:
        self.save([item(key, 1, state="doing", lane="dispatch1", taken_utc="2026-12-01T00:00:00Z")])
        rec = self.record(key, "blocked")
        dispatch_state.write(self.cfg.state_dir, rec)
        return rec

    def test_each_place_a_job_ends_settles_its_item_and_says_so(self):
        sent, said = [], []
        notify = lambda key, text: sent.append(text) or text  # noqa: E731
        rec = self.held()
        with mock.patch("tasks.dispatch_source.Hub", return_value=FakeMerges(self.landed)):
            dispatch_retry.dispose(self.cfg, dict(rec, pr=7), "merged", notify, said.append, lambda cmd, **kw: completed())
        self.assertEqual((self.by_id()["b"]["state"], sent[-1]), ("done", f"b #7 merged: its roadmap item b is done at {self.landed[:10]}"))
        self.held()
        dispatch_drop.drop(self.cfg, "b", "obsolete", said.append)
        self.assertEqual((self.by_id()["b"]["state"], said[-1].split(":")[0]), ("open", "b"))
        self.assertIn("is open again", said[-1])
        rec = self.held()
        dispatch_run._close(self.cfg, rec, {"state": "done", "note": "no change: x"}, time.monotonic(), notify, lambda: None)
        self.assertEqual(self.by_id()["b"]["state"], "open")
        self.assertIn("next: its roadmap item b is open again", sent[-1])
        self.save([item("s", 1)])
        one, _ = dispatch_queue.tagged(1, "s", "Do s.", "sonnet low")
        dispatch_stale.skip(self.cfg, one, "same text", notify)
        self.assertEqual(sent[-1], "s not started, stale: same text; its roadmap item s stays open: retag it with a new slug= to "
                                   "run it, or clear its tag")


class MergeSha(unittest.TestCase):
    def test_the_merge_commit_or_an_error_naming_the_pull_request(self):
        cases = [('{"mergeCommit": {"oid": "abc123"}}', "abc123"), ('{"mergeCommit": null}', "no merge commit"),
                 ('{"mergeCommit": {"oid": ""}}', "no merge commit"), ("not json", "no merge commit")]
        for answer, want in cases:
            with self.subTest(answer):
                hub = Hub("o/demo", run=lambda cmd, answer=answer, **kw: completed(answer))
                if want == "abc123":
                    self.assertEqual(hub.merge_sha(7), want)
                else:
                    with self.assertRaisesRegex(HubError, f"gh pr view 7: {want}"):
                        hub.merge_sha(7)


if __name__ == "__main__":
    unittest.main()
