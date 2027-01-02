"""The run queue: roadmap items that carry a `run`, started detached one at a time per resource and told by plain code."""

import clean_env  # noqa: F401  # isort: skip
import functools
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from agent_tools import host_place, hosts, hosts_state, roadmap
from tasks import pipe_inbox, pr_notify, run_queue, run_queue_host
from tasks.board import Board

T0 = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
TODAY = "2026-12-29"


def run_item(key: str, rank: int, run: dict | None = None, **more) -> dict:
    base = {"id": key, "rank": rank, "title": f"Run {key}", "tags": ["gpu"], "size": "S", "state": "open", "lane": None,
            "sha": None, "taken_utc": None, "done_utc": None, "run": {"cmd": f"train {key}"} | (run or {})}
    return base | more


def plain_item(key: str, rank: int, **more) -> dict:
    """A roadmap item that carries no run."""
    return {k: v for k, v in run_item(key, rank, **more).items() if k != "run"}


class QueueCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "repo" / "state").mkdir(parents=True)
        self.inbox = self.dir / "inbox.json"
        (self.dir / "projects.json").write_text(json.dumps({"projects": {"p": {
            "root": "repo", "roadmap": {"file": "state/roadmap.json"}, "notify": {"inbox_file": str(self.inbox)}}}}), encoding="utf-8")
        patch = mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.dir / "projects.json")})
        patch.start()
        self.addCleanup(patch.stop)
        self.board = Board(self.dir / "records" / "tasks")
        self.live, self.denied, self.launched, self.told, self.runs = set(), set(), [], [], []
        sender = mock.patch.object(pr_notify, "send", side_effect=lambda address, data: self.told.extend(
            json.loads(line)["message"]["content"] for line in data.decode().splitlines()[1:]))
        sender.start()
        self.addCleanup(sender.stop)
        self.inbox_up()

    def inbox_up(self, up: bool = True):
        if up:
            pipe_inbox.write_inbox(self.inbox, {pipe_inbox.SOCKET_VAR: "s", pipe_inbox.TOKEN_VAR: "t"}, T0)
        else:
            self.inbox.unlink(missing_ok=True)

    def save(self, *items):
        (self.dir / "repo" / "state" / "roadmap.json").write_text(json.dumps({"version": 1, "items": list(items)}), encoding="utf-8")

    def items(self) -> dict:
        data = json.loads((self.dir / "repo" / "state" / "roadmap.json").read_text(encoding="utf-8"))
        return {i["id"]: i for i in data["items"]}

    def launch(self, argv, log, cwd, env):
        pid = 1000 + len(self.launched)
        self.launched.append(argv)
        self.live.add(pid)
        return pid

    def go(self, minutes: float = 0.0, project: str = "p") -> list:
        return run_queue.pass_once(self.board, project, now=T0 + timedelta(minutes=minutes), alive=lambda pid: pid in self.live,
                                   launch=self.launch, today=TODAY, denied=lambda pid: pid in self.denied)

    def started(self) -> list:
        return [Path(argv[-1]).name for argv in self.launched]

    def end(self, key: str, code: int, minutes: float = 5.0):
        """The detached wrapper's end: its command exits with code, its end record is written and its process leaves."""
        att = run_queue.attempts(run_queue.runs_dir(self.board, "p"), key)[-1]

        def fake(cmd, **kw):
            self.runs.append((cmd, kw))
            return SimpleNamespace(returncode=code)
        run_queue.execute(att["path"], run=fake, now=lambda: T0 + timedelta(minutes=minutes))
        self.live.discard(att["pid"])


class Outcomes(QueueCase):
    def test_a_run_that_succeeds_is_told_once_and_done_and_the_next_one_starts(self):
        self.save(run_item("a", 1), run_item("b", 2))
        self.assertIn("started a on gpu", self.go()[0])
        self.assertEqual((self.items()["a"]["state"], self.items()["a"]["lane"]), ("doing", run_queue.LANE))
        self.assertEqual(self.go(1), [])
        self.end("a", 0)
        lines = self.go(6)
        self.assertEqual(self.items()["a"]["state"], "done")
        self.assertEqual([self.items()["b"]["state"], self.started()], ["doing", ["a.1.json", "b.1.json"]])
        self.assertEqual(len(self.told), 1)
        self.assertIn("run-queue p: a succeeded after 5 min", self.told[0])
        self.assertIn("noted:", lines[0])
        self.go(7)
        self.assertEqual(len(self.told), 1)

    def test_a_run_that_fails_is_told_with_its_exit_and_is_not_started_again(self):
        self.save(run_item("a", 1), run_item("b", 2))
        self.go()
        self.end("a", 3)
        self.go(6)
        self.assertEqual(len(self.told), 1)
        self.assertIn("a failed (exit 3) after 5 min", self.told[0])
        self.assertEqual((self.items()["a"]["state"], self.started()), ("open", ["a.1.json", "b.1.json"]))
        self.end("b", 0)
        self.go(12)
        self.assertEqual(self.started(), ["a.1.json", "b.1.json"])

    def test_a_process_gone_with_no_end_record_is_told_once(self):
        self.save(run_item("a", 1))
        self.go()
        self.live.clear()
        self.go(10)
        self.go(11)
        self.assertEqual(len(self.told), 1)
        self.assertIn("a ended with no end record, its process 1000 is gone", self.told[0])
        self.assertEqual(self.items()["a"]["state"], "open")
        self.assertEqual(run_queue.attempts(run_queue.runs_dir(self.board, "p"), "a")[0]["end"]["kind"], run_queue.GONE)

    def test_a_process_not_yet_recorded_is_running_only_for_the_grace_period(self):
        att = {"pid": None, "end": None, "started_utc": run_queue.stamp(T0)}
        later = T0 + timedelta(seconds=run_queue.GRACE_S + 1)
        self.assertEqual([run_queue.outcome(att, T0, lambda p: False), run_queue.outcome(att, later, lambda p: False)],
                         [run_queue.RUNNING, run_queue.GONE])

    def test_a_line_that_cannot_be_sent_is_kept_and_sent_by_the_next_pass(self):
        self.save(run_item("a", 1))
        self.inbox_up(False)
        self.go()
        self.end("a", 0)
        first = self.go(6)
        self.assertEqual((self.told, [pr_notify.unsent(line) for line in first]), ([], [True]))
        self.assertEqual(self.items()["a"]["state"], "done")
        self.inbox_up()
        self.assertIn("noted:", self.go(7)[0])
        self.go(8)
        self.assertEqual(len(self.told), 1)


class Held(QueueCase):
    def second_project(self):
        (self.dir / "repo2" / "state").mkdir(parents=True)
        path = self.dir / "projects.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["projects"]["q"] = {**data["projects"]["p"], "root": "repo2"}
        path.write_text(json.dumps(data), encoding="utf-8")

    def save_q(self, *items):
        (self.dir / "repo2" / "state" / "roadmap.json").write_text(json.dumps({"version": 1, "items": list(items)}), encoding="utf-8")

    def test_a_process_windows_denies_this_caller_is_still_running_and_gets_no_gone_record(self):
        self.save(run_item("a", 1), run_item("b", 2))
        self.go()
        self.live.clear()
        self.denied.add(1000)
        att = run_queue.attempts(run_queue.runs_dir(self.board, "p"), "a")[0]
        self.assertEqual(run_queue.outcome(att, T0, lambda pid: False, lambda pid: True), run_queue.RUNNING)
        self.assertEqual(run_queue.outcome(att, T0, lambda pid: False, lambda pid: False), run_queue.GONE)
        self.assertEqual((self.go(10), self.started(), self.told), ([], ["a.1.json"], []))
        self.assertIsNone(run_queue.attempts(run_queue.runs_dir(self.board, "p"), "a")[0]["end"])
        self.denied.clear()
        self.assertIn("started b on gpu", self.go(11)[-1])
        self.assertEqual(len(self.told), 1)

    def test_one_run_per_resource_holds_across_projects_and_without_the_roadmap_line(self):
        self.second_project()
        self.save(run_item("a", 1))
        self.save_q(run_item("x", 1))
        self.go()
        self.assertEqual(self.go(1, "q"), [])
        self.save(plain_item("a", 1, state="doing", lane=run_queue.LANE))
        self.assertEqual(self.go(2, "q"), [])
        self.assertEqual(self.started(), ["a.1.json"])
        self.end("a", 0)
        self.assertIn("started x on gpu", self.go(6, "q")[-1])
        folder = run_queue.runs_dir(self.board, "p").parent
        self.assertEqual(([p.name for p in folder.rglob("pass.lock")], len(self.started())), (["pass.lock"], 2))


class Retry(QueueCase):
    def refused(self, key: str, part: str):
        with self.assertRaises(run_queue.Refused) as caught:
            run_queue.retry(self.board, "p", key, now=T0 + timedelta(minutes=30), alive=lambda pid: pid in self.live,
                            denied=lambda pid: False)
        self.assertIn(part, str(caught.exception))

    def test_a_failed_or_gone_run_starts_again_in_its_place_as_a_resumed_run_only_after_retry(self):
        self.save(run_item("a", 1), run_item("b", 2, {"resource": "cpu"}))
        self.go()
        self.end("a", 3)
        self.live.clear()
        self.go(10)
        self.assertEqual(len(self.told), 2)
        for key in ("a", "b"):
            self.assertTrue(any(f"run-queue retry {key} --project p" in text for text in self.told), self.told)
        self.assertEqual((self.go(11), self.go(12)), ([], []))
        for at, key in enumerate(("a", "b")):
            run_queue.retry(self.board, "p", key, now=T0 + timedelta(minutes=13), alive=lambda pid: pid in self.live,
                            denied=lambda pid: False)
            self.assertIn(f"started {key} on", self.go(14 + at)[-1])
            self.end(key, 0)
            self.assertEqual(self.runs[-1][1]["env"][run_queue.RESUME_VAR], "1")
        self.assertEqual(self.started(), ["b.1.json", "a.1.json", "a.2.json", "b.2.json"])
        self.go(30)
        self.assertEqual([self.items()["a"]["state"], self.items()["b"]["state"]], ["done", "done"])

    def test_retry_refuses_any_other_item_with_the_reason(self):
        self.save(run_item("a", 1), run_item("b", 2), run_item("c", 3), plain_item("plain", 4))
        self.go()
        for key, part in (("b", "not run yet"), ("a", "is doing, not open"), ("plain", "not a run item"), ("zz", "not a run item")):
            with self.subTest(key=key):
                self.refused(key, part)
        self.end("a", 0)
        self.go(6)
        self.refused("a", "is done, not open")
        self.end("b", 3)
        self.go(12)
        run_queue.retry(self.board, "p", "b", now=T0 + timedelta(minutes=13), alive=lambda pid: pid in self.live)
        self.refused("b", "already retried")


class Quiet(QueueCase):
    def test_a_project_the_registry_does_not_know_says_nothing_to_the_scheduled_pass_and_errors_on_the_command_line(self):
        self.save(run_item("a", 1))
        self.assertEqual(run_queue.step(self.board, "unknown", launch=self.launch), [])
        with mock.patch("sys.stderr"):
            code = run_queue.main(SimpleNamespace(action="pass", project="unknown", resource="gpu", record=None), self.board)
        self.assertEqual(code, 1)
        self.assertEqual(self.launched, [])


class Order(QueueCase):
    def test_runs_start_by_rank_one_at_a_time_per_resource_and_a_resource_never_waits_on_another(self):
        self.save(run_item("late", 3), run_item("first", 1), run_item("second", 2), run_item("cpu", 4, {"resource": "cpu"}))
        self.go()
        self.assertEqual(sorted(self.started()), ["cpu.1.json", "first.1.json"])
        self.go(1)
        self.assertEqual(len(self.started()), 2)
        self.end("first", 0)
        self.go(6)
        self.assertEqual(sorted(self.started()), ["cpu.1.json", "first.1.json", "second.1.json"])

    def test_not_before_and_a_gate_hold_a_run_and_a_later_ready_one_goes_ahead(self):
        self.save(run_item("night", 1, {"not_before": "2026-12-29T23:00:00Z"}), run_item("dep", 2, gate="item:other"),
                  run_item("now", 3), run_item("other", 9, state="doing", lane="L1"))
        self.go()
        self.assertEqual(self.started(), ["now.1.json"])
        self.end("now", 0)
        self.go(6)
        self.assertEqual(self.started(), ["now.1.json"])
        listed = run_queue.status(self.board, "p", now=T0 + timedelta(minutes=6), alive=lambda pid: pid in self.live, today=TODAY,
                                  denied=lambda pid: False)
        self.assertEqual([line.split(None, 3)[1:] for line in listed],
                         [["night", "gpu", "waits for 2026-12-29T23:00:00Z"], ["dep", "gpu", "waits for other to be done"],
                          ["now", "gpu", "done"], ["other", "gpu", "doing"]])
        self.go(60 * 11 + 1)
        self.assertEqual(self.started(), ["now.1.json", "night.1.json"])

    def test_a_run_gated_on_an_earlier_run_starts_when_that_run_is_done(self):
        self.save(run_item("a", 1), run_item("b", 2, gate="item:a"))
        self.go()
        self.end("a", 0)
        self.go(6)
        self.assertEqual(self.started(), ["a.1.json", "b.1.json"])


class StopAndResume(QueueCase):
    def test_a_stop_ends_the_run_at_its_safe_point_and_it_runs_again_in_its_place(self):
        self.save(run_item("a", 1), run_item("b", 2))
        self.go()
        run_queue.stop(self.board, "p")
        self.end("a", run_queue.STOP_EXIT)
        stopped_env = self.runs[0][1]["env"]
        self.assertEqual(Path(stopped_env[run_queue.STOP_VAR]).name, "stop-gpu")
        self.assertEqual((stopped_env[run_queue.RESUME_VAR], stopped_env[run_queue.ITEM_VAR]), ("0", "a"))
        self.assertEqual(self.go(6), [])
        self.assertEqual((self.told, self.items()["a"]["state"], self.started()), ([], "open", ["a.1.json"]))
        self.assertEqual(self.go(7), [])
        run_queue.resume(self.board, "p")
        self.assertIn("started a on gpu (pid 1001, resumed)", self.go(8)[0])
        self.assertEqual(self.started(), ["a.1.json", "a.2.json"])
        self.end("a", 0)
        self.assertEqual(self.runs[1][1]["env"][run_queue.RESUME_VAR], "1")
        self.go(15)
        self.assertEqual((self.items()["a"]["state"], self.started()[-1], len(self.told)), ("done", "b.1.json", 1))

    def test_a_run_that_exits_with_the_stop_code_without_a_stop_request_is_a_failure(self):
        self.save(run_item("a", 1))
        self.go()
        self.end("a", run_queue.STOP_EXIT)
        self.go(6)
        self.assertIn("a failed (exit 75)", self.told[0])

    def test_a_run_that_ends_by_itself_after_a_stop_request_is_still_a_success(self):
        self.save(run_item("a", 1))
        self.go()
        run_queue.stop(self.board, "p")
        self.end("a", 0)
        self.go(6)
        self.assertIn("a succeeded", self.told[0])


HEAD = "6d4ac2d" + "0" * 33
RIG = {"transport": "ssh", "address_env": "RIG_HOST", "os": "linux", "gpu_gb": 24, "roles": ["gpu"],
       "src": "$HOME/src/{project}", "lock": "$HOME/{project}-run.lock"}
DESK = {"transport": "local", "os": "windows", "gpu_gb": 16, "roles": ["gpu"]}


class OnAHost(QueueCase):
    """A run whose resource names a hosts.json host (ADR-0242 step 4)."""

    def setUp(self):
        super().setUp()
        self.places, self.held = self.dir / "hosts", []
        for patch in (mock.patch.object(run_queue_host, "folder", return_value=self.places),
                      mock.patch.object(run_queue, "_head", side_effect=lambda root: self.head)):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(self.reset)
        self.reset()

    def reset(self):
        """A fresh queue and fresh hosts for the next case: no runs, places, marks or probes."""
        for place in self.held:
            place.drop()
        shutil.rmtree(run_queue.runs_dir(self.board, "p"), ignore_errors=True)
        shutil.rmtree(self.places, ignore_errors=True)
        self.head, self.probed, self.answer, self.held, self.launched, self.live = HEAD, [], "", [], [], set()
        self.hosts({"rig": RIG, "desk": DESK})

    def hosts(self, data):
        (self.dir / "hosts.json").write_text(json.dumps({"hosts": data}) if isinstance(data, dict) else data, encoding="utf-8")

    def probe(self, host, environ):
        self.probed.append(host.name)
        return self.answer

    def go(self, minutes: float = 0.0, project: str = "p") -> list:
        return run_queue.pass_once(self.board, project, now=T0 + timedelta(minutes=minutes), alive=lambda pid: pid in self.live,
                                   launch=self.launch, today=TODAY, denied=lambda pid: False, probe=self.probe)

    def hold(self, name: str):
        self.places.mkdir(parents=True, exist_ok=True)
        place = host_place.place_lock(hosts.Host(name, "ssh"), self.places, str(self.dir), dict(os.environ))
        self.assertTrue(place.take_now(False, "q parity 1234567", lambda _: None))
        self.held.append(place)

    def test_the_pass_starts_a_run_on_its_host_only_when_the_host_admits_it_and_else_says_why_it_waits(self):
        wsl = {"transport": "wsl", "distro": "u", "os": "linux", "gpu_gb": 8, "roles": ["gpu"]}
        waits = "a waits: rig: "
        cases = [
            ("admitted", {}, lambda: None, "started a on rig at 6d4ac2d (pid 1001)", "running", True),
            ("unset", {}, lambda: os.environ.pop("RIG_HOST"), waits + "RIG_HOST is not set", "", False),
            ("drained", {}, lambda: hosts_state.drain("rig", self.places), waits + "drained", "", False),
            ("down", {}, lambda: hosts_state.mark_down("rig", self.places), waits + "down since", "", False),
            ("off", {}, lambda: self.hosts({"rig": {**RIG, "on": False}}), waits + "off", "", False),
            ("full", {}, lambda: self.hold("rig"), waits + "places 1/1 taken", "", False),
            ("no role", {}, lambda: self.hosts({"rig": {**RIG, "roles": ["build"]}}), waits + "has no gpu role", "", False),
            ("a wsl host", {}, lambda: self.hosts({"rig": wsl}), waits + "is a wsl host", "", False),
            ("windows", {}, lambda: self.hosts({"rig": {**RIG, "os": "windows"}}), waits + "runs windows", "", False),
            ("cwd out", {"cwd": "../x"}, lambda: None, waits + "takes a run.cwd inside the tree, not ../x", "", False),
            ("no answer", {}, lambda: setattr(self, "answer", "rig: did not answer"), waits + "did not answer", "next", True),
            ("no head", {}, lambda: setattr(self, "head", ""), "a not started: the head of", "next", True),
            ("bad file", {}, lambda: self.hosts("{"), "no run starts while hosts.json cannot be used: hosts.json is not JSON",
             "waits: hosts.json cannot be used", False),
        ]
        for name, run, arrange, line, state, probed in cases:
            with self.subTest(name), mock.patch.dict(os.environ, {"RIG_HOST": "me@rig"}):
                self.reset()
                self.save(run_item("a", 1, {"resource": "rig", **run}), run_item("b", 2, {"resource": "gpu"}))
                arrange()
                lines = self.go()
                self.assertIn(line, "\n".join(lines))
                self.assertEqual(self.started(), ["b.1.json", "a.1.json"] if name == "admitted" else
                                 [] if name == "bad file" else ["b.1.json"])
                self.assertEqual(self.probed, ["rig"] if probed else [])
                shown = run_queue.status(self.board, "p", now=T0, alive=lambda pid: pid in self.live, today=TODAY)[0]
                self.assertIn(state or line.removeprefix("a "), shown)
                if name == "admitted":
                    rec = run_queue.attempts(run_queue.runs_dir(self.board, "p"), "a")[0]
                    self.assertEqual((rec["head"], rec["root"], rec["host_cwd"], rec["resume"]),
                                     (HEAD, str(self.dir / "repo"), "", False))
                    self.assertEqual({k: rec["host"][k] for k in ("name", "src", "lock", "label")},
                                     {"name": "rig", "src": "$HOME/src/p", "lock": "$HOME/p-run.lock", "label": "p gpu 6d4ac2d"})
                    self.assertNotIn("me@rig", rec["path"].read_text(encoding="utf-8"))
                else:
                    self.assertEqual(self.items()["a"]["state"], "open")

    def test_a_run_on_a_local_host_holds_a_place_there_and_one_with_no_free_place_starts_again_not_resumed(self):
        self.save(run_item("a", 1, {"resource": "desk"}))
        self.assertIn("started a on desk (pid 1000)", self.go()[0])
        seen = []

        def fake(cmd, **kw):
            seen.append([r.what for r in hosts_state.runs(self.places)])
            return SimpleNamespace(returncode=0)
        self.hold("desk")
        att = run_queue.attempts(run_queue.runs_dir(self.board, "p"), "a")[-1]
        self.assertEqual(run_queue.execute(att["path"], run=fake), run_queue.STOP_EXIT)
        self.live.clear()
        end = run_queue.attempts(run_queue.runs_dir(self.board, "p"), "a")[-1]["end"]
        self.assertEqual((end["kind"], end["note"], seen), (run_queue.STOPPED, "not started: places 1/1 on desk taken", []))
        self.assertEqual(self.go(1), ["run-queue p: a waits: desk: places 1/1 taken"])
        self.assertEqual((self.items()["a"]["state"], self.told), ("open", []))
        self.held.pop().drop()
        self.assertEqual(self.go(2), ["run-queue p: started a on desk (pid 1001)"])
        att = run_queue.attempts(run_queue.runs_dir(self.board, "p"), "a")[-1]
        self.assertEqual(run_queue.execute(att["path"], run=fake), 0)
        self.assertEqual((seen, hosts_state.runs(self.places)), ([["p gpu 6d4ac2d"]], []))
        self.assertFalse(att["resume"])

    def test_a_run_on_an_ssh_host_is_sent_as_a_bundle_run_there_and_ended_by_what_the_host_did(self):
        git, ssh, relayed = [], [], []

        def run(argv, **kw):
            git.append(argv[3:])
            if argv[3:5] == ["bundle", "create"]:
                Path(argv[6]).write_bytes(b"BUNDLE")
            return SimpleNamespace(returncode=0, stderr="")

        class Proc:
            def __init__(self, code, polls):
                self.code, self.polls = code, polls

            def wait(self, timeout=None):
                if self.polls:
                    self.polls -= 1
                    raise subprocess.TimeoutExpired("ssh", timeout)
                return self.code

        sent = f"{run_queue_host.MARK}{HEAD} to /home/me/src/p\n"
        lock = run_queue_host.TREE_BUSY
        cases = [
            ("ran", sent, 0, 0, False, run_queue.SUCCEEDED, 0, None, False),
            ("failed", sent, 3, 0, False, run_queue.FAILED, 3, None, False),
            ("stopped", sent, run_queue.STOP_EXIT, 2, True, run_queue.STOPPED, run_queue.STOP_EXIT, None, False),
            ("lost", sent, 255, 0, False, run_queue.FAILED, 255, "rig went quiet over ssh in mid-run", True),
            ("tree held", "", lock, 0, False, run_queue.STOPPED, None, "not started: a run on rig holds $HOME/p-run.lock", False),
            ("no answer", "", 255, 0, False, run_queue.STOPPED, None, "not started: rig did not answer over ssh", True),
            ("send failed", "fatal: bad bundle\n", 97, 0, False, run_queue.FAILED, None, "the send to rig failed (exit 97)", False),
        ]
        for name, printed, code, polls, stop, kind, kept, note, down in cases:
            with self.subTest(name), mock.patch.dict(os.environ, {"RIG_HOST": "me@rig"}):
                self.reset()
                git.clear(), ssh.clear(), relayed.clear()
                self.save(run_item("a", 1, {"resource": "rig", "cwd": "train"}))
                self.go()
                if stop:
                    run_queue.stop(self.board, "p", "rig")
                att = run_queue.attempts(run_queue.runs_dir(self.board, "p"), "a")[-1]

                def popen(argv, stdin, code=code, polls=polls, log=att["log"], printed=printed):
                    ssh.append((argv, stdin.read()))
                    Path(log).write_text(printed, encoding="utf-8")
                    return Proc(code, polls)
                remote = functools.partial(run_queue_host.run_remote, run=run, popen=popen, say=lambda _: None,
                                           ssh_run=lambda argv, out, timeout: relayed.append(argv[-1]) or 0)
                run_queue.execute(att["path"], remote=remote)
                end = run_queue.attempts(run_queue.runs_dir(self.board, "p"), "a")[-1]["end"]
                self.assertEqual((end["kind"], end["exit"]), (kind, kept))
                if note:
                    self.assertIn(note, end["note"])
                else:
                    self.assertNotIn("note", end)
                self.assertEqual(hosts_state.down_since("rig", self.places) is not None, down)
                self.assertEqual((hosts_state.runs(self.places), list(Path(att["path"]).parent.glob("*.bundle"))), ([], []))
                self.assertEqual(relayed, ['touch "$(git -C "$HOME/src/p" rev-parse --absolute-git-dir)/llmorch-run-stop"']
                                 if stop else [])
                argv, given = ssh[0]
                ref = git[0][1]
                self.assertEqual((git, given), ([["update-ref", ref, HEAD], ["bundle", "create", "-q", git[1][3], ref],
                                                 ["update-ref", "-d", ref]], b"BUNDLE"))
                self.assertTrue(ref.startswith(run_queue_host.REF))
                self.assertEqual((argv[0], argv[-2], "-n" in argv, "BatchMode=yes" in argv), ("ssh", "me@rig", False, True))
                self.assertTrue(argv[-1].startswith(f'flock -n -E {lock} "$HOME/p-run.lock" sh -c '), argv[-1])
                self.assertTrue(argv[-1].endswith(f' run-queue "$HOME/src/p" {HEAD} {ref} train \'train a\' 0 a'), argv[-1])


@unittest.skipUnless(shutil.which("sh") and shutil.which("bash") and shutil.which("git"), "needs sh, bash and git")
class SendScript(unittest.TestCase):
    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, text: str) -> str:
        (self.repo / "train").mkdir(exist_ok=True)
        (self.repo / "train" / "data.txt").write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", text)
        return self.git("rev-parse", "HEAD")

    def send(self, head: str, resume: str) -> subprocess.CompletedProcess:
        target = self.dir / "send.bundle"
        ref = run_queue_host.bundle(str(self.repo), head, target)
        self.assertEqual(self.git("for-each-ref", run_queue_host.REF), "")
        cmd = 'cat data.txt; printf "%s %s %s" "$RUN_QUEUE_ITEM" "$RUN_QUEUE_RESUME" "$RUN_QUEUE_STOP_FILE" > seen; ' \
              'cat ckpt 2>/dev/null; echo kept > ckpt'
        with target.open("rb") as given:
            return subprocess.run([shutil.which("sh"), "-c", run_queue_host.SEND, "run-queue", str(self.src), head, ref,
                                   "train", cmd, resume, "a"], stdin=given, capture_output=True, text=True, timeout=120)

    def test_the_script_checks_out_the_sent_head_in_the_host_copy_and_runs_the_command_there(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.repo, self.src = self.dir / "repo", self.dir / "host" / "src"
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        for text, resume, out in (("one", "0", "one"), ("two", "1", "twokept")):
            head = self.commit(text)
            done = self.send(head, resume)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            lines = done.stdout.splitlines()
            self.assertTrue(lines[0].startswith(f"{run_queue_host.MARK}{head} to "), lines)
            self.assertEqual("".join(lines[1:]), out)
            item, seen_resume, stop = (self.src / "train" / "seen").read_text(encoding="utf-8").split(" ", 2)
            self.assertEqual((item, seen_resume, Path(stop).name, Path(stop).parent.name), ("a", resume, "llmorch-run-stop", ".git"))
            self.assertEqual(subprocess.run(["git", "-C", str(self.src), "rev-parse", "HEAD"], capture_output=True,
                                            text=True).stdout.strip(), head)


class Spec(unittest.TestCase):
    def test_a_run_is_checked_with_the_item(self):
        good = {"cmd": "python train.py", "resource": "gpu", "not_before": "2026-12-29T23:00:00Z", "cwd": "work"}
        cases = [("whole", good, []), ("cmd only", {"cmd": "x"}, []),
                 ("not an object", "x", ["run is "]), ("unknown key", {"cmd": "x", "at": 1}, ["run is "]),
                 ("no cmd", {"resource": "gpu"}, ["run.cmd"]), ("blank cmd", {"cmd": " "}, ["run.cmd"]),
                 ("bad resource", {"cmd": "x", "resource": "a b"}, ["run.resource"]),
                 ("bad time", {"cmd": "x", "not_before": "2026-12-29 23:00"}, ["run.not_before"]),
                 ("a day only", {"cmd": "x", "not_before": "2026-12-29"}, ["run.not_before"]),
                 ("bad cwd", {"cmd": "x", "cwd": ""}, ["run.cwd"])]
        for name, run, want in cases:
            with self.subTest(name):
                found = roadmap.run_problems(run)
                self.assertEqual(len(found), len(want), found)
                for part, text in zip(want, found):
                    self.assertIn(part, text)
        self.assertTrue(any("run.cmd" in p for p in roadmap.shape_problems([run_item("a", 1, {"cmd": ""})])))

    def test_a_lane_cannot_change_a_run(self):
        old, new = [run_item("a", 1)], [run_item("a", 1, {"cmd": "rm -rf x"})]
        self.assertTrue(any("run changed" in p for p in roadmap.drift_problems(new, old, "HEAD")))


if __name__ == "__main__":
    unittest.main()
