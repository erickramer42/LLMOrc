"""agent_tools mutate-changed: a project's mutation gate on a branch's changed lines through stub scripts, a fake WSL and the real test lock."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import re
import shlex
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import mutate_changed  # noqa: E402
from tests.test_agent_lanes import LANES, ProjectCase, call, git  # noqa: E402

HEAD = """import json, os, pathlib, sys
ctl = json.loads(pathlib.Path(os.environ["MUT_CTL"]).read_text(encoding="utf-8"))
def note(*words):
    with open(ctl["calls"], "a", encoding="utf-8") as f:
        f.write(json.dumps(list(words)) + "\\n")
"""
MUT_GATE = HEAD + """note("mut_gate", *sys.argv[1:])
cmd = sys.argv[1]
if cmd == "selftest":
    raise SystemExit(ctl.get("selftest", 0))
if cmd == "plan":
    pathlib.Path(sys.argv[4]).write_text(json.dumps(ctl.get("entries") or [{}] * ctl["lines"]), encoding="utf-8")
    print("\\n".join(ctl.get("plan_out", [])))
    raise SystemExit(ctl.get("plan", 0))
print("\\n".join(ctl.get("judge_out", [])))
raise SystemExit(ctl.get("judge", 0))
"""
MUT_LINES = HEAD + """note("mut_lines", os.getcwd(), [os.path.isdir(ctl["lock"]), os.path.isdir(ctl["build"])], *sys.argv[1:])
if "plan_copy" in ctl:
    pathlib.Path(ctl["plan_copy"]).write_text(pathlib.Path(sys.argv[sys.argv.index("--plan") + 1]).read_text(encoding="utf-8"), encoding="utf-8")
if "out" in ctl:
    pathlib.Path(sys.argv[sys.argv.index("--out") + 1]).write_text(ctl.get("out_raw") or json.dumps(ctl["out"]), encoding="utf-8")
print(ctl.get("lines_log", ""))
raise SystemExit(ctl.get("lines_rc", 0))
"""
WSL = HEAD + """import re, subprocess, shutil
script = sys.argv[1]
if script == "vcan-check":
    note("vcan")
    raise SystemExit(ctl.get("vcan", 0))
if os.name == "nt":
    script = re.sub(r"/mnt/([a-z])/", lambda m: m.group(1).upper() + ":/", script)
raise SystemExit(subprocess.call([shutil.which("bash"), "-c", script]))
"""
SYNC = HEAD + """note("sync", os.getcwd(), os.environ.get("HAVNE_WSL_SRC"))
print(ctl.get("sync_out", ""))
raise SystemExit(ctl.get("sync", 0))
"""
CLEAN = {"lines": 2, "out": {"core/src/a.cpp:3": {"mutant": "x", "cand_kills": ["T.a"], "cases_run": 1}},
         "judge_out": ["2 lines planned, 2 judged, 0 survived"]}
SURVIVOR = CLEAN | {"judge": 1, "out": {"core/src/a.cpp:3": {"mutant": "y", "cases_run": 7}},
                    "judge_out": ["::error file=core/src/a.cpp,line=3::surviving mutant (7 cases ran and passed): y",
                                  "SURVIVED core/src/a.cpp:3: y", "2 lines planned, 2 judged, 1 survived"]}


class MutateCase(ProjectCase):
    def setUp(self):
        super().setUp()
        self.fake = self.dir / "fake"
        self.fake.mkdir()
        self.state = self.dir / "state-dir"
        for name, text in (("wsl.py", WSL), ("sync.py", SYNC)):
            (self.fake / name).write_text(text, encoding="utf-8")
        (self.root / "scripts").mkdir()
        (self.root / "scripts" / "mut_gate.py").write_text(MUT_GATE, encoding="utf-8")
        (self.root / "scripts" / "mut_lines.py").write_text(MUT_LINES, encoding="utf-8")
        self.track()
        git(self.root, "branch", "trunk")
        (self.root / "feature.txt").write_text("x\n", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "feature")
        self.base = git(self.root, "rev-parse", "trunk")
        self.calls_file = self.dir / "calls.log"
        self.ctl_file = self.dir / "ctl.json"
        self.lanes()
        patch = mock.patch.dict(os.environ, {"MUT_CTL": str(self.ctl_file)})
        patch.start()
        self.addCleanup(patch.stop)

    def lanes(self, **change):
        mutate = {"queue": "linux", "src_env": "HAVNE_WSL_SRC", "base": "trunk", "jobs": 3,
                  "python": shlex.quote(Path(sys.executable).as_posix()),
                  "sync": [sys.executable, str(self.fake / "sync.py")],
                  "wsl": [sys.executable, str(self.fake / "wsl.py")],
                  "vcan_check": "vcan-check", "vcan_fix": "bash {main}/linux.sh vcan", "device": "vcan0"} | change
        turn = {"queues": {"linux": {"test": ["t"], "env": {"HAVNE_WSL_SRC": self.root.as_posix()}}}}
        self.write_lanes(LANES | {"turn": turn, "status": {"verify_dir": str(self.state)}, "mutate": mutate})

    def ctl(self, **change):
        data = {"calls": str(self.calls_file), "lock": str(self.state / "linux.lock"),
                "build": str(self.state / "build.lock")} | change
        self.ctl_file.write_text(json.dumps(data), encoding="utf-8")

    def calls(self):
        if not self.calls_file.is_file():
            return []
        return [json.loads(x) for x in self.calls_file.read_text(encoding="utf-8").splitlines()]

    def names(self):
        return [c[0] for c in self.calls()]

    def mutate(self, *extra):
        return call("mutate-changed", "--repo", str(self.root), *extra)


class RunTests(MutateCase):
    def test_zero_planned_lines_exit_0_at_once_before_wsl_is_touched(self):
        self.ctl(lines=0)
        status, out, _ = self.mutate()
        self.assertEqual((status, out.strip()), (0, "plan: 0 lines"))
        self.assertEqual(self.names(), ["mut_gate", "mut_gate"])

    def test_a_clean_run_passes_each_script_its_arguments_in_ci_order_and_exits_0(self):
        self.ctl(**CLEAN)
        status, out, err = self.mutate()
        self.assertEqual((status, err), (0, ""))
        self.assertEqual(out.splitlines(), ["plan: 2 lines", "2 lines planned, 2 judged, 0 survived"])
        calls = self.calls()
        self.assertEqual([c[:2] for c in calls[:2]], [["mut_gate", "selftest"], ["mut_gate", "plan"]])
        plan = calls[1]
        self.assertEqual((plan[2], plan[3], plan[5:]), (self.base, "HEAD", ["--cap", "40"]))
        self.assertTrue(plan[4].endswith("plan.json"))
        self.assertEqual([c[0] for c in calls[2:]], ["vcan", "sync", "mut_lines", "mut_gate"])
        sync = calls[3]
        self.assertEqual((Path(sync[1]).resolve(), sync[2]), (self.root.resolve(), self.root.as_posix()))
        lines = calls[4]
        self.assertEqual((Path(lines[1]).resolve(), lines[3:5]), (self.root.resolve(), ["run", "--tree"]))
        rest = lines[5:]
        self.assertEqual(rest[0], ".")
        flags = dict(zip(rest[1::2], rest[2::2]))
        self.assertEqual((flags["--timeout"], flags["--jobs"]), ("120", "3"))
        self.assertNotIn("--shard", rest)
        self.assertTrue(flags["--plan"].endswith("plan.json") and flags["--out"].endswith("mut-gate.json"))
        self.assertEqual(calls[5][:2], ["mut_gate", "judge"])
        self.assertEqual([Path(x).as_posix() for x in calls[5][2:]], [flags["--plan"], flags["--out"]])

    def test_the_mutation_runs_inside_the_machines_test_lock_and_build_slot_and_frees_them(self):
        self.ctl(**CLEAN)
        self.assertEqual(self.mutate()[0], 0)
        ran = next(c for c in self.calls() if c[0] == "mut_lines")
        self.assertEqual(ran[2], [True, True])
        self.assertFalse((self.state / "linux.lock").exists())
        self.assertFalse((self.state / "build.lock").exists())

    def test_a_judged_survivor_exits_1_with_its_line_mutant_and_cases_run(self):
        self.ctl(**SURVIVOR)
        status, out, _ = self.mutate()
        self.assertEqual(status, 1)
        self.assertEqual(out.splitlines(), ["plan: 2 lines", "survived core/src/a.cpp:3: y (7 cases ran)",
                                            "2 lines planned, 2 judged, 1 survived"])

    def test_json_names_the_survivors_and_the_status(self):
        self.ctl(**SURVIVOR)
        status, out, _ = self.mutate("--json")
        data = json.loads(out)
        self.assertEqual((status, data["rc"], data["planned"]), (1, 1, 2))
        self.assertEqual(data["survivors"], [{"file": "core/src/a.cpp", "line": 3, "mutant": "y", "cases_run": 7}])

    def test_lines_past_the_cap_are_listed_and_do_not_fail(self):
        self.ctl(**CLEAN | {"plan_out": ["::warning file=core/src/c.cpp,line=4::past the gate's cap of 40 lines: not mutated"]})
        status, out, _ = self.mutate()
        self.assertEqual(status, 0)
        self.assertEqual(out.splitlines(), ["plan: 2 lines", "not mutated, past the cap of 40: core/src/c.cpp:4",
                                            "2 lines planned, 2 judged, 0 survived"])

    def test_a_planned_line_the_judge_did_not_judge_is_incomplete_exit_3_never_clean(self):
        warn = "::warning file=core/src/b.cpp,line=9::not judged inside the gate's time cap"
        self.ctl(**CLEAN | {"judge_out": [warn, "2 lines planned, 1 judged, 0 survived"]})
        status, out, _ = self.mutate("--json")
        data = json.loads(out)
        self.assertEqual((status, data["rc"], data["unjudged"]), (3, 3, ["core/src/b.cpp:9"]))
        status, out, _ = self.mutate()
        self.assertEqual((status, out.splitlines()), (3, [
            "plan: 2 lines", "not judged inside the time cap: core/src/b.cpp:9",
            "incomplete: 1 of 2 lines not judged; raise mutate.stop_after or run again",
            "2 lines planned, 1 judged, 0 survived"]))

    def test_a_survivor_with_unjudged_lines_is_still_exit_1(self):
        warn = "::warning file=core/src/b.cpp,line=9::not judged inside the gate's time cap"
        self.ctl(**SURVIVOR | {"judge_out": [warn, *SURVIVOR["judge_out"]]})
        self.assertEqual(self.mutate()[0], 1)

    def test_the_time_cap_defaults_to_ci_four_shards_of_1200_seconds(self):
        self.ctl(**CLEAN)
        self.mutate()
        rest = next(c for c in self.calls() if c[0] == "mut_lines")[5:]
        self.assertEqual(dict(zip(rest[1::2], rest[2::2]))["--stop-after"], "4800")
        self.lanes(stop_after=900)
        self.calls_file.unlink()
        self.mutate()
        rest = next(c for c in self.calls() if c[0] == "mut_lines")[5:]
        self.assertEqual(dict(zip(rest[1::2], rest[2::2]))["--stop-after"], "900")

    def test_base_is_the_flag_else_the_projects_setting(self):
        self.ctl(**CLEAN)
        git(self.root, "branch", "other", "HEAD~1")
        (self.root / "g.txt").write_text("g\n", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "g")
        self.mutate()
        self.assertEqual(self.calls()[1][2], self.base)
        self.calls_file.unlink()
        self.mutate("--base", "HEAD~1")
        self.assertEqual(self.calls()[1][2], git(self.root, "rev-parse", "HEAD~1"))


class DeviceTests(MutateCase):
    ENTRIES = [{"file": "core/src/can.cpp", "line": 4, "cands": ["SocketCanBusTest.Opens"], "remaining": []},
               {"file": "core/src/a.cpp", "line": 3, "cands": ["ParserTest"], "remaining": []},
               {"file": "core/src/b.cpp", "line": 9, "cands": ["ParserTest"], "remaining": ["SimBusTest"]}]

    def setUp(self):
        super().setUp()
        self.lanes(device_tests=[r"^(SocketCanBus|SimBus)Test(\.|$)"])
        self.copy = self.dir / "plan-seen.json"

    def test_a_down_device_skips_only_the_lines_whose_tests_need_it_and_the_rest_still_run(self):
        skips = ["skipped, vcan0 is down: core/src/can.cpp:4 (needs SocketCanBusTest.Opens)",
                 "skipped, vcan0 is down: core/src/b.cpp:9 (needs SimBusTest)"]
        for name, judged, rc, last in (
                ("the rest clean", CLEAN, 3, r"incomplete: 2 of 3 lines skipped; run `bash .*linux\.sh vcan`"),
                ("a survivor in the rest", SURVIVOR, 1, "^2 lines planned, 2 judged, 1 survived$")):
            with self.subTest(name):
                self.ctl(**judged | {"vcan": 1, "entries": self.ENTRIES, "plan_copy": str(self.copy)})
                status, out, err = self.mutate()
                self.assertEqual((status, err), (rc, ""))
                self.assertEqual([c[0] for c in self.calls()[-4:]], ["vcan", "sync", "mut_lines", "mut_gate"])
                self.assertEqual(json.loads(self.copy.read_text(encoding="utf-8")), self.ENTRIES[1:2])
                lines = out.splitlines()
                self.assertTrue(set(skips) <= set(lines))
                self.assertRegex(lines[-1] if rc == 1 else lines[-2], last)

    def test_json_names_each_skipped_line_with_the_tests_that_need_the_device(self):
        self.ctl(**CLEAN | {"vcan": 1, "entries": self.ENTRIES})
        status, out, _ = self.mutate("--json")
        self.assertEqual(status, 3)
        self.assertEqual(json.loads(out)["skipped"],
                         [{"file": "core/src/can.cpp", "line": 4, "tests": ["SocketCanBusTest.Opens"]},
                          {"file": "core/src/b.cpp", "line": 9, "tests": ["SimBusTest"]}])

    def test_every_line_needing_the_device_runs_no_copy_and_no_mutation(self):
        self.ctl(**CLEAN | {"vcan": 1, "entries": [self.ENTRIES[0]]})
        status, out, _ = self.mutate()
        self.assertEqual(status, 3)
        self.assertEqual(self.names(), ["mut_gate", "mut_gate", "vcan"])
        self.assertIn("skipped, vcan0 is down: core/src/can.cpp:4 (needs SocketCanBusTest.Opens)", out)

    def test_an_up_device_mutates_every_line(self):
        self.ctl(**CLEAN | {"entries": self.ENTRIES, "plan_copy": str(self.copy)})
        self.assertEqual(self.mutate()[0], 0)
        self.assertEqual(json.loads(self.copy.read_text(encoding="utf-8")), self.ENTRIES)


class CannotRunTests(MutateCase):
    def fails(self, ctl, says, ran, *extra):
        self.ctl(**CLEAN | ctl)
        status, out, err = self.mutate(*extra)
        self.assertEqual((status, out), (2, ""))
        self.assertRegex(err, says)
        self.assertEqual(self.names(), ran)
        self.assertFalse((self.state / "linux.lock").exists())

    def test_each_failure_exits_2_with_its_reason_and_runs_no_later_step(self):
        gate = ["mut_gate"]
        cases = [({"selftest": 1}, "selftest failed", gate),
                 ({"plan": 3, "plan_out": ["bad range"]}, "plan failed: bad range", gate * 2),
                 ({"vcan": 1}, r"vcan0 is down in WSL: run `bash .*linux\.sh vcan`", gate * 2 + ["vcan"]),
                 ({"sync": 4, "sync_out": "no rsync"}, "copy to WSL failed: no rsync", gate * 2 + ["vcan", "sync"]),
                 ({"lines_rc": 1, "lines_log": "cmake: no compiler"}, "mut_lines exited 1: cmake: no compiler",
                  gate * 2 + ["vcan", "sync", "mut_lines"]),
                 ({"judge": 2}, "judge failed", gate * 2 + ["vcan", "sync", "mut_lines", "mut_gate"])]
        for ctl, says, ran in cases:
            with self.subTest(says):
                if self.calls_file.is_file():
                    self.calls_file.unlink()
                self.fails(ctl, says, ran)

    def test_a_corrupt_verdicts_file_exits_2_with_the_reason_not_a_traceback(self):
        self.ctl(**CLEAN | {"out_raw": "{broken"})
        status, out, err = self.mutate()
        self.assertEqual((status, out), (2, ""))
        self.assertIn("verdicts file cannot be read", err)
        self.assertEqual(self.names()[-1], "mut_lines")

    def test_a_judge_that_exits_1_without_naming_a_survivor_is_a_failure_to_judge(self):
        self.ctl(**CLEAN | {"judge": 1, "judge_out": ["Traceback (most recent call last):", "ValueError: boom"]})
        status, _, err = self.mutate()
        self.assertEqual(status, 2)
        self.assertIn("without naming a survivor: Traceback", err)

    def test_no_verdicts_file_is_never_judged_clean(self):
        self.ctl(lines=2, judge_out=["2 lines planned, 0 judged, 0 survived"])
        status, _, err = self.mutate()
        self.assertEqual(status, 2)
        self.assertIn("wrote no verdicts", err)
        self.assertEqual(self.names()[-1], "mut_lines")

    def test_uncommitted_tracked_changes_are_refused_before_any_script_runs(self):
        (self.root / "feature.txt").write_text("changed\n", encoding="utf-8")
        self.fails({}, "uncommitted tracked changes", [])

    def test_a_base_with_no_merge_base_is_refused(self):
        self.fails({}, "no merge base of nope and HEAD", [], "--base", "nope")

    def test_wsl_that_cannot_start_is_not_reported_as_vcan_down(self):
        self.lanes(wsl=["no-such-wsl-binary-for-test"])
        self.fails({}, "WSL did not answer", ["mut_gate", "mut_gate"])


class ConfigTests(MutateCase):
    def test_each_bad_mutate_section_is_refused_with_the_fix(self):
        cases = [({"queue": ""}, "queue is a non-empty string"), ({"sync": []}, "sync is a non-empty list"),
                 ({"jobs": 0}, "jobs is a whole number"), ({"cap": True}, "cap is a whole number"),
                 ({"wsl": ["wsl.exe", "{lane}"]}, r"names \{lane\}"), ({"extra": 1}, "has extra; it takes"),
                 ({"device_tests": ["("]}, "device_tests has a bad regex"),
                 ({"device_tests": []}, "device_tests is a non-empty list of regexes")]
        for change, says in cases:
            with self.subTest(says):
                self.lanes(**change)
                self.ctl(**CLEAN)
                status, _, err = self.mutate()
                self.assertEqual(status, 2)
                self.assertRegex(err, says)
        self.assertEqual(self.calls(), [])

    def test_a_missing_section_or_key_names_what_to_add(self):
        self.write_lanes(LANES)
        self.assertIn("no mutate section", self.mutate()[2])
        self.write_lanes(LANES | {"mutate": {"queue": "linux"}})
        self.assertIn("lacks src_env, sync, wsl, vcan_check, vcan_fix", self.mutate()[2])

    def test_a_project_that_cannot_be_read_exits_2_with_the_reason(self):
        status, out, err = call("mutate-changed", "--project", "nope", "--repo", str(self.root))
        self.assertEqual((status, out), (2, ""))
        self.assertTrue(err.startswith("cannot mutate: "))

    def test_a_queue_env_without_the_trees_path_is_refused_when_lines_are_planned(self):
        self.lanes(src_env="OTHER")
        self.ctl(**CLEAN)
        status, _, err = self.mutate()
        self.assertEqual(status, 2)
        self.assertIn("env has no OTHER", err)

    def test_havnes_lanes_json_mutate_section_loads(self):
        cfg = mutate_changed.load_config(SimpleNamespace(profile=REPO_ROOT / "profiles" / "havne"))
        self.assertEqual((cfg.queue, cfg.src_env, cfg.wsl[0], cfg.device), ("linux", "HAVNE_WSL_SRC", "wsl.exe", "vcan0"))
        for name, bound in (("SocketCanBusTest.Opens", True), ("SimCarBusTest", True), ("IsoTpConformanceTest.Frames", True),
                            ("SocketCanTest.Parses", False), ("SocketCanSendTest", False), ("SimTest", False)):
            with self.subTest(name):
                self.assertEqual(any(re.search(p, name) for p in cfg.device_tests), bound)

    def test_a_windows_path_is_mounted_as_wsl_does_and_others_are_kept(self):
        for text, want in (("E:/src/x", "/mnt/e/src/x"), ("c:/work/a b", "/mnt/c/work/a b"),
                           ("/srv/a/x", "/srv/a/x")):
            with self.subTest(text):
                self.assertEqual(mutate_changed.wsl_path(text), want)


if __name__ == "__main__":
    unittest.main()
