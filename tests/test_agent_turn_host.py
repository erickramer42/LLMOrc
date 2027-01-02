"""A queue's split run built and tested on the ssh slot's host while the queue's own slot is busy (ADR-0168)."""

import clean_env  # noqa: F401  # isort: skip
import json
import re
import shlex
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import test_lock, turn, turn_host  # noqa: E402
from tests.test_agent_build_lock import _Proj  # noqa: E402
from tests.test_agent_build_slots import SlotCase  # noqa: E402
from tests.test_agent_lanes import LANES, ProjectCase  # noqa: E402
from tests.test_agent_turn import LIVE  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
HOST = "u@h"
LOCK = "$HOME/havne-turn.lock"
SECTION = {"sync": ["sync-tree", "{tree}"], "src_env": "WSL_SRC", "check": "test -d ~/qt",
           "build": "cmake --build build -j {jobs}", "test": "ctest --test-dir build -j {jobs}",
           "list": "ctest --test-dir build -N", "local_tests": ["^SocketCan"]}
REMOTE = {"kind": "ssh", "host_env": "LINUX_HOST", "fallback": "wsl", "src": "$HOME/src/havne", "jobs": 6,
          "lock_env": "SYNC_LOCK", "env": {"SYNC_LOCK": LOCK}}
LISTED = "  Test #1: QmlTest.a\n  Test #2: CoreTest.b\n\nTotal Tests: 2\n"


class FakeSsh:
    """ssh to the host: each call's kind (probe, check, tree, build, list, test) kept, each kind's exit and output
    given."""

    def __init__(self, **codes):
        self.codes, self.calls = {"probe": 0, "check": 0, "tree": 0, "build": 0, "list": 0, "test": 0, **codes}, []
        self.said = {"build": "built\n", "list": LISTED, "test": "100% tests passed\n"}

    def __call__(self, argv, out=None, timeout=None, given=None):
        cmd = argv[-1]
        body = shlex.split(cmd)[-1] if "timeout -k" in cmd else ""
        kind = "probe" if cmd == "true" else "tree" if cmd.endswith(" true") else \
            "list" if " -N" in body else "build" if "cmake --build" in body else "test" if body else "check"
        self.calls.append((kind, body or cmd))
        if out is not None:
            out.write(self.said[kind].encode("utf-8"))
        return self.codes[kind]

    def kinds(self):
        return [k for k, _ in self.calls]


class Config(unittest.TestCase):
    def test_the_havne_linux_queue_opts_in_naming_no_machine_and_no_other_queue_does(self):
        data = json.loads((REPO / "profiles" / "havne" / "lanes.json").read_text(encoding="utf-8"))
        queues = data["turn"]["queues"]
        self.assertEqual([q for q, entry in queues.items() if "host" in entry], ["linux"])
        cfg = turn_host.parse(queues["linux"]["host"], "linux")
        self.assertEqual((cfg.src_env, cfg.sync[-1]), ("HAVNE_WSL_SRC", "sync"))
        self.assertTrue(any(re.search(p, "SocketCanBusTest.a") for p in cfg.local_tests))
        self.assertFalse(any(re.search(p, "CliWriteTest.EveryModeIsInOneCase") for p in cfg.local_tests))
        self.assertNotIn("@", json.dumps(queues["linux"]["host"]))

    def test_each_bad_host_section_is_refused_naming_its_key(self):
        cases = [("not an object", ["x"], "is an object with"),
                 ("a missing key", {k: v for k, v in SECTION.items() if k != "test"}, "lacks test"),
                 ("an unknown key", {**SECTION, "host": "u@h"}, "has host"),
                 ("no sync", {**SECTION, "sync": []}, "sync is a non-empty list"),
                 ("a path for the variable", {**SECTION, "src_env": "$HOME/src"}, "src_env is the name"),
                 ("an empty build", {**SECTION, "build": " "}, "build is a bash command"),
                 ("a placeholder of this machine", {**SECTION, "test": "ctest {tree}"}, "names {tree}"),
                 ("sudo", {**SECTION, "check": "sudo ip link"}, "runs sudo"),
                 ("a bad regex", {**SECTION, "local_tests": ["("]}, "local_tests has a bad regex"),
                 ("local tests and no list", {**SECTION, "list": ""}, "list is needed by local_tests"),
                 ("a flag for a timeout", {**SECTION, "timeout_s": True}, "timeout_s is a whole number")]
        for label, section, says in cases:
            with self.subTest(label), self.assertRaises(turn.TurnError) as got:
                turn_host.parse(section, "linux")
            self.assertIn(says, str(got.exception))


class Served(SlotCase, ProjectCase):
    def setUp(self):
        ProjectCase.setUp(self)
        self.root = self.dir / "state-dir"
        self.root.mkdir()
        self.said, self.shown, self.synced = [], [], []
        self.lanes(SECTION)
        self.wsl = self.place(name="build-wsl.lock", winpid=LIVE)

    def lanes(self, section, slots=None):
        queue = {"slot": "wsl", "build": ["bash", "linux.sh", "build", "app"], "test": ["bash", "linux.sh", "test", "app"]}
        turn_section = {"queues": {"verify": {"test": ["t"]}, "linux": {**queue, **({"host": section} if section else {})}},
                        "slots": {"remote": REMOTE} if slots is None else slots}
        self.write_lanes(LANES | {"turn": turn_section, "status": {"verify_dir": str(self.root)}})

    def serve(self, ssh=None, extra=("-R", "Qml"), env=None, mode="split", sync=0, held=None):
        _, plan = turn.load(_Proj(self.dir), "linux")
        slot = self.slot(plan.rule, "/w/job")
        q = test_lock.Queue(self.root, "linux", slot.q.me, is_alive=slot.q.is_alive, sleep=slot.q.sleep,
                            table=lambda: None)
        self.ssh = ssh or FakeSsh()
        self.held = held

        def sync_run(argv, cwd, senv, timeout):
            self.synced.append((argv, senv))
            return sync, "copy refused\n"

        def run(argv, out=None, timeout=None, given=None):
            if "timeout -k" in argv[-1]:
                self.holding = self.remote_held()
            return self.ssh(argv, out, timeout, given)

        with mock.patch("agent_tools.turn_host.turn.main_tree", return_value="/w/main"):
            got = turn_host.serve(None, q, plan, mode, list(extra), "/w/job", "dispatch/x",
                                  {"LINUX_HOST": HOST} if env is None else env, slot, self.said.append, run, sync_run,
                                  self.shown.append)
        return got

    def remote_held(self):
        return sorted(p.name for p in self.root.glob("build-remote*.lock") if p.is_dir() and any(p.iterdir()))

    def test_a_free_host_builds_and_tests_the_run_there_and_it_reads_as_a_local_run(self):
        cases = [("a regex", ("-R", "Qml|Core"), " -R 'Qml|Core'"),
                 ("a regex in the queue script's second quotes", ("-R", "'Qml|Core'"), " -R 'Qml|Core'"),
                 ("a regex in double quotes", ("-R", '"^(Qml|Core)\\."'), " -R '^(Qml|Core)\\.'"),
                 ("the long form", ("--tests-regex=Qml",), " --tests-regex=Qml")]
        for label, extra, args in cases:
            with self.subTest(label):
                self.said, self.shown, self.synced = [], [], []
                run = self.serve(extra=extra)
                self.assertEqual((run.mode, run.rc, run.steps),
                                 ("split", 0, ["bash linux.sh build app rc=0",
                                               f"bash linux.sh test app {' '.join(extra)} rc=0"]))
                self.assertEqual(self.ssh.kinds(), ["probe", "check", "tree", "build", "list", "test"])
                self.assertEqual(self.ssh.calls[-2][1], f'cd "$HOME/src/havne" && ( ctest --test-dir build -N{args} )')
                self.assertEqual(self.ssh.calls[-1][1],
                                 f'cd "$HOME/src/havne" && ( ctest --test-dir build -j 6{args} )')
                self.assertEqual(self.ssh.calls[3][1], 'cd "$HOME/src/havne" && ( cmake --build build -j 6 )')
                (argv, senv), = self.synced
                self.assertEqual((argv, senv["LINUX_HOST"], senv["WSL_SRC"], senv["SYNC_LOCK"]),
                                 (["sync-tree", "job"], HOST, "$HOME/src/havne", LOCK))
                self.assertEqual(self.shown, ["built\n100% tests passed\n"])
                self.assertEqual((self.holding, self.remote_held()), (["build-remote.lock"], []))
                self.assertTrue(self.wsl.is_dir())
                self.assertEqual(self.said, ["turn: the wsl build lock had no free place: this run was built and "
                                             "tested on the remote build lock's host"])

    def test_a_red_on_the_host_is_the_runs_red_and_is_not_run_again_here(self):
        for label, codes, steps in (("the build", {"build": 2}, ["bash linux.sh build app rc=2"]),
                                    ("the tests", {"test": 8}, ["bash linux.sh build app rc=0",
                                                                "bash linux.sh test app -R Qml rc=8"])):
            with self.subTest(label):
                self.said, self.shown = [], []
                run = self.serve(FakeSsh(**codes))
                self.assertEqual((run.rc, run.steps), (next(iter(codes.values())), steps))
                self.assertEqual(self.ssh.kinds()[-1], "build" if label == "the build" else "test")
                self.assertEqual(len(self.shown), 1)
                self.assertEqual(self.remote_held(), [])

    def test_each_host_that_cannot_take_the_run_sends_it_back_to_the_wsl_line_with_one_line(self):
        asked = ["probe", "check", "tree"]
        cases = [("the host unset", {}, {"env": {}}, [], "LINUX_HOST is not set"),
                 ("the place busy", {}, {"busy": True}, ["probe"], "the remote build lock is busy with another run"),
                 ("no answer", {"probe": 255}, {}, ["probe"], f"{HOST} did not answer over ssh"),
                 ("the host check fails", {"check": 1}, {}, asked[:2], "host check failed"),
                 ("a run on the host holds its tree", {"tree": 75}, {}, asked, f"a run on {HOST} still holds {LOCK}"),
                 ("the copy fails", {}, {"sync": 1}, asked, f"the copy to {HOST} failed: copy refused"),
                 ("the connection lost in the build", {"build": 255}, {}, asked + ["build"],
                  f"{HOST} went quiet over ssh during the build"),
                 ("the host's lock taken first", {"build": 75}, {}, asked + ["build"],
                  f"a run on {HOST} took {LOCK} before the build"),
                 ("the listing fails", {"list": 1}, {}, asked + ["build", "list"], "the test list on the remote build "
                                                                                   "lock's host exited 1"),
                 ("a local test listed", {}, {"listed": "  Test #4: SocketCanBusTest.x\n"}, asked + ["build", "list"],
                  "SocketCanBusTest.x runs here only (turn.queues.linux.host.local_tests)"),
                 ("an empty listing", {}, {"listed": "\nTotal Tests: 0\n"}, asked + ["build", "list"],
                  "names no test these arguments select"),
                 ("the connection lost in the tests", {"test": 255}, {}, asked + ["build", "list", "test"],
                  f"{HOST} went quiet over ssh during the tests"),
                 ("no test named", {}, {"extra": ()}, [], "it names no tests with -R")]
        for label, codes, how, kinds, why in cases:
            with self.subTest(label):
                self.said, self.shown, self.synced = [], [], []
                other = self.place(name="build-remote.lock", winpid=LIVE) if how.get("busy") else None
                ssh = FakeSsh(**codes)
                ssh.said["list"] = how.get("listed", LISTED)
                run = self.serve(ssh, how.get("extra", ("-R", "Qml")), how.get("env"), sync=how.get("sync", 0))
                if other is not None:
                    self.assertEqual(self.remote_held(), ["build-remote.lock"])
                    for f in other.iterdir():
                        f.unlink()
                    other.rmdir()
                self.assertIsNone(run)
                self.assertEqual(self.ssh.kinds(), kinds)
                self.assertEqual(self.shown, [])
                self.assertEqual(len(self.said), 1, self.said)
                self.assertIn(why, self.said[0])
                self.assertTrue(self.said[0].endswith(": this run goes back to the wsl build lock"), self.said[0])
                self.assertEqual(self.remote_held(), [])

    def test_the_host_is_never_asked_while_the_queues_slot_is_free_or_the_run_is_not_a_plain_split_run(self):
        for label, how in (("the wsl slot free", {"free": True}), ("a build only run", {"mode": "build"}),
                           ("a run command", {"mode": "run"}), ("no host section", {"section": None})):
            with self.subTest(label):
                self.said, self.synced = [], []
                if how.get("free"):
                    for f in self.wsl.iterdir():
                        f.unlink()
                    self.wsl.rmdir()
                self.lanes(how.get("section", SECTION))
                self.assertIsNone(self.serve(mode=how.get("mode", "split")))
                self.assertEqual((self.ssh.calls, self.synced, self.said), ([], [], []))
                if how.get("free"):
                    self.wsl = self.place(name="build-wsl.lock", winpid=LIVE)

    def test_a_host_section_with_no_ssh_slot_for_the_queues_slot_is_refused(self):
        self.lanes(SECTION, slots={})
        with self.assertRaises(turn.TurnError) as got:
            self.serve()
        self.assertIn("turn.queues.linux.host needs an ssh slot whose fallback is wsl", str(got.exception))


if __name__ == "__main__":
    unittest.main()
