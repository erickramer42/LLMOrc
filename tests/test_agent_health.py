"""agent_tools health on fixture record directories: each service's staleness, the reads, the keeper STOP, the budget and the verdict (ADR-0120)."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import health, health_digest, health_report  # noqa: E402
from tasks.projects import ProjectError  # noqa: E402

NOW = datetime(2026, 12, 16, 9, 0).astimezone()
POOL = {"command": ["reader", "--model", "{model}"], "strong_model": "big", "light_model": "small",
        "workers": "demo-pool-", "daily_usd": 100, "light_overflow_usd": 0}


def ago(minutes: float) -> str:
    return (NOW - timedelta(minutes=minutes)).isoformat(timespec="seconds")


def put(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


class HealthCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.records = Path(self.tmp.name) / "mcp_records"
        self.projects = Path(self.tmp.name) / "projects.json"
        self.entry = {"root": ".", "github": "o/demo", "pool": POOL, "tribunal_task": "t", "watch_task": "llmorch pr-watch demo"}
        self.write_projects()
        self.up = True
        self.fresh()

    def write_projects(self):
        put(self.projects, {"projects": {"demo": self.entry}})

    def fresh(self):
        pr = self.records / "pr_watch"
        put(pr / "demo.health.json", {"last_pass": {"finished": ago(2), "result": "ok", "errors": []},
                                       "last_ok": ago(2), "errors_in_a_row": 0})
        put(self.records / "worker_pool" / "demo.health.json",
            {"last_pass": {"finished": ago(1), "result": "ok", "errors": []}, "last_ok": ago(1), "errors_in_a_row": 0})
        put(pr / "demo.ci_watch.json", {"last": ago(3)})
        put(pr / "demo.webhook_service.json", {"supervisor": ago(0.5), "children": {
            "listener": {"state": "up", "since": ago(900)}, "forwarder": {"state": "up", "since": ago(900)}}})
        put(self.records / "keeper" / "actions.jsonl",
            json.dumps({"utc": (NOW - timedelta(minutes=4)).astimezone().isoformat(), "action": "hold"}) + "\n")
        put(self.records / "keeper" / "state.json", {"last_reason": "idle"})
        put(self.records / "tribunal" / "decision_debate_1.json", "{}")
        put(self.records / "audit.jsonl", "")

    def task(self, task_id: str, minutes: float, workers: list, caller: str = "pr-5-reader"):
        put(self.records / "tasks" / f"{task_id}.json", {
            "task_id": task_id, "kind": "large_diff_read", "project": "demo", "commit": "a" * 40, "state": "open",
            "created_utc": (NOW - timedelta(minutes=minutes)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "caller": caller, "workers": workers, "claim": None, "attempts": [],
            "diff": {"changed_lines": 10}, "payload": {"findings": []}})

    def ledger(self, dollars: float):
        put(self.records / "worker_pool" / "demo.costs.jsonl", json.dumps(
            {"day": NOW.date().isoformat(), "cost_usd": dollars, "task_id": "t", "pr": 5}) + "\n")

    def report(self):
        return health_report.analyze(health.build("demo", self.records, self.projects, NOW, lambda url: self.up))

    def found(self):
        return {(p.level, p.where) for p in self.report().problems}


class VerdictTests(HealthCase):
    def test_a_healthy_loop_is_ok_with_exit_zero(self):
        report = self.report()
        self.assertEqual((report.verdict, report.code, report.problems), ("OK", 0, []))
        self.assertEqual(health_report.describe(report)[-1], "OK")
        self.assertEqual({r.service for r in report.rows}, set(health.SERVICES))

    def test_a_service_past_its_period_names_its_file_and_fix(self):
        pr = self.records / "pr_watch"
        cases = {
            "pr-watch": (lambda: put(pr / "demo.health.json", {"last_pass": {"finished": ago(90), "result": "ok"}, "last_ok": ago(90)}),
                         "FAIL", 2, "pr_watch/demo.health.json", "service-restart --project demo --service pr-watch"),
            "worker-pool": (lambda: put(self.records / "worker_pool" / "demo.health.json",
                                        {"last_pass": {"finished": ago(70), "result": "ok"}}),
                            "FAIL", 2, "worker_pool/demo.health.json", "service-restart --project demo --service worker-pool"),
            "ci-watch": (lambda: put(pr / "demo.ci_watch.json", {"last": ago(40)}),
                         "WARN", 1, "pr_watch/demo.ci_watch.json", "service-restart --project demo --service ci-watch"),
            "webhook": (lambda: put(pr / "demo.webhook_service.json", {"supervisor": ago(30), "children": {}}),
                        "WARN", 1, "demo.webhook_service.log", "service-restart --project demo --service webhook"),
            "mcp-http": (lambda: setattr(self, "up", False), "WARN", 1, "mcp_http",
                         "service-restart --project demo --service mcp-http"),
        }
        for service, (break_it, level, code, file, fix) in cases.items():
            with self.subTest(service):
                self.fresh()
                self.up = True
                break_it()
                report = self.report()
                [one] = [p for p in report.problems if p.where == service]
                self.assertEqual((one.level, report.code), (level, code))
                self.assertIn(file, one.file)
                self.assertIn(fix, one.fix)
                self.assertEqual(health_report.describe(report)[-1], f"{level}: 1 problem")

    def test_a_held_notify_group_past_twice_batch_min_is_a_problem_line(self):
        stamp = lambda minutes: (NOW - timedelta(minutes=minutes)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
        cases = [("under twice the limit", 30, 59, set()), ("past twice the limit", 30, 61, {("WARN", "notify-held")}),
                 ("no batch_min", None, 600, set())]
        for label, minutes, waited, want in cases:
            with self.subTest(label):
                self.entry["notify"] = {"inbox_file": "C:/inbox/coord.json", **({"batch_min": minutes} if minutes else {})}
                self.write_projects()
                put(self.records / "pr_watch" / "demo.held.json", {"held": [
                    {"key": "m", "to": "C:/inbox/lane1.json", "kind": "merged", "text": "merged: #608", "at": stamp(waited)}]})
                report = self.report()
                self.assertEqual(self.found(), want)
                if want:
                    [one] = report.problems
                    self.assertIn("C:/inbox/lane1.json for 61 min", one.text)
                    self.assertEqual(one.file, "mcp_records/pr_watch/demo.held.json")

    def test_a_project_with_no_pr_watch_shows_the_row_off_not_failed(self):
        health_file = self.records / "pr_watch" / "demo.health.json"
        cases = [("configured, no pass yet", True, False, "absent", {("FAIL", "pr-watch")}),
                 ("not configured, never run", False, False, "off", set()),
                 ("not configured, has run", False, True, "ok", set())]
        for label, configured, ran, state, problems in cases:
            with self.subTest(label):
                self.fresh()
                if not ran:
                    health_file.unlink()
                self.entry.pop("watch_task", None)
                if configured:
                    self.entry["watch_task"] = "llmorch pr-watch demo"
                self.write_projects()
                row = next(r for r in self.report().rows if r.service == "pr-watch")
                self.assertEqual(row.state, state)
                self.assertEqual({p for p in self.found() if p[1] == "pr-watch"}, problems)

    def test_a_webhook_child_that_is_down_is_a_warn_naming_it(self):
        put(self.records / "pr_watch" / "demo.webhook_service.json", {"supervisor": ago(0.5), "children": {
            "listener": {"state": "up"}, "forwarder": {"state": "down", "since": ago(1), "restarts": 9, "last_exit": 1}}})
        [one] = self.report().problems
        self.assertEqual((one.level, one.where), ("WARN", "webhook"))
        self.assertIn("forwarder down, 9 restarts, last exit 1", one.text)

    def test_a_forwarder_that_reads_up_but_exits_at_each_start_is_a_warn_naming_the_log(self):
        pr = self.records / "pr_watch"
        put(pr / "demo.webhook_service.log", "".join(
            f"{ago(m)} exit forwarder code 1 after 2s; restart in 5s: Hook already exists\n" for m in (14, 9, 4)))
        put(pr / "demo.webhook_service.json", {"supervisor": ago(0.5), "children": {
            "listener": {"state": "up", "since": ago(900)}, "forwarder": {"state": "up", "since": ago(0.1), "restarts": 3}}})
        report = self.report()
        [one] = report.problems
        self.assertEqual((one.level, one.where), ("WARN", "webhook"))
        self.assertIn("exited 3 times", one.text)
        self.assertIn("demo.webhook_service.log", one.file)
        self.assertEqual(next(r for r in report.rows if r.service == "webhook").result, "restarting")
        put(pr / "demo.webhook_service.json", {"supervisor": ago(0.5), "children": {
            "listener": {"state": "up", "since": ago(900)}, "forwarder": {"state": "up", "since": ago(3), "restarts": 3}}})
        self.assertEqual(self.report().problems, [])

    def test_a_supervisor_stopped_on_new_code_reads_restarting_until_the_repeat_task_is_overdue(self):
        pr = self.records / "pr_watch"
        stop = "restart: gh_webhook_service.py changed on disk after this supervisor loaded it; stopping so the repeating task starts it on the new code"
        cases = [("within the interval", f"{ago(4)} {stop}\n", "idle", [], f"restarting on new code since {NOW - timedelta(minutes=4):%H:%M}"),
                 ("past the interval", f"{ago(11)} {stop}\n", "absent", [("WARN", "webhook")], ""),
                 ("another line follows", f"{ago(4)} {stop}\n{ago(3)} start listener pid 9\n", "absent", [("WARN", "webhook")], ""),
                 ("no log", None, "absent", [("WARN", "webhook")], "")]
        for label, log, state, problems, result in cases:
            with self.subTest(label):
                self.fresh()
                (pr / "demo.webhook_service.json").unlink()
                (pr / "demo.webhook_service.log").unlink(missing_ok=True)
                if log:
                    put(pr / "demo.webhook_service.log", log)
                report = self.report()
                row = next(r for r in report.rows if r.service == "webhook")
                self.assertEqual((row.state, row.result), (state, result))
                self.assertEqual([(p.level, p.where) for p in report.problems], problems)

    def test_a_supervisor_older_than_the_last_webhook_code_commit_is_a_warn_with_the_restart_command(self):
        put(self.records / "pr_watch" / "demo.webhook_service.json", {"supervisor": ago(0.5), "started": ago(600), "pid": 7, "children": {
            "listener": {"state": "up", "since": ago(600)}, "forwarder": {"state": "up", "since": ago(600)}}})
        for changed, want in ((NOW - timedelta(minutes=60), 1), (NOW - timedelta(minutes=700), 0)):
            with self.subTest(want), mock.patch.object(health.gh_webhook_service, "code_changed", return_value=(changed, "abc1234")):
                found = self.report().problems
                self.assertEqual(len(found), want)
                if want:
                    self.assertEqual((found[0].level, found[0].where), ("WARN", "webhook"))
                    self.assertIn("runs old code", found[0].text)
                    self.assertIn("service-restart --project demo --service webhook", found[0].fix)

    def test_a_project_whose_ci_line_covers_ci_has_no_ci_watch_warning_for_a_missing_pass_record(self):
        (self.records / "pr_watch" / "demo.ci_watch.json").unlink()
        self.entry["notify"] = {"inbox_file": "inbox.md", "ci_line": True}
        self.write_projects()
        self.assertNotIn(("WARN", "ci-watch"), self.found())
        self.entry["notify"]["ci_line"] = False
        self.write_projects()
        self.assertIn(("WARN", "ci-watch"), self.found())

    def test_a_pass_that_failed_warns_and_three_failures_in_a_row_fail(self):
        pr = self.records / "pr_watch"
        for failed, level in ((1, "WARN"), (3, "FAIL")):
            with self.subTest(failed):
                put(pr / "demo.health.json", {"last_pass": {"finished": ago(2), "result": "error", "errors": ["boom"]},
                                               "last_ok": ago(2), "errors_in_a_row": failed})
                self.assertIn((level, "pr-watch"), self.found())

    def test_a_missing_record_is_a_problem_unless_the_service_is_skipped_or_not_configured(self):
        (self.records / "pr_watch" / "demo.ci_watch.json").unlink()
        self.assertIn(("WARN", "ci-watch"), self.found())
        self.entry["health"] = {"skip": ["ci-watch"]}
        self.write_projects()
        self.assertEqual(self.found(), set())
        del self.entry["pool"], self.entry["tribunal_task"], self.entry["health"]
        self.write_projects()
        self.assertEqual({r.service for r in self.report().rows}, {"pr-watch", "ci-watch", "webhook", "lumo-keeper", "mcp-http"})


class ReadTests(HealthCase):
    def test_reads_wait_past_the_limit_or_for_a_service_that_is_down(self):
        self.task("task_20261216_080000_aaaaaa", 100, ["demo-pool-*"])
        self.assertEqual(self.found(), {("WARN", "reads")})
        self.task("task_20261216_085000_bbbbbb", 10, ["tribunal*"])
        put(self.records / "tribunal" / "decision_debate_1.json", "{}")
        os.utime(self.records / "tribunal" / "decision_debate_1.json", (0, 0))
        self.entry["health"] = {"service_minutes": {"tribunal-worker": 5}}
        self.write_projects()
        self.assertEqual(self.found(), {("WARN", "reads"), ("WARN", "tribunal-worker")})

    def test_a_shadow_copy_waiting_for_its_window_is_no_late_read_but_a_real_read_is(self):
        for caller, found in (("shadow-pr-419", set()), ("pr-5-reader", {("WARN", "reads")})):
            with self.subTest(caller):
                self.task("task_20261216_080000_aaaaaa", 100, ["tribunal*"], caller)
                self.assertEqual(self.found(), found)

    def test_a_shadow_copy_held_for_a_route_never_warns_and_is_listed_apart_with_the_routes_cap(self):
        put(self.records / "keeper" / "STOP", "owner: Lumo off")
        for i, caller in enumerate(("pr-488-shadow", "shadow-pr-5", "pr-shadow-6")):
            self.task(f"task_20261216_0{i}0000_aaaaaa", 319 + i, ["stdio*"], caller)
        put(self.records / "keeper" / "state.json", {"actions": [ago(m) for m in range(5, 65, 5)]})
        report = self.report()
        self.assertEqual(self.found(), {("WARN", "lumo-keeper")})
        text = "\n".join(health_report.describe(report))
        self.assertNotIn("pool.stale_minutes", text)
        self.assertIn("reads waiting: 0, 0 past", text)
        info = health_report.as_json(report)["shadows"]
        self.assertEqual((info["count"], info["oldest_minutes"]), (3, 321))
        self.assertEqual(info["route"]["route"], "stdio*")
        self.assertEqual(report.shadow_cap["used"], 11)
        self.assertIn("shadow copies waiting: 3, oldest", text)

    def test_the_routes_cap_state_counts_only_the_last_hour(self):
        put(self.records / "keeper" / "state.json", {"actions": [ago(m) for m in (1, 2, 90)]})
        cap = self.report().shadow_cap
        self.assertEqual((cap["used"], cap["at_cap"]), (2, False))

    def test_a_demand_driven_service_is_idle_not_stale_with_nothing_waiting(self):
        os.utime(self.records / "tribunal" / "decision_debate_1.json", (0, 0))
        rows = {r.service: r for r in self.report().rows}
        self.assertEqual((rows["tribunal-worker"].state, self.found()), ("idle", set()))

    def test_the_keeper_stop_names_the_route_it_takes_out_and_the_reads_held_for_it(self):
        put(self.records / "keeper" / "STOP", "2026-12-16 owner: Lumo fell off 2.0 Max")
        self.task("task_20261216_085000_cccccc", 10, ["stdio*"])
        report = self.report()
        self.assertEqual(self.found(), {("WARN", "lumo-keeper"), ("WARN", "reads")})
        stop = report.keeper_stop
        self.assertEqual((stop["route"], stop["text"]), ("stdio*", "2026-12-16 owner: Lumo fell off 2.0 Max"))
        [line] = [x for x in health_report.describe(report) if x.startswith("keeper STOP")]
        self.assertIn("stdio*", line)
        self.assertEqual([r["services"] for r in report.reads], [["lumo-keeper"]])

    def test_a_configured_route_maps_a_worker_pattern_to_a_service(self):
        self.task("task_20261216_085000_dddddd", 10, ["other*"])
        self.assertEqual([r["services"] for r in self.report().reads], [[]])
        self.entry["health"] = {"routes": {"other": "tribunal-worker"}}
        self.write_projects()
        self.assertEqual([r["services"] for r in self.report().reads], [["tribunal-worker"]])


class BudgetHoldTests(HealthCase):
    def test_the_pool_budget_shows_used_and_left_and_a_reached_cap_fails(self):
        for spent, stage, level in ((10, "open", None), (85, "warning", "WARN"), (100, "budget reached", "FAIL")):
            with self.subTest(stage):
                self.ledger(spent)
                report = self.report()
                self.assertEqual((report.budget["stage"], report.budget["left_usd"]), (stage, 100 - spent))
                self.assertEqual({p.level for p in report.problems if p.where == "pool-budget"}, {level} - {None})
        self.assertIn("pool budget budget reached: $100.00 spent 2026-12-16, 1 reads, of $100 cap, $0.00 left",
                      health_report.describe(report))

    def test_open_holds_and_the_write_stop_are_listed(self):
        put(self.records / "pr_holds.json", {"demo": {"82": "hand hold"}})
        put(self.records / "STOP_WRITES", "paused")
        report = self.report()
        self.assertEqual(report.holds, {82: "hand hold"})
        self.assertIn("holds: #82 hand hold", health_report.describe(report))
        self.assertEqual(self.found(), {("WARN", "stop-writes")})


class ConfigCliTests(HealthCase):
    def test_a_bad_health_block_is_refused(self):
        for block in ({"nope": 1}, {"service_minutes": {"pr-watch": 0}}, {"service_minutes": {"x": 5}},
                      {"read_minutes": -1}, {"skip": ["x"]}, {"routes": {"a": "x"}}):
            with self.subTest(block):
                self.entry["health"] = block
                self.write_projects()
                with self.assertRaises(ProjectError):
                    self.report()

    def test_a_longer_period_in_the_config_clears_a_stale_service(self):
        put(self.records / "pr_watch" / "demo.ci_watch.json", {"last": ago(40)})
        self.assertEqual(self.found(), {("WARN", "ci-watch")})
        self.entry["health"] = {"service_minutes": {"ci-watch": 60}}
        self.write_projects()
        self.assertEqual(self.found(), set())

    def run_cli(self, *argv):
        env = {"LLMORCH_RECORDS_DIR": str(self.records), "LLMORCH_PROJECTS_FILE": str(self.projects)}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(health, "http_probe", lambda url: self.up), \
                mock.patch.object(health_digest, "disabled_tasks", lambda: None), \
                mock.patch.object(health, "datetime", wraps=datetime) as clock, contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            clock.now.return_value = NOW
            code = cli.main(["health", *argv])
        return code, out.getvalue()

    def test_the_command_exits_0_1_or_2_and_prints_json_on_request(self):
        code, text = self.run_cli()
        self.assertEqual((code, text.splitlines()[-1]), (0, "OK"))
        self.up = False
        code, text = self.run_cli("--json")
        self.assertEqual((code, json.loads(text)["verdict"]), (1, "WARN"))
        (self.records / "pr_watch" / "demo.health.json").unlink()
        code, text = self.run_cli("--project", "demo")
        self.assertEqual((code, text.splitlines()[-1]), (2, "FAIL: 2 problems"))
        self.assertEqual(self.run_cli("--project", "nope")[0], 2)


class LaneDocTests(HealthCase):
    def docs(self, text: str, **rule):
        (Path(self.tmp.name) / "LANE.md").write_text(text, encoding="utf-8")
        self.entry["lane_docs"] = {"files": ["LANE.md"], **rule}
        self.write_projects()

    def test_a_command_no_lane_doc_names_is_a_warn_naming_the_tool_and_file(self):
        names = cli.build_parser()[1]
        self.docs(" ".join(n for n in names if n not in ("where", "measure")), exclude=["measure"])
        report = self.report()
        self.assertEqual(report.unnamed_tools, [("where", "LANE.md")])
        problem = [p for p in report.problems if p.where == "lane-docs"][0]
        self.assertEqual(problem.file, "LANE.md")
        self.assertEqual((problem.level, "add where to LANE.md" in problem.fix), ("WARN", True))

    def test_a_project_with_every_command_named_has_no_warning(self):
        self.docs(" ".join(cli.build_parser()[1]))
        self.assertEqual(self.report().problems, [])

    def test_a_bad_lane_docs_entry_is_refused_naming_the_fix(self):
        for bad in ({"files": []}, {"files": "x"}, {"files": ["a"], "exclude": "m"}, {"files": ["a"], "other": 1}, []):
            with self.subTest(bad):
                self.entry["lane_docs"] = bad
                self.write_projects()
                with self.assertRaisesRegex(ProjectError, "lane_docs takes files"):
                    self.report()


if __name__ == "__main__":
    unittest.main()
