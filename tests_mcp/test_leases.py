"""Leases on the job store (ADR-0073): servers sharing one database."""

import test_00_clean_env  # noqa: F401  # isort: skip
import threading
import time
from unittest import mock

from llmorch import agent_client, config, hosted_check
from llmorch.config import MODELS
from mcp_server import jobs
from mcp_server.job_store import JobStore
from mcp_server.jobs import ReviewQueue
from test_durable import Crash, stored_job
from test_server import DIFF, ServerTestCase

LEASE = 60.0


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


class StoreLeaseTests(ServerTestCase):

    def stores(self, **fields):
        job = stored_job(**{"state": "queued", **fields})
        first, second = JobStore(self.records), JobStore(self.records)
        first.insert(job)
        return first, second, job["record_id"]

    def claim(self, store, record_id, holder, now):
        return store.claim(record_id, holder, now + LEASE, now, "2026-12-11T00:00:00+00:00")

    def test_exactly_one_of_many_concurrent_claims_wins(self):
        first, second, rid = self.stores()
        won, gate = [], threading.Barrier(8)

        def attempt(i):
            gate.wait()
            job = self.claim(first if i % 2 else second, rid, f"w{i}", 1000.0)
            if job is not None:
                won.append(job)
        threads = [threading.Thread(target=attempt, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(won), 1)
        self.assertEqual((won[0]["lease_gen"], won[0]["starts"], won[0]["state"]),
                         (1, 1, "running"))

    def test_a_lease_is_reclaimed_only_after_it_expires_and_gets_a_new_token(self):
        first, second, rid = self.stores()
        self.assertEqual(self.claim(first, rid, "a", 1000.0)["lease_gen"], 1)
        self.assertIsNone(self.claim(second, rid, "b", 1000.0 + LEASE - 1))
        self.assertIsNone(self.claim(first, rid, "c", 1000.0 + LEASE - 1))
        taken = self.claim(second, rid, "b", 1000.0 + LEASE)
        self.assertEqual((taken["lease_holder"], taken["lease_gen"], taken["starts"]), ("b", 2, 2))

    def test_a_stale_holders_writes_are_refused_by_the_token(self):
        first, second, rid = self.stores()
        self.claim(first, rid, "a", 1000.0)
        self.claim(second, rid, "b", 1000.0 + LEASE)
        stale = {"rounds": [{"round": 1}]}
        self.assertIsNone(first.write_held(rid, "a", 1, 5000.0, **stale))
        self.assertIsNone(first.write_held(rid, "a", 1, None, state="done", args=None))
        row = second.get(rid)
        self.assertEqual((row["state"], row["lease_holder"], row["rounds"]),
                         ("running", "b", None))
        self.assertIs(second.write_held(rid, "b", 2, 5000.0, rounds=[{"round": 1}]), False)
        self.assertEqual(second.get(rid)["rounds"], [{"round": 1}])

    def test_a_heartbeat_keeps_the_lease_and_a_finished_job_cannot_be_claimed(self):
        first, second, rid = self.stores()
        self.claim(first, rid, "a", 1000.0)
        first.write_held(rid, "a", 1, 1000.0 + 2 * LEASE)
        self.assertIsNone(self.claim(second, rid, "b", 1000.0 + LEASE))
        first.write_held(rid, "a", 1, None, state="done")
        self.assertIsNone(self.claim(second, rid, "b", 1000.0 + 10 * LEASE))

    def test_a_job_from_before_leases_is_claimable(self):
        first, _, rid = self.stores(state="running")
        self.assertEqual(self.claim(first, rid, "a", 1000.0)["lease_gen"], 1)


class SharedQueueTests(ServerTestCase):

    def queue(self, run, **kw):
        return ReviewQueue(self.records, {"name": "mcp"}, run=run, poll_seconds=0.05,
                           lease_seconds=LEASE, **kw)

    def test_two_servers_run_each_job_once_and_both_see_it_done(self):
        ran, lock = [], threading.Lock()

        def run(*a, **k):
            with lock:
                ran.append(k["debate_id"])
            time.sleep(0.05)
            return {}
        first, second = self.queue(run), self.queue(run)
        first.start()
        second.start()
        ids = [first.submit("p", DIFF) for _ in range(4)]
        first.join()
        second.join()
        self.assertEqual(sorted(ran), sorted(ids))
        for rid in ids:
            for q in (first, second):
                self.assertEqual(q.status(rid)["state"], "done")

    def test_a_job_whose_holder_died_resumes_from_its_checkpoint_after_the_lease(self):
        clock = Clock()

        def dies_after_round_one(*a, **k):
            k["on_round"]([{"round": 1}])
            raise Crash()
        first = self.queue(dies_after_round_one, clock=clock)
        first.start()
        rid = first.submit("p", DIFF)
        deadline = time.monotonic() + 10
        while first.store.get(rid)["rounds"] is None and time.monotonic() < deadline:
            time.sleep(0.01)
        resumed = []

        def finish(*a, **k):
            resumed.append((k["resume_rounds"], k["interface"].get("resumed_after_round")))
            return {}
        second = self.queue(finish, clock=clock)
        second.start()
        time.sleep(0.3)
        self.assertEqual(resumed, [])
        clock.now += LEASE + 1
        second.join()
        self.assertEqual(resumed, [([{"round": 1}], 1)])
        self.assertEqual(second.store.get(rid)["state"], "done")
        self.assertEqual(second.store.get(rid)["starts"], 2)

    def test_a_holder_that_lost_its_lease_writes_nothing_and_never_finishes_the_job(self):
        clock = Clock()
        finished, rival = [], self.queue(lambda *a, **k: {}, clock=clock)

        def run(*a, **k):
            clock.now += LEASE + 1
            self.assertIsNotNone(rival.store.claim(k["debate_id"], "rival", clock.now + LEASE,
                                                   clock.now, "2026-12-11T00:00:00+00:00"))
            k["on_round"]([{"round": 1}])
            raise AssertionError("the checkpoint should have refused the stale holder")
        first = self.queue(run, clock=clock, on_finish=lambda job, result: finished.append(job))
        first.start()
        rid = first.submit("p", DIFF)
        deadline = time.monotonic() + 10
        while first.status(rid)["state"] != "running" and time.monotonic() < deadline:
            time.sleep(0.01)
        first.stop()
        row = first.store.get(rid)
        self.assertEqual((row["state"], row["lease_holder"], row["rounds"]),
                         ("running", "rival", None))
        self.assertEqual(finished, [])
        self.assertNotIn(first.status(rid)["state"], ("done", "failed", "canceled"))

    def test_each_model_request_renews_the_lease_so_a_long_call_keeps_its_job(self):
        clock, rival, taken = Clock(), JobStore(self.records), []

        def slow_attempt(*_a, **_k):
            clock.now += LEASE * 0.75
            taken.append(rival.claim(self.rid, "rival", clock.now + LEASE, clock.now,
                                     "2026-12-23T00:00:00+00:00"))
            return {}, {}, None, "read timed out", None

        def slow_check(*_a):
            slow_attempt()
            return {"subtype": "error", "result": "timed out"}

        def run(*a, **k):
            self.rid = k["debate_id"]
            checker = hosted_check.Checker(cap_usd=1.0, runner=slow_check)
            agent_client.call_agent(MODELS["code_reviewer"], "system", "transcript", 0.0)
            checker._call("system", "user")
            return {}
        first = self.queue(run, clock=clock)
        with mock.patch.object(agent_client, "_attempt", slow_attempt), \
                mock.patch.object(agent_client, "backoff_s", lambda _retry: 0.0), \
                mock.patch.object(agent_client.gpu_guard, "closed", lambda: None), \
                mock.patch.object(agent_client, "USED_OLLAMA_MODELS", set()):
            first.start()
            rid = first.submit("p", DIFF)
            first.join()
        self.assertEqual(taken, [None] * (agent_client.MAX_ATTEMPTS + 1))
        row = first.store.get(rid)
        self.assertEqual((row["state"], row["starts"]), ("done", 1))

    def test_the_lease_outlasts_one_request_with_its_pause_and_one_hosted_check(self):
        longest = max(config.REQUEST_TIMEOUT_S + 2 * agent_client.RETRY_BACKOFF_CAP_S,
                      config.HOSTED_CHECK_TIMEOUT_S)
        self.assertGreater(jobs.LEASE_SECONDS, longest)

    def test_a_cancel_reaches_a_job_another_server_runs(self):
        started, proceed = threading.Event(), threading.Event()

        def run(*a, **k):
            started.set()
            proceed.wait(10)
            k["on_round"]([{"round": 1}])
            return {}
        first, second = self.queue(run), self.queue(run)
        first.start()
        rid = first.submit("p", DIFF)
        self.assertTrue(started.wait(10))
        self.assertEqual(second.cancel(rid, "stdio"), "running")
        self.assertIsNone(second.cancel(rid, "someone-else"))
        proceed.set()
        first.join()
        self.assertEqual(first.status(rid)["state"], "canceled")
        self.assertEqual(list(self.records.rglob("decision_*.json")), [])

    def test_a_queued_job_another_server_claimed_is_not_canceled_from_under_it(self):
        first, second = self.queue(lambda *a, **k: {}), self.queue(lambda *a, **k: {})
        rid = first.submit("p", DIFF)
        self.assertIsNotNone(second.store.claim(rid, "other", time.time() + LEASE, time.time(),
                                                "2026-12-11T00:00:00+00:00"))
        self.assertEqual(first.cancel(rid, "stdio"), "running")
        self.assertEqual(first.store.get(rid)["state"], "running")


class WorkerSlotTests(ServerTestCase):

    def queue(self, run=lambda *a, **k: {}, **kw):
        return ReviewQueue(self.records, {"name": "mcp"}, run=run, poll_seconds=0.05,
                           lease_seconds=LEASE, **kw)

    def test_a_restart_without_a_worker_id_resumes_its_job_at_once(self):
        clock = Clock()

        def dies_after_round_one(*a, **k):
            k["on_round"]([{"round": 1}])
            raise Crash()
        first = self.queue(dies_after_round_one, clock=clock)
        first.start()
        rid = first.submit("p", DIFF)
        deadline = time.monotonic() + 10
        while first.store.get(rid)["rounds"] is None and time.monotonic() < deadline:
            time.sleep(0.01)
        name = first.holder
        first.stop()
        resumed = []

        def finish(*a, **k):
            resumed.append(k["resume_rounds"])
            return {}
        second = self.queue(finish, clock=clock)
        second.start()
        self.assertEqual(second.holder, name)
        second.join()
        self.assertEqual(resumed, [[{"round": 1}]])
        self.assertEqual(second.store.get(rid)["state"], "done")

    def test_servers_alive_together_get_distinct_names_and_a_freed_slot_is_reused(self):
        first, second = self.queue(), self.queue()
        first.start()
        with self.assertLogs(level="WARNING") as logged:
            second.start()
        self.assertNotEqual(first.holder, second.holder)
        self.assertIn("slot 2", logged.output[0])
        first.stop()
        third = self.queue()
        third.start()
        self.assertEqual(third.holder, first.holder)
        third.stop()
        second.stop()

    def test_a_given_name_is_kept_and_a_store_with_every_slot_held_gets_a_unique_name(self):
        named = self.queue(holder="w1")
        named.start()
        self.assertEqual(named.holder, "w1")
        with mock.patch.object(jobs, "MAX_SLOTS", 1):
            held, extra = self.queue(), self.queue()
            held.start()
            with self.assertLogs(level="WARNING") as logged:
                extra.start()
        self.assertIn("all 1 worker slots", logged.output[0])
        self.assertNotEqual(extra.holder, held.holder)
        for q in (held, extra):
            q.stop()
