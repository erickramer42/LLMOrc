"""A dispatcher fix round's quick push: the runner's mode, its read, what runs and skips, the log, and the setting off."""

import clean_env  # noqa: F401  # isort: skip
import json
import re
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

from agent_tools import cli_precheck, lane_config, parity, precheck, precheck_pass, precheck_quick  # noqa: E402
from tasks import dispatch_deny, dispatch_push_guard, dispatch_quick  # noqa: E402
from tasks.dispatch_hub import HubError, Pull  # noqa: E402

PARITY = {"mode": "warn", "steps": ["coverage", "mutate"], "paths": ["^core/"]}


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def section(log, on=True, **more):
    out = {"parity": PARITY, "fix_round_suites": ["python3", "-m", "pytest", "{pytest}"],
           "fix_round_ci": {"coverage": "diff-coverage"}, "fix_round_log": str(log), **more}
    return {**out, "fix_rounds": "quick"} if on else out


class Hub:
    def __init__(self, pull=None, fail=None):
        self.pull, self.fail, self.asked = pull, fail, []

    def view(self, number):
        self.asked.append(number)
        if self.fail:
            raise self.fail
        return self.pull


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        root = Path(self.dir.name)
        self.repo, self.hooks, self.profile = root / "r", root / "hooks-folder", root / "profile"
        self.log = root / "logs" / "fix-round.jsonl"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        self.commit("a")
        git(self.repo, "checkout", "-q", "-b", "dispatch/x")
        self.since = self.commit("b")
        self.head = self.commit("c")
        self.hooks.mkdir()
        (self.hooks / "pre-push").write_text(f"#!/bin/sh\n{dispatch_push_guard.MARKER}\n", encoding="utf-8")
        git(self.repo, "config", "core.hooksPath", self.hooks.as_posix())
        self.profile.mkdir()
        self.cfg = SimpleNamespace(safety_label="safety", safety_globs=("core/src/**",))
        self.rec = {"kind": "fix", "pr": 7, "branch": "dispatch/x", "safety": False, "item": "x", "round": 2}

    def commit(self, name):
        (self.repo / name).write_text(name, encoding="utf-8")
        git(self.repo, "add", name)
        git(self.repo, "commit", "-q", "-m", name)
        return git(self.repo, "rev-parse", "HEAD")

    def lanes(self, body):
        body = {k: v for k, v in body.items() if k != "parity"}
        (self.profile / "lanes.json").write_text(json.dumps({"precheck": body}), encoding="utf-8")
        return SimpleNamespace(profile=self.profile, name="p", github="o/r")

    def pull(self, **more):
        return Pull({"number": 7, "state": "OPEN", "branch": "dispatch/x", "head": self.since, "labels": [],
                     "files": ["cli/a.cpp"], **more})

    def decide(self, hub, rec=None, on=True):
        return dispatch_quick.write(self.cfg, self.lanes(section(self.log, on)), rec or self.rec, hub, self.hooks)

    def mode_file(self):
        return self.hooks / precheck_quick.FILE


class Runner(Base):
    def test_a_fix_round_on_an_open_non_safety_pull_request_gets_quick_since_its_head(self):
        said = self.decide(Hub(self.pull()))
        self.assertEqual(said, f"precheck: quick for #7's fix round since {self.since[:12]}")
        data = json.loads(self.mode_file().read_text(encoding="utf-8"))
        self.assertEqual((data["mode"], data["pr"], data["branch"], data["since"], data["safety_globs"]),
                         ("quick", 7, "dispatch/x", self.since, ["core/src/**"]))
        self.assertEqual(precheck_quick.read(str(self.repo)),
                         (precheck_quick.Quick(7, self.since, "dispatch/x", ("core/src/**",)), ""))

    def test_a_first_push_is_full_and_reads_nothing(self):
        hub = Hub(self.pull())
        said = self.decide(hub, {**self.rec, "kind": "task", "pr": None})
        self.assertEqual(said, "precheck: full, a job's first push")
        self.assertEqual(hub.asked, [])
        self.assertFalse(self.mode_file().exists())

    def test_safety_by_label_is_full(self):
        said = self.decide(Hub(self.pull(labels=["safety"])))
        self.assertIn("safety label or changes a file on a safety path", said)
        self.assertFalse(self.mode_file().exists())

    def test_safety_by_a_path_anywhere_in_the_pull_request_is_full(self):
        said = self.decide(Hub(self.pull(files=["docs/a.md", "core/src/b.cpp"])))
        self.assertTrue(said.startswith("precheck: full, #7 carries"))
        self.assertFalse(self.mode_file().exists())

    def test_a_safety_task_is_full(self):
        self.assertEqual(self.decide(Hub(self.pull()), {**self.rec, "safety": True}), "precheck: full, a safety task")

    def test_unreadable_state_is_full(self):
        cases = [(Hub(fail=HubError("gh pr view 7 failed")), "cannot be read"),
                 (Hub(self.pull(state="MERGED")), "is merged, not open"),
                 (Hub(self.pull(head=None)), "head cannot be read"),
                 (Hub(self.pull(branch="other")), "head branch is not the job's")]
        for hub, why in cases:
            with self.subTest(why=why):
                self.assertIn(why, self.decide(hub))
                self.assertFalse(self.mode_file().exists())
        self.cfg = SimpleNamespace(safety_label=None, safety_globs=())
        self.assertIn("no safety label or paths", self.decide(Hub(self.pull())))

    def test_the_setting_off_reads_and_writes_nothing(self):
        hub = Hub(self.pull())
        self.assertEqual(self.decide(hub, on=False), "")
        self.assertEqual(hub.asked, [])
        self.assertFalse(self.mode_file().exists())

    def test_the_mode_file_name_is_a_guard_file_a_job_cannot_name(self):
        rules = {r["id"]: r for r in dispatch_deny.guard_rules()}
        self.assertTrue(re.search(rules["job-no-guard-files-edit"]["match"], f"x/{precheck_quick.FILE}"))
        self.assertEqual(precheck_quick.GUARD_MARK, dispatch_push_guard.MARKER)


class Read(Base):
    def write(self, **more):
        body = {"mode": "quick", "pr": 7, "branch": "dispatch/x", "since": self.since, "safety_globs": [], **more}
        self.mode_file().write_text(json.dumps(body), encoding="utf-8")

    def test_no_file_malformed_or_not_a_guard_folder_is_full(self):
        self.assertIsNone(precheck_quick.read(str(self.repo))[0])
        self.mode_file().write_text("{", encoding="utf-8")
        self.assertEqual(precheck_quick.read(str(self.repo)), (None, "the mode file or the push guard cannot be read"))
        self.mode_file().write_text(json.dumps({"mode": "quick", "pr": 7, "branch": "dispatch/x", "since": self.since}),
                                    encoding="utf-8")
        self.assertEqual(precheck_quick.read(str(self.repo)), (None, "the mode file or the push guard cannot be read"))
        self.write(since="abc")
        self.assertEqual(precheck_quick.read(str(self.repo)), (None, "the mode file is malformed"))
        self.write(safety_globs="core/**")
        self.assertEqual(precheck_quick.read(str(self.repo)), (None, "the mode file is malformed"))
        self.write()
        (self.hooks / "pre-push").write_text("#!/bin/sh\n", encoding="utf-8")
        self.assertIn("not a dispatcher job's", precheck_quick.read(str(self.repo))[1])

    def test_another_branch_or_a_head_without_the_round_base_is_full(self):
        self.write(branch="dispatch/y")
        self.assertIn("not the round's dispatch/y", precheck_quick.read(str(self.repo))[1])
        self.write(since="0" * 40)
        self.assertIn("round's own diff cannot be read", precheck_quick.read(str(self.repo))[1])

    def test_the_environment_does_not_turn_it_on(self):
        with mock.patch.dict("os.environ", {"AGENT_TOOLS_PRECHECK_MODE": "quick", "PRECHECK_MODE": "quick"}):
            self.assertIsNone(precheck_quick.read(str(self.repo))[0])


class Push(Base):
    def quick_mode(self):
        self.mode_file().write_text(json.dumps({"mode": "quick", "pr": 7, "branch": "dispatch/x", "since": self.since,
                                                "safety_globs": ["core/src/**"]}), encoding="utf-8")

    def run_extra(self, body, steps_seen, suites_rc=0, push=True, prior=()):
        calls = []

        def run(argv, cwd, env=None):
            if argv[0] == "git":
                return precheck.run_process(argv, cwd, env)
            calls.append(argv)
            return suites_rc, "1 failed" if suites_rc else "ok"

        def by_steps(r, spec, prior, steps):
            steps_seen.append(list(steps))
            return [precheck.Result("affected-suites", "pass", []), precheck.Result("diff-coverage", "pass", [])]

        found = SimpleNamespace(ctest=[], pytest=["tests/test_c.py"])
        with mock.patch.object(precheck_quick.affected, "find", return_value=found):
            got = precheck_quick.extra(body, str(self.repo), by_steps, run, iter([0.0, 30.0]).__next__, push=push)(
                str(self.repo), "main..HEAD", list(prior))
        return got, calls

    def test_a_quick_push_runs_the_round_suites_and_the_steps_ci_has_no_job_for(self):
        self.quick_mode()
        steps = []
        got, calls = self.run_extra(section(self.log), steps)
        self.assertEqual(steps, [["mutate"]])
        self.assertEqual(calls, [[sys.executable, "-m", "pytest", "tests/test_c.py"]])
        self.assertEqual(got[0].name, "fix-round")
        self.assertIn("skipped coverage (CI job diff-coverage)", got[0].detail[0])
        self.assertTrue(any(word in got[0].detail[0] for word in precheck_pass.UNCHECKED))
        self.assertEqual(got[1], precheck.Result("round-suites", "pass", [f"{sys.executable} -m pytest tests/test_c.py"]))
        entry = json.loads(self.log.read_text(encoding="utf-8"))
        self.assertEqual((entry["sha"], entry["kind"], entry["pr"], entry["skipped"], entry["s"]),
                         (self.head, "quick", 7, {"coverage": "diff-coverage"}, 30.0))

    def test_a_failing_round_suite_fails_the_push_and_logs_nothing(self):
        self.quick_mode()
        got, _ = self.run_extra(section(self.log), [], suites_rc=1)
        self.assertTrue(precheck.failed(got))
        self.assertFalse(self.log.exists())

    def test_a_refused_push_by_an_earlier_check_logs_nothing(self):
        self.quick_mode()
        got, _ = self.run_extra(section(self.log), [], prior=[precheck.Result("prose", "fail", ["x"])])
        self.assertEqual(got[1].status, "pass")
        self.assertFalse(self.log.exists())

    def test_a_precheck_that_is_no_push_logs_nothing(self):
        for mode in (False, True):
            with self.subTest(quick=mode):
                if mode:
                    self.quick_mode()
                got, _ = self.run_extra(section(self.log), [], push=False)
                self.assertFalse(precheck.failed(got))
                self.assertFalse(self.log.exists())

    def test_a_round_that_changes_a_file_on_a_safety_path_is_full(self):
        self.quick_mode()
        (self.repo / "core" / "src").mkdir(parents=True)
        (self.repo / "core" / "src" / "b.cpp").write_text("b", encoding="utf-8")
        git(self.repo, "add", "core/src/b.cpp")
        git(self.repo, "commit", "-q", "-m", "safety")
        steps = []
        got, calls = self.run_extra(section(self.log), steps)
        self.assertEqual((steps, calls), ([["coverage", "mutate"]], []))
        self.assertEqual(got[0].detail, ["full precheck: the round changes core/src/b.cpp, on a safety path"])
        self.assertEqual(json.loads(self.log.read_text(encoding="utf-8"))["kind"], "full")

    def test_a_round_that_moves_a_file_off_a_safety_path_is_full(self):
        (self.repo / "core" / "src").mkdir(parents=True)
        (self.repo / "core" / "src" / "b.cpp").write_text("a long enough body to be seen as a rename\n" * 5,
                                                          encoding="utf-8")
        git(self.repo, "add", "core/src/b.cpp")
        git(self.repo, "commit", "-q", "-m", "base")
        self.since = git(self.repo, "rev-parse", "HEAD")
        self.quick_mode()
        git(self.repo, "mv", "core/src/b.cpp", "b.cpp")
        git(self.repo, "commit", "-q", "-m", "move")
        got, _ = self.run_extra(section(self.log), [])
        self.assertIn("core/src/b.cpp, on a safety path", got[0].detail[0])

    def test_without_the_mode_file_every_step_runs_and_the_full_time_is_logged(self):
        steps = []
        got, calls = self.run_extra(section(self.log), steps)
        self.assertEqual((steps, calls), ([["coverage", "mutate"]], []))
        self.assertIn("full precheck: no runner's mode file", got[0].detail[0])
        entry = json.loads(self.log.read_text(encoding="utf-8"))
        self.assertEqual((entry["kind"], entry["s"]), ("full", 30.0))


class Report(Base):
    def test_counts_quick_pushes_reds_a_skipped_step_caught_and_minutes_saved(self):
        self.log.parent.mkdir(parents=True)
        lines = [{"sha": "a" * 40, "kind": "full", "s": 600}, {"sha": "b" * 40, "kind": "full", "s": 1200},
                 {"sha": "c" * 40, "kind": "quick", "pr": 7, "skipped": {"coverage": "diff-coverage"}, "s": 60},
                 {"sha": "d" * 40, "kind": "quick", "pr": 7, "skipped": {"coverage": "diff-coverage"}, "s": 120}]
        self.log.write_text("\n".join(json.dumps(x) for x in lines) + "\nnot json\n", encoding="utf-8")
        answers = {"c" * 40: "pass", "d" * 40: "fail"}
        asked = []

        def ci(gh, github, sha, job):
            asked.append((sha, job))
            return answers[sha]

        out = precheck_quick.report(section(self.log), "o/r", None, ci)
        self.assertEqual(out[:2], ["cccccccccc #7 quick: skipped coverage (CI diff-coverage: pass)",
                                   "dddddddddd #7 quick: skipped coverage (CI diff-coverage: fail)"])
        self.assertEqual(out[2], "2 quick pushes; 1 reds a skipped step would have caught; 27 minutes saved "
                                 "(median full push 15.0 min over 2)")
        precheck_quick.report(section(self.log), "o/r", None, ci)
        self.assertEqual(len(asked), 2)

    def test_no_full_push_says_the_minutes_are_unknown(self):
        self.log.parent.mkdir(parents=True)
        self.log.write_text(json.dumps({"sha": "c" * 40, "kind": "quick", "pr": 7, "skipped": {}, "s": 1}) + "\n",
                            encoding="utf-8")
        out = precheck_quick.report(section(self.log), "o/r", None, lambda *a: "pass")
        self.assertIn("minutes saved unknown", out[-1])


class Off(Base):
    def test_the_setting_off_is_the_parity_step_alone_even_with_a_mode_file(self):
        self.mode_file().write_text(json.dumps({"mode": "quick", "pr": 7, "branch": "dispatch/x", "since": self.since}),
                                    encoding="utf-8")
        proj = self.lanes(section(self.log, on=False))
        sec = {**lane_config.precheck(proj), "parity": PARITY}
        seen = []

        def for_range(p, r, spec, parity_section, prior, mode, why):
            seen.append(parity_section)
            return [precheck.Result("affected-suites", "pass", [])]

        with mock.patch.object(parity, "for_range", for_range), \
                mock.patch.object(cli_precheck.precheck_quick, "extra", side_effect=AssertionError("read")):
            _, extra, _, _ = cli_precheck._checks(proj, sec, str(self.repo), lambda argv: (1, ""))
            got = extra(str(self.repo), "main..HEAD", [])
        self.assertEqual(got, [precheck.Result("affected-suites", "pass", [])])
        self.assertEqual(seen, [sec["parity"]])
        self.assertFalse(self.log.exists())

    def test_config_refusals(self):
        bad = [({"fix_rounds": "fast"}, "fix_rounds is full"), ({"fix_rounds": "quick"}, "needs fix_round_suites"),
               ({"fix_round_ci": {"tests": "x"}}, "fix_round_ci maps")]
        for body, why in bad:
            with self.subTest(why=why):
                with self.assertRaises(lane_config.LaneConfigError) as caught:
                    lane_config.precheck(self.lanes(body))
                self.assertIn(why, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
