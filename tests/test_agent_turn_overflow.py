"""A verify run the laptop takes over ssh while this machine's free memory is under the floor (ADR-0168)."""

import clean_env  # noqa: F401  # isort: skip
import base64
import json
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import build_lock, test_lock, turn, turn_overflow, turn_route  # noqa: E402
from tests.test_agent_build_lock import _Proj  # noqa: E402
from tests.test_agent_build_slots import SlotCase  # noqa: E402
from tests.test_agent_lanes import LANES, ProjectCase  # noqa: E402
from tests.test_agent_turn import LIVE  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
OVERFLOW = {"host_env": "LAP", "src_env": "LAP_SRC", "args": ["--changed"], "never_paths": ["app/**", "third_party/**"],
            "run": "BUILD_CORE=ON bash verify.sh --changed", "env": {"JOBS": "{jobs}", "_CL_": "-MP{jobs}"}}
QUEUES = {"verify": {"build": ["b"], "test": ["t"], "overflow": OVERFLOW}}
ENV = {"LAP": "u@laptop", "LAP_SRC": "C:/src/havne"}


def havne_overflow() -> dict:
    data = json.loads((REPO / "profiles" / "havne" / "lanes.json").read_text(encoding="utf-8"))
    return data["turn"]["queues"]["verify"]["overflow"]


class Config(unittest.TestCase):
    def test_the_havne_profile_overflows_one_job_of_core_only_work_and_names_no_machine(self):
        cfg = turn_overflow.parse(havne_overflow(), "verify")
        self.assertEqual((cfg.host_env, cfg.src_env, cfg.args, cfg.jobs), ("HAVNE_LAPTOP_HOST", "HAVNE_LAPTOP_SRC", ["--changed"], 1))
        self.assertEqual(cfg.never_paths, ["app/**", "third_party/**"])
        script = turn_overflow.remote_script(cfg, "C:/src/havne", "refs/x")
        self.assertIn("export _CL_=-MP1;", script)
        self.assertIn("HAVNE_BUILD_CORE_ONLY=ON bash scripts/verify.sh --changed", script)

    def test_each_bad_overflow_section_is_refused_naming_its_key(self):
        cases = [
            ("not an object", ["x"], "is an object with"),
            ("a missing key", {k: v for k, v in OVERFLOW.items() if k != "run"}, "lacks run"),
            ("an unknown key", {**OVERFLOW, "mutate": True}, "has mutate"),
            ("a host written in the file", {**OVERFLOW, "host_env": "me@box"}, "host_env is the name of the variable"),
            ("a path written in the file", {**OVERFLOW, "src_env": "C:/src"}, "src_env is the name of the variable"),
            ("no argument", {**OVERFLOW, "args": []}, "args is a non-empty list"),
            ("no never path", {**OVERFLOW, "never_paths": []}, "never_paths is a non-empty list"),
            ("sudo", {**OVERFLOW, "run": "sudo make"}, "runs sudo"),
            ("an env key that is no variable", {**OVERFLOW, "env": {"a b": "1"}}, "env is an object of strings"),
            ("no jobs", {**OVERFLOW, "jobs": 0}, "jobs is a whole number"),
            ("a long connect bound", {**OVERFLOW, "connect_timeout_s": 61}, "from 1 to 60"),
            ("a flag for a timeout", {**OVERFLOW, "timeout_s": True}, "timeout_s is a whole number"),
            ("a lock name with a dash", {**OVERFLOW, "slot": "my-laptop"}, "slot is a lock name"),
        ]
        for label, section, says in cases:
            with self.subTest(label):
                with self.assertRaises(turn.TurnError) as got:
                    turn_overflow.parse(section, "verify")
                self.assertIn(says, str(got.exception))

    def test_the_remote_command_is_plain_text_a_default_shell_passes_on_and_decodes_to_the_script(self):
        cfg = turn_overflow.parse(OVERFLOW, "verify")
        script = turn_overflow.remote_script(cfg, "C:/src/havne", "refs/llmorch/overflow-job")
        command = turn_overflow.remote_command(script)
        self.assertRegex(command, r'^bash -lc "echo [A-Za-z0-9+/=]+ \| base64 -d \| bash"$')
        self.assertEqual(base64.b64decode(re.search(r"echo (\S+)", command).group(1)).decode("utf-8"), script)
        self.assertEqual(script, 'cd "C:/src/havne" && git checkout -q -f --detach refs/llmorch/overflow-job && '
                                 'git clean -fdq && export JOBS=1; export _CL_=-MP1; ( BUILD_CORE=ON bash verify.sh --changed )')


class Overflowed(SlotCase, ProjectCase):
    def setUp(self):
        ProjectCase.setUp(self)
        self.root = self.dir / "state-dir"
        self.root.mkdir()
        self.said, self.ran, self.ssh, self.held = [], [], [], []
        self.write_lanes(LANES | {"turn": {"queues": QUEUES, "min_free_gb": 7}, "status": {"verify_dir": str(self.root)}})
        self.proj = _Proj(self.dir)

    def serve(self, free=3.0, extra=("--changed", ), env=None, mode="split", files=("core/a.cpp",), status=(0, ""),
              probe=0, push=0, build=0, log="", hold=False):
        _, plan = turn.load(self.proj, None)
        slot = self.slot(plan.rule, "/w/job", floor=7.0, free_gb=lambda: free)
        q = test_lock.Queue(self.root, "verify", slot.q.me, is_alive=slot.q.is_alive, sleep=slot.q.sleep, table=lambda: None)
        if hold:
            slot.q.held = self.root / "build.lock"

        def run_process(argv, cwd, env):
            self.ran.append(argv)
            return status if argv[3] == "status" else (push, "out\nlast line")

        def run(argv, out=None, timeout=None):
            command = argv[-1]
            self.ssh.append((command, timeout))
            if command == "true":
                return probe
            self.held.append(sorted(p.name for p in self.root.glob("*.lock")))
            out.write(log.encode("utf-8"))
            return build

        with mock.patch("agent_tools.turn_overflow.turn.main_tree", return_value="/w/main"), \
                mock.patch("agent_tools.turn_overflow.tempfile.gettempdir", return_value=str(self.dir)):
            got = turn_overflow.serve(self.proj, q, plan, mode, list(extra), "/w/job", "dispatch/x", ENV if env is None else env,
                                      slot, self.said.append, run_process, lambda top, base: files if files is None else list(files), run)
        return got, slot

    def test_a_run_goes_to_the_laptop_with_one_job_while_memory_is_low_and_the_laptops_place_is_held_meanwhile(self):
        run, slot = self.serve()
        self.assertEqual((run.mode, run.rc, run.steps), ("split", 0, ["on the laptop: --changed"]))
        self.assertEqual(self.ran[0][3:], ["status", "--porcelain"])
        self.assertEqual(self.ran[1][3:], ["push", "--force", "ssh://u@laptop/C:/src/havne", "HEAD:refs/llmorch/overflow-job"])
        self.assertEqual([c for c, _ in self.ssh][0], "true")
        script = base64.b64decode(re.search(r"echo (\S+)", self.ssh[1][0]).group(1)).decode("utf-8")
        self.assertIn('cd "C:/src/havne" && git checkout -q -f --detach refs/llmorch/overflow-job', script)
        self.assertIn("export _CL_=-MP1;", script)
        self.assertEqual(self.held, [["build-laptop.lock"]])
        self.assertEqual((slot.q.held, sorted(p.name for p in self.root.glob("*.lock"))), (None, []))
        self.assertIn("3.0 GB free, 7 needed: this run goes to the laptop, one job, core only", self.said[0])
        self.assertRegex(self.said[-1], r"^turn: passed on the laptop: --changed; log ")

    def test_a_failed_laptop_run_fails_the_turn_with_the_log_tail_and_is_not_run_again_here(self):
        run, _ = self.serve(build=1, log="compiling\nFAILED: core/a.o\n")
        self.assertEqual(run.rc, 1)
        self.assertIn("turn: the laptop run failed, exit 1", self.said[-1])
        self.assertIn("FAILED: core/a.o", self.said[-1])

    def test_a_laptop_that_goes_quiet_during_the_run_sends_it_back_to_this_machine(self):
        run, _ = self.serve(build=255)
        self.assertIsNone(run)
        self.assertIn("went quiet over ssh during the run, so it is run here", self.said[-1])

    def test_each_case_the_laptop_may_not_take_stays_here_with_the_reason_and_runs_nothing_on_it(self):
        cases = [
            ("memory at the floor", {"free": 9.0}, ""),
            ("an app file", {"files": ["core/a.cpp", "app/qml/Main.qml"]}, "app/qml/Main.qml is built here only"),
            ("a third party file", {"files": ["third_party/x/y.c"]}, "third_party/x/y.c is built here only"),
            ("no merge base", {"files": None}, "no merge base with origin/main"),
            ("an uncommitted file", {"status": (0, " M core/a.cpp\n")}, "uncommitted or untracked files"),
            ("an unreadable status", {"status": (128, "")}, "git status failed"),
            ("a laptop that is off", {"probe": 255}, "so it is taken as off"),
            ("a failed copy", {"push": 1}, "the copy to u@laptop failed"),
        ]
        for label, kwargs, says in cases:
            with self.subTest(label):
                self.said.clear(), self.ran.clear(), self.ssh.clear(), self.held.clear()
                run, slot = self.serve(**kwargs)
                self.assertIsNone(run)
                self.assertEqual(self.held, [])
                self.assertEqual(sorted(p.name for p in self.root.glob("*.lock")), [])
                if says:
                    self.assertTrue(self.said[-1].startswith("turn: this run stays on the build lock: "))
                    self.assertIn(says, self.said[-1])
                else:
                    self.assertEqual((self.said, self.ran, self.ssh), ([], [], []))

    def test_the_stop_writes_switch_keeps_the_copy_off_the_laptop_and_the_run_here(self):
        stopped = turn_overflow.stop_writes.WritesStopped("overflow copy to the laptop refused: on")
        with mock.patch("agent_tools.turn_overflow.stop_writes.check", side_effect=stopped):
            run, _ = self.serve()
        self.assertIsNone(run)
        self.assertEqual([argv[3] for argv in self.ran], ["status"])
        self.assertIn("overflow copy to the laptop refused: on", self.said[-1])

    def test_a_laptop_with_a_run_already_on_it_is_not_waited_for(self):
        self.place(name="build-laptop.lock", winpid=LIVE)
        run, _ = self.serve()
        self.assertIsNone(run)
        self.assertIn("the laptop is busy with another run (3.0 GB free, 7 needed here)", self.said[-1])
        self.assertEqual(self.ssh, [])

    def test_only_a_split_run_with_exactly_the_overflows_arguments_and_both_variables_set_is_served(self):
        for label, kwargs in (("a build only run", {"mode": "build-only"}), ("a whole run", {"mode": "whole"}),
                              ("a mutation run's argument", {"extra": ["--mutate"]}), ("more arguments", {"extra": ["--changed", "-v"]}),
                              ("no host", {"env": {"LAP_SRC": "C:/src/havne"}}), ("no copy", {"env": {"LAP": "u@laptop"}}),
                              ("a nested run", {"hold": True})):
            with self.subTest(label):
                run, _ = self.serve(**kwargs)
                self.assertIsNone(run)
                self.assertEqual((self.said, self.ran, self.ssh), ([], [], []))

    def test_a_copy_path_with_a_quote_or_a_variable_stays_here(self):
        run, _ = self.serve(env={**ENV, "LAP_SRC": 'C:/x" && rm -rf /'})
        self.assertIsNone(run)
        self.assertIn("LAP_SRC is no plain absolute path", self.said[-1])

    def test_a_queue_without_an_overflow_section_is_never_served_and_memory_low_reads_the_floor(self):
        _, plan = turn.load(self.proj, None)
        plan.overflow = None
        slot = self.slot(plan.rule, "/w/job", floor=7.0, free_gb=lambda: 1.0)
        self.assertIsNone(turn_overflow.serve(self.proj, None, plan, "split", ["--changed"], "/w/job", "b", ENV, slot))
        self.assertEqual(slot.memory_low(), "1.0 GB free, 7 needed")
        self.assertEqual(self.slot(plan.rule, "/w/job", floor=0.0, free_gb=lambda: 1.0).memory_low(), "")
        self.assertEqual(self.slot(plan.rule, "/w/job", floor=7.0, free_gb=lambda: None).memory_low(), "")
        self.assertEqual(self.slot(plan.rule, "/w/job", floor=7.0, free_gb=lambda: 7.0).memory_low(), "")


class Composed(unittest.TestCase):
    def test_the_turn_command_asks_the_host_then_the_laptop_then_the_route(self):
        for label, host, overflow, route, answer in (("the host serves", "hosted", "never", "never", "hosted"),
                                                     ("the laptop serves", None, "ran", "never", "ran"),
                                                     ("the route serves", None, None, "routed", "routed")):
            with self.subTest(label), \
                    mock.patch("agent_tools.turn_route.turn_host.serve", return_value=host) as hosted, \
                    mock.patch("agent_tools.turn_route.turn_overflow.serve", return_value=overflow) as first, \
                    mock.patch("agent_tools.turn_route.serve", return_value=route) as second, \
                    mock.patch("agent_tools.turn_route.turn.command", side_effect=lambda a, p, serve: serve(1, 2)) as command:
                self.assertEqual(turn_route.command("args", "proj"), answer)
                self.assertEqual((command.call_count, hosted.call_count, first.call_count, second.call_count),
                                 (1, 1, 0 if host else 1, 0 if host or overflow else 1))
                hosted.assert_called_once_with(1, 2)

    def test_the_default_slot_has_no_memory_floor_so_a_plain_run_never_overflows(self):
        self.assertEqual(build_lock.BuildLock(mock.Mock(), 0.0, {}, free_gb=lambda: 0.1).memory_low(), "")


if __name__ == "__main__":
    unittest.main()
