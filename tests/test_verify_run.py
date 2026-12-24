"""Tests of the executable verifier (ADR-0111): the verdict from runs only, the stages' order, and the headless worker's contract through a stand-in CLI; real git, no model."""

import clean_env  # noqa: F401  # isort: skip
import hashlib
import json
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

from agent_tools import affected  # noqa: E402
from tasks import projects, repro_runner, verify_run  # noqa: E402
from test_repro_runner import git  # noqa: E402

INSTRUCTIONS_SHA = "f179c2327dc4c12e"
PROBE_TEXT = "import unittest\n"
PROJ = projects.Project(name="demo", root=Path("repo"))
FAKE_CLI = """\
import json, os, sys, time
mode = sys.argv[1]
prompt = sys.stdin.read()
if mode == "slow":
    time.sleep(60)
if mode == "garbage":
    print("not json")
    sys.exit(2)
errors = {"error_result": (True, "error_max_turns"), "error_flag": (True, "success"),
          "error_subtype": (False, "error_during_execution")}
if mode in errors:
    os.makedirs("tests", exist_ok=True)
    with open("tests/test_verify_probe.py", "w", encoding="utf-8") as f:
        f.write("import unittest\\n")
    flag, subtype = errors[mode]
    print(json.dumps({"is_error": flag, "subtype": subtype, "result": "stopped"}))
    sys.exit(0)
if mode == "write":
    os.makedirs("tests", exist_ok=True)
    with open("tests/test_verify_probe.py", "w", encoding="utf-8") as f:
        f.write("import unittest\\n")
    with open("tasks.py", "w", encoding="utf-8") as f:
        f.write("changed\\n")
seen = {k: os.environ.get(k) for k in ("CLAUDECODE", "LLMORC_GH_TOKEN", "NO_PROXY", "HTTPS_PROXY")}
system = open(sys.argv[2], encoding="utf-8").read()
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "num_turns": 3,
                  "total_cost_usd": 0.42, "result": json.dumps({"seen": seen,
                  "system_starts": system[:16], "prompt_has_subject": "BEGIN DATA\\nfeat: x" in prompt})}))
"""


def passes(**kw):
    return {"status": repro_runner.PASSES, "exit": 0, "log_tail": "-" * 70 + "\r\nRan 1 test in 0.003s\r\n\r\nOK\r\n", **kw}


def fails(**kw):
    return {"status": repro_runner.FAILS, "exit": 1, "log_tail": "FAILED (failures=1)", **kw}


class Stub:
    """A runner whose results come per command, and a worker that records its calls."""

    def __init__(self, tests=None, probe=None, work=None):
        self.results = {"probe": probe or passes(), **(tests or {})}
        self.work = work if work is not None else {"probe": PROBE_TEXT, "cost_usd": 0.5, "result": "passed"}
        self.runs, self.worked = [], 0

    def runner(self, proj, rule, head, command, cwd="", files=None):
        self.runs.append((command, files))
        return self.results["probe" if command == verify_run.PROBE_COMMAND else command]

    def worker(self, proj, head, subject, diff):
        self.worked += 1
        return self.work

    def verify(self, commands=("t1",)):
        return verify_run.run(PROJ, "abc", "feat: x", "diff", runner=self.runner, worker=self.worker,
                              commands=lambda root, head: list(commands))


class VerdictTests(unittest.TestCase):

    def test_pass_needs_the_change_s_tests_then_the_probe_to_pass_in_a_fresh_tree(self):
        stub = Stub(tests={"t1": passes()})
        got = stub.verify()
        self.assertEqual((got["verdict"], got["infra"], got["cost_usd"]), (verify_run.PASS, [], 0.5))
        self.assertEqual(stub.runs, [("t1", None), (verify_run.PROBE_COMMAND, {verify_run.PROBE: PROBE_TEXT})])
        self.assertEqual(got["probe"], PROBE_TEXT)

    def test_every_other_outcome_is_fail_and_a_run_that_could_not_happen_is_infra(self):
        timeout = {"status": repro_runner.TIMEOUT, "exit": None, "log_tail": "", "reason": "over 600 seconds"}
        for name, stub, worked, infra in (
                ("a failing test ends the run before the worker", Stub(tests={"t1": fails()}), 0, 0),
                ("a test timeout", Stub(tests={"t1": timeout}), 0, 1),
                ("a failing probe", Stub(tests={"t1": passes()}, probe=fails()), 1, 0),
                ("a probe timeout", Stub(tests={"t1": passes()}, probe=timeout), 1, 1),
                ("no probe written, whatever the worker says",
                 Stub(tests={"t1": passes()}, work={"probe": "  ", "result": "it passed"}), 1, 1),
                ("a worker error with a probe left",
                 Stub(tests={"t1": passes()}, work={"probe": PROBE_TEXT, "error": "over 1200 seconds"}), 1, 1)):
            with self.subTest(name):
                got = stub.verify()
                self.assertEqual((got["verdict"], stub.worked, len(got["infra"])), (verify_run.FAIL, worked, infra),
                                 got)

    def test_a_probe_that_exits_0_without_testing_anything_is_fail(self):
        for name, tail in (("a skip", "Ran 1 test in 0.001s\n\nOK (skipped=1)\n"),
                           ("an expected failure", "Ran 1 test in 0.001s\n\nOK (expected failures=1)\n"),
                           ("both", "Ran 2 tests in 0.001s\n\nOK (skipped=1, expected failures=1)\n"),
                           ("no test", "Ran 0 tests in 0.000s\n\nOK\n"),
                           ("no summary read", "OK\n"), ("an empty log", ""),
                           ("a second summary printed after a skip",
                            "Ran 1 test in 0.001s\r\n\r\nOK (skipped=1)\r\nRan 1 test in 0.001s\r\n\r\nOK\r\n")):
            with self.subTest(name):
                got = Stub(tests={"t1": passes()}, probe=passes(log_tail=tail)).verify()
                self.assertEqual(got["verdict"], verify_run.FAIL, got)
        self.assertEqual(Stub(tests={"t1": passes(log_tail="Ran 3 tests in 1s\n\nOK (skipped=1)\n")}).verify()["verdict"],
                         verify_run.PASS)

    def test_a_probe_that_tests_something_is_pass_with_output_after_its_summary_or_a_skip(self):
        for name, tail in (("its stdout after OK", "Ran 1 test in 0.000s\r\n\r\nOK\r\nrefused: queue is unreadable\r\n"),
                           ("one of two skipped", "Ran 2 tests in 0.000s\r\n\r\nOK (skipped=1)\r\n")):
            with self.subTest(name):
                got = Stub(tests={"t1": passes()}, probe=passes(log_tail=tail)).verify()
                self.assertEqual(got["verdict"], verify_run.PASS, got)

    def test_a_change_with_no_named_tests_rests_on_the_probe(self):
        self.assertEqual(Stub().verify(commands=())["verdict"], verify_run.PASS)
        self.assertEqual(Stub(probe=fails()).verify(commands=())["verdict"], verify_run.FAIL)

    def test_a_raise_anywhere_is_a_fail_with_its_reason_never_a_raise(self):
        def boom(root, head):
            raise affected.AffectedError("bad range")
        got = verify_run.run(PROJ, "abc", "s", "d", runner=Stub().runner, worker=Stub().worker, commands=boom)
        self.assertEqual((got["verdict"], got["infra"]), (verify_run.FAIL, ["error: AffectedError: bad range"]))


class CommandTests(unittest.TestCase):

    def test_each_named_test_file_or_folder_runs_through_unittest_discover_on_the_rule(self):
        answer = mock.Mock(pytest=["tests/test_a.py", "tests_mcp/test_b.py", "tests_mcp"])
        with mock.patch.object(affected, "find", return_value=answer) as find:
            got = verify_run.test_commands(Path("repo"), "h")
        self.assertEqual(find.call_args.args, ("repo", "h^..h"))
        self.assertEqual(got, ["python -m unittest discover -s tests -p test_a.py",
                               "python -m unittest discover -s tests_mcp -p test_b.py",
                               "python -m unittest discover -s tests_mcp"])
        for command in [*got, verify_run.PROBE_COMMAND]:
            self.assertIsNotNone(repro_runner.refusal(verify_run.RULE, command)[0], command)

    def test_the_worker_instructions_are_pinned_to_their_version(self):
        self.assertEqual((verify_run.VERIFY_VERSION,
                          hashlib.sha256(verify_run.INSTRUCTIONS.encode("utf-8")).hexdigest()[:16]),
                         ("vr2", INSTRUCTIONS_SHA))


class CliWorkerTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        root = self.tmp / "proj"
        root.mkdir()
        (root / "tasks.py").write_text("base\n", encoding="utf-8")
        git(self.tmp, "init", "-q", "-b", "main", str(root))
        git(root, "add", ".")
        git(root, "commit", "-q", "-m", "base")
        self.head = git(root, "rev-parse", "HEAD")
        self.root = root
        (self.tmp / "cli.py").write_text(FAKE_CLI, encoding="utf-8")
        self.proj = projects.Project(name="demo", root=root, worktrees=self.tmp / "wts")

    def work(self, mode, **kw):
        command = (sys.executable, str(self.tmp / "cli.py"), mode, "{system_file}")
        with mock.patch.dict("os.environ", {"CLAUDECODE": "1", "LLMORC_GH_TOKEN": "t"}):
            return verify_run.cli_worker(self.proj, self.head, "feat: x", "+a\n", command=command,
                                         pass_hosts="api.example", **kw)

    def trees(self):
        return git(self.root, "worktree", "list", "--porcelain").count("worktree ")

    def test_the_cli_runs_at_the_head_with_the_instructions_and_no_secrets_and_only_the_probe_is_kept(self):
        got = self.work("write")
        said = json.loads(got["result"])
        self.assertEqual((got["probe"], got["cost_usd"], got["turns"], "error" in got),
                         (PROBE_TEXT, 0.42, 3, False))
        self.assertEqual(said["seen"], {"CLAUDECODE": None, "LLMORC_GH_TOKEN": None, "NO_PROXY": repro_runner.LOOPBACK + ",api.example",
                                        "HTTPS_PROXY": repro_runner.NO_NETWORK["HTTPS_PROXY"]})
        self.assertEqual((said["system_starts"], said["prompt_has_subject"]), (verify_run.INSTRUCTIONS[:16], True))
        self.assertEqual(self.trees(), 1)
        self.assertEqual((self.root / "tasks.py").read_text(encoding="utf-8"), "base\n")

    def test_no_probe_a_timeout_output_that_is_not_json_and_no_command_set_are_errors(self):
        with mock.patch.object(verify_run.config, "VERIFY_COMMAND", []):
            unset = verify_run.cli_worker(self.proj, self.head, "feat: x", "+a\n")
        self.assertEqual((unset["probe"], unset["error"]), (None, "no worker command: LLMORCH_VERIFY_COMMAND is unset"))
        quiet = self.work("quiet")
        self.assertEqual((quiet["probe"], quiet.get("error")), (None, None))
        for mode, kw, start in (("slow", {"timeout_s": 1}, "over 1 seconds"),
                                ("garbage", {}, "exit 2, output is not JSON")):
            with self.subTest(mode):
                got = self.work(mode, **kw)
                self.assertTrue(got["error"].startswith(start), got)
                self.assertIsNone(got["probe"])
        for mode, start in (("error_result", "cli error_max_turns"), ("error_flag", "cli success"),
                            ("error_subtype", "cli error_during_execution")):
            with self.subTest(mode):
                got = self.work(mode)
                self.assertTrue(got["error"].startswith(start), got)
                self.assertEqual(got["probe"], PROBE_TEXT)
        self.assertEqual(self.trees(), 1)


class WorkerGuardTests(unittest.TestCase):

    def test_the_worker_s_python_resolves_only_the_pass_hosts_and_their_subdomains(self):
        code = ("import socket\n"
                "for host in ('api.example', 'x.api.example', 'example.com'):\n"
                "    try:\n"
                "        socket.getaddrinfo(host, 443)\n"
                "        print(host, 'resolved')\n"
                "    except PermissionError:\n"
                "        print(host, 'guard')\n"
                "    except OSError:\n"
                "        print(host, 'lookup failed')\n")
        out = subprocess.run([sys.executable, "-c", code], env=verify_run.worker_env("api.example"),
                             capture_output=True, text=True, timeout=60).stdout.splitlines()
        self.assertEqual([line.rsplit(" ", 1)[-1] != "guard" for line in out], [True, True, False], out)


class RunnerFilesTests(unittest.TestCase):

    def test_files_are_written_inside_the_tree_and_a_path_outside_it_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp)
            repro_runner.place(tree, {"tests/test_p.py": "a\nb\n"})
            self.assertEqual((tree / "tests" / "test_p.py").read_bytes(), b"a\nb\n")
            for bad in ("../x.py", "/x.py", "C:/x.py", "a\\b.py", ""):
                with self.subTest(bad), self.assertRaises(projects.ProjectError):
                    repro_runner.place(tree, {bad: "x"})


if __name__ == "__main__":
    unittest.main()
