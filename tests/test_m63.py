"""Tests of the Sixty-Third Measurement's runner: sample, refusals, spend caps, window, worker inputs, classification, preflight and score; stand-in worker and steps, no model, no network."""

import clean_env  # noqa: F401  # isort: skip
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TESTS = Path(__file__).resolve().parent
for p in (TESTS.parent, TESTS):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from eval_harness import m63_repro  # noqa: E402
from tasks import repro_runner  # noqa: E402
from tasks.projects import ReproRule  # noqa: E402

HEAD = "a" * 40
NIGHT, NOON = datetime(2026, 12, 21, 23, 30), datetime(2026, 12, 21, 12, 0)
PROBE = "#include <gtest/gtest.h>\nTEST(ReproProbe, ChecksTheDefect) {\n  EXPECT_EQ(1, 2);\n}\n"


def text(claim, file="core/gate.h"):
    return f"claim: {claim}; file: {file}; quote: q {claim}"


def hosted_row(finding, claim, file="core/gate.h", verdict="supported"):
    return {"finding": finding, "blocker": text(claim, file), "verdict": verdict}


def record(pr, head, rows):
    return {"pr": pr, "head": head, "created_utc": "2026-12-14T01:00:00Z", "task_id": f"t{pr}",
            "route": {"reader": "r"}, "hosted": {"items": rows}}


def unit(n, refused=False, file="core/gate.h"):
    return {"key": f"k{n}", "pr": n, "head": HEAD, "claim": f"claim {n}", "file": file, "quote": f"quote {n}",
            "task_id": f"t{n}", "refused": refused, "label": "valid", "arm": "A", "route": "r"}


def step(command, status="passes", **more):
    return {"command": command, "status": status, "exit": 0 if status == "passes" else 1,
            "log_tail": "", "wall_s": 5.0, **more}


def steps_result(status, last, head=HEAD):
    ok = [step(m63_repro.configure_command()), step(m63_repro.build_command())]
    return {"status": status, "head": head, "steps": [*ok, last] if last else ok}


class Proj:
    repro = object()

    def show(self, head, path):
        return "add_executable(test_core a.cpp)\ngtest_discover_tests(test_core DISCOVERY_TIMEOUT 60)\n"


class Fixture(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.out = self.dir / "runs.jsonl"
        self.calls, self.said = [], []

    def worker(self, cost=0.5, probe=PROBE, error=None):
        def work(proj, head, blocker, diff, **kw):
            self.calls.append((head, blocker, diff))
            return {"probe": probe, "cost_usd": cost, **({"error": error} if error else {})}
        return work

    def steps(self, result=None):
        def run(proj, rule, head, commands, **kw):
            self.calls.append(("steps", head, commands, kw))
            return result or steps_result("fails", step(commands[2], "fails"))
        return run

    def run_all(self, listing, now=NIGHT, **kw):
        tasks = self.dir
        with mock.patch.object(m63_repro, "diff_of", return_value="diff text"):
            return m63_repro.run_all(Proj(), listing, tasks, self.out, say=self.said.append,
                                     now=lambda: now, **{"worker": self.worker(), "steps": self.steps(), **kw})


class SampleTests(unittest.TestCase):

    def test_blockers_with_a_final_hosted_row_count_once_at_the_first_head_and_a_file_outside_the_core_is_refused(self):
        recs = [record(5, HEAD, [hosted_row(0, "a"), hosted_row(1, "b", "app/x.cpp"), hosted_row(2, "c", verdict="failed")]),
                record(5, "b" * 40, [hosted_row(0, "a")])]
        got = m63_repro.sample(recs)
        self.assertEqual([(u["claim"], u["head"][0], u["refused"]) for u in got], [("a", "a", False), ("b", "a", True)])

    def test_the_sample_is_at_most_eighty_and_forty_when_the_cold_build_passes_twelve_minutes(self):
        recs = [record(n, HEAD, [hosted_row(0, f"c{n}")]) for n in range(1, 91)]
        self.assertEqual(len(m63_repro.sample(recs, limit=500)), 80)
        for build_s, want in [(None, 80), (719.0, 80), (721.0, 40)]:
            self.assertEqual(m63_repro.sample_limit(build_s), want)

    def test_the_window_is_23_to_04_local(self):
        for hour, want in [(22, False), (23, True), (0, True), (3, True), (4, False), (12, False)]:
            self.assertEqual(m63_repro.in_window(datetime(2026, 12, 21, hour, 59)), want, hour)


class WorkerTests(Fixture):

    def test_the_worker_is_sonnet_with_five_tools_no_shell_and_a_one_dollar_call_cap(self):
        cmd = m63_repro.worker_command(client="cli")
        self.assertEqual(cmd[0], "cli")
        self.assertEqual(cmd[cmd.index("--model") + 1], "sonnet")
        self.assertEqual(cmd[cmd.index("--tools") + 1], "Read,Grep,Glob,Write,Edit")
        self.assertEqual(cmd[cmd.index("--max-budget-usd") + 1], "1.00")
        self.assertIn("{system_file}", cmd)
        self.assertNotIn("Bash", " ".join(cmd))

    def test_the_worker_gets_the_blocker_as_stored_and_the_diff_and_never_the_label_or_the_hosted_verdict(self):
        self.run_all([unit(1)])
        head, blocker, diff = self.calls[0]
        self.assertEqual((head, set(blocker), diff), (HEAD, {"claim", "file", "quote"}, "diff text"))
        said = m63_repro.preface(blocker)
        for word in ("valid", "supported", "hosted", "label", "refuted"):
            self.assertNotIn(word, said + m63_repro.INSTRUCTIONS.replace("valid", ""))
        self.assertIn("claim: claim 1; file: core/gate.h; quote: quote 1", said)


class RunTests(Fixture):

    def test_a_refused_blocker_gets_a_row_and_no_call_and_a_done_one_is_not_run_again(self):
        rows = self.run_all([unit(1, refused=True, file="app/x.cpp"), unit(2)])
        self.assertEqual([(r["outcome"], r["called"]) for r in rows], [("refused", False), ("fails", True)])
        before = len(self.calls)
        self.run_all([unit(1, refused=True), unit(2)])
        self.assertEqual(len(self.calls), before)

    def test_a_blocker_with_only_an_infra_row_is_run_again_and_scored_on_its_rerun(self):
        infra = {"key": "k1", "claim": "c1", "outcome": "infra", "infra": ["LowMemory"], "called": True,
                 "cost_usd": 0.5, "wall_s": 60, "run": None}
        self.out.write_text(json.dumps(infra) + "\n", encoding="utf-8")
        rows = self.run_all([unit(1)])
        self.assertEqual([r["outcome"] for r in rows], ["infra", "fails"])
        self.assertEqual(len([c for c in self.calls if c[0] != "steps"]), 1)
        got = m63_repro.score(rows, [unit(1)], {"k1": "valid"}, {})
        self.assertEqual((got["fails"], got["reachable"], got["by_outcome"]["infra"]), (1, 1, 0))

    def test_no_call_starts_when_the_spend_plus_one_call_cap_would_pass_the_run_cap(self):
        with mock.patch.object(m63_repro, "CAP_USD", 2.5):
            rows = self.run_all([unit(n) for n in range(1, 6)], worker=self.worker(cost=0.9))
        self.assertEqual(len(rows), 2)
        self.assertIn("stopped", self.said[-1])

    def test_a_call_that_reported_no_cost_counts_at_its_cap(self):
        rows = [{"called": True, "cost_usd": None}, {"called": True, "cost_usd": 0.25}, {"called": False, "cost_usd": None}]
        self.assertEqual(m63_repro.spent_usd(rows), 1.25)
        self.assertEqual((m63_repro.CAP_USD, m63_repro.CALL_USD), (40.0, 1.0))

    def test_a_call_exactly_at_the_cap_still_runs_and_none_starts_outside_the_window(self):
        with mock.patch.object(m63_repro, "CAP_USD", 2.0):
            rows = self.run_all([unit(n) for n in range(1, 4)], worker=self.worker(cost=0.5))
        self.assertEqual(len(rows), 3)
        self.out.unlink()
        self.assertEqual(self.run_all([unit(1)], now=NOON), [])
        self.assertIn("window", self.said[-1])

    def test_a_refused_blocker_is_listed_outside_the_window_too(self):
        rows = self.run_all([unit(1, refused=True)], now=NOON)
        self.assertEqual(rows[0]["outcome"], "refused")

    def test_a_worker_error_without_a_file_is_listed_and_no_file_runs_no_steps(self):
        rows = self.run_all([unit(1)], worker=self.worker(probe=None, error="over 1200 seconds"))
        self.assertEqual((rows[0]["outcome"], len(rows[0]["infra"])), ("no file", 1))
        self.assertFalse([c for c in self.calls if c[0] == "steps"])

    def test_the_steps_run_once_in_one_call_with_the_probe_and_the_patched_cmake_at_the_head(self):
        self.run_all([unit(1)])
        _, head, commands, kw = next(c for c in self.calls if c[0] == "steps")
        self.assertEqual((head, kw["case"], sorted(kw["files"])), (HEAD, "ReproProbe.ChecksTheDefect",
                                                                  [m63_repro.CMAKE, m63_repro.PROBE]))
        self.assertEqual(len(commands), 3)
        self.assertIn(m63_repro.SOURCE_LINE, kw["files"][m63_repro.CMAKE])


class ClassifyTests(unittest.TestCase):

    def test_a_repro_fails_only_when_configure_and_build_passed_and_the_case_failed(self):
        case = m63_repro.ctest_command("ReproProbe.A")
        bad_build = {"status": "fails", "head": HEAD, "steps": [step(m63_repro.configure_command()),
                                                               step(m63_repro.build_command(), "fails")]}
        absent = steps_result("error", step(case, "error", reason="no case"))
        for res, want in [(steps_result("fails", step(case, "fails")), "fails"), (steps_result("passes", step(case)), "passes"),
                          (bad_build, "broken"), (absent, "broken"), (steps_result("timeout", step(case, "timeout")), "infra"),
                          ({"status": "refused", "head": HEAD, "steps": []}, "infra"),
                          ({"status": "error", "head": HEAD, "steps": []}, "infra")]:
            self.assertEqual(m63_repro.classify(res), want, res["status"])

    def test_a_probe_with_no_case_is_broken_and_a_cmake_without_its_anchor_is_infra(self):
        steps = mock.Mock()
        self.assertEqual(m63_repro.attempt(Proj(), unit(1), "int x;", steps)["outcome"], "broken")
        bare = SimpleNamespace(show=lambda h, p: "project(x)\n")
        self.assertEqual(m63_repro.attempt(bare, unit(1), PROBE, steps)["outcome"], "infra")
        steps.assert_not_called()

    def test_the_probe_is_added_to_test_core_before_its_discovery_line(self):
        got = m63_repro.patched_cmake("a\ngtest_discover_tests(test_core X)\nb\n")
        self.assertEqual(got, "a\n" + m63_repro.SOURCE_LINE + "gtest_discover_tests(test_core X)\nb\n")
        self.assertIsNone(m63_repro.patched_cmake("a\n"))
        self.assertEqual(m63_repro.probe_case("TEST_F(ReproProbe, Fx) {}\nTEST(Other, X) {}\nTEST(ReproProbe, Y) {}"),
                         "ReproProbe.Y")


class PreflightTests(unittest.TestCase):

    def proj(self, bash, source, extra_allow=True):
        run = "bash scripts/verify-turn.sh --run "
        allow = [run + "cmake -B build-repro -DCMAKE_BUILD_TYPE=Release -DHAVNE_BUILD_CORE_ONLY=ON -DHAVNE_CLI_TEST_SEAMS=ON",
                 run + "cmake -B build-repro -DCMAKE_BUILD_TYPE=Release -DHAVNE_BUILD_CORE_ONLY=ON -DHAVNE_CLI_TEST_SEAMS=ON -A x64",
                 run + "cmake --build build-repro --config Release --target test_core --parallel 4"]
        allow += [run + "ctest --test-dir build-repro -C Release -R"] if extra_allow else []
        import shlex
        rule = ReproRule(tuple(tuple(shlex.split(a)) for a in allow), programs=(("bash", str(bash)),),
                         args=(((("bash", "scripts/verify-turn.sh", "--run", "cmake", "-B")),
                                (m63_repro.GOOGLETEST_ARG + str(source),)),))
        return SimpleNamespace(repro=rule, root=Path("."))

    def test_the_run_needs_the_commands_allowed_gits_bash_by_full_path_and_the_pinned_googletest_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            git_bash = Path(tmp) / "Git" / "bin" / "bash.exe"
            git_bash.parent.mkdir(parents=True)
            git_bash.write_text("", encoding="utf-8")
            wsl = Path(tmp) / "System32" / "bash.exe"
            wsl.parent.mkdir()
            wsl.write_text("", encoding="utf-8")
            src = Path(tmp) / "gt"
            src.mkdir()
            tagged, other = (lambda f: "v1.14.0"), (lambda f: "v1.13.0")
            self.assertEqual(m63_repro.preflight(self.proj(git_bash, src), tagged), [])
            for proj, describe, fragment in [(self.proj(wsl, src), tagged, "not Git's bash"),
                                             (self.proj("bash", src), tagged, "not Git's bash"),
                                             (self.proj(git_bash, Path(tmp) / "none"), tagged, "-DFETCHCONTENT_SOURCE_DIR_GOOGLETEST"),
                                             (self.proj(git_bash, src), other, "is not v1.14.0"),
                                             (self.proj(git_bash, src, extra_allow=False), tagged, "allowlist")]:
                self.assertTrue(any(fragment in p for p in m63_repro.preflight(proj, describe)), fragment)

    def test_the_hosts_bash_and_the_googletest_argument_are_added_to_the_configure_argv(self):
        rule = self.proj("C:/Git/bin/bash.exe", "/gt").repro
        argv, _ = repro_runner.refusal(rule, m63_repro.configure_command())
        got = repro_runner.host_argv(rule, SimpleNamespace(root=Path(".")), argv)
        self.assertEqual((got[0], got[-1]), ("C:/Git/bin/bash.exe", "-DFETCHCONTENT_SOURCE_DIR_GOOGLETEST=/gt"))


class ScoreTests(unittest.TestCase):

    def rows(self, spec):
        return [{"key": f"k{i}", "claim": f"c{i}", "outcome": o, "infra": [], "cost_usd": 0.5, "wall_s": 60,
                 "run": {"build_s": 100.0}} for i, o in enumerate(spec)]

    def test_the_ship_rule_needs_20_labeled_with_8_valid_and_4_false_then_6_fails_at_most_1_false_and_25_percent_cover(self):
        listing = [unit(i) for i in range(30)]
        labels = {f"k{i}": "valid" if i < 12 else "false" for i in range(30)}
        fails = lambda valid, false: ["fails"] * valid + ["passes"] * (12 - valid) + ["fails"] * false + ["passes"] * (18 - false)
        for spec, lab, start in [(fails(6, 1), labels, "the promote-only"), (fails(6, 2), labels, "the repro stays"),
                                 (fails(2, 0), labels, "the repro stays"), (fails(6, 0)[:19], labels, "undecided"),
                                 (fails(6, 0), {k: "valid" for k in labels}, "undecided")]:
            got = m63_repro.score(self.rows(spec), listing, lab, {})
            self.assertTrue(got["ship"].startswith(start), (got["ship"], start))

    def test_refused_rows_are_not_reachable_and_a_failing_repro_on_a_false_blocker_is_listed(self):
        listing = [unit(0), unit(1), unit(2)]
        rows = self.rows(["refused", "fails", "passes"])
        got = m63_repro.score(rows, listing, {"k1": "false", "k2": "valid"}, {})
        self.assertEqual((got["reachable"], got["fails_false"], got["by_outcome"]["refused"]), (2, ["c1"], 1))
        self.assertEqual((got["precision"], got["cover"]), (0.0, 0.0))

    def test_an_infra_row_is_never_reachable_or_labeled(self):
        listing = [unit(0), unit(1)]
        got = m63_repro.score(self.rows(["infra", "fails"]), listing, {"k0": "valid", "k1": "valid"}, {})
        self.assertEqual((got["runs"], got["reachable"], got["labeled"], got["valid"]), (2, 1, 1, 1))
        self.assertEqual((got["cover"], got["by_outcome"]["infra"]), (1.0, 1))

    def test_the_labels_must_be_committed_before_a_score(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q", tmp], check=True)
            label = Path(tmp) / "labels.json"
            label.write_text(json.dumps({"labels": {}}), encoding="utf-8")
            self.assertFalse(m63_repro.committed(label))
            env = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
            subprocess.run(["git", "-C", tmp, "add", "labels.json"], check=True)
            subprocess.run(["git", "-C", tmp, *env, "commit", "-q", "-m", "labels", "--no-gpg-sign"], check=True)
            self.assertTrue(m63_repro.committed(label))
            label.write_text("{}", encoding="utf-8")
            self.assertFalse(m63_repro.committed(label))


if __name__ == "__main__":
    unittest.main()
