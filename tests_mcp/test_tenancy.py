"""Tests of tenancy (ADR-0012): isolation, quotas, the fair queue and tenant tokens."""

import test_00_clean_env  # noqa: F401  # isort: skip
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from mcp.client import Client  # noqa: E402

from mcp_server.jobs import ReviewQueue  # noqa: E402
from mcp_server.tokens import StaticTokenVerifier, TokenStore, tenant_of  # noqa: E402
from test_server import DIFF, ServerTestCase, run  # noqa: E402

RED = ("alice", {"read", "review"}, "red")
BLUE = ("bob", {"read", "review"}, "blue")
ADMIN = ("ops", {"read", "review", "admin"}, "ops")
STORED_ID = "debate_20200101_000000_abcdef"


class TenancyTestCase(ServerTestCase):

    def blocked_server(self, **settings):
        """A server whose reviews hold the worker until released."""
        self.release = threading.Event()

        def held(*_a, **_k):
            self.release.wait(10)
            raise OSError("stopped")
        queue = ReviewQueue(self.records, {"name": "mcp"}, max_pending=8, run=held)
        self.addCleanup(lambda: (self.release.set(), queue.join(10)))
        server = self.server(queue, **settings)
        self.who = [RED]
        patch = mock.patch.object(server.guard, "_caller", lambda: self.who[0])
        patch.start()
        self.addCleanup(patch.stop)
        return server

    def as_(self, who, server, calls):
        """Run (tool or resource uri, args) calls as who; each result or exception."""
        self.who[0] = who

        async def go():
            out = []
            async with Client(server) as c:
                for name, args in calls:
                    try:
                        out.append(await (c.read_resource(name) if args is None
                                          else c.call_tool(name, args)))
                    except Exception as exc:  # noqa: BLE001 - a refused resource read
                        out.append(exc)
            return out
        return run(go)

    def audit(self):
        return [json.loads(line) for line in
                (self.records / "audit.jsonl").read_text(encoding="utf-8").splitlines()]


class IsolationTests(TenancyTestCase):

    def test_another_tenants_review_is_unknown_and_each_refusal_is_audited(self):
        server = self.blocked_server()
        [sub] = self.as_(RED, server, [("review_diff", {"proposal": "p", "diff": DIFF})])
        rid = sub.structured_content["record_id"]
        stored = self.records / "tenants" / "red" / f"decision_{STORED_ID}.json"
        stored.parent.mkdir(parents=True, exist_ok=True)
        stored.write_text(json.dumps({"metadata": {"debate_id": STORED_ID}}), encoding="utf-8")

        get, cancel, listed, resource = self.as_(BLUE, server, [
            ("get_decision", {"record_id": rid}), ("cancel_review", {"record_id": rid}),
            ("list_decisions", {}), (f"decision://{STORED_ID}", None)])
        self.assertTrue(get.is_error)
        self.assertIn(f"unknown review {rid}", get.content[0].text)
        self.assertTrue(cancel.is_error)
        self.assertEqual(listed.structured_content["reviews"], [])
        self.assertIsInstance(resource, Exception)
        blue = [e for e in self.audit() if e["caller"] == "bob" and "event" not in e]
        self.assertEqual([(e.get("tool") or e.get("uri"), e.get("cross_tenant")) for e in blue],
                         [("get_decision", True), ("cancel_review", None),
                          ("list_decisions", None), (f"decision://{STORED_ID}", True)])
        self.assertEqual({e["tenant"] for e in blue}, {"blue"})

        for who in (RED, ADMIN):
            get, listed = self.as_(who, server, [("get_decision", {"record_id": rid}),
                                                 ("list_decisions", {})])
            self.assertFalse(get.is_error, (who, get.content))
            self.assertEqual([r["record_id"] for r in listed.structured_content["reviews"]],
                             [rid, STORED_ID], who)

    def test_a_tenant_at_its_quota_is_refused_while_another_tenant_submits(self):
        tokens = self.tmp / "tokens.json"
        tokens.write_text(json.dumps({"tokens": [], "tenants": {"red": {"max_active": 1}}}),
                          encoding="utf-8")
        server = self.blocked_server(tokens_file=tokens)
        args = {"proposal": "p", "diff": DIFF}
        first, second = self.as_(RED, server, [("review_diff", args), ("review_diff", args)])
        [other] = self.as_(BLUE, server, [("review_diff", args)])
        self.assertFalse(first.is_error, first.content)
        self.assertTrue(second.is_error)
        self.assertIn("tenant red has 1 reviews queued or running", second.content[0].text)
        self.assertFalse(other.is_error, other.content)
        self.assertEqual([e["outcome"] for e in self.audit() if e.get("tool") == "review_diff"],
                         ["ok", "rate_limited", "ok"])


class QueueTests(unittest.TestCase):

    def test_the_worker_takes_tenants_in_turn_and_writes_under_each_tenant(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        order = []

        def ran(*_a, debate_id, records_dir, interface, **_k):
            order.append((interface["tenant"], Path(records_dir).name))
            return {}
        queue = ReviewQueue(Path(tmp.name), {"name": "mcp"}, max_pending=8, run=ran)
        for tenant in ("red", "red", "red", "blue"):
            queue.submit("p", DIFF, tenant=tenant)
        queue.start()
        self.addCleanup(queue.stop)
        queue.join()
        self.assertEqual(order, [("blue", "blue"), ("red", "red"), ("red", "red"),
                                 ("red", "red")])
        self.assertEqual(queue.store.in_states("done")[0]["tenant"], "red")


class TokenTests(unittest.TestCase):

    def test_a_token_carries_its_tenant_and_the_file_its_quotas(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = TokenStore(Path(tmp.name) / "tokens.json")
        token = store.add("ci", ["read"], "red")
        legacy = {"id": "old", "sha256": "0" * 64, "scopes": ["admin"]}
        data = json.loads(store.path.read_text(encoding="utf-8"))
        data["tokens"].append(legacy)
        data["tenants"] = {"red": {"max_active": 2}}
        store.path.write_text(json.dumps(data), encoding="utf-8")
        access = run(StaticTokenVerifier(store).verify_token, token)
        self.assertEqual((access.client_id, access.claims, access.scopes),
                         ("ci", {"tenant": "red"}, ["read"]))
        self.assertEqual((store.quota("red"), store.quota("blue")), ({"max_active": 2}, {}))
        self.assertEqual(tenant_of(legacy), "default")
        store.revoke("ci")
        self.assertEqual(json.loads(store.path.read_text(encoding="utf-8"))["tenants"],
                         {"red": {"max_active": 2}})
        with self.assertRaisesRegex(ValueError, "a tenant is"):
            store.add("x", ["read"], "../red")


if __name__ == "__main__":
    unittest.main()
