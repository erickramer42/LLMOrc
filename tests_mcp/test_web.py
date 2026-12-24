"""Tests of the web API (ADR-0015): token and tenant rules, the event stream, cancel and the Host check."""

import test_00_clean_env  # noqa: F401  # isort: skip
import json
import os
import sys
import tempfile
import threading
import unittest
import unittest.mock
from datetime import datetime
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

try:
    from fastapi.testclient import TestClient

    from mcp_server.web import build_web_app
except ImportError:
    TestClient = None

from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

from mcp_server.guard import AuditLog  # noqa: E402
from mcp_server.http_server import WebRoutes  # noqa: E402
from mcp_server.jobs import ReviewQueue  # noqa: E402
from mcp_server.server import Settings, build_server  # noqa: E402
from mcp_server.tokens import TokenStore  # noqa: E402
from test_server import DIFF  # noqa: E402


@unittest.skipIf(TestClient is None, "the web extra is not installed")
class WebTestCase(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.records = self.tmp / "records"
        store = TokenStore(self.tmp / "tokens.json")
        self.red = {"Authorization": "Bearer " + store.add("alice", ["review"], "red")}
        self.reader = {"Authorization": "Bearer " + store.add("carol", ["read"], "red")}
        self.blue = {"Authorization": "Bearer " + store.add("bob", ["review"], "blue")}
        self.release = threading.Event()

        def held(*_a, on_progress, **_k):
            on_progress({"round": 1, "agent": "reviewer"})
            self.release.wait(10)
            raise OSError("stopped")
        queue = ReviewQueue(self.records, {"name": "mcp"}, max_pending=8, run=held)
        self.addCleanup(lambda: (self.release.set(), queue.join(10), queue.stop()))
        projects = self.tmp / "projects.json"
        projects.write_text(json.dumps({"projects": {"zeta": {"root": "."}, "alpha": {"root": "."},
                                                     "beta": {"root": ".", "pool": {}}}}),
                            encoding="utf-8")
        server = build_server(Settings(records_dir=self.records, index_dir=self.tmp,
                                       tokens_file=store.path, projects_file=projects),
                              queue, transport="http")
        self.server = server
        self.client = TestClient(build_web_app(server, store))

    def audit(self):
        return [json.loads(line) for line in
                (self.records / "audit.jsonl").read_text(encoding="utf-8").splitlines()]


class WebTests(WebTestCase):

    def test_tokens_scopes_and_tenants_decide_every_answer(self):
        body = {"proposal": "p", "diff": DIFF}
        self.assertEqual(self.client.get("/api/reviews").status_code, 401)
        self.assertEqual(self.client.post("/api/reviews", json=body, headers=self.reader)
                         .status_code, 403)
        sub = self.client.post("/api/reviews", json=body, headers=self.red)
        self.assertEqual(sub.status_code, 202, sub.text)
        rid = sub.json()["record_id"]
        mine = self.client.get(f"/api/reviews/{rid}", headers=self.reader)
        theirs = self.client.get(f"/api/reviews/{rid}", headers=self.blue)
        cancel = self.client.post(f"/api/reviews/{rid}/cancel", headers=self.blue)
        listed = self.client.get("/api/reviews", headers=self.blue)
        self.assertEqual((mine.status_code, theirs.status_code, cancel.status_code),
                         (200, 404, 404))
        self.assertIn(f"unknown review {rid}", theirs.json()["detail"])
        self.assertEqual(listed.json()["reviews"], [])
        lines = [(e["caller"], e["method"], e["outcome"], e.get("cross_tenant"))
                 for e in self.audit() if e.get("transport") == "web"]
        self.assertEqual(lines, [(None, "GET", "unauthenticated", None),
                                 ("carol", "POST", "insufficient_scope", None),
                                 ("alice", "POST", "ok", None), ("carol", "GET", "ok", None),
                                 ("bob", "GET", "tool_error", True),
                                 ("bob", "POST", "tool_error", None), ("bob", "GET", "ok", None)])

    def test_an_id_that_climbs_out_of_the_tenants_folder_reads_nothing(self):
        rid = "debate_20261223_120000_abcdef"
        blue = self.records / "tenants" / "blue"
        blue.mkdir(parents=True)
        (blue / f"decision_{rid}.json").write_text(
            json.dumps({"metadata": {"debate_id": rid}, "secret": "BLUE_ONLY"}), encoding="utf-8")
        self.assertEqual(self.client.get(f"/api/reviews/{rid}", headers=self.red).status_code, 404)
        for climb in ("%5C..%5C..%5Cblue%5Cdecision_", "..%5C..%5Cblue%5Cdecision_"):
            for path in (f"/api/reviews/{climb}{rid}?record=true",
                         f"/api/reviews/{climb}{rid}/events"):
                got = self.client.get(path, headers=self.red)
                self.assertEqual(got.status_code, 400, (path, got.text))
                self.assertNotIn("BLUE_ONLY", got.text)
                self.assertTrue(got.json()["detail"].startswith("not a review id"), got.text)
        for climb in ("\\..\\..\\blue\\decision_", "/../../blue/decision_"):
            with self.assertRaisesRegex(ToolError, "^not a review id"):
                self.server.tribunal.describe(f"{climb}{rid}", True, "red", False)

    def test_the_event_stream_follows_the_review_to_its_end(self):
        rid = self.client.post("/api/reviews", json={"proposal": "p", "diff": DIFF},
                               headers=self.red).json()["record_id"]
        events = []
        with self.client.stream("GET", f"/api/reviews/{rid}/events", headers=self.red) as r:
            self.assertEqual(r.headers["content-type"].split(";")[0], "text/event-stream")
            name = None
            for line in r.iter_lines():
                if line.startswith("event: "):
                    name = line[7:]
                elif line.startswith("data: "):
                    state = json.loads(line[6:])
                    events.append((name, state["status"]))
                    if name == "status" and state.get("round") == 1:
                        self.release.set()
                    if name == "done":
                        break
        self.assertEqual(events[0][0], "status")
        self.assertEqual(events[-1], ("done", "failed"))
        missing = self.client.get("/api/reviews/debate_20200101_000000_abcdef/events",
                                  headers=self.red)
        self.assertEqual(missing.status_code, 404)


@unittest.skipIf(TestClient is None, "the web extra is not installed")
class DashboardTests(WebTestCase):

    def test_the_built_dashboard_is_served_and_unknown_paths_get_its_page(self):
        from mcp_server import web
        dist = self.tmp / "dist"
        (dist / "assets").mkdir(parents=True)
        (dist / "index.html").write_text("<p>page</p>", encoding="utf-8")
        (dist / "assets" / "app.js").write_text("app()", encoding="utf-8")
        (self.tmp / "secret.txt").write_text("secret", encoding="utf-8")
        with unittest.mock.patch.object(web, "DIST", dist):
            got = {path: self.client.get(path).text for path in (
                "/ui/", "/ui/assets/app.js", "/ui/reviews/x", "/ui/..%2Fsecret.txt")}
        self.assertEqual(got, {"/ui/": "<p>page</p>", "/ui/assets/app.js": "app()",
                               "/ui/reviews/x": "<p>page</p>",
                               "/ui/..%2Fsecret.txt": "<p>page</p>"})
        with unittest.mock.patch.object(web, "DIST", self.tmp / "none"):
            self.assertEqual(self.client.get("/ui/").status_code, 404)


@unittest.skipIf(TestClient is None, "the web extra is not installed")
class CostViewTests(WebTestCase):

    def test_costs_need_an_admin_token_and_name_a_damaged_ledger(self):
        from tasks import pool_budget
        ledger = self.records / "worker_pool" / "demo.costs.jsonl"
        day = pool_budget.day_of(datetime.now())
        pool_budget.append(ledger, [{"day": day, "model": "m", "side": "A", "outcome": "done",
                                     "cost_usd": 2.5}])
        admin = {"Authorization": "Bearer " + TokenStore(self.tmp / "tokens.json").add(
            "root", ["admin"], "red")}
        refused = self.client.get("/api/costs?project=demo", headers=self.red)
        got = self.client.get("/api/costs?project=demo&days=1", headers=admin)
        self.assertEqual(refused.status_code, 403)
        self.assertEqual(got.status_code, 200, got.text)
        self.assertEqual(got.json()["pool"]["days"][0]["by_side"], {"A": 2.5})
        saved = got.json()["saved"]
        self.assertEqual((saved["estimate"], saved["free_reads"], saved["total_usd"]), (True, 0, 0.0))
        self.assertEqual(saved["basis"]["median_usd_per_done_pool_read"], 2.5)
        self.assertEqual(self.client.get("/api/costs/sessions", headers=admin).status_code, 404)
        with open(ledger, "a", encoding="utf-8") as f:
            f.write("not json\n")
        damaged = self.client.get("/api/costs?project=demo", headers=admin)
        self.assertEqual((damaged.status_code, damaged.json()["detail"]),
                         (400, "cost view: demo.costs.jsonl line 2 is not a ledger entry"))
        self.assertEqual([e["outcome"] for e in self.audit() if e.get("tool") == "cost_view"],
                         ["insufficient_scope", "ok", "not_found", "tool_error"])


@unittest.skipIf(TestClient is None, "the web extra is not installed")
class ProjectListTests(WebTestCase):

    def test_project_names_are_listed_to_an_admin_only(self):
        admin = {"Authorization": "Bearer " + TokenStore(self.tmp / "tokens.json").add(
            "root", ["admin"], "red")}
        self.assertEqual(self.client.get("/api/projects").status_code, 401)
        self.assertEqual(self.client.get("/api/projects", headers=self.red).status_code, 403)
        got = self.client.get("/api/projects", headers=admin)
        self.assertEqual(got.status_code, 200, got.text)
        self.assertEqual(got.json(), {"projects": [{"name": "alpha", "pool": False},
                                                   {"name": "beta", "pool": True},
                                                   {"name": "zeta", "pool": False}],
                                      "default": "beta"})
        self.assertNotIn("root", got.text)


class StaleDashboardTests(unittest.TestCase):

    def test_a_build_older_than_its_sources_is_named(self):
        from mcp_server import web
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dist, src = Path(tmp.name) / "dist", Path(tmp.name) / "src"
        (dist / "assets").mkdir(parents=True)
        src.mkdir()
        built, edited = dist / "assets" / "app.js", src / "Costs.tsx"
        built.write_text("x", encoding="utf-8")
        edited.write_text("y", encoding="utf-8")
        os.utime(built, (1000, 1000))
        os.utime(edited, (2000, 2000))
        self.assertIn("web/src/Costs.tsx", web.stale_dist(dist, src))
        os.utime(edited, (500, 500))
        self.assertIsNone(web.stale_dist(dist, src))
        self.assertIsNone(web.stale_dist(Path(tmp.name) / "none", src))
        self.assertIsNone(web.stale_dist(dist, Path(tmp.name) / "none"))


@unittest.skipIf(TestClient is None, "the web extra is not installed")
class RoutingTests(unittest.TestCase):

    def test_api_paths_need_an_allowed_host_and_others_reach_mcp(self):
        async def mcp(scope, receive, send):
            await send({"type": "http.response.start", "status": 299, "headers": []})
            await send({"type": "http.response.body", "body": b""})

        async def web(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b""})
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        log = Path(tmp.name) / "audit.jsonl"
        client = TestClient(WebRoutes(mcp, web, ["good:8765"], AuditLog(log)))
        self.assertEqual(client.get("/api/reviews", headers={"Host": "good:8765"}).status_code,
                         200)
        self.assertEqual(client.get("/api/reviews", headers={"Host": "evil:8765"}).status_code,
                         421)
        self.assertEqual(client.get("/mcp", headers={"Host": "evil:8765"}).status_code, 299)
        lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(e["event"], e["status"], e["path"]) for e in lines],
                         [("http_refused", 421, "/api/reviews")])


if __name__ == "__main__":
    unittest.main()
