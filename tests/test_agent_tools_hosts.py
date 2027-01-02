"""agent_tools hosts (ADR-0242 steps 1 and 3) with ssh faked; every host name here is a placeholder."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from agent_tools import cli_parser, host_place, hosts, hosts_check, hosts_cli, hosts_implied, hosts_state

SSH = {"transport": "ssh", "address_env": "LINUX1_HOST", "os": "linux", "roles": ["build"]}


def lanes() -> dict:
    return {"template": "{lane} {task}", "copies": {"dir": "$HOME/copies", "host_env": "COPIES_HOST"},
            "turn": {"slots": {"remote": {"kind": "ssh", "host_env": "LINUX1_HOST", "fallback": "build",
                                          "src": "$HOME/src/demo", "lock_env": "DEMO_LOCK", "env": {"DEMO_LOCK": "$HOME/demo.lock"}}},
                     "queues": {"verify": {"build": ["b"], "test": ["t"],
                                           "overflow": {"host_env": "LAPTOP1_HOST", "src_env": "LAPTOP1_SRC", "args": ["-R", "x"],
                                                        "run": "r", "never_paths": ["app/**"], "connect_timeout_s": 5}}}}}


class HostsFileTest(unittest.TestCase):
    def test_each_refusal_names_the_key_and_the_fix(self):
        rows = [
            ([], 'one object named hosts'),
            ({"hosts": {}, "extra": 1}, 'one object named hosts'),
            ({"hosts": {"Linux1": SSH}}, "'Linux1' is no host name"),
            ({"hosts": {"a": []}}, "hosts.a is an object"),
            ({"hosts": {"a": {**SSH, "colour": "red"}}}, "hosts.a has colour; it takes transport"),
            ({"hosts": {"a": {**SSH, "transport": "provider"}}}, "provider is a later step of ADR-0242"),
            ({"hosts": {"a": {**SSH, "transport": "ftp"}}}, "hosts.a.transport is one of local, wsl, docker, ssh"),
            ({"hosts": {"a": {k: v for k, v in SSH.items() if k != "address_env"}}}, "has transport ssh and no address_env: add the name"),
            ({"hosts": {"a": {**SSH, "address_env": "user@linux1"}}}, "address_env holds an address: write the name of the variable"),
            ({"hosts": {"a": {**SSH, "address_env": "linux1_host"}}}, "address_env is the name of the variable that holds user@host"),
            ({"hosts": {"a": {"transport": "local", "os": "linux", "address_env": "X"}}}, "address_env is for transport ssh only"),
            ({"hosts": {"a": {"transport": "wsl", "os": "linux"}}}, "has transport wsl and no distro: add the WSL distro's name"),
            ({"hosts": {"a": {"transport": "docker", "os": "linux"}}}, "has transport docker and no image"),
            ({"hosts": {"a": {"transport": "local", "os": "linux", "image": "i"}}}, "image is for transport docker only"),
            ({"hosts": {"a": {**SSH, "os": "beos"}}}, "hosts.a.os is one of windows, linux, macos"),
            ({"hosts": {"a": {**SSH, "on": "yes"}}}, "hosts.a.on is true or false"),
            ({"hosts": {"a": {**SSH, "roles": ["build", "deploy"]}}}, "roles has 'deploy', which is no role: the roles are build"),
            ({"hosts": {"a": {**SSH, "roles": ["gpu"]}}}, "has the gpu role and no gpu_gb"),
            ({"hosts": {"a": {**SSH, "tools": ["CMake"]}}}, "tools has 'CMake': a tool is a lowercase name"),
            ({"hosts": {"a": {**SSH, "cores": 0}}}, "hosts.a.cores is a whole number, 1 or more"),
            ({"hosts": {"a": {**SSH, "memory_gb": True}}}, "hosts.a.memory_gb is a number of GB above 0"),
            ({"hosts": {"a": {**SSH, "src": "u@linux1:/src"}}}, "hosts.a.src holds an address"),
            ({"hosts": {"a": {**SSH, "lock": "$HOME/{tree}.lock"}}}, "hosts.a.lock is a plain path with no quote"),
            ({"hosts": {"a": {**SSH, "connect_timeout_s": 61}}}, "connect_timeout_s is a whole number of seconds from 1 to 60"),
            ({"hosts": {"a": {**SSH, "limits": {"slots": 2}}}}, "hosts.a.limits has slots; it takes max_jobs"),
            ({"hosts": {"a": {**SSH, "limits": {"max_jobs": 0}}}}, "limits.max_jobs is a whole number, 1 or more"),
            ({"hosts": {"a": {**SSH, "limits": {"hours": "8-23"}}}}, "limits.hours is the host's local hours"),
            ({"hosts": {"a": {**SSH, "limits": {"hours": "23-23"}}}}, "limits.hours is the host's local hours"),
            ({"hosts": {"a": {**SSH, "limits": {"min_free_gb": -1}}}}, "limits.min_free_gb is a number of GB, 0 or more"),
            ({"hosts": {"a": {**SSH, "agent_ok": "soon"}}}, "agent_ok is the date the owner said yes"),
            ({"hosts": {"a": {**SSH, "roles": ["review_read"], "model_url_env": "http://gpu1:11434/api/chat"}}},
             "model_url_env holds a URL: write the name of the variable"),
            ({"hosts": {"a": {**SSH, "roles": ["review_read"], "model_url_env": "gpu1_model_url"}}},
             "model_url_env is the name of the variable that holds the model server's chat URL"),
            ({"hosts": {"a": {**SSH, "model_url_env": "GPU1_MODEL_URL"}}}, "model_url_env is for a host with the review_read role"),
        ]
        for data, expected in rows:
            with self.subTest(expected=expected):
                with self.assertRaises(hosts.HostsError) as caught:
                    hosts.parse(data)
                self.assertIn(expected, str(caught.exception))

    def test_a_valid_file_reads_in_file_order_with_its_limits(self):
        found = hosts.parse({"hosts": {
            "laptop1": {**SSH, "address_env": "LAPTOP1_HOST", "os": "windows", "src": "C:/src/{project}",
                        "limits": {"max_jobs": 2, "hours": "08-23", "min_free_gb": 4}, "agent_ok": "2027-01-31"},
            "desk": {"transport": "local", "os": "windows", "gpu_gb": 16, "roles": ["gpu", "build", "review_read"], "on": False,
                     "model_url_env": "DESK_MODEL_URL"}}})
        self.assertEqual([h.name for h in found], ["laptop1", "desk"])
        self.assertEqual((found[0].max_jobs, found[0].hours, found[0].min_free_gb, found[0].src, found[0].model_url_env),
                         (2, "08-23", 4, "C:/src/{project}", ""))
        self.assertEqual((found[1].on, found[1].roles, found[1].implied, found[1].model_url_env),
                         (False, ("gpu", "build", "review_read"), False, "DESK_MODEL_URL"))

    def test_no_file_reads_as_no_hosts_and_a_broken_one_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "hosts.json")
            self.assertEqual(hosts.load(path), [])
            path.write_text("{", encoding="utf-8")
            with self.assertRaisesRegex(hosts.HostsError, "hosts.json is not JSON"):
                hosts.load(path)


class ImpliedTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        (self.base / "demo/profile").mkdir(parents=True)
        (self.base / "demo/profile/lanes.json").write_text(json.dumps(lanes()), encoding="utf-8")
        (self.base / "demo/roadmap.json").write_text(json.dumps({"version": 1, "items": [
            {"id": "m1", "rank": 1, "run": {"cmd": "python m.py"}}]}), encoding="utf-8")
        self.projects = self.base / "projects.json"
        self.projects.write_text(json.dumps({"projects": {"demo": {
            "root": "demo", "profile": "demo/profile", "roadmap": {"file": "roadmap.json"},
            "state_backup": {"host": "u@backup-host", "folder": "b", "include": ["x"]},
            "dispatch": {"run_in": {"distro": {"wsl": "jobs-ubuntu", "user": "agent"}}}}}}), encoding="utf-8")
        self.hosts_file = self.base / "hosts.json"
        env = mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.projects)})
        env.start()
        self.addCleanup(env.stop)

    @staticmethod
    def git(root, args):
        return {"config": "backup", "remote": "ssh://u@mirror-host/git/demo.git"}[args[0]]

    def listed(self):
        return hosts_cli.list_lines(self.projects, self.hosts_file, self.base / "places", self.git)

    def test_with_no_hosts_json_each_old_key_is_one_implied_host(self):
        code, lines, notes = self.listed()
        self.assertEqual((code, notes), (0, []))
        self.assertEqual(lines, [
            "remote ssh linux on build,mutation places 0/1 (implied by demo turn.slots.remote)",
            "laptop ssh windows on test places 0/1 (implied by demo turn.queues.verify.overflow)",
            "copies ssh linux on - places 0/1 (implied by demo copies.host_env)",
            "backup ssh ? on backup places 0/1 (implied by demo state_backup.host)",
            "mirror ssh ? on mirror places 0/1 (implied by demo precheck.mirror)",
            "gpu local ? on gpu places 0/1 (implied by demo run.resource)",
            "run-in wsl linux on agent places 0/1 (implied by demo dispatch.run_in)",
        ])
        self.assertNotIn("u@", "\n".join(lines))

    def test_the_same_machine_is_one_host_and_a_file_host_wins_by_name_or_variable(self):
        data = lanes()
        data["copies"]["host_env"] = "LINUX1_HOST"
        (self.base / "demo/profile/lanes.json").write_text(json.dumps(data), encoding="utf-8")
        found, _ = hosts_implied.read(self.projects, self.git)
        remote = next(h for h in found if h.name == "remote")
        self.assertEqual(remote.source, "demo turn.slots.remote; demo copies.host_env")
        self.assertNotIn("copies", [h.name for h in found])
        self.hosts_file.write_text(json.dumps({"hosts": {"linux1": SSH, "laptop": {**SSH, "address_env": "OTHER"}}}), encoding="utf-8")
        places = self.base / "places"
        place = host_place.place_lock(hosts.parse_host("linux1", SSH), places, "/w/a", {})
        self.assertTrue(place.take_now(False, "demo parity 6d4ac2d", lambda _: None))
        self.addCleanup(place.drop)
        hosts_state.mark_down("linux1", places)
        hosts_state.drain("laptop", places)
        code, lines, _ = self.listed()
        self.assertRegex(lines[0], r"^linux1 ssh linux on build places 1/1 \(demo parity 6d4ac2d\) down since \d\d:\d\d$")
        self.assertEqual(lines[1], "laptop ssh linux on build places 0/1 drained")
        self.assertFalse(any(line.startswith("remote ") or "overflow" in line for line in lines))

    def test_drain_and_resume_mark_a_filed_host_alone_and_say_what_changed(self):
        self.hosts_file.write_text(json.dumps({"hosts": {"linux1": SSH}}), encoding="utf-8")
        places = self.base / "places"
        rows = [("drain", "linux1", 0, "linux1 drained: no new step goes there until `hosts resume linux1`", True),
                ("drain", "linux1", 0, "linux1 is drained already", True),
                ("resume", "linux1", 0, "linux1 resumed: new steps go there again", False),
                ("resume", "linux1", 0, "linux1 is not drained", False),
                ("drain", "laptop", 2, "laptop is implied by demo turn.queues.verify.overflow, so the placer takes it with "
                                       "no drain mark: name it in hosts.json to drain it", False),
                ("drain", "nas", 2, "no host nas: `hosts list` names the hosts", False)]
        for cmd, name, code, says, marked in rows:
            with self.subTest(cmd=cmd, name=name), mock.patch("agent_tools.hosts_state.places_dir", return_value=places), \
                    mock.patch("agent_tools.hosts_cli.projects_path", return_value=self.projects), \
                    mock.patch("agent_tools.hosts_cli.hosts_implied.run_git", self.git):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    got = hosts_cli.main(cli_parser.build_parser()[0].parse_args(["hosts", cmd, name]))
                self.assertEqual((got, (out.getvalue() if code == 0 else err.getvalue()).strip()),
                                 (code, says if code == 0 else f"note: {says}"))
                self.assertEqual((places / "drain-linux1").exists(), marked)
        code, lines, _ = hosts_cli.mark("drain", "linux1", self.projects, self.hosts_file, places, self.git,
                                        live=lambda folder, now: True)
        self.assertEqual(lines, ["linux1 drained: no new step goes there until `hosts resume linux1`"])
        (places / "host-linux1.lock").mkdir()
        (places / "host-linux1.2.lock").mkdir()
        for live, ends in ((lambda folder, now: folder.name.endswith("2.lock"), "; 1 run there ends as before"),
                           (lambda folder, now: True, "; 2 runs there end as before")):
            with self.subTest(ends=ends):
                _, lines, _ = hosts_cli.mark("drain", "linux1", self.projects, self.hosts_file, places, self.git, live)
                self.assertEqual(lines, ["linux1 is drained already" + ends])

    def test_list_makes_no_network_call(self):
        calls = []

        def spy(argv, *a, **k):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 1, "", "")
        with mock.patch("subprocess.run", spy), mock.patch("subprocess.Popen", side_effect=AssertionError("no process")):
            code, lines, _ = hosts_cli.list_lines(self.projects, self.hosts_file, self.base / "places")
        self.assertEqual(code, 0)
        self.assertTrue(calls)
        self.assertTrue(all(argv[0] == "git" and "-C" in argv for argv in calls), calls)

    def test_a_broken_file_exits_2_naming_it_and_the_command_reads_it_beside_projects_json(self):
        self.hosts_file.write_text(json.dumps({"hosts": {"a": {**SSH, "address_env": "u@h"}}}), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = hosts_cli.main(SimpleNamespace(hosts_cmd="list"))
        self.assertEqual(code, 2)
        self.assertIn("hosts.a.address_env holds an address", err.getvalue())


class CheckTest(unittest.TestCase):
    LINUX = hosts.Host("linux1", "ssh", "linux", address_env="LINUX1_HOST", src="$HOME/src/{project}",
                       lock="$HOME/{project}-turn.lock", tools=("cmake",))
    LAPTOP = hosts.Host("laptop1", "ssh", "windows", address_env="LAPTOP1_HOST", connect_timeout_s=5)

    def run_check(self, names, answers, environ=None):
        seen = []

        def fake(argv, timeout):
            seen.append(argv)
            return answers[argv[-2]]
        clock = iter([10.0, 11.2] * 4)
        env = {"LINUX1_HOST": "u@h1", "LAPTOP1_HOST": "u@h2"} if environ is None else environ
        code, lines = hosts_check.check([self.LINUX, self.LAPTOP], names, ("demo",), env, fake, lambda: next(clock))
        return code, lines, seen

    def test_up_and_down_lines_and_the_exit_of_a_named_host(self):
        up = (0, "mem 11848909\npath ok 0\npath ok 1\ntool ok cmake\n")
        down = (255, "")
        code, lines, seen = self.run_check([], {"u@h1": up, "u@h2": down})
        self.assertEqual((code, lines), (0, ["linux1 up 1.2 s, free 11.3 GB, src ok, lock ok, tools ok",
                                             "laptop1 down: ssh exit 255, no answer in 5 s"]))
        self.assertEqual(seen[0][:4], ["ssh", "-n", "-o", "BatchMode=yes"])
        self.assertIn('[ -e "$HOME"/src/demo ]', seen[0][-1])
        self.assertTrue(seen[1][-1].startswith("powershell -NoProfile -NonInteractive -EncodedCommand "))
        rows = [(["laptop1"], 1), (["linux1"], 0)]
        for names, exit_code in rows:
            with self.subTest(names=names):
                self.assertEqual(self.run_check(names, {"u@h1": up, "u@h2": down})[0], exit_code)
        code, lines, _ = self.run_check(["linux1"], {"u@h1": (0, "path missing 0\npath ok 1\ntool missing cmake\n")})
        self.assertEqual(lines, ["linux1 up 1.2 s, free ?, src missing (demo), lock ok, tools missing cmake"])

    def test_an_unset_variable_or_an_unknown_name(self):
        code, lines, seen = self.run_check(["laptop1"], {}, environ={})
        self.assertEqual((code, lines, seen), (1, ["laptop1 down: LAPTOP1_HOST is not set"], []))
        code, lines, _ = self.run_check(["nas"], {})
        self.assertEqual((code, lines), (2, ["hosts check: no host named nas: the hosts are linux1, laptop1"]))


if __name__ == "__main__":
    unittest.main()
