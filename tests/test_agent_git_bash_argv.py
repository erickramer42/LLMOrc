"""A lanes.json argv whose first word is bare bash runs as Git Bash on Windows, in every place agent_tools spawns one."""

import clean_env  # noqa: F401  # isort: skip
import os
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from agent_tools import mutants, mutate_changed, precheck, preland, proc_tree, turn  # noqa: E402

GB = "C:/Program Files/Git/bin/bash.exe"
WHERE = {"main": "E:/main", "tree": "E:/tree", "tmp": "E:/tmp"}
SYNC = ["bash", "{main}/scripts/linux.sh", "sync"]
EXPANDED = [turn.expand(w, WHERE) for w in SYNC]


def spawned(call, *args):
    seen = []

    def run(argv, *args, **kw):
        seen.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")

    with mock.patch.object(subprocess, "run", run), mock.patch.object(proc_tree, "run", run):
        call(*args)
    return seen[0]


def popened(call):
    seen = []

    def popen(argv, cwd, env):
        seen.append(list(argv))
        raise OSError("stop")

    call(popen)
    return seen[0]


class GitBashArgvTests(unittest.TestCase):
    def spawners(self):
        cfg = SimpleNamespace(sync=SYNC)
        return {
            "mutate sync": lambda argv: mutate_changed._sync(cfg, ".", WHERE, {}),
            "run_process": lambda argv: precheck.run_process(argv, "."),
            "preland step": lambda argv: preland.run_step(argv, ".", {}, 5),
        }

    def test_each_spawn_point_runs_a_bare_bash_argv_as_git_bash_on_windows_and_as_bash_elsewhere(self):
        for name, spawn in self.spawners().items():
            for platform, first in (("win32", GB), ("linux", "bash")):
                with self.subTest(name, platform=platform):
                    resolved = mock.patch.object(mutants, "git_bash", return_value=GB) if platform == "win32" \
                        else mock.patch.object(sys, "platform", "linux")
                    with resolved:
                        argv = spawned(spawn, EXPANDED)
                    self.assertEqual(argv, [first, *EXPANDED[1:]])

    def test_the_turn_command_runs_a_bare_bash_argv_as_git_bash_on_windows_and_as_bash_elsewhere(self):
        for platform, first in (("win32", GB), ("linux", "bash")):
            with self.subTest(platform):
                resolved = mock.patch.object(mutants, "git_bash", return_value=GB) if platform == "win32" \
                    else mock.patch.object(sys, "platform", "linux")
                with resolved, mock.patch("builtins.print"):
                    argv = popened(lambda popen: turn.execute(mock.Mock(), EXPANDED, ".", {}, turn.Run("run"), popen))
                self.assertEqual(argv, [first, *EXPANDED[1:]])

    def test_only_a_bare_bash_first_word_is_replaced(self):
        with mock.patch.object(mutants, "git_bash", return_value=GB):
            for argv in (["/usr/bin/bash", "x"], ["wsl.exe", "-e", "bash", "-lc"], ["python", "bash"], []):
                self.assertEqual(mutants.with_git_bash(argv), argv)

    def test_a_missing_git_bash_refuses_with_its_message_and_starts_nothing(self):
        refusal = mutants.PlanError("Git Bash not found: install Git for Windows")
        with mock.patch.object(mutants, "git_bash", side_effect=refusal), \
                mock.patch.object(subprocess, "run", side_effect=AssertionError("started")):
            self.assertEqual(precheck.run_process(SYNC, "."), (127, str(refusal)))
            self.assertEqual(preland.run_step(SYNC, ".", {}, 5), (127, str(refusal)))
            with self.assertRaises(mutate_changed.MutateError) as ctx:
                mutate_changed._sync(SimpleNamespace(sync=SYNC), ".", WHERE, {})
            self.assertIn("Git Bash not found: install Git for Windows", str(ctx.exception))
            run = turn.Run("run")
            with mock.patch("builtins.print") as said:
                self.assertEqual(turn.execute(mock.Mock(), SYNC, ".", {}, run, popen=mock.Mock()), 127)
            self.assertIn("Git Bash not found", str(said.call_args))


if __name__ == "__main__":
    unittest.main()
