"""The health digest across projects: sent once per change, never as a repeat, with each service's restart path checked (ADR-0155)."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
for folder in (REPO_ROOT, TESTS):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import test_agent_health as base  # noqa: E402
from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import health_digest, schedule_os  # noqa: E402
from schedule_fakes import FakeOS  # noqa: E402
from tasks import pr_notify, stop_writes  # noqa: E402

ALL = {"llmorch pr-watch demo", "llmorch worker-pool demo", "llmorch tribunal-worker demo", "llmorch ci-watch demo",
       "llmorch gh-webhook demo", "llmorch gh-webhook-repeat demo", "llmorch lumo-keeper", "llmorch mcp-http"}


class Sink:
    def __init__(self, why=""):
        self.why, self.texts = why, []

    def __call__(self, projects_file, to, text):
        self.texts.append(text)
        return self.why


class DigestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.records = Path(self.tmp.name) / "mcp_records"
        self.projects = Path(self.tmp.name) / "projects.json"
        self.entry = {"root": ".", "github": "o/demo", "pool": base.POOL, "tribunal_task": "llmorch tribunal-worker demo", "watch_task": "llmorch pr-watch demo"}
        self.up = True
        self.registered = set(ALL)
        self.write_projects()
        base.HealthCase.fresh(self)

    def write_projects(self, **more):
        base.put(self.projects, {"projects": {"demo": self.entry, **more}})

    def run_digest(self, sink, **kw):
        return health_digest.run(self.records, self.projects, "demo", base.NOW, lambda url: self.up,
                                 kw.pop("registered", self.registered), deliver=sink, **kw)


class SendOnlyOnChange(DigestCase):
    def held(self, sink, **kw):
        self.assertEqual(self.run_digest(sink, **kw), [])
        return self.run_digest(sink, **kw)

    def test_a_healthy_loop_sends_nothing_and_a_problem_is_sent_once_it_holds(self):
        sink = Sink()
        self.assertEqual(self.run_digest(sink), [])
        self.up = False
        [text] = self.held(sink)
        self.assertIn("host WARN (was new): 1 problem", text)
        self.assertIn("WARN mcp-http: does not answer", text)
        self.assertEqual(self.run_digest(sink), [])
        self.assertEqual(len(sink.texts), 1)

    def test_a_problem_that_clears_and_returns_run_to_run_is_sent_once(self):
        sink = Sink()
        self.up = False
        self.held(sink)
        for up in (True, False, True, False):
            self.up = up
            self.assertEqual(self.run_digest(sink), [])
        self.assertEqual(len(sink.texts), 1)
        self.up = True
        self.assertIn("host OK (was WARN)", self.held(sink)[0])

    def test_a_change_is_sent_on_its_second_run_and_a_fail_at_once(self):
        sink = Sink()
        self.up = False
        self.assertEqual(self.run_digest(sink), [])
        self.assertEqual(len(self.run_digest(sink)), 1)
        base.put(self.records / "pr_watch" / "demo.health.json", {"last_pass": {"finished": base.ago(500), "result": "ok", "errors": []}, "last_ok": base.ago(500), "errors_in_a_row": 0})
        [text] = self.run_digest(sink)
        self.assertIn("demo FAIL (was OK)", text)
        self.assertNotIn("host", text)

    def test_a_growing_age_is_not_a_change_but_a_new_service_or_a_recovery_is(self):
        sink = Sink()
        base.put(self.records / "pr_watch" / "demo.ci_watch.json", {"last": base.ago(40)})
        [text] = self.held(sink)
        self.assertIn("demo WARN (was new): 1 problem", text)
        base.put(self.records / "pr_watch" / "demo.ci_watch.json", {"last": base.ago(50)})
        self.assertEqual(self.held(sink), [])
        self.up = False
        [text] = self.held(sink)
        self.assertNotRegex(text, r"(?m)^demo ")
        self.assertIn("host WARN (was OK): 1 problem", text)
        base.HealthCase.fresh(self)
        self.up = True
        [text] = self.held(sink)
        self.assertIn("demo OK (was WARN): no problems", text)
        self.assertIn("host OK (was WARN): no problems", text)
        self.assertEqual(self.run_digest(sink), [])
        self.assertEqual(len(sink.texts), 3)

    def test_an_unsent_digest_keeps_no_sent_state_so_the_next_run_sends_it(self):
        self.up = False
        failing = Sink("no inbox file at x")
        self.assertEqual(self.run_digest(failing), [])
        [why, text] = self.run_digest(failing)
        self.assertEqual(why, "health digest unsent: no inbox file at x")
        self.assertEqual(health_digest.read_state(self.records)["sent"], {})
        self.assertFalse(health_digest.log_path(self.records).exists())
        working = Sink()
        self.assertEqual(self.run_digest(working), [text])
        self.assertEqual(self.run_digest(working), [])

    def test_a_dry_run_sends_and_saves_nothing(self):
        self.up = False
        sink = Sink()
        self.assertEqual(self.run_digest(sink, dry_run=True), [])
        self.assertFalse(health_digest.state_path(self.records).exists())
        self.run_digest(sink)
        before = health_digest.state_path(self.records).read_text(encoding="utf-8")
        self.assertEqual(len(self.run_digest(sink, dry_run=True)), 1)
        self.assertEqual(sink.texts, [])
        self.assertEqual(health_digest.state_path(self.records).read_text(encoding="utf-8"), before)

    def test_each_send_appends_one_json_line_beside_the_state(self):
        sink = Sink()
        self.up = False
        self.held(sink)
        self.up = True
        self.held(sink)
        lines = [json.loads(x) for x in health_digest.log_path(self.records).read_text(encoding="utf-8").splitlines()]
        self.assertEqual(health_digest.log_path(self.records).parent, health_digest.state_path(self.records).parent)
        self.assertEqual([[e["name"] for e in x["entries"]] for x in lines], [["host"], ["host"]])
        self.assertEqual([x["entries"][0]["verdict"] for x in lines], ["WARN", "OK"])
        self.assertEqual(lines[0]["entries"][0]["keys"], ["WARN mcp-http does not answer"])
        self.assertIn("time", lines[0])

    def test_a_task_id_with_hex_letters_does_not_change_the_fingerprint(self):
        def key(text):
            return health_digest.fingerprint(health_digest.Problem(health_digest.WARN, "pool", text, "x", "y"))
        self.assertEqual(key("held task_20261219_2b5639 for 5 min"), key("held task_20261219_9f01ac for 7 min"))
        self.assertNotEqual(key("held decade"), key("held facade"))

    def test_the_keeper_and_mcp_problems_are_one_host_entry_not_one_per_project(self):
        self.write_projects(two={"root": ".", "github": "o/two", "watch_task": "llmorch pr-watch two"})
        self.up = False
        entries = {e.name: e for e in health_digest.collect(self.records, self.projects, base.NOW, lambda url: False, self.registered)}
        self.assertEqual([p.where for p in entries["host"].problems], ["mcp-http"])
        for name in ("demo", "two"):
            self.assertNotIn("mcp-http", [p.where for p in entries[name].problems])

    def test_a_project_with_no_github_repository_is_left_out(self):
        self.write_projects(local={"root": "."})
        names = [e.name for e in health_digest.collect(self.records, self.projects, base.NOW, None, self.registered)]
        self.assertEqual(names, ["host", "demo"])


class RestartPaths(DigestCase):
    def found(self, registered):
        entries = health_digest.collect(self.records, self.projects, base.NOW, lambda url: True, registered)
        return sorted((e.name, p.where, p.text) for e in entries for p in e.problems)

    def test_a_service_with_no_scheduled_task_gets_an_alert_naming_the_task_and_fix(self):
        self.registered.discard("llmorch worker-pool demo")
        self.assertEqual(self.found(self.registered),
                         [("demo", "worker-pool", "no restart path: scheduled task 'llmorch worker-pool demo' is not registered")])
        report = base.health_report.analyze(base.health.build("demo", self.records, self.projects, base.NOW, lambda url: True))
        [one] = health_digest.restart_problems("demo", self.entry, report, self.registered)
        self.assertEqual((one.level, one.file), ("WARN", "Task Scheduler"))
        self.assertEqual(one.fix, "python -m tasks worker-pool --project demo --install --apply")

    def test_either_webhook_task_is_a_path_and_the_keeper_and_mcp_fixes_name_their_installer(self):
        self.registered -= {"llmorch gh-webhook demo"}
        self.assertEqual(self.found(self.registered), [])
        self.registered -= {"llmorch gh-webhook-repeat demo", "llmorch lumo-keeper", "llmorch mcp-http"}
        report = base.health_report.analyze(base.health.build("demo", self.records, self.projects, base.NOW, lambda url: True))
        fixes = {p.where: p.fix for p in health_digest.restart_problems("demo", self.entry, report, self.registered)}
        self.assertEqual(set(fixes), {"webhook", "lumo-keeper", "mcp-http"})
        self.assertIn("--project demo --install --apply", fixes["webhook"])
        self.assertIn("services-install --apply", fixes["mcp-http"])

    def test_the_configured_task_name_wins_and_an_off_row_needs_no_task(self):
        self.entry["watch_task"] = "custom watch"
        self.write_projects()
        self.assertEqual(health_digest.task_names("pr-watch", "demo", self.entry), ["custom watch"])
        self.assertEqual(self.found(self.registered), [("demo", "pr-watch", "no restart path: scheduled task 'custom watch' is not registered")])
        self.registered.add("custom watch")
        self.assertEqual(self.found(self.registered), [])
        del self.entry["watch_task"]
        (self.records / "pr_watch" / "demo.health.json").unlink()
        self.write_projects()
        self.assertEqual(self.found(self.registered), [])

    def test_tasks_that_cannot_be_listed_raise_no_alert(self):
        self.assertEqual(self.found(None), [])

    def test_the_task_list_is_read_from_schtasks_csv_and_none_when_it_fails(self):
        out = '"\\llmorch pr-watch demo","N/A","Ready"\n"\\Other\\Thing","N/A","Ready"\n'
        with mock.patch.object(health_digest.os, "name", "nt"):
            ok = mock.Mock(return_value=mock.Mock(returncode=0, stdout=out))
            self.assertEqual(health_digest.registered_tasks(ok), {"llmorch pr-watch demo", "other\\thing"})
            bad = mock.Mock(return_value=mock.Mock(returncode=1, stdout=""))
            self.assertIsNone(health_digest.registered_tasks(bad))
            self.assertIsNone(health_digest.registered_tasks(mock.Mock(side_effect=OSError)))

    def test_off_windows_the_task_list_is_the_os_scheduler_jobs_and_none_without_one(self):
        fake = FakeOS(have=("crontab",))
        fake.cron = schedule_os.plan("linux", "llmorch pr-watch Demo", ["py"], None, Path("/r"), every=5).cron + "\n"
        with mock.patch.object(health_digest.os, "name", "posix"), \
                mock.patch.object(schedule_os, "current_os", return_value="linux"), \
                mock.patch.object(schedule_os.shutil, "which", fake.which):
            self.assertEqual(health_digest.registered_tasks(fake), {"llmorch pr-watch demo"})
            fake.have = set()
            self.assertIsNone(health_digest.registered_tasks(fake))


class DisabledTasks(DigestCase):
    """mcp-http and the tribunal worker are off, not faulted, while their own scheduled task is registered and disabled."""

    TASKS = {"mcp-http": "llmorch mcp-http", "tribunal-worker": "llmorch tribunal-worker demo"}

    def setUp(self):
        super().setUp()
        self.task("task_20261216_085000_bbbbbb", 10, ["tribunal*"])
        os.utime(self.records / "tribunal" / "decision_debate_1.json", (0, 0))
        self.entry["health"] = {"service_minutes": {"tribunal-worker": 5}}
        self.write_projects()
        self.up = False

    task = base.HealthCase.task

    def listing(self, service, how):
        """The schtasks and PowerShell stand-in: every other task enabled, the service's own task as `how` says; the
        schtasks status column is in French, so only PowerShell's State says which task is disabled."""
        own = self.TASKS[service]
        rows = [(n, "Prêt") for n in sorted(ALL - {own})]
        rows += {"disabled": [(own, "Désactivé")], "enabled": [(own, "Prêt")]}.get(how, [])
        text = "".join(f'"\\{name}","N/A","{status}"\n' for name, status in rows)

        def run(argv, **_):
            if argv[0] == "schtasks":
                return mock.Mock(returncode=1 if how == "unreadable" else 0, stdout=text)
            return mock.Mock(returncode=0, stdout="\\" + own + "\n" if how == "disabled" else "")
        return mock.Mock(side_effect=run)

    def test_a_disabled_task_reads_as_off_with_no_warn_and_no_digest_line_whatever_else_is_listed(self):
        for service in self.TASKS:
            for how in ("disabled", "enabled", "absent", "unreadable"):
                with self.subTest(service=service, how=how):
                    run = self.listing(service, how)
                    with mock.patch.object(health_digest.os, "name", "nt"):
                        disabled, registered = health_digest.disabled_tasks(run), health_digest.registered_tasks(run)
                    self.assertEqual(disabled is None, how == "unreadable")
                    report = base.health_report.analyze(base.health.build("demo", self.records, self.projects, base.NOW,
                                                                          lambda url: self.up, disabled))
                    row = {r.service: r for r in report.rows}[service]
                    entries = health_digest.collect(self.records, self.projects, base.NOW, lambda url: self.up, registered, disabled)
                    digest = [p.text for e in entries for p in e.problems if p.where == service]
                    lines = base.health_report.describe(report)
                    shown = [x.split() for x in lines if x.split()[:1] == [service]]
                    if how == "disabled":
                        self.assertEqual((row.state, row.detail), ("off", "its task is disabled"))
                        held = [p for p in report.problems if p.where == "reads"]
                        self.assertEqual([p.where for p in report.problems if p.where == service], [])
                        self.assertEqual([p.text for p in held], [
                            "1 read held for tribunal-worker, whose task is disabled" if service == "tribunal-worker"
                            else "1 read held for tribunal-worker, which is down"])
                        self.assertEqual(digest, [])
                        self.assertEqual(shown[0][:2], [service, "off"])
                    else:
                        self.assertEqual(row.state, "stale")
                        self.assertEqual([p.where for p in report.problems if p.where == service], [service])
                        self.assertEqual(any("no restart path" in t for t in digest), how == "absent")
                        self.assertTrue(any("does not answer" in t or "past its" in t for t in digest))

    def test_the_other_service_stays_stale_when_only_one_task_is_disabled(self):
        with mock.patch.object(health_digest.os, "name", "nt"):
            disabled = health_digest.disabled_tasks(self.listing("mcp-http", "disabled"))
        rows = {r.service: r.state for r in base.health.build("demo", self.records, self.projects, base.NOW, lambda url: False, disabled).rows}
        self.assertEqual((rows["mcp-http"], rows["tribunal-worker"]), ("off", "stale"))

    def test_a_disabled_task_is_matched_by_its_folder_path_not_its_leaf_name(self):
        """PowerShell prints what the script asks for: a disabled task in a subfolder reads disabled, and a disabled
        one in another folder with the root task's leaf name leaves the root task enabled."""
        tasks = [("\\", "llmorch mcp-http", "Ready"), ("\\Other\\", "llmorch mcp-http", "Disabled"), ("\\Sub\\", "Thing", "Disabled")]
        listing = "".join(f'"{path}{name}","N/A","Prêt"\n' for path, name, _ in tasks)

        def run(argv, **_):
            if argv[0] == "schtasks":
                return mock.Mock(returncode=0, stdout=listing)
            full = "$_.TaskPath + $_.TaskName" in argv[-1]
            return mock.Mock(returncode=0, stdout="".join(f"{path + name if full else name}\n" for path, name, state in tasks if state == "Disabled"))
        with mock.patch.object(health_digest.os, "name", "nt"):
            self.assertEqual(health_digest.task_states(run),
                             {"llmorch mcp-http": False, "other\\llmorch mcp-http": True, "sub\\thing": True})

    def test_a_read_held_for_a_pr_watch_off_for_want_of_a_watch_task_does_not_say_its_task_is_disabled(self):
        del self.entry["watch_task"]
        self.entry["health"]["routes"] = {"other": "pr-watch"}
        self.write_projects()
        (self.records / "pr_watch" / "demo.health.json").unlink()
        self.task("task_20261216_085500_cccccc", 10, ["other*"])
        report = base.health_report.analyze(base.health.build("demo", self.records, self.projects, base.NOW, lambda url: True, set()))
        self.assertEqual({r.service: r.state for r in report.rows}["pr-watch"], "off")
        self.assertEqual([r["services"] for r in report.reads if r["task_id"].endswith("cccccc")], [["pr-watch"]])
        self.assertEqual([p.text for p in report.problems if p.where == "reads" and "pr-watch" in p.text], [])

    def test_the_health_command_reads_the_task_states_and_prints_both_as_off(self):
        env = {"LLMORCH_RECORDS_DIR": str(self.records), "LLMORCH_PROJECTS_FILE": str(self.projects)}
        states = {name.lower(): name in self.TASKS.values() for name in ALL}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(base.health, "http_probe", lambda url: False), \
                mock.patch.object(health_digest, "task_states", lambda run=None: states), contextlib.redirect_stdout(out):
            cli.main(["start", "--health", "--project", "demo"])
        shown = {x.split()[0]: x.split()[1] for x in out.getvalue().splitlines() if x.split()[:1] and x.split()[0] in self.TASKS}
        self.assertEqual(shown, {"mcp-http": "off", "tribunal-worker": "off"})


class Delivery(DigestCase):
    def setUp(self):
        super().setUp()
        self.inbox = Path(self.tmp.name) / "inbox.json"
        base.put(self.inbox, {"socket": "pipe", "token": "t"})
        self.entry["notify"] = {"inbox_file": str(self.inbox)}
        self.write_projects()
        env = {"LLMORCH_RECORDS_DIR": str(self.records), "LLMORCH_PROJECTS_FILE": str(self.projects)}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        stop_writes._said.clear()

    def test_a_send_writes_one_user_message_to_the_inbox_pipe(self):
        with mock.patch.object(pr_notify, "send") as sent:
            self.assertEqual(health_digest.send(self.projects, "demo", "hello"), "")
        address, data = sent.call_args.args
        self.assertEqual(address, "pipe")
        self.assertIn(b'"content":"hello"', data)

    def test_a_stop_writes_switch_stops_the_send_and_a_missing_inbox_is_named(self):
        base.put(self.records / "STOP_WRITES", "paused")
        with mock.patch.object(pr_notify, "send") as sent, mock.patch.object(stop_writes.log, "warning"):
            self.assertIn("STOP_WRITES is set: paused", health_digest.send(self.projects, "demo", "hello"))
        sent.assert_not_called()
        (self.records / "STOP_WRITES").unlink()
        self.assertIn("no notify inbox_file", health_digest.send(self.projects, "other", "hello"))
        self.inbox.unlink()
        self.assertIn("no inbox file at", health_digest.send(self.projects, "demo", "hello"))

    def test_the_command_prints_the_digest_and_exits_zero(self):
        out = io.StringIO()
        self.up = False
        with mock.patch.object(base.health, "http_probe", lambda url: False), \
                mock.patch.object(health_digest, "task_states", lambda: dict.fromkeys(ALL, False)), \
                contextlib.redirect_stdout(out):
            code = cli.main(["health-digest", "--to", "demo", "--dry-run"])
        self.assertEqual(code, 0)
        self.assertIn("health digest ", out.getvalue())
        self.assertIn("demo FAIL (was new)", out.getvalue())
        self.assertNotIn("host WARN", out.getvalue())


if __name__ == "__main__":
    unittest.main()
