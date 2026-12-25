"""Tests of the GPU quiet-window guard and the unload of a live run's models (ADR-0088); no model, no network, a temp tree and a fake process list."""

import clean_env  # noqa: F401  # isort: skip
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import requests  # noqa: E402

from eval_harness import raw_call  # noqa: E402
from llmorch import agent_client, gpu_guard, gpu_run  # noqa: E402
from support import FakeResp, NoSleep  # noqa: E402

SPEC = {"night": ["23:00", "04:00"], "quiet_seconds": 120, "max_run_minutes": 30,
        "wait_minutes": 60, "poll_seconds": 10, "lock": "{temp}/verify-turn/verify.lock",
        "queues": ["{temp}/verify-turn/verify.build", "{temp}/verify-turn/verify.queue"],
        "processes": ["cl.exe", "Ninja.exe", "cmake.exe"]}


def at(hour, minute=0):
    return datetime(2026, 12, 13, hour, minute)


class Clock:
    """A clock that sleep advances; samples are taken as the clock reads."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class GuardTree(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        spec = dict(SPEC, lock=str(self.root / "verify.lock"),
                    queues=[str(self.root / "verify.build"), str(self.root / "verify.queue")])
        self.guard = gpu_guard.parse(spec)
        for folder in self.guard.queues:
            folder.mkdir()
        self.procs = []
        self.addCleanup(gpu_guard.reset)

    def busy(self):
        return gpu_guard.busy(self.guard, lambda: list(self.procs))


class QuietTests(GuardTree):
    def test_night_is_a_window_that_may_cross_midnight(self):
        for hour, minute, night in [(22, 59, False), (23, 0, True), (2, 30, True),
                                    (3, 59, True), (4, 0, False), (12, 0, False)]:
            with self.subTest(hour=hour, minute=minute):
                self.assertEqual(gpu_guard.is_night(self.guard, at(hour, minute)), night)
        self.assertFalse(gpu_guard.is_night(gpu_guard.parse({}), at(2)))

    def test_what_makes_the_gpu_busy(self):
        self.assertIsNone(self.busy())
        cases = [("lock", lambda: (self.root / "verify.lock").write_text("1")),
                 ("build", lambda: (self.root / "verify.build" / "job").write_text("1")),
                 ("queue", lambda: (self.root / "verify.queue" / "job").write_text("1")),
                 ("process", lambda: self.procs.extend(["python.exe", "NINJA.EXE"]))]
        for name, make in cases:
            with self.subTest(name=name):
                make()
                self.assertIsNotNone(self.busy())
                for path in self.root.rglob("*"):
                    if path.is_file():
                        path.unlink()
                self.procs.clear()
                self.assertIsNone(self.busy())

    def test_the_wait_needs_an_unbroken_quiet_streak(self):
        clock = Clock()
        samples = iter(["lock", None, None, "lock"] + [None] * 30)
        with mock.patch.object(gpu_guard, "busy", side_effect=lambda *a: next(samples)):
            gpu_guard.wait_quiet(self.guard, True, clock, clock.sleep)
        self.assertEqual(clock.now, 40 + 120)

    def test_an_impatient_wait_stops_at_the_first_busy_sample_a_patient_one_at_its_limit(self):
        (self.root / "verify.lock").write_text("1")
        clock = Clock()
        with self.assertRaises(gpu_guard.NotQuiet):
            gpu_guard.wait_quiet(self.guard, False, clock, clock.sleep)
        self.assertEqual(clock.now, 0)
        with self.assertRaises(gpu_guard.NotQuiet):
            gpu_guard.wait_quiet(self.guard, True, clock, clock.sleep)
        self.assertEqual(clock.now, 3600)

    def test_the_window_closes_at_the_run_limit_or_when_a_build_is_queued(self):
        self.assertIsNone(gpu_guard.window_check(self.guard, 0, 1799))
        self.assertIn("30 minute limit", gpu_guard.window_check(self.guard, 0, 1800))
        (self.root / "verify.queue" / "job").write_text("1")
        self.assertIn("queued", gpu_guard.window_check(self.guard, 0, 1))

    def test_the_watcher_closes_the_window_when_a_build_gains_an_entry(self):
        guard = gpu_guard.parse(dict(SPEC, poll_seconds=0.01, lock=None,
                                     queues=[str(self.root / "verify.build")]))
        stop = threading.Event()
        thread = gpu_guard.watch(guard, stop)
        self.assertIsNone(gpu_guard.closed())
        (self.root / "verify.build" / "job").write_text("1")
        thread.join(5)
        stop.set()
        self.assertIn("queued", gpu_guard.closed())

    def test_a_closed_window_fails_a_call_closed_without_a_request(self):
        gpu_guard.close("a build was queued")
        with mock.patch.object(agent_client.requests, "post") as post:
            out = agent_client.call_agent("m", "sys", "t", 0.7, provider="ollama")
        post.assert_not_called()
        self.assertEqual(out["verdict"], "PARSE_FAILURE")
        self.assertIn("GPU window closed", out["failure_reason"])
        with mock.patch.object(raw_call.requests, "post") as post:
            self.assertEqual(raw_call.review("m", "sys", "code")[1], "parse")
            self.assertIn("GPU window closed", raw_call.chat("m", "s", "u", False)[1]["error"])
        post.assert_not_called()

    def test_a_profile_block_loads_and_a_missing_one_means_no_guard(self):
        with mock.patch.dict(os.environ, {gpu_guard.ENV_OFF: ""}):
            self.assertIsNotNone(gpu_guard.load())
            self.assertIsNone(gpu_guard.load(Path(__file__).resolve().parent.parent
                                             / "profiles" / "toy"))
        with mock.patch.dict(os.environ, {gpu_guard.ENV_OFF: "off"}):
            self.assertIsNone(gpu_guard.load())
        with self.assertRaises(ValueError):
            gpu_guard.parse({"night": ["late"]})


class UnloadTests(NoSleep):
    def setUp(self):
        super().setUp()
        agent_client.USED_OLLAMA_MODELS.clear()
        raw_call.USED.clear()
        self.addCleanup(agent_client.USED_OLLAMA_MODELS.clear)
        self.addCleanup(raw_call.USED.clear)

    def test_each_used_model_gets_its_own_keep_alive_0_request_and_a_failure_is_not_raised(self):
        with mock.patch.object(agent_client.requests, "post",
                               side_effect=[FakeResp({"verdict": "approve"})] * 2) as post:
            agent_client.call_agent("laguna", "sys", "t", 0.7, provider="ollama")
            agent_client.call_agent("gemma", "sys", "t", 0.7, provider="ollama")
        with mock.patch.object(agent_client.requests, "post",
                               side_effect=[FakeResp({}), requests.exceptions.ConnectionError()]
                               ) as post:
            out = agent_client.unload_models()
        self.assertEqual([c.kwargs["json"] for c in post.call_args_list],
                         [{"model": m, "messages": [], "keep_alive": 0} for m in ("gemma", "laguna")])
        self.assertEqual([(o["model"], o["unloaded"]) for o in out],
                         [("gemma", True), ("laguna", False)])
        with mock.patch.object(agent_client.requests, "post") as post:
            self.assertEqual(agent_client.unload_models(), [])
        post.assert_not_called()

    def test_a_model_called_outside_the_provider_is_not_unloaded(self):
        with mock.patch.object(agent_client.requests, "post",
                               side_effect=requests.exceptions.ConnectionError()):
            agent_client.call_agent("remote", "sys", "t", 0.7, provider="openai")
        self.assertEqual(agent_client.USED_OLLAMA_MODELS, set())

    def test_the_raw_calls_unload_what_they_used(self):
        with mock.patch.object(raw_call.requests, "post",
                               side_effect=[FakeResp({"verdict": "approve"}), FakeResp({})]):
            raw_call.review("probe-model", "sys", "code")
        with mock.patch.object(raw_call.requests, "post") as post:
            raw_call.unload()
        self.assertEqual(post.call_args.kwargs["json"],
                         {"model": "probe-model", "messages": [], "keep_alive": 0})


class LiveRunTests(GuardTree):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {gpu_guard.ENV_OFF: ""})
        env.start()
        self.addCleanup(env.stop)
        self.unload = mock.patch.object(agent_client, "unload_models")
        self.raw = mock.patch.object(raw_call, "unload")
        self.mock_unload, self.mock_raw = self.unload.start(), self.raw.start()
        self.addCleanup(self.unload.stop)
        self.addCleanup(self.raw.stop)
        load = mock.patch.object(gpu_guard, "load", return_value=self.guard)
        load.start()
        self.addCleanup(load.stop)

    def quiet(self):
        return mock.patch.object(gpu_guard, "wait_quiet")

    def test_by_day_it_waits_for_quiet_and_unloads_when_the_run_ends(self):
        with self.quiet() as wait:
            with gpu_run.live_run(now=lambda: at(12)):
                self.mock_unload.assert_not_called()
        wait.assert_called_once_with(self.guard, True)
        self.mock_unload.assert_called_once_with()
        self.mock_raw.assert_called_once_with()

    def test_by_night_it_does_not_wait_and_still_unloads(self):
        with self.quiet() as wait:
            with gpu_run.live_run(now=lambda: at(2)):
                pass
        wait.assert_not_called()
        self.mock_unload.assert_called_once_with()

    def test_a_failing_run_unloads_too(self):
        with self.quiet(), self.assertRaises(KeyError):
            with gpu_run.live_run(now=lambda: at(12)):
                raise KeyError("run failed")
        self.mock_unload.assert_called_once_with()
        self.mock_raw.assert_called_once_with()

    def test_a_busy_gpu_ends_the_command_or_raises_and_nothing_starts(self):
        (self.root / "verify.lock").write_text("1")
        with self.assertRaises(SystemExit) as raised, \
                gpu_run.live_run(patient=False, now=lambda: at(12)):
            self.fail("the run started")
        self.assertIn("GPU not quiet", str(raised.exception))
        with self.assertRaises(gpu_guard.NotQuiet), \
                gpu_run.live_run(patient=False, quiet_exit=False, now=lambda: at(12)):
            self.fail("the run started")
        self.mock_unload.assert_not_called()

    def test_a_queued_build_closes_the_window_while_the_run_goes_on(self):
        self.guard = gpu_guard.parse(dict(SPEC, poll_seconds=0.01, quiet_seconds=0, lock=None,
                                          queues=[str(self.root / "verify.build")], processes=[]))
        with mock.patch.object(gpu_guard, "load", return_value=self.guard):
            with gpu_run.live_run(now=lambda: at(12)):
                (self.root / "verify.build" / "job").write_text("1")
                for _ in range(500):
                    if gpu_guard.closed():
                        break
                    threading.Event().wait(0.01)
                self.assertIn("queued", gpu_guard.closed())
        self.assertIsNone(gpu_guard.closed())
        self.mock_unload.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
