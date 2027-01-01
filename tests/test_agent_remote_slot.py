"""The ssh build slot: its config refusals, the parity build routed to the host and nothing else, and the fallback."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import build_slots, capacity, mutate_changed, parity, remote_slot, turn  # noqa: E402

QUEUES = {"verify": {"test": ["t"]}, "linux": {"slot": "wsl", "test": ["t"]}}
REMOTE = {"kind": "ssh", "host_env": "HAVNE_LINUX_HOST", "fallback": "wsl", "src": "$HOME/src/havne", "jobs": 6,
          "env": {"HAVNE_LINUX_JOBS": "{jobs}", "HAVNE_SYNC_LOCK": "$HOME/havne-turn.lock"}}
SLOTS = {"wsl": {"counts_in": "build"}, "remote": REMOTE}
SECTION = {"queue": "linux", "src_env": "HAVNE_WSL_SRC", "sync": ["bash", "linux.sh", "sync"],
           "wsl": ["wsl.exe", "-e", "bash", "-lc"], "jobs": 4,
           "build": "cmake --build build-cov -j {jobs} && ctest -R {ctest} && gcov {report}"}
REGEX = r"^(Core\.a$)"
HOST = "u@h"


def havne() -> dict:
    return json.loads((REPO_ROOT / "profiles" / "havne" / "lanes.json").read_text(encoding="utf-8"))


class Config(unittest.TestCase):
    def test_an_ssh_slot_is_read_with_its_host_variable_fallback_and_copy(self):
        rule = build_slots.parse(SLOTS, QUEUES)["remote"]
        self.assertEqual((rule.remote, rule.host_env, rule.fallback, rule.src, rule.jobs, rule.connect_timeout_s,
                          rule.counts_in), (True, "HAVNE_LINUX_HOST", "wsl", "$HOME/src/havne", 6, 10, None))
        self.assertEqual(rule.build_env(0), {"HAVNE_LINUX_JOBS": "6", "HAVNE_SYNC_LOCK": "$HOME/havne-turn.lock"})
        self.assertEqual(rule.label(), "remote build lock")

    def test_each_bad_ssh_slot_is_refused_naming_its_key(self):
        cases = [
            ("an unknown kind", {"remote": {**REMOTE, "kind": "docker"}}, QUEUES, "kind is local"),
            ("no host variable", {"remote": {k: v for k, v in REMOTE.items() if k != "host_env"}}, QUEUES, "host_env is the name"),
            ("a host written in the file", {"remote": {**REMOTE, "host_env": "user@example.test"}}, QUEUES, "never written in lanes.json"),
            ("no fallback", {"remote": {k: v for k, v in REMOTE.items() if k != "fallback"}}, QUEUES, "fallback is a non-empty string"),
            ("a fallback no queue names", {"remote": {**REMOTE, "fallback": "mac"}}, QUEUES, "fallback names a slot on this machine"),
            ("a fallback to itself", {"remote": {**REMOTE, "fallback": "remote"}}, QUEUES, "fallback names a slot on this machine"),
            ("no copy of the tree", {"remote": {**REMOTE, "src": " "}}, QUEUES, "src is a non-empty string"),
            ("a pool on this machine", {"remote": {**REMOTE, "counts_in": "build"}}, QUEUES, "counts_in is not for an ssh slot"),
            ("sudo in its env", {"remote": {**REMOTE, "env": {"X": "sudo ip link"}}}, QUEUES, "runs sudo"),
            ("no connect bound", {"remote": {**REMOTE, "connect_timeout_s": 0}}, QUEUES, "connect_timeout_s is a whole number"),
            ("a long connect bound", {"remote": {**REMOTE, "connect_timeout_s": 61}}, QUEUES, "from 1 to 60"),
            ("a flag for a bound", {"remote": {**REMOTE, "connect_timeout_s": True}}, QUEUES, "connect_timeout_s is a whole number"),
            ("a queue's build on it", {"remote": REMOTE}, {**QUEUES, "app": {"slot": "remote", "test": ["t"]}}, "name it in no turn.queues"),
            ("a local slot counting in it", {"wsl": {"counts_in": "remote"}, "remote": REMOTE}, QUEUES, "an ssh slot: name a slot on this machine"),
            ("two on one fallback", {"remote": REMOTE, "skynet": REMOTE}, QUEUES, "both fall back to wsl"),
            ("an ssh key on a local slot", {"wsl": {"host_env": "HAVNE_LINUX_HOST"}}, QUEUES, "wsl has host_env"),
            ("a lock its env does not hold", {"remote": {**REMOTE, "lock_env": "HAVNE_LOCK"}}, QUEUES, "lock_env names a variable of"),
        ]
        for label, slots, queues, says in cases:
            with self.subTest(label):
                with self.assertRaises(build_slots.SlotError) as got:
                    build_slots.parse(slots, queues)
                self.assertIn(says, str(got.exception))

    def test_a_named_build_lock_on_the_ssh_slot_is_refused(self):
        rules = build_slots.parse(SLOTS, QUEUES)
        with mock.patch.object(turn, "load", return_value=(Path("/state"), SimpleNamespace(rules=rules))):
            with self.assertRaises(turn.TurnError) as got:
                turn.project_build_lock(SimpleNamespace(), "/tree", "b", {}, slot="remote")
        self.assertIn("an ssh slot, which takes only the parity build", str(got.exception))


class Routing(unittest.TestCase):
    def test_in_the_havne_profile_only_the_parity_queues_slot_falls_back_from_the_host(self):
        data = havne()
        rules = build_slots.parse(data["turn"]["slots"], data["turn"]["queues"])
        queue_slots = {q: rules[e.get("slot", build_slots.DEFAULT)] for q, e in data["turn"]["queues"].items()}
        self.assertFalse(any(r.remote for r in queue_slots.values()))
        parity_slot = queue_slots[data["precheck"]["parity"]["queue"]].name
        self.assertEqual((parity_slot, build_slots.remote_for(rules, parity_slot).name), ("wsl", "remote"))
        self.assertIsNone(build_slots.remote_for(rules, "build"))
        self.assertEqual((rules["remote"].host_env, rules["remote"].src, rules["remote"].build_env(0)["HAVNE_LINUX_JOBS"]),
                         ("HAVNE_LINUX_HOST", "$HOME/src/havne", "6"))
        self.assertEqual(rules["remote"].host_lock, "$HOME/havne-turn.lock")
        self.assertNotIn("remote", capacity.places(rules, 0))
        self.assertEqual(build_slots.local_env(SimpleNamespace(rules=rules, rule=rules["wsl"])), {"HAVNE_LINUX_HOST": ""})
        self.assertEqual(build_slots.local_env(SimpleNamespace(rules=rules, rule=rules["build"])), {})

    def test_a_mutation_run_the_host_does_not_take_runs_in_wsl_and_its_copy_never_goes_to_the_host(self):
        rules = build_slots.parse(SLOTS, QUEUES)
        plan = SimpleNamespace(env={"HAVNE_WSL_SRC": "$HOME/src/{tree}"}, rules=rules, rule=rules["wsl"], queue="linux")
        cfg = SimpleNamespace(base="origin/main", queue="linux", src_env="HAVNE_WSL_SRC", vcan_fix="fix", python="python3",
                              scripts="scripts", timeout=60, jobs=2, stop_after=10, wsl=["wsl.exe", "-e", "bash", "-lc"],
                              sync=["bash", "linux.sh", "sync"])
        seen = {}
        with mock.patch.dict(os.environ, {"HAVNE_LINUX_HOST": HOST}), \
                mock.patch.object(mutate_changed, "_plan", return_value=(1, [])), \
                mock.patch.object(mutate_changed, "_range", return_value="b"), \
                mock.patch.object(mutate_changed.mutate_host, "serve", return_value="busy"), \
                mock.patch.object(mutate_changed.turn, "load", return_value=(Path("/state"), plan)), \
                mock.patch.object(mutate_changed.turn, "main_tree", return_value="/main"), \
                mock.patch.object(mutate_changed, "_vcan", return_value=True), \
                mock.patch.object(mutate_changed, "_sync", side_effect=lambda c, t, w, env: seen.update(env=env)), \
                mock.patch.object(mutate_changed, "_locked", side_effect=lambda r, p, t, env, argv, proj: seen.update(argv=argv) or 0):
            with self.assertRaises(mutate_changed.MutateError):
                mutate_changed._run(SimpleNamespace(base=None), SimpleNamespace(), cfg, "/tree", Path("/w"))
        self.assertEqual((seen["env"]["HAVNE_LINUX_HOST"], seen["argv"][:4]), ("", cfg.wsl))


class FakeSsh:
    """ssh answering from a table by what it runs: the probe, the build, the report's copy."""

    def __init__(self, probe=0, build=0, fetch=0, tree=0):
        self.codes, self.calls = {"true": probe, "bash": build, "cat": fetch, "tree": tree}, []

    def __call__(self, argv, out=None, timeout=None):
        self.calls.append((argv, timeout))
        what = argv[-1].split()[0]
        if what == "flock":
            what = "tree" if argv[-1].endswith(" true") else "bash"
        if out is not None and self.codes[what] != remote_slot.LOST:
            out.write(b"{}" if what == "cat" else b"built\nFAILED: core\n")
        return self.codes[what]


class Parity(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        base = Path(self.dir.name)
        self.root, self.work, self.repo = base / "state", base / "work", base / "repo"
        for p in (self.root, self.work, self.repo):
            p.mkdir()
        rules = build_slots.parse(SLOTS, QUEUES)
        self.plan = SimpleNamespace(env={"HAVNE_WSL_SRC": "$HOME/src/{tree}"}, rules=rules, rule=rules["wsl"],
                                    stale_hours=6, queue="linux")
        self.synced, self.wsl = [], []

    def sync(self, argv, cwd, env=None):
        self.synced.append(dict(env))
        return 0, "synced"

    def locked(self, root, plan, top, env, argv, proj):
        self.wsl.append(argv)
        (self.work / "report.json").write_text("{}", encoding="utf-8")
        return 0

    def build(self, ssh, host=HOST, section=SECTION):
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"HAVNE_LINUX_HOST": host}), \
                mock.patch.object(parity.turn, "load", return_value=(self.root, self.plan)), \
                mock.patch.object(parity.turn, "main_tree", return_value="/main"), \
                mock.patch.object(remote_slot, "run_ssh", ssh), \
                mock.patch.object(parity.precheck, "run_process", self.sync), \
                contextlib.redirect_stderr(err):
            got = parity._build(SimpleNamespace(), str(self.repo), section, REGEX, self.work, self.locked)
        self.err = err.getvalue()
        return got

    def test_the_parity_build_and_its_scoped_ctest_run_on_the_host_with_no_stdin_and_never_in_wsl(self):
        ssh = FakeSsh()
        got = self.build(ssh)
        self.assertEqual((got.status, got.detail), ("pass", [f"ctest -R '{REGEX}' on the remote build lock"]))
        self.assertEqual(self.wsl, [])
        (probe, wait), (built, _), (fetch, _) = ssh.calls
        opts = ["ssh", "-n", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15",
                "-o", "ServerAliveCountMax=4", HOST]
        self.assertEqual((probe, wait), (opts + ["true"], 15))
        script = (f'cd "$HOME/src/havne" && ( cmake --build build-cov -j 6 && ctest -R {shlex.quote(REGEX)} '
                  f'&& gcov .llmorch-parity-report.json )')
        self.assertEqual(built, opts + ["bash -lc " + shlex.quote(script)])
        self.assertEqual(fetch, opts + ['cat "$HOME/src/havne/.llmorch-parity-report.json"'])
        env = self.synced[0]
        self.assertEqual((env["HAVNE_LINUX_HOST"], env["HAVNE_WSL_SRC"], env["HAVNE_LINUX_JOBS"], env["HAVNE_SYNC_LOCK"]),
                         (HOST, "$HOME/src/havne", "6", "$HOME/havne-turn.lock"))
        self.assertEqual((self.work / "report.json").read_text(encoding="utf-8"), "{}")
        self.assertEqual([p.name for p in self.root.glob("*.lock")], [])

    def test_a_host_that_does_not_answer_sends_the_build_to_wsl_at_once_with_the_copy_kept_local(self):
        for label, ssh in (("a timeout", FakeSsh(probe=124)), ("ssh's own error", FakeSsh(probe=remote_slot.LOST))):
            with self.subTest(label):
                self.wsl.clear()
                self.synced.clear()
                got = self.build(ssh)
                self.assertEqual(got.status, "pass")
                self.assertEqual(got.detail, [f"ctest -R '{REGEX}'"])
                self.assertEqual((len(ssh.calls), len(self.wsl), self.wsl[0][:4]), (1, 1, SECTION["wsl"]))
                self.assertEqual([e["HAVNE_LINUX_HOST"] for e in self.synced], [""])
                self.assertIn(f"parity: {HOST} did not answer over ssh within 10 s, so it is taken as off: the build "
                              f"runs on the wsl build lock instead", self.err)
                self.assertEqual(list(self.root.glob("build-remote*")), [])

    def test_a_real_ssh_timeout_reads_as_no_answer_and_ssh_never_reads_stdin(self):
        with mock.patch.object(remote_slot.subprocess, "run", side_effect=subprocess.TimeoutExpired("ssh", 15)) as run:
            self.assertEqual(remote_slot.run_ssh(["ssh", "true"], None, 15), 124)
        self.assertIs(run.call_args.kwargs["stdin"], subprocess.DEVNULL)
        rule = build_slots.parse(SLOTS, QUEUES)["remote"]
        with mock.patch.object(remote_slot.subprocess, "run", side_effect=subprocess.TimeoutExpired("ssh", 15)):
            self.assertIn("taken as off", remote_slot.probe(rule, HOST))

    def test_a_host_lost_during_the_build_falls_back_and_an_unset_host_or_sudo_asks_nothing_of_ssh(self):
        cases = (("lost mid-build", FakeSsh(build=remote_slot.LOST), HOST, SECTION, 2, "went quiet over ssh during the build"),
                 ("no host", FakeSsh(), "", SECTION, 0, "HAVNE_LINUX_HOST is not set"),
                 ("sudo", FakeSsh(), HOST, {**SECTION, "build": "sudo ip link set vcan0 up && ctest -R {ctest}"}, 0,
                  "parity.build runs sudo"))
        for label, ssh, host, section, calls, says in cases:
            with self.subTest(label):
                self.wsl.clear()
                got = self.build(ssh, host, section)
                self.assertEqual((got.status, len(ssh.calls), len(self.wsl)), ("pass", calls, 1))
                self.assertIn(says, self.err)

    def test_with_a_host_lock_the_build_runs_under_it_and_a_run_that_holds_it_sends_the_build_to_wsl(self):
        rules = build_slots.parse({**SLOTS, "remote": {**REMOTE, "lock_env": "HAVNE_SYNC_LOCK"}}, QUEUES)
        self.plan.rules, self.plan.rule = rules, rules["wsl"]
        ssh = FakeSsh()
        self.assertEqual(self.build(ssh).status, "pass")
        self.assertEqual(self.wsl, [])
        under = 'flock -n -E 75 "$HOME/havne-turn.lock" '
        self.assertEqual([c[0][-1].split(" bash -lc ")[0] for c in ssh.calls],
                         ["true", under + "true", under.rstrip(), 'cat "$HOME/src/havne/.llmorch-parity-report.json"'])
        for label, ssh, synced, says in (
                ("held before the copy", FakeSsh(tree=75), [""], f"a run on {HOST} still holds $HOME/havne-turn.lock"),
                ("taken before the build", FakeSsh(build=75), [HOST, ""],
                 f"a run on {HOST} took $HOME/havne-turn.lock before the build")):
            with self.subTest(label):
                self.wsl.clear()
                self.synced.clear()
                self.assertEqual(self.build(ssh).status, "pass")
                self.assertEqual((len(self.wsl), [e["HAVNE_LINUX_HOST"] for e in self.synced]), (1, synced))
                self.assertIn(says, self.err)

    def test_a_build_that_fails_on_the_host_fails_the_suites_and_is_not_run_again_in_wsl(self):
        got = self.build(FakeSsh(build=2))
        self.assertEqual(got.status, "fail")
        self.assertEqual(got.detail[0], f"ctest -R '{REGEX}' on the remote build lock exit 2")
        self.assertIn("FAILED: core", got.detail)
        self.assertEqual(self.wsl, [])
        got = self.build(FakeSsh(fetch=1))
        self.assertEqual((got.status, got.detail[0]), ("fail", f"ctest -R '{REGEX}' on the remote build lock wrote no coverage report"))


if __name__ == "__main__":
    unittest.main()
