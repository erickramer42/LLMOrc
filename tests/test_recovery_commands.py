"""`gpu-stop` and `service-restart`: who holds the GPU and the end of a run's tree, a service's old process ended by the pid and start time it recorded, its scheduled task run again and only a new process's answer read, the fix lines of health, and the docs block that lists them."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import re
import shlex
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
for folder in (REPO_ROOT, TESTS):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import test_agent_health as base  # noqa: E402
from agent_tools import (  # noqa: E402
    cli_parser,
    gpu_stop,
    health,
    health_digest,
    health_report,
    recovery_log,
    schedule_os,
    start,
)
from agent_tools.health import Row  # noqa: E402
from tasks import __main__ as tasks_cli  # noqa: E402
from tasks import gh_webhook_service, job_guard, pr_service, service_restart, worker_pool  # noqa: E402
from tasks.board import Board  # noqa: E402

LISTING = "NAME ID SIZE PROCESSOR UNTIL\nqwen3:14b abc123 11 GB 100% GPU 4 minutes from now\n"
LIVE, GONE, REUSED, UNVERIFIED, UNREADABLE = (gpu_stop.LIVE, gpu_stop.GONE, gpu_stop.REUSED, gpu_stop.UNVERIFIED,
                                              gpu_stop.UNREADABLE)


class World:
    """Processes by pid with their start times, those Windows refuses this caller (`denied`: alive reads them as gone), the
    ending of a tree, and what each call did in order."""

    def __init__(self, procs, ends=True, denied=()):
        self.procs, self.ends, self.denied, self.calls = dict(procs), ends, set(denied), []

    def is_alive(self, pid):
        return pid in self.procs and pid not in self.denied

    def is_denied(self, pid):
        return pid in self.procs and pid in self.denied

    def start_of(self, pid):
        return self.procs.get(pid)

    def end(self, pid):
        self.calls.append(("end", pid))
        if self.ends:
            self.procs.pop(pid, None)
        return None if self.ends else "access denied"

    def unload(self, names):
        self.calls.append(("unload", tuple(names)))
        return [f"unloaded {n}" for n in names]

    def probes(self, listing=LISTING):
        return gpu_stop.Probes(self.is_alive, self.start_of, lambda: [], self.end, lambda: listing, self.unload, lambda s: None)


class Unreadable(World):
    """A world whose start times read for the first `readable` calls and are unreadable (None) after."""

    def __init__(self, procs, readable, ends=True):
        super().__init__(procs, ends)
        self.readable, self.reads = readable, 0

    def start_of(self, pid):
        self.reads += 1
        return super().start_of(pid) if self.reads <= self.readable else None


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.markers, self.records = self.root / "gpu-run", self.root / "records"
        self.said = []

    def say(self, text):
        self.said.append(text)

    def marker(self, name, text):
        self.markers.mkdir(exist_ok=True)
        (self.markers / name).write_text(text, encoding="utf-8")
        return self.markers / name

    def log(self):
        path = recovery_log.path(self.records)
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


class WhoHoldsTheGpu(Case):
    def test_each_marker_reads_as_one_state_by_its_pid_and_start_time(self):
        cases = [("live", "100 555\nrun a\n", {100: 555}, LIVE, True),
                 ("process gone", "101 555\nrun b\n", {}, GONE, True),
                 ("pid reused by another process", "102 555\nrun c\n", {102: 999}, REUSED, True),
                 ("no start time recorded", "103\nrun d\n", {103: 1}, UNVERIFIED, False),
                 ("start time of the pid unreadable", "104 555\nrun e\n", {104: None}, UNVERIFIED, False),
                 ("no pid", "x\nrun f\n", {}, UNREADABLE, False)]
        for label, text, procs, state, ok in cases:
            with self.subTest(label):
                world = World(procs)
                path = self.marker("m.run", text)
                found = gpu_stop.read_holder(path, world.is_alive, world.start_of, lambda: [])
                self.assertEqual(found.state, state)
                self.said.clear()
                self.assertEqual(gpu_stop.stop(True, "red timing case", self.say, self.markers, world.probes(), self.records), 0 if ok else 1)
                self.assertEqual([c for c in world.calls if c[0] == "end"], [("end", int(text.split()[0]))] if state == LIVE else [])
                self.assertTrue(path.exists(), "a stopped run's marker is kept, so its holder can start it again")
                world.calls.clear()
                path.unlink()

    def test_the_dry_run_names_the_holder_and_the_model_and_ends_and_logs_nothing(self):
        world = World({100: 555})
        self.marker("a.run", "100 555\nm-81 gpu arm\n")
        self.assertEqual(gpu_stop.stop(False, "", self.say, self.markers, world.probes(), self.records), 0)
        text = "\n".join(self.said)
        self.assertIn("m-81 gpu arm (pid 100, started 555): live", text)
        self.assertIn("qwen3:14b loaded", text)
        self.assertIn("dry run", text)
        self.assertEqual((world.calls, self.log(), 100 in world.procs), ([], [], True))

    def test_apply_ends_the_run_before_it_unloads_the_model_and_logs_who_when_and_why(self):
        world = World({100: 555})
        path = self.marker("a.run", "100 555\nm-81 gpu arm\n")
        code = gpu_stop.stop(True, "timing case red beside it", self.say, self.markers, world.probes(), self.records, "me (test)")
        self.assertEqual((code, world.calls), (0, [("end", 100), ("unload", ("qwen3:14b",))]))
        self.assertTrue(path.exists())
        begin, end = self.log()
        self.assertEqual((begin["phase"], end["phase"], begin["why"], begin["who"], begin["command"]),
                         ("begin", "end", "timing case red beside it", "me (test)", "gpu-stop"))
        self.assertEqual(begin["runs"], [{"label": "m-81 gpu arm", "pid": 100, "start": "555", "state": "live"}])
        self.assertIn("time", begin)

    def test_a_reused_pid_is_never_ended_even_when_its_start_time_changes_after_the_read(self):
        world = World({100: 555})
        self.marker("a.run", "100 555\nrun\n")
        reads = iter([555])
        late = gpu_stop.Probes(world.is_alive, lambda pid: next(reads, 777), lambda: [], world.end, lambda: "",
                               world.unload, lambda s: None)
        self.assertEqual(gpu_stop.stop(True, "why", self.say, self.markers, late, self.records), 0)
        self.assertEqual(world.calls, [])
        self.assertIn("it ended or the pid changed since the read", "\n".join(self.said))

    def test_a_start_time_that_cannot_be_read_when_the_run_is_to_end_is_never_taken_for_an_end(self):
        for label, readable_reads, ends in (("before the end", 1, []), ("after the end", 2, [("end", 100)])):
            with self.subTest(label):
                world = Unreadable({100: 555}, readable_reads, ends=False)
                self.marker("a.run", "100 555\nrun\n")
                self.said.clear()
                self.assertEqual(gpu_stop.stop(True, "why", self.say, self.markers, world.probes(), self.records), 1)
                text = "\n".join(self.said)
                self.assertEqual(world.calls, ends)
                self.assertNotIn("ended run", text)
                self.assertIn("models left loaded", text)
                (self.markers / "a.run").unlink()

    def test_a_run_that_survives_its_end_fails_the_command_and_keeps_the_model_loaded(self):
        world = World({100: 555}, ends=False)
        self.marker("a.run", "100 555\nrun\n")
        self.assertEqual(gpu_stop.stop(True, "why", self.say, self.markers, world.probes(), self.records), 1)
        self.assertEqual(world.calls, [("end", 100)])
        self.assertIn("still running, the OS said: access denied", "\n".join(self.said))
        self.assertIn("models left loaded", "\n".join(self.said))

    def test_apply_needs_a_reason_and_a_log_that_can_be_written(self):
        world = World({100: 555})
        self.marker("a.run", "100 555\nrun\n")
        self.assertEqual(gpu_stop.stop(True, "  ", self.say, self.markers, world.probes(), self.records), 2)
        blocked = self.root / "file"
        blocked.write_text("x", encoding="utf-8")
        self.assertEqual(gpu_stop.stop(True, "why", self.say, self.markers, world.probes(), blocked / "inside"), 1)
        self.assertEqual(world.calls, [])

    def test_the_tree_is_ended_by_taskkill_on_windows_and_leaves_first_elsewhere(self):
        asked = []

        def run(argv, **kw):
            asked.append(argv)
            return mock.Mock(returncode=1, stdout="", stderr="Access is denied.")
        self.assertEqual(gpu_stop.end_tree(7, run=run, windows=True), "Access is denied.")
        self.assertEqual(asked, [["taskkill", "/F", "/T", "/PID", "7"]])
        rows = [{"ProcessId": 7, "ParentProcessId": 1}, {"ProcessId": 8, "ParentProcessId": 7},
                {"ProcessId": 9, "ParentProcessId": 8}, {"ProcessId": 10, "ParentProcessId": 1}]
        killed, groups = [], []
        self.assertIsNone(gpu_stop.end_tree(7, kill=lambda pid, sig: killed.append(pid), getpgid=lambda pid: pid,
                                            killpg=lambda pid, sig: groups.append(pid), getpgrp=lambda: 1,
                                            windows=False, table=lambda: rows))
        self.assertEqual((killed, groups), ([9, 8, 7], [7]))

    def test_a_dispatcher_job_is_refused_before_anything_is_read(self):
        args = mock.Mock(apply=True, reason="why", caller=None)
        with mock.patch.dict(os.environ, {job_guard.ENV: "deny.json"}), mock.patch.object(gpu_stop, "stop") as stop, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(gpu_stop.main(args), 2)
        stop.assert_not_called()
        self.assertIn("never a dispatcher job's", err.getvalue())


class FakeScheduler(schedule_os.Scheduler):
    """A scheduler whose rerun ends no process (as `schtasks /End` leaves the python child running), notes each run in
    `calls` and calls `on_run`, which stands for the new run writing its record."""

    def __init__(self, tasks, fail="", calls=None, on_run=lambda: None):
        self.listed, self.fail, self.ran, self.calls, self.on_run = tasks, fail, [], calls, on_run

    def tasks(self):
        return dict(self.listed)

    def rerun(self, name):
        self.ran.append(name)
        if self.calls is not None:
            self.calls.append(("rerun", name))
        if self.fail:
            raise schedule_os.ScheduleError(self.fail)
        self.on_run()


ENTRY = {"root": ".", "github": "o/demo", "tribunal_task": "llmorch tribunal-worker demo", "watch_task": "llmorch pr-watch demo"}
TASKS = {"llmorch pr-watch demo": True, "llmorch worker-pool demo": True, "llmorch tribunal-worker demo": True,
         "llmorch ci-watch demo": True, "llmorch gh-webhook demo": True, "llmorch lumo-keeper": True, "llmorch mcp-http": True,
         "llmorch dispatch-fill demo": True}
SERVICE_TASKS = {"pr-watch": "llmorch pr-watch demo", "worker-pool": "llmorch worker-pool demo",
                 "tribunal-worker": "llmorch tribunal-worker demo", "ci-watch": "llmorch ci-watch demo",
                 "webhook": "llmorch gh-webhook demo", "lumo-keeper": "llmorch lumo-keeper", "mcp-http": "llmorch mcp-http",
                 "dispatch-fill": "llmorch dispatch-fill demo"}
T0 = base.NOW
OLD = (T0 - timedelta(minutes=10)).isoformat()
NEW_RUN = {"pr-watch": {"last_pass": {"started": T0.isoformat()}}, "worker-pool": {"last_pass": {"started": T0.isoformat()}},
           "webhook": {"pid": 5151, "started": T0.isoformat()}}


def fresh(service, minutes_after=1.0):
    return Row(service, health.STATE_OK, T0 + timedelta(minutes=minutes_after), "ok", 20)


class ServiceRestart(Case):
    def write_records(self, records):
        """Each service's record file: a run begun at the restart unless `records` names another body."""
        board = Board(self.records / "tasks")
        paths = {"pr-watch": pr_service.paths(board, "demo").health, "worker-pool": worker_pool.paths(board, "demo").health,
                 "webhook": gh_webhook_service.state_path(board, "demo")}
        for service, path in paths.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(records.get(service, NEW_RUN[service])), encoding="utf-8")

    def restart(self, service, scheduler=None, apply=True, reason="why", rows=None, wait_s=30.0, world=None,
                mcp=(0, "no server to stop"), records=None):
        rows = list(rows or [fresh(service)])
        clock = iter(range(0, 10_000, 5))
        world = world or World({})
        scheduler = scheduler or FakeScheduler(TASKS, calls=world.calls, on_run=lambda: self.write_records({}))
        self.write_records(records or {})
        probes = service_restart.Probes(world.is_alive, world.start_of, world.end,
                                        lambda: (world.calls.append(("stop", "mcp-http")), mcp)[1], world.is_denied)
        code = service_restart.restart("demo", service, apply, reason, self.say, scheduler, ENTRY,
                                       lambda: rows.pop(0) if len(rows) > 1 else rows[0], wait_s, lambda s: None,
                                       lambda: next(clock), lambda: T0, self.records, "me (test)", probes)
        return code, scheduler

    def test_the_old_process_is_ended_by_the_pid_and_start_time_it_recorded_before_the_task_runs_again(self):
        hung = {"pr-watch": {"last_pass": {"started": OLD}, "running": {"pid": 4242, "started": OLD}},
                "webhook": {"pid": 4242, "started": OLD}}
        before, after = T0 - timedelta(minutes=10, seconds=3), T0 - timedelta(minutes=2)
        cases = [("pr-watch's hung pass outlives its task's end", "pr-watch", {4242: before}, True, (), None, 0,
                  [("end", 4242), ("rerun", "llmorch pr-watch demo")], "ended pr-watch pid 4242"),
                 ("the webhook supervisor outlives its task's end", "webhook", {4242: before}, True, (), None, 0,
                  [("end", 4242), ("rerun", "llmorch gh-webhook demo")], "ended webhook pid 4242"),
                 ("a pass in another session Windows refuses this caller", "pr-watch", {4242: before}, True, {4242},
                  None, 0, [("end", 4242), ("rerun", "llmorch pr-watch demo")], "ended pr-watch pid 4242"),
                 ("another session's pass whose start time cannot be read", "pr-watch", {4242: None}, True, {4242},
                  None, 0, [("rerun", "llmorch pr-watch demo")],
                  "Windows refuses this caller its process (another session's, such as a scheduled task's in session 0)"),
                 ("another session's pass that will not end", "pr-watch", {4242: before}, False, {4242}, None, 1,
                  [("end", 4242)], "could not end pr-watch pid 4242 (demo.health.json, began"),
                 ("a pid another process took since", "webhook", {4242: after}, True, (), None, 0,
                  [("rerun", "llmorch gh-webhook demo")], "another process took its pid since: nothing to end"),
                 ("a start time that cannot be read", "webhook", {4242: None}, True, (), None, 0,
                  [("rerun", "llmorch gh-webhook demo")], "not ended, and the old process may still run"),
                 ("a process that will not end", "pr-watch", {4242: before}, False, (), None, 1, [("end", 4242)],
                  "could not end pr-watch pid 4242 (demo.health.json, began"),
                 ("mcp-http's server ended by its pid file", "mcp-http", {}, True, (), (0, "ended the server, pid 9"), 0,
                  [("stop", "mcp-http"), ("rerun", "llmorch mcp-http")], "mcp-http: ended the server, pid 9"),
                 ("mcp-http's server that will not end", "mcp-http", {}, True, (), (1, "could not end pid 9"), 1,
                  [("stop", "mcp-http")], "mcp-http: could not end pid 9"),
                 ("a service that records no pid", "worker-pool", {}, True, (), None, 0,
                  [("rerun", "llmorch worker-pool demo")], "records no pid, so an old run of it may still run")]
        for label, service, procs, ends, denied, mcp, code, calls, text in cases:
            with self.subTest(label):
                self.said.clear()
                world = World(procs, ends, denied)
                got, _ = self.restart(service, world=world, mcp=mcp or (0, "no server to stop"), records=hung)
                self.assertEqual((got, world.calls), (code, calls))
                self.assertIn(text, "\n".join(self.said))
                self.assertIn(text, self.log()[-1]["old"])

    def test_an_answer_from_the_old_process_is_not_taken_as_the_restart_s(self):
        cases = [("the old webhook supervisor still beats", "webhook", {"started": OLD}, 1, "came from a run begun"),
                 ("the old supervisor recorded no start", "webhook", {}, 1, "came from a run that recorded no start"),
                 ("pr-watch's old pass finished after the restart", "pr-watch", {"last_pass": {"started": OLD}}, 1,
                  "not from the new one"),
                 ("the pool's last pass began before the restart", "worker-pool", {"last_pass": {"started": OLD}}, 1,
                  "not from the new one"),
                 ("a supervisor begun at the restart", "webhook", NEW_RUN["webhook"], 0, "answers: its last pass")]
        for label, service, record, code, text in cases:
            with self.subTest(label):
                self.said.clear()
                scheduler = FakeScheduler(TASKS)
                got, _ = self.restart(service, scheduler, records={service: record})
                self.assertEqual(got, code)
                self.assertIn(text, self.said[-1])

    def test_each_service_runs_its_own_scheduled_task_and_says_it_answers(self):
        self.assertEqual(set(SERVICE_TASKS), set(service_restart.NAMES))
        for service, task in SERVICE_TASKS.items():
            with self.subTest(service):
                self.said.clear()
                row = Row(service, health.STATE_OK, T0 + timedelta(minutes=1), "ok", 20)
                code, scheduler = self.restart(service, rows=[row])
                self.assertEqual(scheduler.ran, [task])
                want = 0
                if service == "dispatch-fill":
                    self.assertIn("a fill leaves no heartbeat", self.said[-1])
                else:
                    self.assertIn("answers", self.said[-1])
                self.assertEqual(code, want)
                self.assertIn(f"restarted {task!r}", "\n".join(self.said))

    def test_the_dry_run_names_the_task_and_runs_nothing(self):
        for service, task in SERVICE_TASKS.items():
            with self.subTest(service):
                self.said.clear()
                code, scheduler = self.restart(service, apply=False, reason="")
                self.assertEqual((code, scheduler.ran, self.log()), (0, [], []))
                self.assertIn(f"{task!r} is registered and enabled", self.said[0])
                self.assertIn("dry run", self.said[-1])

    def test_what_cannot_be_restarted_is_named_and_runs_nothing(self):
        gone = {k: v for k, v in TASKS.items() if k != "llmorch worker-pool demo"}
        off = {**TASKS, "llmorch mcp-http": False}
        cases = [("an unknown name", "pr-wach", None, "why", "unknown service 'pr-wach': one of pr-watch"),
                 ("no registered task", "worker-pool", FakeScheduler(gone), "why",
                  "python -m tasks worker-pool --project demo --install --apply"),
                 ("a disabled task", "mcp-http", FakeScheduler(off), "why", "is disabled, so running it again starts nothing"),
                 ("no reason", "pr-watch", None, " ", "--apply needs --reason")]
        for label, service, scheduler, reason, text in cases:
            with self.subTest(label):
                self.said.clear()
                scheduler = scheduler or FakeScheduler(TASKS)
                code, _ = self.restart(service, scheduler, reason=reason)
                self.assertEqual((code, scheduler.ran, self.log()), (2, [], []))
                self.assertIn(text, "\n".join(self.said))

    def test_a_project_s_own_watch_task_is_the_one_restarted_and_either_webhook_task_will_do(self):
        entry = {**ENTRY, "watch_task": "custom watch"}
        repeat = "LLMORCH GH-WEBHOOK-REPEAT DEMO"
        cases = [("the project's own watch task", "pr-watch", {**TASKS, "custom watch": True}, "custom watch"),
                 ("the repeat task alone", "webhook", {repeat: True}, repeat),
                 ("the first webhook task disabled, the repeat task enabled", "webhook",
                  {"llmorch gh-webhook demo": False, repeat: True}, repeat),
                 ("both enabled, the first taken", "webhook", {"llmorch gh-webhook demo": True, repeat: True},
                  "llmorch gh-webhook demo")]
        for label, service, tasks, want in cases:
            with self.subTest(label):
                self.assertEqual(service_restart.plan(service, "demo", entry, tasks), want)
        with self.assertRaisesRegex(service_restart.RestartError, "'llmorch gh-webhook demo' is disabled"):
            service_restart.plan("webhook", "demo", entry, {"llmorch gh-webhook demo": False, repeat: False})

    def test_a_task_the_installer_does_not_register_is_named_as_the_one_to_register(self):
        own = {**ENTRY, "watch_task": "custom watch", "tribunal_task": "llmorch tribunal-worker demo"}
        cases = [("pr-watch", "register the scheduled task 'custom watch'"), ("tribunal-worker", "tribunal-worker --project demo --install --apply"),
                 ("worker-pool", "worker-pool --project demo --install --apply")]
        for service, text in cases:
            with self.subTest(service):
                self.assertIn(text, service_restart.install_fix(service, "demo", own))
                with self.assertRaisesRegex(service_restart.RestartError, re.escape(text)):
                    service_restart.plan(service, "demo", own, {})

    def test_the_answer_is_read_until_it_comes_and_a_service_that_stays_silent_fails(self):
        before = Row("pr-watch", health.STATE_OK, T0 - timedelta(minutes=3), "ok", 20)
        stale = Row("pr-watch", health.STATE_STALE, T0 - timedelta(minutes=30), "ok", 20)
        cases = [("answers on the third read", [before, before, fresh("pr-watch")], 0, "answers: its last pass"),
                 ("never answers", [before], 1, "does not answer yet: its last pass or heartbeat was at"),
                 ("stale to the end", [stale], 1, "does not answer: health reads it as stale"),
                 ("idle, nothing can tell", [Row("tribunal-worker", health.STATE_IDLE, None, "none", 60)], 0, "nothing can tell")]
        for label, rows, code, text in cases:
            with self.subTest(label):
                self.said.clear()
                service = rows[0].service
                got, _ = self.restart(service, rows=rows, wait_s=20)
                self.assertEqual(got, code)
                self.assertIn(text, self.said[-1])

    def test_a_task_that_will_not_run_fails_and_the_log_keeps_who_when_and_why(self):
        code, scheduler = self.restart("pr-watch", FakeScheduler(TASKS, fail="schtasks /Run failed: busy"), reason="stalled 40 min")
        self.assertEqual((code, scheduler.ran), (1, ["llmorch pr-watch demo"]))
        begin, end = self.log()
        self.assertEqual((begin["phase"], end["phase"], begin["why"], begin["who"], begin["service"], begin["task"]),
                         ("begin", "end", "stalled 40 min", "me (test)", "pr-watch", "llmorch pr-watch demo"))
        self.assertIn("could not run", end["result"])

    def test_a_dispatcher_job_is_refused_and_a_bad_project_is_a_usage_error(self):
        args = mock.Mock(project="demo", service="pr-watch", apply=True, reason="why", caller=None)
        with mock.patch.dict(os.environ, {job_guard.ENV: "deny.json"}), mock.patch.object(service_restart, "restart") as run, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(service_restart.command(args), 2)
        run.assert_not_called()
        self.assertIn("never a dispatcher job's", err.getvalue())
        with self.assertRaises(service_restart.RestartError):
            service_restart.entry_of("nope", self.root / "none.json")


def commands_in(text):
    """Each `python -m tasks|agent_tools ...` or `python scripts/run_tasks.py ...` a line names, as (parser, argv)."""
    out = []
    for found in re.finditer(r"python (?:-m (tasks|agent_tools)|scripts/run_tasks\.py) ([^,;`]*)", text):
        out.append((found.group(1) or "tasks", shlex.split(found.group(2).strip())))
    return out


def parses(kind, argv):
    parser = cli_parser.build_parser()[0] if kind == "agent_tools" else tasks_cli._parser()
    with contextlib.redirect_stderr(io.StringIO()) as err:
        try:
            parser.parse_args(argv)
        except SystemExit:
            return err.getvalue().strip().splitlines()[-1:] or ["exit"]
    return None


def broken_report():
    rows = [Row(s, health.STATE_STALE, T0 - timedelta(hours=2), "ok", 20) for s in health.SERVICES]
    old = {"task_id": "t1", "age_minutes": 90, "services": ["worker-pool"], "shadow": False, "workers": ["demo-pool-"]}
    old2 = {**old, "task_id": "t2", "services": []}
    report = health.Report("demo", T0, rows, [old], {"file": "k/STOP", "text": "x", "route": "stdio", "service": "lumo-keeper"},
                           "writes stopped", {"stage": "budget reached", "line": "pool budget reached"}, {}, health.Config(),
                           Path("rec"), unnamed_tools=[("gpu-stop", "docs/x.md")], state_backup="archive 3 days old")
    return report, health.Report("demo", T0, rows, [old2], None, None, None, {}, health.Config(), Path("rec"))


class FixLines(unittest.TestCase):
    def test_every_command_a_health_fix_line_names_parses_on_this_version(self):
        fixes = []
        for report in broken_report():
            fixes += [p.fix for p in health_report.problems(report)]
            fixes += [p.fix for p in health_digest.restart_problems("demo", ENTRY, report, set())]
        fixes += [p.fix for p in start._health("demo", lambda name, records: broken_report()[0])[1]]
        fixes += [f.format(p="demo") for f in service_restart.INSTALL.values()]
        named = [c for fix in fixes for c in commands_in(fix)]
        self.assertGreater(len(named), 20)
        self.assertEqual([(c, parses(*c)) for c in named if parses(*c)], [])

    def test_a_service_that_is_down_gets_the_restart_of_that_service_and_one_that_has_no_task_its_installer(self):
        report = broken_report()[0]
        down = {p.where: p.fix for p in health_report.problems(report) if p.where in health.SERVICES and "STOP file" not in p.text}
        apply = 'service-restart --project demo --service {} --apply --reason "<why>"'
        self.assertEqual(down, {s: "python -m tasks " + apply.format(s) for s in health.SERVICES})
        held = [p.fix for p in health_report.problems(report) if p.where == "reads" and "oldest" in p.text]
        self.assertEqual(held, ["python -m tasks " + apply.format("worker-pool")])
        custom = {**ENTRY, "watch_task": "custom watch"}
        row = next(r for r in report.rows if r.service == "pr-watch")
        [one] = health_digest.restart_problems("demo", custom, health.Report("demo", T0, [row], [], None, None, None, {}, health.Config(), Path("r")), set())
        self.assertIn("register the scheduled task 'custom watch'", one.fix)
        unrouted = [p.fix for p in health_report.problems(broken_report()[1]) if p.where == "reads" and "oldest" in p.text]
        self.assertEqual(unrouted, ["python -m tasks pr-actions --project demo"])
        for row in report.rows:
            [one] = health_digest.restart_problems("demo", ENTRY, health.Report("demo", T0, [row], [], None, None, None, {}, health.Config(), Path("r")), set())
            self.assertRegex(one.fix, r"^python -m tasks [a-z-]+ .*--apply$")
            self.assertEqual(parses(*commands_in(one.fix)[0]), None)

    def test_the_webhook_texts_name_the_same_restart_the_fix_lines_do(self):
        line = health.gh_webhook_service.restart_command("demo")
        self.assertEqual(health_report.FILES["webhook"][1].format(p="demo"), line)
        self.assertTrue(line.endswith('--apply --reason "<why>"'), "the line starts nothing without --apply")


class DocsBlock(unittest.TestCase):
    def test_usage_lists_symptom_and_command_for_each_stop(self):
        text = (REPO_ROOT / "docs" / "usage.md").read_text(encoding="utf-8")
        block = text[text.index("When something stops"):]
        for need in ("gpu-stop", "service-restart", "pr-watch", "worker-pool", "ci-watch", "webhook", "dispatch-fill",
                     "dispatch stop", "recheck", "hold-text", "gh run rerun"):
            self.assertIn(need, block)


if __name__ == "__main__":
    unittest.main()
