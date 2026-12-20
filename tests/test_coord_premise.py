import clean_env  # noqa: F401  # isort: skip
import os
import subprocess
import unittest

from plugin.hooks import premise_loop
from tasks.projects import ProjectError, load_project
from tests.coord_support import CoordCase, run_hook

RUN_FAIL = ("run: exit 1 after 3.0 s: python -m unittest discover -s tests\nlog: /tmp/run_1.log (4 KB)\n"
            "unittest run: 120 tests, 3.1 s, FAILED (failures=1)\nFAIL test_alpha (tests.test_a.A.test_alpha)\n"
            "  tests/test_a.py:12: AssertionError: 1 != 2\n")
TURN_FAIL = "sha=abc\ntree=def\ndirty=0\nmode=split\nstatus=fail\nrc=1\nstep=python -m unittest rc=1\n"
TURN_OK = "sha=abc\ntree=def\ndirty=0\nmode=split\nstatus=ok\nrc=0\nstep=python -m unittest rc=0\n"


class PremiseCase(CoordCase):

    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.home = self.tmp / "home"
        self.git("init", "-q", "-b", "feat/x")
        self.git("config", "user.email", "a@b.c")
        self.git("config", "user.name", "n")
        (self.repo / "a.py").write_text("x = 1\n", encoding="utf-8")
        self.git("add", "a.py")
        self.git("commit", "-q", "-m", "first")
        self.stamp = 0
        self.uses = 0

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)

    def hook(self, data, **kw):
        base = {"tool_name": "Bash", "cwd": str(self.repo)}
        return run_hook(premise_loop, self.argv(), {**base, **data}, home=self.home, **kw)

    def ran(self, output=RUN_FAIL, failure=False):
        self.uses += 1
        key = "error" if failure else "tool_response"
        body = ("Exit code 1\n" + output) if failure else {"stdout": output}
        return self.hook({"tool_input": {"command": "python -m agent_tools run -- python -m unittest"},
                          key: body, "tool_use_id": f"u{self.uses}"})

    def turned(self, text=TURN_FAIL):
        result = self.repo.parent / "turn.result"
        result.write_text(text, encoding="utf-8")
        self.stamp += 10_000_000
        os.utime(result, ns=(self.stamp, self.stamp))
        return self.hook({"tool_input": {"command": f"python -m agent_tools turn --result {result}"}})

    def edit(self, text):
        (self.repo / "a.py").write_text(text, encoding="utf-8")


class PremiseLoopTests(PremiseCase):

    def test_a_check_failing_three_times_prints_one_block_and_not_before(self):
        self.configure()
        codes = [self.ran()[::2] for _ in range(3)]
        self.assertEqual([c[0] for c in codes], [0, 0, 2])
        self.assertEqual(codes[0][1], "")
        block = codes[2][1]
        for part in ("test the premise", "python -m unittest discover -s tests", "failed 3 times on feat/x",
                     "FAIL test_alpha", "nothing changed", "Stop retrying"):
            self.assertIn(part, block)
        self.assertLessEqual(len(block.encode("utf-8")), 1000)

    def test_it_reads_a_failed_call_the_same_as_a_finished_one(self):
        self.configure()
        results = [self.ran(failure=i % 2 == 0) for i in range(3)]
        self.assertEqual([r[0] for r in results], [0, 0, 2])

    def test_the_block_names_what_changed_between_tries(self):
        self.configure()
        self.ran()
        self.edit("x = 2\n")
        self.ran()
        (self.repo / "b.py").write_text("y = 1\n", encoding="utf-8")
        _, _, block = self.ran()
        self.assertIn("1>2 changed a.py", block)
        self.assertIn("2>3 changed b.py", block)

    def test_a_pass_between_failures_starts_the_count_again(self):
        self.configure()
        self.ran()
        self.ran()
        self.ran(output="run: exit 0 after 1.0 s: python -m unittest discover -s tests\nlog: /tmp/x.log (1 KB)\n")
        self.assertEqual(self.ran()[0], 0)
        self.assertEqual(self.ran()[0], 0)
        self.assertEqual(self.ran()[0], 2)

    def test_a_different_failure_of_the_same_command_is_progress_not_a_loop(self):
        self.configure()
        for name in ("alpha", "beta", "gamma", "delta"):
            code = self.ran(output=RUN_FAIL.replace("alpha", name))[0]
            self.assertEqual(code, 0, name)

    def test_the_block_comes_again_at_each_multiple_and_only_then(self):
        self.configure()
        self.assertEqual([self.ran()[0] for _ in range(7)], [0, 0, 2, 0, 0, 2, 0])

    def test_the_count_comes_from_the_project_config(self):
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "premise_after": 2})
        self.assertEqual([self.ran()[0] for _ in range(4)], [0, 2, 0, 2])

    def test_a_turn_result_file_counts_by_its_failing_step_and_a_stale_file_once(self):
        self.configure()
        self.assertEqual([self.turned()[0] for _ in range(2)], [0, 0])
        code, _, block = self.turned()
        self.assertEqual(code, 2)
        self.assertIn("turn split", block)
        self.assertIn("python -m unittest rc=1", block)
        self.assertEqual(self.turned(TURN_OK)[0], 0)
        self.assertEqual([self.turned()[0] for _ in range(2)], [0, 0])

    def test_the_same_result_file_read_again_is_not_a_new_failure(self):
        self.configure()
        self.turned()
        command = {"tool_input": {"command": f"python -m agent_tools turn --result {self.repo.parent / 'turn.result'}"}}
        for _ in range(5):
            self.assertEqual(self.hook(command)[0], 0)

    def test_the_same_call_seen_twice_counts_once(self):
        self.configure()
        data = {"tool_input": {"command": "x"}, "tool_response": {"stdout": RUN_FAIL}, "tool_use_id": "same"}
        for _ in range(5):
            self.assertEqual(self.hook(data)[0], 0)

    def test_ci_lines_for_a_branch_count_until_a_green_one(self):
        self.configure()
        red = "CI {n} feat/x@0123456789ab: red: build, step compile\n"
        self.assertEqual([self.hook({"tool_input": {"command": "cat inbox"}, "tool_response": red.format(n=n)})[0]
                          for n in (1, 2, 3)], [0, 0, 2])
        green = "CI 4 feat/x@0123456789ab: green\n"
        self.assertEqual(self.hook({"tool_input": {"command": "cat inbox"}, "tool_response": green})[0], 0)
        self.assertEqual(self.hook({"tool_input": {"command": "cat inbox"}, "tool_response": red.format(n=5)})[0], 0)

    def test_each_branch_keeps_its_own_count(self):
        self.configure()
        self.ran()
        self.ran()
        self.git("checkout", "-q", "-b", "feat/y")
        self.assertEqual(self.ran()[0], 0)
        self.git("checkout", "-q", "feat/x")
        self.assertEqual(self.ran()[0], 2)

    def test_a_long_history_and_long_lines_still_fit_the_byte_budget(self):
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "premise_after": 4})
        long = RUN_FAIL.replace("AssertionError: 1 != 2", "AssertionError: " + "x" * 400)
        for i in range(4):
            for n in range(5):
                (self.repo / f"{'d' * 60}_{i}_{n}.py").write_text("y\n", encoding="utf-8")
            code, _, block = self.ran(output=long.replace("FAIL test_alpha", "FAIL test_alpha " + "y" * 300))
        self.assertEqual(code, 2)
        self.assertLessEqual(len(block.encode("utf-8")), 1000)
        self.assertIn("Stop retrying", block)

    def test_a_branch_name_of_any_length_still_fits_the_byte_budget(self):
        entry = {"at": 0.0, "head": "a" * 40, "files": {}, "line": "FAIL " + "t" * 300}
        tries = [{**entry, "files": {"d" * 60 + str(i): "x"}} for i in range(4)]
        text = premise_loop.block(str(self.repo), "feat/" + "b" * 400, "run " + "c" * 300, 12, tries)
        self.assertLessEqual(len(text.encode("utf-8")), 1000)
        self.assertIn("Stop retrying", text)

    def test_a_commit_between_tries_is_named_by_the_files_it_changed(self):
        self.configure()
        self.ran()
        self.edit("x = 3\n")
        self.git("commit", "-q", "-am", "second")
        self.ran()
        _, _, block = self.ran()
        self.assertIn("1>2 changed a.py", block)

    def test_output_that_a_file_read_shows_is_not_a_check(self):
        self.configure()
        for _ in range(4):
            data = {"tool_name": "Read", "tool_response": {"stdout": RUN_FAIL}, "tool_input": {"command": "x"}}
            self.assertEqual(self.hook(data)[0], 0)

    def test_a_call_that_is_not_a_check_stays_quiet(self):
        self.configure()
        for data in ({"tool_name": "Edit", "tool_input": {"file_path": "a.py"}},
                     {"tool_input": {"command": "ls"}, "tool_response": {"stdout": "a.py\n"}},
                     {"tool_input": "ls"}, {"tool_input": {"command": ["ls"]}, "tool_response": None},
                     {"tool_input": {"command": "python -m agent_tools turn --result /nowhere/x"}}, {}):
            with self.subTest(data):
                self.assertEqual(self.hook(data), (0, "", ""))
        self.assertFalse(self.home.exists())

    def test_a_project_without_a_block_never_blocks_a_call(self):
        self.configure(None)
        code, out, err = self.ran()
        self.assertEqual((code, out), (0, ""))
        self.assertIn("no coordination block", err)

    def test_a_call_that_is_no_check_never_reads_the_project_file(self):
        self.projects.write_text("{", encoding="utf-8")
        for data in ({"tool_input": {"command": "ls"}, "tool_response": {"stdout": "a.py\n"}}, {"tool_input": {"command": "ls"}}):
            self.assertEqual(self.hook(data), (0, "", ""))
        self.assertIn("cannot read", self.ran()[2])


class PremiseConfigTests(CoordCase):

    def test_premise_after_takes_a_whole_number_of_two_or_more(self):
        for value, ok in ((2, True), (3, True), (10, True), (1, False), (0, False), (True, False), ("3", False), (2.5, False)):
            with self.subTest(value):
                self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "premise_after": value})
                if ok:
                    self.assertEqual(load_project("demo", self.projects).coordination.premise_after, value)
                else:
                    with self.assertRaisesRegex(ProjectError, "premise_after takes a whole number, 2 or more"):
                        load_project("demo", self.projects)

    def test_the_default_is_three(self):
        self.configure()
        self.assertEqual(load_project("demo", self.projects).coordination.premise_after, 3)


if __name__ == "__main__":
    unittest.main()
