"""Tests of the repro runner (ADR-0105): the allowlist, the throwaway worktree, the five statuses, the environment and the GPU rule for builds; real git and real child processes, no model."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from llmorch import gpu_guard  # noqa: E402
from tasks import projects, repro_runner  # noqa: E402
from tasks.projects import ProjectError, ReproRule  # noqa: E402

SCRIPTS = {
    "ok.py": "print('fine')\n",
    "bad.py": "import sys\nprint('broken: count went past 10')\nsys.exit(3)\n",
    "slow.py": "import time\ntime.sleep(60)\n",
    "loud.py": "print('x' * 10000 + 'END')\n",
    "env.py": ("import json, os\n"
               "keys = ['GH_TOKEN', 'LLMORCH_X', 'LLMORC_GH_TOKEN', 'PYTHONPATH', 'HTTP_PROXY', "
               "'CUDA_VISIBLE_DEVICES', 'KEPT']\n"
               "print(json.dumps({k: os.environ.get(k) for k in keys}))\n"),
    "where.py": "import os\nprint(os.getcwd())\n",
    "guard.py": ("import json, socket\n"
                 "def attempt(f):\n"
                 "    try:\n"
                 "        f()\n"
                 "        return 'reached'\n"
                 "    except PermissionError as exc:\n"
                 "        return 'guard' if 'guard' in str(exc) else repr(exc)\n"
                 "    except OSError as exc:\n"
                 "        return repr(exc)\n"
                 "udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
                 "print(json.dumps({\n"
                 "    'connect': attempt(lambda: socket.create_connection(('192.0.2.1', 9), timeout=2)),\n"
                 "    'resolve': attempt(lambda: socket.getaddrinfo('example.com', 443)),\n"
                 "    'udp': attempt(lambda: udp.sendto(b'x', ('192.0.2.1', 53)))}))\n"),
    "loop.py": ("import http.server, socketserver, threading, urllib.request\n"
                "class Server(http.server.HTTPServer):\n"
                "    def server_bind(self):\n"
                "        socketserver.TCPServer.server_bind(self)\n"
                "        self.server_name, self.server_port = self.server_address[0], self.server_address[1]\n"
                "srv = Server(('127.0.0.1', 0), http.server.SimpleHTTPRequestHandler)\n"
                "threading.Thread(target=srv.serve_forever, daemon=True).start()\n"
                "print(urllib.request.urlopen(f'http://127.0.0.1:{srv.server_port}/', timeout=10).status)\n"),
    "sub/inner.py": "import os\nprint(os.path.basename(os.getcwd()))\n",
    "argv.py": "import sys\nprint('ARGS', *sys.argv[1:])\n",
    "make.py": "open('built.txt', 'w').write('x')\n",
    "check.py": "import os, sys\nsys.exit(0 if os.path.exists('built.txt') else 1)\n",
    "sibling.py": ("import sys\n"
                   "print('1/2 Test #1: Suite.Named ........   Passed    0.01 sec')\n"
                   "print('2/2 Test #2: Suite.Named2 .......***Failed    0.02 sec')\n"
                   "print('The following tests FAILED:')\n"
                   "print('\\t  2 - Suite.Named2 (Failed)')\n"
                   "sys.exit(8)\n"),
    "none.py": "print('No tests were found!!!')\n",
    "word.py": ("import sys\n"
                "word = sys.argv[2]\n"
                "print('1/1 Test #1: Suite.Named ......' + ('' if word == 'Passed' else '***') + word + '   0.10 sec')\n"
                "sys.exit(0 if word == 'Passed' else 8)\n"),
}
RULE = ReproRule(allow=(("python",),), build=(("python", "ok.py"),), timeout_s=30)


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "core.autocrlf=false", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


@contextlib.contextmanager
def quiet(**_):
    yield None


@contextlib.contextmanager
def busy(**_):
    raise gpu_guard.NotQuiet("running: cl.exe")
    yield None


class RunnerCase(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        root = self.tmp / "proj"
        for name, text in SCRIPTS.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding="utf-8")
        git(self.tmp, "init", "-q", "-b", "main", str(root))
        git(root, "add", ".")
        git(root, "commit", "-q", "-m", "base")
        self.head = git(root, "rev-parse", "HEAD")
        self.root = root
        (self.tmp / "projects.json").write_text(json.dumps({"projects": {"demo": {
            "root": str(root), "worktrees": "../wts"}}}), encoding="utf-8")
        self.proj = projects.load_project("demo", self.tmp / "projects.json")

    def run_it(self, command, cwd="", rule=RULE, **kw):
        return repro_runner.run(self.proj, rule, self.head, command, cwd, guarded=quiet, **kw)

    def trees(self):
        return git(self.root, "worktree", "list", "--porcelain").count("worktree ")


class RefusalTests(unittest.TestCase):

    def test_only_one_line_commands_that_start_with_an_allowed_prefix_run_and_inside_the_repository(self):
        rule = ReproRule(allow=(("python", "-m", "unittest"), ("make", "check")))
        for name, command, cwd, ok in (
                ("a prefix", "python -m unittest tests.test_a", "", True),
                ("the whole prefix", "make check", "core", True),
                ("quoted arguments", "python -m unittest -k 'a or b'", "", True),
                ("another program", "rm -rf x", "", False),
                ("a shorter command", "python -m", "", False),
                ("a longer program name", "python3 -m unittest", "", False),
                ("a chained command", "make check && make install", "", False),
                ("a pipe", "make check | tee x", "", False),
                ("a redirect", "make check > out", "", False),
                ("a substitution", "make check $(id)", "", False),
                ("a backtick", "make check `id`", "", False),
                ("a second line", "make check\nmake install", "", False),
                ("an unbalanced quote", "make check 'x", "", False),
                ("nothing", "", "", False),
                ("an absolute cwd", "make check", "/etc", False),
                ("a drive cwd", "make check", "C:/x", False),
                ("a parent cwd", "make check", "../x", False),
                ("a parent inside cwd", "make check", "a/../../x", False),
                ("a backslash cwd", "make check", "a\\b", False)):
            with self.subTest(name):
                argv, why = repro_runner.refusal(rule, command, cwd)
                self.assertEqual(argv is not None, ok, why)
                self.assertEqual(why is None, ok)

    def test_the_rule_reads_prefixes_from_projects_json_and_refuses_a_malformed_one(self):
        good = projects._repro_rule({"allow": ["python -m unittest"], "build": ["cmake --build"],
                                     "timeout_s": 5}, "x")
        self.assertEqual((good.allow, good.build, good.timeout_s, good.per_head),
                         ((("python", "-m", "unittest"),), (("cmake", "--build"),), 5, 5))
        self.assertIsNone(projects._repro_rule(None, "x"))
        for name, entry in (("no allow", {}), ("empty allow", {"allow": []}),
                            ("an empty prefix", {"allow": [" "]}), ("an unbalanced prefix", {"allow": ["a 'b"]}),
                            ("not a list", {"allow": "make"}), ("an unknown key", {"allow": ["a"], "shell": 1}),
                            ("zero", {"allow": ["a"], "timeout_s": 0}), ("a bool", {"allow": ["a"], "pass_s": True}),
                            ("too long a timeout", {"allow": ["a"], "timeout_s": 99999}),
                            ("not an object", ["a"])):
            with self.subTest(name), self.assertRaises(ProjectError):
                projects._repro_rule(entry, "x")


class StatusTests(RunnerCase):

    def test_each_outcome_has_its_status_and_leaves_no_worktree_behind(self):
        for name, command, cwd, status, code in (
                ("exit 0", "python ok.py", "", repro_runner.PASSES, 0),
                ("exit 3", "python bad.py", "", repro_runner.FAILS, 3),
                ("not allowed", "python -c x; ls", "", repro_runner.REFUSED, None),
                ("no such program", "python ok.py", "nope", repro_runner.ERROR, None)):
            with self.subTest(name):
                got = self.run_it(command, cwd)
                self.assertEqual((got["status"], got["exit"]), (status, code), got)
                self.assertEqual(self.trees(), 1)
        failing = self.run_it("python bad.py")
        self.assertIn("broken: count went past 10", failing["log_tail"])
        self.assertEqual((failing["head"], failing["network"] in ("netns", "env"), failing["build"]),
                         (self.head, True, False))
        self.assertGreaterEqual(failing["wall_s"], 0)

    def test_a_command_over_its_timeout_is_killed_and_reported(self):
        got = self.run_it("python slow.py", timeout_s=1)
        self.assertEqual((got["status"], got["exit"]), (repro_runner.TIMEOUT, None), got)
        self.assertLess(got["wall_s"], 30)
        self.assertEqual(self.trees(), 1)

    def test_the_rule_s_timeout_applies_when_none_is_given(self):
        with mock.patch.object(repro_runner, "_execute", return_value={"status": "passes"}) as ex:
            self.run_it("python ok.py", rule=RULE._replace(timeout_s=7))
        self.assertEqual(ex.call_args.args[-1], 7)

    def test_the_log_keeps_only_its_tail(self):
        got = self.run_it("python loud.py")
        self.assertEqual(len(got["log_tail"]), repro_runner.LOG_TAIL_CHARS)
        self.assertTrue(got["log_tail"].rstrip().endswith("END"))

    def test_the_command_runs_in_a_worktree_at_the_head_and_in_the_named_folder(self):
        tree = Path(self.run_it("python where.py")["log_tail"].strip())
        self.assertEqual(tree.parent.resolve(), (self.tmp / "wts").resolve())
        self.assertTrue(tree.name.startswith(f"board-repro-{self.head[:12]}-"), tree.name)
        self.assertEqual(self.run_it("python inner.py", "sub")["log_tail"].strip(), "sub")

    def test_a_head_that_is_no_commit_is_an_error_and_a_failure_inside_the_runner_never_raises(self):
        got = repro_runner.run(self.proj, RULE, "zzzz", "python ok.py", guarded=quiet)
        self.assertEqual(got["status"], repro_runner.ERROR)
        with mock.patch.object(repro_runner, "_throwaway", side_effect=RuntimeError("boom")):
            got = self.run_it("python ok.py")
        self.assertEqual((got["status"], got["reason"]), (repro_runner.ERROR, "RuntimeError: boom"))

    def test_a_project_with_no_worktrees_folder_is_an_error_not_a_checkout_of_its_own_tree(self):
        (self.tmp / "projects.json").write_text(json.dumps({"projects": {"demo": {
            "root": str(self.root)}}}), encoding="utf-8")
        proj = projects.load_project("demo", self.tmp / "projects.json")
        got = repro_runner.run(proj, RULE, self.head, "python ok.py", guarded=quiet)
        self.assertEqual(got["status"], repro_runner.ERROR)
        self.assertIn("worktrees", got["reason"])


class EnvironmentTests(RunnerCase):

    def test_the_command_sees_no_secret_no_python_path_no_network_route_and_no_gpu(self):
        env = {"GH_TOKEN": "t", "LLMORCH_X": "1", "LLMORC_GH_TOKEN": "t", "PYTHONPATH": "/elsewhere",
               "HTTP_PROXY": "http://example.invalid:3128", "CUDA_VISIBLE_DEVICES": "0", "KEPT": "yes"}
        with mock.patch.dict(os.environ, env):
            seen = json.loads(self.run_it("python env.py")["log_tail"])
        self.assertEqual(seen, {"GH_TOKEN": None, "LLMORCH_X": None, "LLMORC_GH_TOKEN": None,
                                "PYTHONPATH": str(repro_runner.NET_GUARD), "HTTP_PROXY": "http://127.0.0.1:9",
                                "CUDA_VISIBLE_DEVICES": "-1", "KEPT": "yes"})

    def test_python_s_sockets_reach_no_address_and_resolve_no_name_beyond_loopback(self):
        got = self.run_it("python guard.py")
        self.assertEqual(json.loads(got["log_tail"]), {"connect": "guard", "resolve": "guard", "udp": "guard"}, got)

    def test_a_test_s_own_loopback_server_is_reached_past_the_dead_proxy(self):
        got = self.run_it("python loop.py")
        self.assertEqual(got["status"], repro_runner.PASSES, got)
        self.assertEqual(got["log_tail"].split()[-1], "200", got)


class BuildTests(RunnerCase):

    def test_a_build_command_runs_in_the_guard_and_is_refused_for_a_retry_when_the_gpu_is_busy(self):
        with mock.patch.object(repro_runner.gpu_run, "live_run", side_effect=quiet) as guard:
            got = repro_runner.run(self.proj, RULE, self.head, "python ok.py")
            self.assertEqual((got["status"], got["build"], guard.call_count), ("passes", True, 1))
            guard.reset_mock()
            self.assertEqual(repro_runner.run(self.proj, RULE, self.head, "python bad.py")["status"],
                             "fails")
            self.assertEqual(guard.call_count, 0)
        before = self.trees()
        got = repro_runner.run(self.proj, RULE, self.head, "python ok.py", guarded=busy)
        self.assertEqual((got["status"], got["retry"]), (repro_runner.REFUSED, True))
        self.assertIn("GPU not quiet: running: cl.exe", got["reason"])
        self.assertEqual(self.trees(), before)

    def test_a_build_takes_the_machine_build_slot_before_the_gpu_guard_and_a_plain_run_does_not(self):
        events = []

        class Slot:
            @contextlib.contextmanager
            def held(self, priority, command, say=print):
                events.append("slot")
                yield self
                events.append("slot dropped")

        @contextlib.contextmanager
        def guard():
            events.append("guard")
            yield None

        with mock.patch.object(repro_runner.turn, "project_build_lock", return_value=Slot()):
            self.assertEqual(repro_runner.run(self.proj, RULE, self.head, "python ok.py", guarded=guard)["status"],
                             "passes")
            self.assertEqual(events, ["slot", "guard", "slot dropped"])
            events.clear()
            repro_runner.run(self.proj, RULE, self.head, "python bad.py", guarded=guard)
            self.assertEqual(events, [])
            repro_runner.run_steps(self.proj, RULE, self.head, ["python ok.py", "python bad.py"], guarded=guard)
            self.assertEqual(events, ["slot", "guard", "slot dropped"])

    def test_run_steps_takes_the_default_guard_when_none_is_given(self):
        with mock.patch.object(repro_runner.gpu_run, "live_run", side_effect=quiet) as guard:
            got = repro_runner.run_steps(self.proj, RULE, self.head, ["python ok.py"])
        self.assertEqual((got["status"], guard.call_count), (repro_runner.PASSES, 1))

    def test_the_default_guard_never_waits(self):
        with mock.patch.object(repro_runner.gpu_run, "live_run", side_effect=quiet) as guard:
            with repro_runner._guarded():
                pass
        self.assertEqual(guard.call_args.kwargs, {"patient": False, "quiet_exit": False})


class HostTests(RunnerCase):

    def test_a_program_runs_by_the_rules_path_and_a_matching_command_gets_the_rules_arguments(self):
        mapped = ReproRule(allow=(("tool", "ok.py"),), programs=(("tool", sys.executable),), timeout_s=30)
        got = self.run_it("tool ok.py", rule=mapped)
        self.assertEqual((got["status"], got["log_tail"].strip()), (repro_runner.PASSES, "fine"), got)
        self.assertEqual(self.run_it("tool ok.py", rule=mapped._replace(programs=()))["status"], repro_runner.ERROR)
        added = ReproRule(allow=(("python",),), args=((("python", "argv.py"), ("-D{root}/x", "last")),), timeout_s=30)
        root = self.proj.root.resolve().as_posix()
        self.assertEqual(self.run_it("python argv.py one", rule=added)["log_tail"].strip(),
                         f"ARGS one -D{root}/x last")
        self.assertEqual(self.run_it("python argv.py", rule=added._replace(args=()))["log_tail"].strip(), "ARGS")
        other = added._replace(args=((("python", "nomatch.py"), ("-Dnever",)),))
        self.assertEqual(self.run_it("python argv.py one", rule=other)["log_tail"].strip(), "ARGS one")
        self.assertEqual(self.run_it("python ok.py", rule=added)["log_tail"].strip(), "fine")

    def test_the_rule_reads_programs_and_added_arguments_from_projects_json_and_refuses_a_malformed_one(self):
        good = projects._repro_rule({"allow": ["a"], "programs": {"bash": "C:/Git/bin/bash.exe"},
                                     "args": [{"after": "cmake -B", "add": ["-DX={root}/y"]}]}, "x")
        self.assertEqual((good.programs, good.args),
                         ((("bash", "C:/Git/bin/bash.exe"),), ((("cmake", "-B"), ("-DX={root}/y",)),)))
        for name, entry in (("programs as a list", {"programs": ["bash"]}), ("an empty path", {"programs": {"a": ""}}),
                            ("args as an object", {"args": {"after": "a", "add": ["b"]}}),
                            ("an entry with no add", {"args": [{"after": "a"}]}),
                            ("an extra key", {"args": [{"after": "a", "add": ["b"], "x": 1}]}),
                            ("an empty add item", {"args": [{"after": "a", "add": [" "]}]})):
            with self.subTest(name), self.assertRaises(ProjectError):
                projects._repro_rule({"allow": ["a"], **entry}, "x")


class StepsTests(RunnerCase):

    def steps(self, commands, **kw):
        return repro_runner.run_steps(self.proj, RULE, self.head, commands, guarded=quiet, **kw)

    def test_the_commands_share_one_worktree_stop_at_the_first_that_does_not_pass_and_leave_none_behind(self):
        got = self.steps(["python make.py", "python check.py"])
        self.assertEqual((got["status"], [s["status"] for s in got["steps"]]), (repro_runner.PASSES, ["passes", "passes"]), got)
        self.assertEqual(self.trees(), 1)
        got = self.steps(["python bad.py", "python make.py"])
        self.assertEqual((got["status"], len(got["steps"]), got["steps"][0]["exit"]), (repro_runner.FAILS, 1, 3))
        self.assertEqual(self.steps(["python check.py"])["status"], repro_runner.FAILS)

    def test_a_command_the_rule_refuses_refuses_them_all_before_a_worktree_is_made(self):
        for name, commands in (("one off the list", ["python ok.py", "rm -rf x"]), ("shell syntax", ["python ok.py; ls"]),
                               ("none", [])):
            with self.subTest(name):
                got = self.steps(commands)
                self.assertEqual((got["status"], got["steps"]), (repro_runner.REFUSED, []), got)
                self.assertEqual(self.trees(), 1)

    def test_a_build_step_needs_the_quiet_gpu_before_any_step_runs(self):
        got = repro_runner.run_steps(self.proj, RULE, self.head, ["python bad.py", "python ok.py"], guarded=busy)
        self.assertEqual((got["status"], got["retry"], got["steps"]), (repro_runner.REFUSED, True, []))

    def test_a_ctest_step_counts_only_the_named_cases_own_result(self):
        for name, command, case, status in (
                ("a sibling fails and the named case passes", "python sibling.py ctest", "Suite.Named", repro_runner.PASSES),
                ("the failing case is the named one", "python sibling.py ctest", "Suite.Named2", repro_runner.FAILS),
                ("the named case is not in the output", "python sibling.py ctest", "Suite.Other", repro_runner.ERROR),
                ("no test ran and the exit is 0", "python none.py ctest", "Suite.Named", repro_runner.ERROR)):
            with self.subTest(name):
                got = self.steps([command], case=case)
                self.assertEqual(got["status"], status, got)
        for word, status in (("Passed", repro_runner.PASSES), ("Failed", repro_runner.FAILS),
                             ("Exception: SegFault", repro_runner.FAILS), ("Timeout", repro_runner.TIMEOUT),
                             ("Not Run", repro_runner.ERROR), ("Disabled", repro_runner.ERROR),
                             ("Something New", repro_runner.ERROR)):
            with self.subTest(word):
                got = self.steps([f"python word.py ctest '{word}'"], case="Suite.Named")
                self.assertEqual(got["status"], status, got)
                if status != repro_runner.PASSES and status != repro_runner.FAILS:
                    self.assertIn(word, got["steps"][0]["reason"])
        plain = self.steps(["python sibling.py ctest"])
        self.assertEqual(plain["status"], repro_runner.FAILS)
        self.assertEqual(self.steps(["python sibling.py"], case="Suite.Named")["status"], repro_runner.FAILS)


class FreshFileTests(unittest.TestCase):
    """place(fresh=True), as a reader's test is written: only a new file inside the tree, never over the head's own."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tree, self.away = Path(tmp.name) / "tree", Path(tmp.name) / "away"
        (self.tree / "src").mkdir(parents=True)
        self.away.mkdir()
        (self.tree / "src" / "a.py").write_text("HEAD\n", encoding="utf-8")

    def test_a_file_the_head_has_is_refused_fresh_and_replaced_otherwise(self):
        with self.assertRaisesRegex(ProjectError, "in the tree at the head"):
            repro_runner.place(self.tree, {"src/a.py": "MINE\n"}, fresh=True)
        self.assertEqual((self.tree / "src" / "a.py").read_text(encoding="utf-8"), "HEAD\n")
        repro_runner.place(self.tree, {"tests/new/t.py": "NEW\n"}, fresh=True)
        self.assertEqual((self.tree / "tests" / "new" / "t.py").read_text(encoding="utf-8"), "NEW\n")
        repro_runner.place(self.tree, {"src/a.py": "MINE\n"})
        self.assertEqual((self.tree / "src" / "a.py").read_text(encoding="utf-8"), "MINE\n")

    def test_a_folder_that_leads_outside_the_tree_is_refused_before_anything_is_made(self):
        try:
            os.symlink(self.away, self.tree / "out", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("this machine makes no symbolic link")
        with self.assertRaisesRegex(ProjectError, "resolves outside the tree"):
            repro_runner.place(self.tree, {"out/sub/t.py": "X\n"}, fresh=True)
        self.assertEqual(list(self.away.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
