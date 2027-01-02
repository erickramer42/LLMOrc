"""precheck.parity: the mode switch, the coverage and mutation steps, the local-against-CI log, and the hook's extra results."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import (  # noqa: E402
    cli_precheck,  # noqa: E402
    lane_config,
    mutate_changed,
    parity,
    parity_config,
    precheck,
    precheck_hook,
)
from agent_tools.precheck import Result  # noqa: E402
from tests.test_agent_precheck import BASE, HEAD, FakeRun, Repo  # noqa: E402
from tests.test_agent_precheck_pass import git  # noqa: E402

SECTION = {"mode": "warn", "paths": [r"^(core|cli|app)/.+\.(cpp|h)$"], "queue": "linux", "src_env": "SRC",
           "sync": [sys.executable, "-c", "pass"], "wsl": ["wsl.exe", "-e", "bash", "-lc"],
           "build": "ctest -R {ctest} && gcov {report}",
           "judge": ["python3", "-P", "scripts/diff_cover.py", "judge", "{base}", "{head}", "{report}"],
           "ci_jobs": {"diff-coverage": "diff-coverage"}}
DAY = date(2026, 12, 17)


class Config(unittest.TestCase):
    def test_a_valid_section_is_accepted_and_each_bad_one_names_its_key(self):
        self.assertEqual(parity_config.problem(SECTION), "")
        for name, change, says in (
                ("not an object", [], "parity is an object"),
                ("an unknown key", {"x": 1}, "parity has x"),
                ("no mode", {"mode": None}, "parity lacks mode"),
                ("a bad mode", {"mode": "loud"}, "parity.mode is one of"),
                ("auto without since", {"mode": "auto"}, "needs parity.since"),
                ("auto with a bad date", {"mode": "auto", "since": "12-17"}, "needs parity.since"),
                ("a negative window", {"warn_days": -1}, "warn_days is a whole number"),
                ("no pairs needed", {"min_pairs": 0}, "min_pairs is a whole number, 1 or more"),
                ("a negative allowance", {"max_false_alarms": -1}, "max_false_alarms is a whole number, 0 or more"),
                ("an unknown step", {"steps": ["lint"]}, "parity.steps is a list of"),
                ("empty paths", {"paths": []}, "parity.paths is a non-empty list"),
                ("a bad regex", {"paths": ["("]}, "parity.paths has a bad regex"),
                ("a bad safety regex", {"mutate_paths": ["("]}, "parity.mutate_paths has a bad regex"),
                ("empty safety paths", {"mutate_paths": []}, "parity.mutate_paths is a non-empty list"),
                ("no time bound", {"mutate_stop_after": 0}, "parity.mutate_stop_after is a whole number"),
                ("a text time bound", {"mutate_stop_after": "900"}, "parity.mutate_stop_after is a whole number"),
                ("an unknown build place", {"build": "run {nope}"}, "parity.build names {nope}"),
                ("an unknown judge place", {"judge": ["j", "{ctest}"]}, "parity.judge names {ctest}"),
                ("an unknown CI check", {"ci_jobs": {"lint": "x"}}, "parity.ci_jobs maps"),
                ("no build jobs", {"jobs": 0}, "parity.jobs is a whole number"),
                ("a text for jobs", {"jobs": "4", "build": "make -j {jobs}"}, "parity.jobs is a whole number"),
                ("jobs a build never takes", {"jobs": 4}, "parity.build has no {jobs}"),
                ("a reuse with no no-code paths", {"mutate_reuse": {"comments": ["x"]}}, "parity.mutate_reuse is an object"),
                ("a reuse with an unknown key", {"mutate_reuse": {"no_code": ["x"], "tests": ["y"]}},
                 "parity.mutate_reuse is an object"),
                ("empty reuse markers", {"mutate_reuse": {"no_code": ["x"], "markers": []}},
                 "parity.mutate_reuse.markers is a non-empty list"),
                ("a bad reuse regex", {"mutate_reuse": {"no_code": ["x"], "comments": ["("]}},
                 "parity.mutate_reuse.comments has a bad regex")):
            with self.subTest(name):
                bad = change if isinstance(change, list) else {**SECTION, **change}
                if isinstance(change, dict) and change.get("mode", 1) is None:
                    bad = {k: v for k, v in SECTION.items() if k != "mode"}
                self.assertIn(says, parity_config.problem(bad))

    def test_lanes_json_refuses_a_bad_parity_section(self):
        proj = SimpleNamespace(profile=None, name="p")
        with tempfile.TemporaryDirectory() as tmp:
            proj.profile = Path(tmp)
            (Path(tmp) / "lanes.json").write_text(json.dumps({"precheck": {"parity": {**SECTION, "mode": "loud"}}}),
                                                  encoding="utf-8")
            with self.assertRaisesRegex(lane_config.LaneConfigError, "precheck.parity.mode is one of"):
                lane_config.precheck(proj)
            (Path(tmp) / "lanes.json").write_text(json.dumps({"precheck": {"parity": SECTION}}), encoding="utf-8")
            self.assertEqual(lane_config.precheck(proj), {"parity": SECTION})


    def test_an_unreadable_lanes_json_raises_never_an_empty_section(self):
        for name, text in (("a trailing comma", '{"precheck": {"generated": {"fail": true, "files": []}},}'),
                           ("a top-level list", "[]"), ("an empty file", "")):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                proj = SimpleNamespace(profile=Path(tmp), name="p")
                (Path(tmp) / "lanes.json").write_text(text, encoding="utf-8")
                with self.assertRaises(lane_config.LaneConfigError):
                    lane_config.precheck(proj)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(lane_config.precheck(SimpleNamespace(profile=Path(tmp), name="p")), {})


def evidence(pairs=0, false_alarms=0, unread=False):
    return lambda: parity_config.Evidence(pairs, false_alarms, unread)


class Mode(unittest.TestCase):
    AUTO = {**SECTION, "mode": "auto", "since": "2026-12-17"}

    def test_auto_warns_for_the_window_and_reads_no_evidence_in_it(self):
        def never():
            raise AssertionError("the log was read inside the window")
        for today in (date(2026, 12, 17), date(2026, 12, 23)):
            self.assertEqual(parity_config.decide(self.AUTO, today, never), ("warn", "until 2026-12-24"))
        self.assertEqual(parity_config.decide({**self.AUTO, "warn_days": 2}, date(2026, 12, 19), evidence(10, 0))[0], "block")

    def test_after_the_window_it_blocks_only_on_enough_pairs_and_few_false_alarms_and_a_readable_ci(self):
        after = date(2026, 12, 24)
        for name, found, mode in (("10 pairs, 1 false alarm", evidence(10, 1), "block"),
                                  ("more pairs", evidence(30, 0), "block"),
                                  ("9 pairs", evidence(9, 0), "warn"),
                                  ("2 false alarms", evidence(40, 2), "warn"),
                                  ("a CI read failed", evidence(40, 0, True), "warn"),
                                  ("an empty log", evidence(), "warn")):
            with self.subTest(name):
                got, why = parity_config.decide(self.AUTO, after, found)
                self.assertEqual(got, mode)
                self.assertEqual(" compared diff-coverage pairs (need 10)" in why, True)

    def test_the_two_numbers_come_from_the_section(self):
        section = {**self.AUTO, "min_pairs": 3, "max_false_alarms": 0}
        self.assertEqual(parity_config.decide(section, date(2027, 1, 1), evidence(3, 0))[0], "block")
        self.assertEqual(parity_config.decide(section, date(2027, 1, 1), evidence(3, 1))[0], "warn")
        self.assertEqual(parity_config.decide(section, date(2027, 1, 1), evidence(2, 0))[0], "warn")

    def test_a_fixed_mode_ignores_the_date_and_the_log(self):
        for mode in ("warn", "block"):
            self.assertEqual(parity_config.decide({**SECTION, "mode": mode}, date(2030, 1, 1), evidence()), (mode, ""))

    def test_the_generated_checks_fail_only_when_the_mode_blocks(self):
        files = {"files": [{"name": "x"}]}
        self.assertEqual(parity_config.generated_for(files, "warn"), files)
        self.assertEqual(parity_config.generated_for(files, "block"), {**files, "fail": True})


class Steps(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.work = Path(self.dir.name) / "work"
        self.work.mkdir()
        self.repo = Path(self.dir.name) / "repo"
        self.repo.mkdir()
        self.calls = []
        patches = [mock.patch.object(parity.tempfile, "mkdtemp", side_effect=self.make_work),
                   mock.patch.object(parity.affected, "find", return_value=SimpleNamespace(ctest=["Core.a", "Core.b"])),
                   mock.patch.object(parity.mutate_changed, "_range", return_value=BASE),
                   mock.patch.object(parity.turn, "main_tree", return_value="/main"),
                   mock.patch.object(parity.turn, "load",
                                     return_value=(Path("/state"), SimpleNamespace(env={"SRC": "$HOME/src/{tree}"})))]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def make_work(self, **kw):
        self.work.mkdir(exist_ok=True)
        return str(self.work)

    def locked(self, rc=0, report=True):
        def run(root, plan, top, env, argv, proj):
            self.calls.append(argv)
            if report:
                (self.work / "report.json").write_text("{}", encoding="utf-8")
            (self.work / "build.log").write_text("noise\nFAILED: core\n", encoding="utf-8")
            return rc
        return run

    def coverage(self, fake, locked, section=SECTION):
        return parity.coverage_checks(SimpleNamespace(), str(self.repo), BASE, HEAD, section, fake, locked)

    def test_the_suites_run_under_the_lock_with_coverage_and_the_judge_reads_the_report(self):
        fake = FakeRun(changed=["core/src/a.cpp", "docs/x.md"], scripts={"diff_cover.py judge": (0, "90.0%\n")})
        got = self.coverage(fake, self.locked())
        self.assertEqual([(r.name, r.status) for r in got], [("affected-suites", "pass"), ("diff-coverage", "pass")])
        script = self.calls[0][-1]
        self.assertEqual(self.calls[0][:4], SECTION["wsl"])
        self.assertIn(r"ctest -R '^(Core\.a$|Core\.b$)' && gcov", script)
        judge = [c for c in fake.calls if "diff_cover.py" in " ".join(c)][0]
        self.assertEqual(judge[2:], ["scripts/diff_cover.py", "judge", BASE, HEAD, str(self.work / "report.json")])
        self.assertFalse(self.work.exists())

    def test_the_build_takes_the_configured_job_cap_and_the_machines_cores_without_one(self):
        fake = FakeRun(changed=["core/src/a.cpp"], scripts={"diff_cover.py judge": (0, "90.0%\n")})
        for name, extra, want in (("capped", {"jobs": 3}, "make -j 3 "), ("uncapped", {}, "make -j $(nproc) ")):
            with self.subTest(name):
                self.calls.clear()
                self.coverage(fake, self.locked(), {**SECTION, "build": "make -j {jobs} && ctest -R {ctest} && gcov {report}", **extra})
                self.assertIn(want, self.calls[0][-1])

    def test_the_build_runs_in_the_machines_build_slot(self):
        lock = SimpleNamespace()
        proj = SimpleNamespace(name="p")
        with mock.patch.object(mutate_changed.turn, "turn", return_value=SimpleNamespace(rc=0)) as run, \
                mock.patch.object(mutate_changed.turn, "slot_lock", return_value=lock), \
                mock.patch.object(mutate_changed.build_home, "attach") as attach, \
                mock.patch.object(mutate_changed, "_git", return_value=(0, "main")):
            mutate_changed._locked(Path("/state"), SimpleNamespace(queue="linux", stale_hours=6), str(self.repo), {}, ["x"], proj)
        self.assertIs(run.call_args.kwargs["with_build"], True)
        self.assertIs(run.call_args.kwargs["build"], lock)
        self.assertEqual(attach.call_args.args[:3], (lock, proj, str(self.repo)))

    def test_a_profile_with_a_build_home_reaches_the_build_slot_through_the_precheck(self):
        profile = Path(self.dir.name) / "profile"
        profile.mkdir()
        (profile / "lanes.json").write_text(
            json.dumps({"build_home": {"root": str(Path(self.dir.name) / "bh"), "trees": ["build"]}}), encoding="utf-8")
        proj = SimpleNamespace(name="demo", profile=profile, root=Path(self.dir.name) / "proj")
        slot = SimpleNamespace()
        fake = FakeRun(changed=["core/src/a.cpp"], scripts={"diff_cover.py judge": (0, "90.0%\n")})
        with mock.patch.object(mutate_changed.turn, "turn", return_value=SimpleNamespace(rc=0)), \
                mock.patch.object(mutate_changed.turn, "slot_lock", return_value=slot), \
                mock.patch.object(parity.turn, "load", return_value=(
                    Path("/state"), SimpleNamespace(env={"SRC": "$HOME/src/{tree}"}, queue="linux", stale_hours=6))), \
                mock.patch.object(mutate_changed.test_lock, "Queue"), \
                mock.patch.object(mutate_changed.test_lock, "who", return_value="w"), \
                mock.patch.object(mutate_changed, "_git", return_value=(0, "main")):
            got = parity.coverage_checks(proj, str(self.repo), BASE, HEAD, SECTION, fake)
        self.assertNotIn("cannot run", " ".join(got[0].detail))
        self.assertEqual(slot.env_extra["SCCACHE_DIR"], (Path(self.dir.name) / "bh" / "sccache").as_posix())

    def test_a_judge_failure_is_a_failure_with_its_lines_and_a_missing_judge_only_a_warning(self):
        for code, out, status in ((1, "::error file=core/a.cpp::changed lines no test ran: 4-9\n78.0%\n", "fail"),
                                  (127, "python3: not found", "warn")):
            with self.subTest(code=code):
                fake = FakeRun(changed=["core/src/a.cpp"], scripts={"diff_cover.py judge": (code, out)})
                got = self.coverage(fake, self.locked())
                self.assertEqual(got[1].status, status)
                self.assertTrue(any("no test ran: 4-9" in d or "not found" in d for d in got[1].detail))

    def test_a_failed_build_fails_the_suites_with_the_log_tail_and_runs_no_judge(self):
        fake = FakeRun(changed=["core/src/a.cpp"])
        got = self.coverage(fake, self.locked(rc=2, report=False))
        self.assertEqual([(r.name, r.status) for r in got], [("affected-suites", "fail"), ("diff-coverage", "skipped")])
        self.assertIn("FAILED: core", got[0].detail)
        self.assertFalse(any("diff_cover.py" in " ".join(c) for c in fake.calls))

    def test_a_run_that_wrote_no_report_is_not_judged_clean(self):
        got = self.coverage(FakeRun(changed=["core/src/a.cpp"]), self.locked(rc=0, report=False))
        self.assertEqual((got[0].status, got[1].status), ("fail", "skipped"))
        self.assertIn("wrote no coverage report", got[0].detail[0])

    def test_nothing_under_the_judged_paths_or_no_suite_builds_nothing(self):
        for name, files, ctest, says in (("docs only", ["docs/x.md", "core/README.md"], ["Core.a"], "no changed file"),
                                         ("no suite", ["core/src/a.cpp"], [], "no ctest suite")):
            with self.subTest(name), mock.patch.object(parity.affected, "find",
                                                       return_value=SimpleNamespace(ctest=ctest)):
                got = self.coverage(FakeRun(changed=files), self.locked())
                self.assertEqual([(r.name, r.status) for r in got], [("diff-coverage", "skipped")])
                self.assertIn(says, got[0].detail[0])
                self.assertEqual(self.calls, [])

    def test_a_dirty_tree_or_a_failed_copy_is_a_warning_not_a_pass(self):
        with mock.patch.object(parity.mutate_changed, "_range", side_effect=mutate_changed.MutateError("dirty")):
            got = self.coverage(FakeRun(changed=["core/src/a.cpp"]), self.locked())
        self.assertEqual([(r.status, r.detail) for r in got], [("warn", ["dirty"])])
        broken = {**SECTION, "sync": [sys.executable, "-c", "raise SystemExit(3)"]}
        got = self.coverage(FakeRun(changed=["core/src/a.cpp"]), self.locked(), broken)
        self.assertEqual((got[0].name, got[0].status), ("affected-suites", "warn"))
        self.assertIn("the copy to WSL failed", got[0].detail[0])
        self.assertEqual(self.calls, [])


class Mutate(unittest.TestCase):
    def check(self, report=None, error=None, files=("core/src/a.cpp",), free=32.0, section=None, floor=10.0):
        plan = SimpleNamespace(min_free_gb=floor)
        cfg = mutate_changed.Config("linux", "SRC", ["sync"], ["wsl"], "check", "fix")
        with mock.patch.object(parity.mutate_changed, "load_config", return_value=cfg),                 mock.patch.object(parity.turn, "load", return_value=(Path("/state"), plan)),                 mock.patch.object(parity.mutate_changed, "_run", return_value=report, side_effect=error) as ran:
            got = parity.mutate_check(SimpleNamespace(), "/repo", BASE, section or SECTION, HEAD, FakeRun(changed=files),
                                      lambda: free)
        self.ran = ran
        return got

    def test_each_exit_of_the_gate_has_its_own_status(self):
        def report(rc):
            return mutate_changed.Report(3, ["survived core/a.cpp:4: x"], [], "", rc, [])
        self.assertEqual(self.check(report(0)).status, "pass")
        self.assertEqual(self.check(report(mutate_changed.INCOMPLETE)).status, "warn")
        gone = self.check(error=mutate_changed.MutateError("WSL did not answer"))
        self.assertEqual((gone.status, gone.detail), ("warn", ["cannot mutate: WSL did not answer"]))

    def test_a_survivor_fails_with_its_line_and_the_test_to_add(self):
        survivor = {"file": "core/src/a.cpp", "line": 4, "mutant": "a < b -> a <= b", "cases_run": 7}
        report = mutate_changed.Report(3, ["survived core/src/a.cpp:4: a < b -> a <= b (7 cases ran)"], [survivor],
                                       "3 lines planned, 3 judged, 1 survived", 1, [])
        got = self.check(report)
        self.assertEqual(got.status, "fail")
        self.assertEqual(got.detail, ["plan: 3 lines",
                                      "core/src/a.cpp:4: a < b -> a <= b survived (7 cases ran): add a test that fails "
                                      "with this change, in a suite that runs core/src/a.cpp",
                                      "3 lines planned, 3 judged, 1 survived"])

    def test_no_changed_safety_file_runs_nothing_and_the_safety_area_is_the_projects_to_name(self):
        for name, files, section, ran in (
                ("outside the paths", ["docs/x.md"], SECTION, False),
                ("inside the paths", ["core/src/a.cpp"], SECTION, True),
                ("a narrower safety area", ["cli/main.cpp"], {**SECTION, "mutate_paths": [r"^core/src/"]}, False),
                ("a wider safety area", ["docs/x.md"], {**SECTION, "mutate_paths": [r"^docs/"]}, True)):
            with self.subTest(name):
                got = self.check(mutate_changed.Report(0, [], [], "", 0, []), files=files, section=section)
                self.assertEqual((got.status == "skipped", self.ran.called), (not ran, ran))
                self.assertEqual(len(got.detail), 1)

    def test_memory_under_the_floor_skips_with_one_line_and_runs_nothing(self):
        got = self.check(free=4.0)
        self.assertEqual((got.status, len(got.detail), self.ran.called), ("skipped", 1, False))
        self.assertIn("4.0 GB free, 10 needed", got.detail[0])
        for name, kwargs in (("enough", {"free": 10.0}), ("unreadable", {"free": None}), ("no floor", {"floor": 0.0})):
            with self.subTest(name):
                self.check(mutate_changed.Report(0, [], [], "", 0, []), **kwargs)
                self.assertTrue(self.ran.called)

    def test_the_time_bound_is_the_sections_and_the_gates_own_when_there_is_none(self):
        clean = mutate_changed.Report(0, [], [], "", 0, [])
        self.check(clean, section={**SECTION, "mutate_stop_after": 900})
        self.assertEqual(self.ran.call_args.args[2].stop_after, 900)
        self.check(clean)
        self.assertEqual(self.ran.call_args.args[2].stop_after, 4800)


class MutatePass(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.repo = Path(self.dir.name) / "repo"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        self.base = self.commit("docs/x.md")
        self.section = {**SECTION, "log": str(Path(self.dir.name) / "parity.jsonl"), "steps": ["mutate"]}
        self.cfg = mutate_changed.Config("linux", "SRC", ["sync"], ["wsl"], "check", "fix")

    def commit(self, rel, text="x"):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(path.read_text(encoding="utf-8") + text if path.exists() else text, encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", rel)
        return git(self.repo, "rev-parse", "HEAD")

    def push(self, report, now=1_800_000_000.0, section=None, head="HEAD", run=None, base=None):
        plan = SimpleNamespace(min_free_gb=0.0)
        with mock.patch.object(parity.mutate_changed, "load_config", return_value=self.cfg), \
                mock.patch.object(parity.turn, "load", return_value=(Path("/state"), plan)), \
                mock.patch.object(parity.mutate_changed, "_run", return_value=report) as ran:
            found = parity.mutate_check(SimpleNamespace(name="p"), str(self.repo), base or self.base,
                                        section or self.section, head, run or precheck.run_process, lambda: 32.0,
                                        lambda: now)
        return found, ran.call_count

    def test_a_core_diffs_first_push_runs_the_gate_and_lists_every_survivor_in_one_result(self):
        self.commit("core/src/a.cpp")
        survivors = [{"file": "core/src/a.cpp", "line": n, "mutant": f"m{n}", "cases_run": 2} for n in (3, 8, 12)]
        report = mutate_changed.Report(3, [f"survived core/src/a.cpp:{n}: m{n} (2 cases ran)" for n in (3, 8, 12)],
                                       survivors, "3 lines planned, 3 judged, 3 survived", 1, [])
        with mock.patch.object(parity.mutate_changed, "_run", return_value=report) as ran, \
                mock.patch.object(parity.mutate_changed, "load_config", return_value=self.cfg), \
                mock.patch.object(parity.turn, "load", return_value=(Path("/state"), SimpleNamespace(min_free_gb=0.0))):
            got = parity.results(SimpleNamespace(name="p"), str(self.repo), self.base, "HEAD", self.section,
                                 precheck.run_process, "block", "")
        mutate = [r for r in got if r.name == "mutate"]
        self.assertEqual((ran.call_count, len(mutate), mutate[0].status), (1, 1, "fail"))
        self.assertEqual([line.split(" survived")[0] for line in mutate[0].detail if "add a test" in line],
                         ["core/src/a.cpp:3: m3", "core/src/a.cpp:8: m8", "core/src/a.cpp:12: m12"])

    def test_a_later_push_of_a_tree_that_passed_under_the_same_settings_does_not_run_it_again(self):
        clean = mutate_changed.Report(2, [], [], "", 0, [])
        first = self.commit("core/src/a.cpp")
        self.commit("core/src/b.cpp")
        self.assertEqual(self.push(clean), (Result("mutate", "pass", ["plan: 2 lines"]), 1))
        again, ran = self.push(clean, now=1_800_003_600.0)
        self.assertEqual((again.status, ran), ("pass", 0))
        self.assertIn("not run again", again.detail[0])
        self.assertEqual(self.push(clean, now=1_800_003_600.0, head=first)[1], 1)
        for name, change, want in (
                ("other settings", lambda: {**self.section, "mutate_stop_after": 900}, 1),
                ("a day later", lambda: None, 1),
                ("a new tree", lambda: self.commit("core/src/a.cpp", "y") and None, 1)):
            with self.subTest(name):
                section = change()
                now = 1_800_000_000.0 + (2 * 86400 if name == "a day later" else 60)
                self.assertEqual(self.push(clean, now, section)[1], want)

    def test_a_non_core_diff_or_a_gate_that_did_not_pass_stores_nothing_and_runs_again(self):
        self.assertEqual(self.push(mutate_changed.Report(0, [], [], "", 0, []))[0].status, "skipped")
        self.commit("core/src/a.cpp")
        for rc in (1, mutate_changed.INCOMPLETE):
            with self.subTest(rc):
                report = mutate_changed.Report(2, ["incomplete"], [], "", rc, [])
                self.push(report)
                self.assertEqual(self.push(report)[1], 1)


SOURCE = ("// Testing: FooTest,\n"
          "//   BarTest\n"
          "int f(int a) {\n"
          "    return a < 2;  // small\n"
          "}\n"
          "/* block\n"
          " * more\n"
          " */\n"
          "const char *s = \"// not a comment\";\n")
REUSE = {"no_code": [r"^docs/", r"^changelog\.d/"], "comments": [r"^core/.+\.(cpp|h)$"],
         "markers": ["Testing:", r"^\s*//\s{2,}\S"]}
TREE = {"core/src/a.cpp": SOURCE, "tests/a_test.cpp": "// case\nTEST(A, B) {}\n", "CMakeLists.txt": "# build\n",
        "scripts/mut_gate.py": "# gate\n", "scripts/mut_suite_map.json": "{}\n", "scripts/mut_equivalents.txt": "# none\n"}
CLEAN = mutate_changed.Report(2, [], [], "", 0, [])
NOW = 1_800_000_000.0


class MutateReuse(unittest.TestCase):
    commit, push = MutatePass.commit, MutatePass.push

    def setUp(self):
        MutatePass.setUp(self)
        self.section = {**self.section, "mutate_reuse": REUSE}

    def edit(self, files):
        for rel, text in files.items():
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text(text, encoding="utf-8", newline="\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "edit")
        return git(self.repo, "rev-parse", "HEAD")

    def judged(self):
        """A fresh repository: the base, a later docs commit, then the tree judged clean against the base."""
        self.repo = Path(tempfile.mkdtemp(dir=self.dir.name)) / "repo"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        self.base = self.commit("docs/x.md")
        self.later = self.commit("docs/n.md")
        head = self.edit(TREE)
        self.assertEqual(self.push(CLEAN), (Result("mutate", "pass", ["plan: 2 lines"]), 1))
        return head

    def test_a_push_whose_commits_since_the_judged_head_change_no_code_takes_its_pass_and_names_that_head(self):
        for name, files in (
                ("docs only", {"docs/y.md": "a link\n"}),
                ("a changelog entry and comment lines in a safety-area source",
                 {"changelog.d/x.txt": "x\n", "core/src/a.cpp": SOURCE.replace(" * more", " * more words").replace(
                     "/* block", "// why it is so\n\n/* block")})):
            with self.subTest(name):
                head = self.judged()
                self.edit(files)
                got, ran = self.push(CLEAN, NOW + 60)
                self.assertEqual((got.status, ran), ("pass", 0))
                self.assertEqual(got.detail, [f"{head[:12]} was judged at this merge base in the last day and the "
                                              "commits since change no code (parity.mutate_reuse): not run again"])

    def test_any_other_change_or_a_kept_verdict_that_does_not_serve_runs_the_gate(self):
        def failing(argv, cwd, env):
            return (128, "fatal: bad object") if "--name-status" in argv else precheck.run_process(argv, cwd, env)
        docs = {"docs/y.md": "a link\n"}
        failed = mutate_changed.Report(2, ["survived"], [], "", 1, [])
        torn = mutate_changed.Report(2, ["incomplete"], [], "", mutate_changed.INCOMPLETE, [])
        for name, files, kwargs, between in (
                ("code", {"core/src/a.cpp": SOURCE.replace("a < 2", "a < 3")}, {}, []),
                ("a trailing comment on a code line", {"core/src/a.cpp": SOURCE.replace("small", "tiny")}, {}, []),
                ("a comment in a test source", {"tests/a_test.cpp": "// a case\nTEST(A, B) {}\n"}, {}, []),
                ("the equivalents list", {"scripts/mut_equivalents.txt": "# one\n"}, {}, []),
                ("a mutation script and its suite map", {"scripts/mut_suite_map.json": "{\"a\": []}\n"}, {}, []),
                ("a build file's comment", {"CMakeLists.txt": "# the build\n"}, {}, []),
                ("a comment that holds a suppression", {"core/src/a.cpp": SOURCE + "// NOLINTNEXTLINE(x)\n"}, {}, []),
                ("a comment that holds a marker", {"core/src/a.cpp": SOURCE.replace("}\n", "}\n//   QuxTest\n")}, {}, []),
                ("a comment above a marker, which moves it", {"core/src/a.cpp": "// note\n" + SOURCE}, {}, []),
                ("a prose line in a block comment", {"core/src/a.cpp": SOURCE.replace(" * more", "   more")}, {}, []),
                ("a comment that does not close", {"core/src/a.cpp": SOURCE + "/* open\n"}, {}, []),
                ("a change that cannot be read", docs, {"run": failing}, []),
                ("a moved merge base", docs, {"base": "later"}, []),
                ("other gate settings", docs, {"section": {"mutate_stop_after": 900}}, []),
                ("other reuse settings", docs, {"section": {"mutate_reuse": {**REUSE, "markers": ["x"]}}}, []),
                ("the setting off", docs, {"section": {"mutate_reuse": None}}, []),
                ("a day later", docs, {"now": NOW + 2 * 86400}, []),
                ("a failed verdict since, its code taken out again", {**docs, "core/src/a.cpp": SOURCE}, {},
                 [({"core/src/a.cpp": SOURCE + "int g;\n"}, failed)]),
                ("an incomplete verdict since, its code taken out again", {**docs, "core/src/a.cpp": SOURCE}, {},
                 [({"core/src/a.cpp": SOURCE + "int g;\n"}, torn)]),
                ("a head a day after the judged one, past a skipped push", docs, {"now": NOW + 86400 + 3600},
                 [({"docs/z.md": "z\n"}, None)])):
            with self.subTest(name):
                self.judged()
                for change, report in between:
                    self.edit(change)
                    got, ran = self.push(report or CLEAN, NOW + 86400 - 60 if report is None else NOW + 60)
                    self.assertEqual(ran, 0 if report is None else 1)
                self.edit(files)
                section = {k: v for k, v in {**self.section, **kwargs.get("section", {})}.items() if v is not None}
                base = self.later if kwargs.get("base") else self.base
                got, ran = self.push(CLEAN, kwargs.get("now", NOW + 120), section, run=kwargs.get("run"), base=base)
                self.assertEqual((got.status, ran), ("pass", 1))


class Modes(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.section = {**SECTION, "log": str(Path(self.dir.name) / "parity.jsonl"), "steps": ["mutate"]}

    def logged(self):
        return [json.loads(x) for x in Path(self.section["log"]).read_text(encoding="utf-8").splitlines()]

    def run_results(self, mode, status, prior=(), why=""):
        with mock.patch.object(parity, "mutate_check", return_value=Result("mutate", status, ["survived a:1"])):
            return parity.results(SimpleNamespace(), "/repo", BASE, HEAD, self.section, None, mode, why, list(prior))

    def test_a_failure_warns_in_warn_mode_and_fails_in_block_mode_and_is_logged_as_a_failure_both_times(self):
        for mode, status in (("warn", "warn"), ("block", "fail")):
            with self.subTest(mode):
                got = self.run_results(mode, "fail")
                self.assertEqual([(r.name, r.status) for r in got], [("parity", "note"), ("mutate", status)])
                self.assertEqual(self.logged()[-1]["local"], "fail")
                self.assertEqual(self.logged()[-1]["mode"], mode)
                self.assertEqual(precheck.failed(got), mode == "block")
        self.assertIn("would fail (warn mode)", self.run_results("warn", "fail")[1].detail[0])

    def test_a_pass_a_skip_and_a_warning_that_is_not_a_stale_file_are_not_logged_as_outcomes(self):
        before = len(self.logged()) if Path(self.section["log"]).exists() else 0
        self.run_results("warn", "skipped")
        self.run_results("warn", "warn")
        stale = Result("generated-ecuio", "warn", ["ecuio is stale against its generator"])
        cannot = Result("generated-docs", "warn", ["cannot run python3: not found"])
        ok = Result("generated-x", "pass", [])
        self.run_results("warn", "skipped", [stale, cannot, ok, Result("docs_size", "pass", [])])
        rows = self.logged()[before:]
        self.assertEqual([(r["check"], r["local"]) for r in rows], [("generated-ecuio", "fail"), ("generated-x", "pass")])

    def test_the_note_says_why_the_mode_is_what_it_is(self):
        got = self.run_results("warn", "pass", why="the log does not yet back blocking: 9 compared diff-coverage pairs (need 10)")
        self.assertEqual(got[0].detail, ["mode warn: the log does not yet back blocking: 9 compared diff-coverage pairs (need 10)"])
        self.assertEqual(self.run_results("block", "pass")[0].detail, ["mode block"])


class Report(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.section = {**SECTION, "log": str(Path(self.dir.name) / "p.jsonl"), "ci_jobs": {"diff-coverage": "diff-coverage"}}

    def test_each_logged_sha_is_set_beside_ci_and_the_disagreements_are_counted(self):
        entries = [("a" * 40, "diff-coverage", "pass"), ("b" * 40, "diff-coverage", "pass"),
                   ("c" * 40, "diff-coverage", "fail"), ("d" * 40, "diff-coverage", "fail"),
                   ("e" * 40, "mutate", "pass"), ("f" * 40, "diff-coverage", "pass")]
        Path(self.section["log"]).write_text("\n".join(json.dumps({"sha": s, "check": c, "local": r})
                                                      for s, c, r in entries) + "\n", encoding="utf-8")
        ci = {"a": "success", "b": "failure", "c": "success", "d": "failure", "f": None}

        def gh(argv):
            sha = argv[2].split("/commits/")[1].split("/")[0]
            return 0, json.dumps({"check_runs": [{"name": "diff-coverage", "conclusion": ci[sha[0]]}]})
        lines = parity.describe_rows(parity.rows(self.section, "o/r", gh))
        self.assertEqual(lines[:6], ["aaaaaaaaaa diff-coverage: local pass, CI pass",
                                     "bbbbbbbbbb diff-coverage: local pass, CI fail",
                                     "cccccccccc diff-coverage: local fail, CI pass",
                                     "dddddddddd diff-coverage: local fail, CI fail",
                                     "eeeeeeeeee mutate: local pass, CI no job",
                                     "ffffffffff diff-coverage: local pass, CI running"])
        self.assertEqual(lines[6], "4 compared: 2 agree, 1 missed locally (local pass, CI fail), "
                                   "1 false alarms (local fail, CI pass)")

    def test_an_empty_log_and_an_unreadable_ci_say_so(self):
        self.assertEqual(parity.describe_rows(parity.rows(self.section, "o/r", None)), ["no local parity result logged yet"])
        Path(self.section["log"]).write_text(json.dumps({"sha": "a" * 40, "check": "diff-coverage", "local": "pass"}),
                                             encoding="utf-8")
        self.assertEqual(parity.rows(self.section, "o/r", lambda argv: (1, "no auth"))[0].ci, "unread")


class Evidence(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.section = {**SECTION, "log": str(Path(self.dir.name) / "p.jsonl"), "ci_jobs": {"diff-coverage": "diff-coverage"}}
        self.calls = []

    def log(self, *entries):
        lines = [json.dumps({"sha": s * 40, "check": c, "local": r}) for s, c, r in entries]
        Path(self.section["log"]).write_text("\n".join(lines) + "\n", encoding="utf-8")

    def gh(self, ci):
        def run(argv):
            self.calls.append(argv)
            sha = argv[2].split("/commits/")[1].split("/")[0]
            if ci[sha[0]] == "down":
                return 1, "no network"
            return 0, json.dumps({"check_runs": [{"name": "diff-coverage", "conclusion": ci[sha[0]]}]})
        return run

    def test_only_the_diff_coverage_pairs_count_and_a_failed_ci_read_is_flagged(self):
        self.log(("a", "diff-coverage", "pass"), ("b", "diff-coverage", "fail"), ("c", "mutate", "fail"),
                 ("d", "diff-coverage", "pass"))
        ci = {"a": "success", "b": "success", "c": "success", "d": "failure"}
        self.section["ci_jobs"] = {"diff-coverage": "diff-coverage", "mutate": "diff-coverage"}
        self.assertEqual(parity.evidence(self.section, "o/r", self.gh(ci)), parity_config.Evidence(3, 1, False))
        parity._cache(self.section).unlink()
        self.assertEqual(parity.evidence(self.section, "o/r", self.gh({**ci, "d": "down"})),
                         parity_config.Evidence(2, 1, True))

    def test_a_sha_with_a_result_is_read_once_and_one_without_is_asked_again(self):
        self.log(("a", "diff-coverage", "pass"), ("b", "diff-coverage", "pass"), ("c", "diff-coverage", "pass"))
        parity.rows(self.section, "o/r", self.gh({"a": "success", "b": None, "c": "down"}))
        self.assertEqual(len(self.calls), 3)
        self.calls.clear()
        again = parity.rows(self.section, "o/r", self.gh({"a": "down", "b": "failure", "c": "success"}))
        self.assertEqual([(r.sha[0], r.ci) for r in again], [("a", "pass"), ("b", "fail"), ("c", "pass")])
        self.assertEqual(sorted(c[2].split("/commits/")[1][0] for c in self.calls), ["b", "c"])

    def test_an_unreadable_cache_is_ignored_not_trusted(self):
        self.log(("a", "diff-coverage", "pass"))
        for text in ("not json", "[1]"):
            parity._cache(self.section).write_text(text, encoding="utf-8")
            self.assertEqual(parity.rows(self.section, "o/r", self.gh({"a": "failure"}))[0].ci, "fail")
            parity._cache(self.section).unlink()


class Hook(unittest.TestCase):
    def test_an_extra_result_that_fails_refuses_the_push_and_a_warning_does_not(self):
        repo = Repo()
        self.addCleanup(repo.close)
        seen = []
        for status, want in (("fail", 1), ("warn", 0)):
            def extra(r, spec, results, status=status):
                seen.append((spec, [x.name for x in results][:1]))
                return [Result("diff-coverage", status, ["no test ran"])]
            code, out = precheck_hook.pre_push(str(repo.path), [f"refs/heads/x {HEAD} refs/heads/x {BASE}"],
                                               run=FakeRun(), env={"CLANG_TIDY": str(repo.tidy)}, extra=extra)
            self.assertEqual(code, want)
            self.assertIn("diff-coverage: " + status, out)
        self.assertEqual(seen[0][0], f"origin/main..{HEAD}")
        self.assertTrue(seen[0][1])


class Command(unittest.TestCase):
    def run_cli(self, mode, *flags, found=None, **more):
        body = {"generated": {"files": [{"name": "x", "inputs": ["a"], "check": ["c"]}]},
                "parity": {**SECTION, "mode": mode, **more}}
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "lanes.json").write_text(json.dumps({"precheck": body}), encoding="utf-8")
            proj = SimpleNamespace(root=Path(tmp), github="o/r", github_host="github.com", name="p", profile=Path(tmp))
            out = io.StringIO()
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(cli.review, "project", return_value=proj))
                check = stack.enter_context(mock.patch.object(cli_precheck.precheck, "check", return_value=[]))
                extra = stack.enter_context(mock.patch.object(
                    cli_precheck.parity, "for_range", return_value=[Result("diff-coverage", "fail", ["no test ran"])]))
                stack.enter_context(mock.patch.object(cli_precheck.parity, "rows", return_value=[]))
                stack.enter_context(mock.patch.object(cli_precheck.parity, "evidence", return_value=found))
                stack.enter_context(mock.patch.object(cli.open_claims, "precheck_results", return_value=[]))
                stack.enter_context(mock.patch.object(cli_precheck.trunk, "range_spec", return_value=("origin/main..HEAD", [])))
                stack.enter_context(contextlib.redirect_stdout(out))
                status = cli.main(["precheck", "--project", "p", "--repo", tmp, *flags])
        return status, check, extra, out.getvalue()

    def test_an_auto_mode_past_its_window_blocks_only_when_the_log_backs_it(self):
        for name, found, strict, mode in (("backed", parity_config.Evidence(12, 1, False), True, "block"),
                                          ("too few pairs", parity_config.Evidence(9, 0, False), None, "warn"),
                                          ("CI unreadable", parity_config.Evidence(50, 0, True), None, "warn")):
            with self.subTest(name):
                status, check, extra, out = self.run_cli("auto", found=found, since="2020-01-01")
                self.assertEqual(check.call_args.kwargs["generated"].get("fail"), strict)
                self.assertEqual(extra.call_args.args[-2], mode)

    def test_the_parity_results_join_the_run_and_a_blocking_mode_makes_the_generated_checks_strict(self):
        for mode, strict in (("warn", None), ("block", True)):
            with self.subTest(mode):
                status, check, extra, out = self.run_cli(mode)
                self.assertEqual(check.call_args.kwargs["generated"].get("fail"), strict)
                self.assertEqual((status, extra.call_count), (1, 1))
                self.assertIn("diff-coverage: fail", out)

    def test_the_report_flag_prints_the_log_and_runs_no_check(self):
        status, check, extra, out = self.run_cli("warn", "--parity-report")
        self.assertEqual((status, check.call_count, extra.call_count), (0, 0, 0))
        self.assertIn("no local parity result logged yet", out)


if __name__ == "__main__":
    unittest.main()
