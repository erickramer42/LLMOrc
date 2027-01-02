"""precheck's clang-tidy on a hosts.json host: placement, the send, the host's database and the fallback (ADR-0242 step 6)."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import shlex
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import cli_precheck, host_place, hosts_state, precheck, precheck_hook, precheck_tidy_host  # noqa: E402
from tasks import run_queue_host  # noqa: E402
from tests.test_agent_precheck import BASE, HEAD, FakeRun, Repo  # noqa: E402

ROOT = "/srv/demo"
TIDY = {"transport": "ssh", "os": "linux", "roles": ["tidy"], "src": "$HOME/src/{project}",
        "lock": "$HOME/{project}-tidy.lock"}
REGISTRY = {"hosts": {"desk": {"transport": "local", "os": "windows", "roles": ["tidy"]},
                      "win1": {**TIDY, "address_env": "WIN1_HOST", "os": "windows"},
                      "linux1": {**TIDY, "address_env": "LINUX1_HOST"},
                      "linux2": {**TIDY, "address_env": "LINUX2_HOST"}}}
ENV = {"LINUX1_HOST": "u@linux1", "LINUX2_HOST": "u@linux2", "WIN1_HOST": "u@win1"}
ENTRIES = [{"directory": f"{ROOT}/build-tidy", "file": f"{ROOT}/core/src/a.cpp"},
           {"directory": f"{ROOT}/build-tidy", "file": "../app/c.cpp"}, {"file": "/elsewhere/x.cpp"}, "not an entry"]
SENT = f"{ROOT}\nbuild-tidy\n{json.dumps(ENTRIES)}"
WARNING = f"{ROOT}/core/src/a.cpp:3:1: warning: bad [bugprone-x]"


class FakeSsh:
    """ssh: `true` answers the probe, a call with stdin the send, the rest clang-tidy on the host; each from a table by
    host, with every call kept."""

    def __init__(self, probe=None, sent=None, version="22.1.8", tidy=None):
        self.probe, self.sent, self.version, self.tidy = probe or {}, sent or {}, version, tidy or {}
        self.calls = []

    def __call__(self, argv, given, timeout):
        where, command = argv[-2], argv[-1]
        self.calls.append((where, command, given is not None))
        if command == "true":
            return self.probe.get(where, 0), "", ""
        if given is not None:
            return self.sent.get(where, (0, SENT, ""))
        words = shlex.split(command)
        argv = words[words.index("tidy") + 2:]
        if argv[1] == "--version":
            return 0, f"LLVM version {self.version}\n", ""
        return self.tidy.get(where, (0, "", ""))

    def tidied(self):
        return [(w, shlex.split(c)[-4:]) for w, c, given in self.calls if c != "true" and not given
                and "--version" not in c]


class TidyHost(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "hosts.json").write_text(json.dumps(REGISTRY), encoding="utf-8")
        for patch in (mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.dir / "projects.json")}),
                      mock.patch.object(host_place, "places_dir", return_value=self.dir / "places"),
                      mock.patch.object(run_queue_host, "bundle", side_effect=self.bundle)):
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def bundle(root, head, target):
        Path(target).write_bytes(b"bundle")
        return "refs/llmorch-send/x"

    def check(self, ssh, step=None, tidy=True, local_out=None):
        lanes = self.dir / "lanes.json"
        lanes.write_text(json.dumps({"hosts": {"steps": {} if step is None else {"tidy": step}}}), encoding="utf-8")
        repo = Repo(tidy=tidy)
        self.addCleanup(repo.close)
        fake = FakeRun(changed=["core/src/a.cpp"], tidy_out=local_out)
        env = {**ENV, "PATH": ""} | ({"CLANG_TIDY": str(repo.tidy)} if tidy else {})
        with mock.patch.object(precheck_tidy_host, "run_ssh", ssh):
            result = precheck.tidy_check(str(repo.path), BASE, HEAD, fake, env, lanes=lanes, project="demo")
        here = [a for a in fake.calls if a[0].endswith("clang-tidy") and a[0] != "clang-tidy" and a[1] == "-p"]
        return result, bool(here)

    def test_the_step_goes_to_the_first_host_that_takes_it_and_else_to_this_machine(self):
        remote, local = {"role": "tidy"}, {"role": "tidy", "prefer": "local"}
        quiet = "u@linux1 did not answer over ssh within 10 s, so it is taken as off"
        cases = [
            ("a host runs it and its lines are judged here", FakeSsh(tidy={"u@linux1": (1, WARNING + "\n", "")}), remote,
             True, "fail", ["host: tidy on linux1", WARNING], False, ["u@linux1"]),
            ("a host that does not answer passes it to the next", FakeSsh(probe={"u@linux1": 255}), remote, True,
             "pass", ["host: tidy on linux2"], False, ["u@linux2"]),
            ("no host answering leaves it to this machine", FakeSsh(probe={"u@linux1": 255, "u@linux2": 124}), remote,
             True, "pass", [f"host: tidy on desk (linux1: {quiet}; linux2: {quiet.replace('linux1', 'linux2')})"],
             True, []),
            ("no compile database on the host", FakeSsh(sent={"u@linux1": (0, f"{ROOT}\n\n", ""),
                                                              "u@linux2": (0, f"{ROOT}\n\n", "")}), remote, True,
             "pass", ["host: tidy on desk (linux1: no compile_commands.json under $HOME/src/demo/build*/ there: configure "
                      "one in that copy with -DCMAKE_EXPORT_COMPILE_COMMANDS=ON; linux2: no compile_commands.json under "
                      "$HOME/src/demo/build*/ there: configure one in that copy with -DCMAKE_EXPORT_COMPILE_COMMANDS=ON)"],
             True, []),
            ("a lock held on the copy", FakeSsh(sent={"u@linux1": (75, "", ""), "u@linux2": (97, "", "no git")}), remote,
             True, "pass", ["host: tidy on desk (linux1: a run there holds $HOME/demo-tidy.lock, the lock on its copy of "
                            "the tree; linux2: the send of aaaaaaaaaaaa exited 97: no git)"], True, []),
            ("an older clang-tidy on the host", FakeSsh(version="21.1.0"), remote, True, "pass",
             ["host: tidy on desk (linux1: clang-tidy at the host's PATH is 21.1.0; CI pins 22.1.8; linux2: clang-tidy "
              "at the host's PATH is 21.1.0; CI pins 22.1.8)"], True, []),
            ("prefer local runs here when this machine can", FakeSsh(), local, True, "pass", [], True, []),
            ("and goes to a host when clang-tidy is not installed here", FakeSsh(), local, False, "pass",
             ["host: tidy on linux1"], False, ["u@linux1"]),
            ("a step the block leaves out runs here", FakeSsh(), None, True, "pass", [], True, []),
        ]
        for label, ssh, step, installed, status, first, here, tidied in cases:
            with self.subTest(label):
                result, ran_here = self.check(ssh, step, installed)
                self.assertEqual((result.status, result.detail[:len(first)]), (status, first))
                self.assertEqual(ran_here, here)
                self.assertEqual(ssh.tidied(), [(w, ["-p", f"{ROOT}/build-tidy", "--quiet", "core/src/a.cpp"])
                                                for w in tidied])
                self.assertFalse(any(w == "u@win1" for w, _, _ in ssh.calls))

    def test_a_run_lost_in_mid_run_marks_the_host_down_and_a_second_loss_ends_it_red(self):
        ssh = FakeSsh(tidy={"u@linux1": (255, "", ""), "u@linux2": (255, "", "")})
        result, here = self.check(ssh, {"role": "tidy"})
        self.assertEqual((result.status, here), ("fail", False))
        self.assertEqual(result.detail[-1], "host: tidy lost in mid-run twice, so it ends red: linux1: u@linux1 went "
                                            "quiet over ssh in mid-run; linux2: u@linux2 went quiet over ssh in mid-run")
        for name in ("linux1", "linux2"):
            self.assertIsNotNone(hosts_state.down_since(name, self.dir / "places", time.time()))

    def test_the_send_checks_the_head_out_under_the_hosts_lock_and_names_the_trees_precheck_reads_first(self):
        ssh = FakeSsh()
        self.check(ssh, {"role": "tidy"})
        where, command, given = next(c for c in ssh.calls if c[2])
        words = shlex.split(command)
        self.assertEqual((where, words[:5]), ("u@linux1", ["flock", "-n", "-E", "75", "$HOME/demo-tidy.lock"]))
        self.assertEqual(words[-6:], ["tidy", "$HOME/src/demo", HEAD, "refs/llmorch-send/x", *precheck.TREES])

    def test_the_command_and_the_hook_hand_the_check_the_projects_lanes_json(self):
        lanes = self.dir / "lanes.json"
        lanes.write_text("{}", encoding="utf-8")
        cases = [("a profile with lanes.json", SimpleNamespace(name="demo", profile=self.dir),
                  {"lanes": lanes, "project": "demo"}),
                 ("a profile without one", SimpleNamespace(name="demo", profile=self.dir / "none"), {}),
                 ("no profile", SimpleNamespace(name="demo", profile=None), {}), ("no project", None, {})]
        for label, proj, want in cases:
            with self.subTest(label):
                self.assertEqual(cli_precheck.tidy_hosts(proj), want)
        seen = []
        precheck_hook.pre_push(str(self.dir), [f"refs/heads/x {HEAD} refs/heads/x {BASE}"],
                               run=lambda argv, cwd, env: (0, HEAD + "\n"),
                               check=lambda *a, **kw: seen.append(kw) or [], lanes=lanes, project="demo")
        self.assertEqual([(kw["lanes"], kw["project"]) for kw in seen], [(lanes, "demo")])

    def test_the_hosts_database_is_read_by_repo_relative_path_under_the_copys_root(self):
        self.assertEqual(precheck_tidy_host.database(ROOT, "build-tidy", json.dumps(ENTRIES)),
                         {"core/src/a.cpp": f"{ROOT}/build-tidy", "app/c.cpp": f"{ROOT}/build-tidy"})
        with self.assertRaisesRegex(precheck_tidy_host.Refused, "build-tidy/compile_commands.json there is not JSON"):
            precheck_tidy_host.database(ROOT, "build-tidy", "{")


if __name__ == "__main__":
    unittest.main()
