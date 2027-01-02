"""A dispatcher fix round's quick push: the runner's mode, its read, what runs and skips, the log, and the setting off."""

import clean_env  # noqa: F401  # isort: skip
import json
import re
import shutil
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

from agent_tools import (  # noqa: E402
    affected,
    cli_precheck,
    lane_config,
    parity,
    precheck,
    precheck_once,
    precheck_pass,
    precheck_quick,
)
from tasks import dispatch_deny, dispatch_push_guard, dispatch_quick, dispatch_state  # noqa: E402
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

    def for_branch(self, branch):
        self.asked.append(branch)
        if self.fail:
            raise self.fail
        return [self.pull["number"]] if self.pull else []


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
        self.cfg = SimpleNamespace(safety_label="safety", safety_globs=("core/src/**",), trunk="main")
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
        self.assertIn("not the job's dispatch/y", precheck_quick.read(str(self.repo))[1])
        self.write(since="0" * 40)
        self.assertIn("#7's head 000000000000, so the push's own diff cannot be read",
                      precheck_quick.read(str(self.repo))[1])

    def test_the_environment_does_not_turn_it_on(self):
        with mock.patch.dict("os.environ", {"AGENT_TOOLS_PRECHECK_MODE": "quick", "PRECHECK_MODE": "quick"}):
            self.assertIsNone(precheck_quick.read(str(self.repo))[0])


class Push(Base):
    def quick_mode(self):
        self.mode_file().write_text(json.dumps({"mode": "quick", "pr": 7, "branch": "dispatch/x", "since": self.since,
                                                "safety_globs": ["core/src/**"]}), encoding="utf-8")

    def run_extra(self, body, steps_seen, suites_rc=0, push=True, prior=(), found=None, specs=None, **more):
        """`found` is the affected answer, or a function of the range that gives it; `specs` collects the steps' ranges."""
        calls = []

        def run(argv, cwd, env=None):
            if argv[0] == "git":
                return precheck.run_process(argv, cwd, env)
            calls.append(argv)
            return suites_rc, "1 failed" if suites_rc else "ok"

        def by_steps(r, spec, prior, steps):
            steps_seen.append(list(steps))
            (specs if specs is not None else []).append(spec)
            return [precheck.Result("affected-suites", "pass", []), precheck.Result("diff-coverage", "pass", [])]

        found = found or SimpleNamespace(files=[], ctest=[], pytest=["tests/test_c.py"])
        answer = found if callable(found) else lambda repo, spec: found
        with mock.patch.object(precheck_quick.affected, "find", side_effect=answer):
            got = precheck_quick.extra(body, str(self.repo), by_steps, run, iter([0.0, 30.0]).__next__, push=push,
                                       **more)(str(self.repo), "main..HEAD", list(prior))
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

    def test_a_step_named_for_ci_is_left_to_it_on_a_routine_push_and_kept_on_a_safety_push(self):
        ci = {"coverage": "diff-coverage", "mutate": "mutation"}
        named = section(self.log, fix_round_ci=ci, fix_round_ci_local=["mutate"])
        cases = [("routine", named, False, [[]], "skipped coverage (CI job diff-coverage), mutate (CI job mutation);"),
                 ("not named", section(self.log, fix_round_ci=ci), False, [["mutate"]],
                  "skipped coverage (CI job diff-coverage);"),
                 ("safety", named, True, [["coverage", "mutate"]], "full precheck: the push changes core/src/b.cpp")]
        for name, body, safety, want, said in cases:
            with self.subTest(name):
                self.quick_mode()
                if safety:
                    (self.repo / "core" / "src").mkdir(parents=True)
                    (self.repo / "core" / "src" / "b.cpp").write_text("b", encoding="utf-8")
                    git(self.repo, "add", "core/src/b.cpp")
                    git(self.repo, "commit", "-q", "-m", "safety")
                steps = []
                got, _ = self.run_extra(body, steps)
                self.assertEqual(steps, want)
                self.assertIn(said, got[0].detail[0])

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
        self.assertEqual(got[0].detail, ["full precheck: the push changes core/src/b.cpp, on a safety path"])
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

    def test_a_suite_the_command_cannot_be_given_makes_the_push_full(self):
        ctest_only = ["bash", "scripts/verify-turn.sh", "--no-cross", "-R", "{ctest}"]
        cases = [(ctest_only, SimpleNamespace(ctest=[], pytest=["tests/test_c.py"]), "takes no {pytest}"),
                 (["python3", "-m", "pytest", "{pytest}"], SimpleNamespace(ctest=["Suite"], pytest=[]),
                  "takes no {ctest}"),
                 (ctest_only + ["{pytest}"], SimpleNamespace(ctest=[], pytest=["tests/test_c.py"]),
                  "no ctest suite to fill")]
        for argv, found, why in cases:
            with self.subTest(why=why):
                self.quick_mode()
                steps = []
                got, calls = self.run_extra({**section(self.log), "fix_round_suites": argv}, steps, found=found)
                self.assertEqual((steps, calls), ([["coverage", "mutate"]], []))
                self.assertTrue(got[0].detail[0].startswith("full precheck: the push names"))
                self.assertIn(why, got[0].detail[0])
        steps = []
        got, calls = self.run_extra({**section(self.log), "fix_round_suites": ctest_only}, steps,
                                    found=SimpleNamespace(ctest=["Suite"], pytest=[]))
        self.assertEqual((steps, len(calls)), ([["mutate"]], 1))
        self.assertNotIn("", calls[0])

    def test_without_the_mode_file_every_step_runs_and_the_full_time_is_logged(self):
        steps = []
        got, calls = self.run_extra(section(self.log), steps)
        self.assertEqual((steps, calls), ([["coverage", "mutate"]], []))
        self.assertEqual(got[0].detail[0], "full precheck: no runner's mode file (a push the runner kept full, or no "
                                           "dispatcher job)")
        entry = json.loads(self.log.read_text(encoding="utf-8"))
        self.assertEqual((entry["kind"], entry["s"]), ("full", 30.0))

    def test_a_quick_push_runs_its_suites_and_steps_once_per_head_and_again_only_on_what_changed(self):
        """A quick push, a change, the same push again: what the second one runs, over which range, and how many checks
        it says it kept or narrowed. A failed check keeps no verdict; a safety path or no mode file runs every step."""
        body = section(self.log, parity={**PARITY, "mutate_reuse": {"no_code": [r"\.md$"]}})
        folder = Path(git(self.repo, "rev-parse", "--path-format=absolute", "--git-common-dir")) / precheck_pass.FOLDER
        pytest = [sys.executable, "-m", "pytest"]
        own = SimpleNamespace(files=[affected.FileMap("tests/test_d.py", "A", [], ["a pytest file"], None)], ctest=[],
                              pytest=["tests/test_d.py"])
        code = SimpleNamespace(files=[affected.FileMap("c.py", "A", [], [], None)], ctest=[], pytest=["tests/test_c.py"])

        def add(path):
            def made():
                (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
                (self.repo / path).write_text("x", encoding="utf-8")
                git(self.repo, "add", path)
                git(self.repo, "commit", "-q", "-m", path)
            return made

        cases = [("the same head", lambda: None, 0, code, [], [], 2),
                 ("a docs-only commit", add("a.md"), 0, code, [], [], 2),
                 ("a tests-only commit", add("tests/test_d.py"), 0, own, [["mutate"]], [pytest + ["tests/test_d.py"]], 2),
                 ("a code commit", add("c.py"), 0, code, [["mutate"]], [pytest + ["tests/test_c.py"]], 0),
                 ("a failed round suite", lambda: None, 1, code, [], [pytest + ["tests/test_c.py"]], 1),
                 ("a safety path", add("core/src/b.cpp"), 0, code, [["coverage", "mutate"]], [], 0),
                 ("no mode file", lambda: self.mode_file().unlink(), 0, code, [["coverage", "mutate"]], [], 0),
                 ("an unreadable range", lambda: git(self.repo, "branch", "-D", "main"), 0, code,
                  [["coverage", "mutate"]], [], 0)]
        for name, between, first_rc, later, want_steps, want_calls, notes in cases:
            with self.subTest(name):
                git(self.repo, "reset", "-q", "--hard", self.head)
                shutil.rmtree(folder, ignore_errors=True)
                self.quick_mode()
                self.run_extra(body, [], suites_rc=first_rc)
                between()
                head = git(self.repo, "rev-parse", "HEAD")
                first = SimpleNamespace(files=[], ctest=[], pytest=["tests/test_c.py"])
                steps, specs = [], []

                def find(repo, spec, first=first, later=later):
                    return first if spec.startswith(self.since) else later
                got, calls = self.run_extra(body, steps, specs=specs, found=find)
                self.assertEqual((steps, calls), (want_steps, want_calls))
                self.assertEqual(len([r for r in got if r.name == precheck_once.NAME]), notes)
                if name == "a tests-only commit":
                    self.assertEqual(specs, [f"{self.head}..{head}"])


class Default(Base):
    """default_pushes quick: a push outside a dispatcher job gets the quick checks on its branch's diff from origin's
    trunk; a safety path, a job's guard, an absent key or a safety rule it cannot read keeps it full."""
    SAFETY = ("core/src/**",)
    run_extra, quick_mode = Push.run_extra, Push.quick_mode

    def setUp(self):
        super().setUp()
        (self.hooks / "pre-push").write_text("#!/bin/sh\n", encoding="utf-8")
        self.base = git(self.repo, "rev-list", "--max-parents=0", "HEAD")
        git(self.repo, "update-ref", "refs/remotes/origin/main", self.base)

    def body(self, **more):
        return section(self.log, on=False, default_pushes="quick", **more)

    def test_a_default_push_runs_the_branch_suites_and_is_logged_as_one(self):
        steps = []
        got, calls = self.run_extra(self.body(), steps, trunk="main", safety=self.SAFETY)
        self.assertEqual((steps, calls), ([["mutate"]], [[sys.executable, "-m", "pytest", "tests/test_c.py"]]))
        self.assertEqual(got[0].detail[0], "quick push of dispatch/x's push, the project's default: skipped coverage "
                                           "(CI job diff-coverage); not checked here, CI is the gate")
        entry = json.loads(self.log.read_text(encoding="utf-8"))
        self.assertEqual((entry["kind"], entry["push"], entry["pr"], entry["since"], entry["branch"]),
                         ("quick", "default", None, self.base, "dispatch/x"))

    def test_a_runner_mode_file_still_decides_a_job_while_the_default_is_on(self):
        self.quick_mode()
        (self.hooks / "pre-push").write_text(f"#!/bin/sh\n{dispatch_push_guard.MARKER}\n", encoding="utf-8")
        got, _ = self.run_extra({**self.body(), "fix_rounds": "quick"}, [], trunk="main", safety=self.SAFETY)
        self.assertIn("#7's fix round, the runner's mode", got[0].detail[0])
        self.assertEqual(json.loads(self.log.read_text(encoding="utf-8"))["since"], self.since)

    def test_what_keeps_a_default_push_full(self):
        guard = f"#!/bin/sh\n{dispatch_push_guard.MARKER}\n"

        def safety_file():
            (self.repo / "core" / "src").mkdir(parents=True)
            (self.repo / "core" / "src" / "b.cpp").write_text("b", encoding="utf-8")
            git(self.repo, "add", "core/src/b.cpp")
            git(self.repo, "commit", "-q", "-m", "safety")

        pushed = lambda: git(self.repo, "update-ref", "refs/remotes/origin/dispatch/x", self.head)  # noqa: E731
        job = lambda: (self.hooks / "pre-push").write_text(guard, encoding="utf-8")  # noqa: E731
        fix_full = lambda: (job(), self.quick_mode())  # noqa: E731
        cases = [("the key is absent", lambda: None, {"default_pushes": "full"}, {}, "no runner's mode file"),
                 ("a job's push, no mode file", job, {}, {}, "no runner's mode file"),
                 ("a job's fix round while fix_rounds is full", fix_full, {}, {}, "fix_rounds is full"),
                 ("no safety paths", lambda: None, {}, {"safety": ()}, "safety rule cannot be read"),
                 ("no trunk", lambda: None, {}, {"trunk": ""}, "safety rule cannot be read"),
                 ("origin has no trunk", lambda: git(self.repo, "update-ref", "-d", "refs/remotes/origin/main"), {}, {},
                  "origin/main has no merge base"),
                 ("no branch", lambda: git(self.repo, "checkout", "-q", "--detach"), {}, {}, "on no branch"),
                 ("a safety file in the branch", safety_file, {}, {}, "core/src/b.cpp, on a safety path"),
                 ("a safety label and a pushed branch, offline", pushed, {}, {"label": "safety"}, "labels cannot be read"),
                 ("a pull request with the safety label", pushed, {},
                  {"label": "safety", "labels": lambda b: ["bug", "safety"]}, "carries the safety label")]
        for name, arrange, body, more, why in cases:
            with self.subTest(name):
                self.setUp()
                arrange()
                steps = []
                got, calls = self.run_extra({**self.body(), **body}, steps,
                                            **{"trunk": "main", "safety": self.SAFETY, **more})
                self.assertEqual((steps, calls), ([["coverage", "mutate"]], []))
                self.assertTrue(got[0].detail[0].startswith("full precheck: "), got[0].detail)
                self.assertIn(why, got[0].detail[0])

    def test_a_named_safety_label_is_ruled_out_only_by_no_pull_request_or_a_read_without_it(self):
        cases = [("a branch origin does not hold", False, None), ("a pull request without it", True, lambda b: ["bug"]),
                 ("a branch with no pull request", True, lambda b: [])]
        for name, pushed, labels in cases:
            with self.subTest(name):
                self.setUp()
                if pushed:
                    git(self.repo, "update-ref", "refs/remotes/origin/dispatch/x", self.head)
                steps = []
                got, calls = self.run_extra(self.body(), steps, trunk="main", safety=self.SAFETY, label="safety",
                                            labels=labels)
                self.assertEqual((steps, len(calls)), ([["mutate"]], 1))
                self.assertIn("the project's default", got[0].detail[0])

    def test_the_branch_pull_requests_labels_are_read_from_gh_or_unread(self):
        pulls = json.dumps([{"labels": [{"name": "bug"}]}, {"labels": [{"name": "safety"}]}])
        cases = [("two pull requests", (0, pulls), "o/r", ["bug", "safety"]), ("none", (0, "[]"), "o/r", []),
                 ("gh fails", (1, pulls), "o/r", None), ("not json", (0, "x"), "o/r", None),
                 ("not a list", (0, "{}"), "o/r", None), ("no labels key", (0, '[{"x": 1}]'), "o/r", None),
                 ("no repository", (0, pulls), "", None)]
        for name, answer, github, want in cases:
            with self.subTest(name):
                self.assertEqual(precheck_quick.pr_labels(lambda argv, a=answer: a, github, "dispatch/x"), want)

    def test_the_check_set_names_the_default_push_so_a_stored_pass_serves_only_the_same_choice(self):
        proj = self.lanes(self.body())
        sec = {**lane_config.precheck(proj), "parity": PARITY}
        with mock.patch.object(cli_precheck, "_trunk_and_safety", return_value=("main", self.SAFETY, "")):
            on = cli_precheck.plan(proj, sec, str(self.repo), lambda argv: (1, ""))[4]
            off = cli_precheck.plan(proj, {k: v for k, v in sec.items() if k != "default_pushes"}, str(self.repo),
                                    lambda argv: (1, ""))[4]
        self.assertEqual((on["quick"], off["quick"]), (["default", self.base], None))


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
        self.assertEqual(out[2], "2 quick pushes (0 first pushes, 2 fix rounds, 0 default pushes); 1 reds a skipped "
                                 "step would have caught (0 on first pushes, 1 on fix rounds, 0 on default pushes); "
                                 "27 minutes saved (median full push 15.0 min over 2)")
        self.assertEqual(out[3], "trial: 2 of 10 judged pushes, 1 misses")
        precheck_quick.report(section(self.log), "o/r", None, ci)
        self.assertEqual(len(asked), 2)

    def test_no_full_push_says_the_minutes_are_unknown(self):
        self.log.parent.mkdir(parents=True)
        self.log.write_text(json.dumps({"sha": "c" * 40, "kind": "quick", "pr": 7, "skipped": {}, "s": 1}) + "\n",
                            encoding="utf-8")
        out = precheck_quick.report(section(self.log), "o/r", None, lambda *a: "pass")
        self.assertIn("minutes saved unknown", out[-2])
        self.assertEqual(out[-1], "trial: 0 of 10 judged pushes, 0 misses")

    def test_the_trial_line_counts_the_judged_first_pushes_and_fix_rounds_and_says_when_the_bar_is_met(self):
        met = "; the bar is met, default_pushes can be set"
        cases = [("clean", "first", {}, ["pass"] * 10, f"trial: 10 of 10 judged pushes, 0 misses{met}"),
                 ("set already", "first", {"default_pushes": "quick"}, ["pass"] * 10,
                  "trial: 10 of 10 judged pushes, 0 misses"),
                 ("pending", "fix", {}, ["pass"] * 9 + ["pending"], "trial: 9 of 10 judged pushes, 0 misses"),
                 ("miss", "first", {}, ["pass"] * 9 + ["fail"], "trial: 10 of 10 judged pushes, 1 misses"),
                 ("default pushes only", "default", {}, ["pass"] * 9 + ["fail"], "trial: 0 of 10 judged pushes, 0 misses")]
        for name, kind, more, results, line in cases:
            with self.subTest(name):
                log = self.log.with_name(f"{name}.jsonl".replace(" ", "-"))
                log.parent.mkdir(parents=True, exist_ok=True)
                lines = [{"sha": f"{i:040x}", "kind": "quick", "push": kind, "pr": None, "branch": "dispatch/x",
                          "skipped": {"coverage": "diff-coverage"}, "s": 60} for i in range(10)]
                log.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
                answers = {f"{i:040x}": r for i, r in enumerate(results)}
                out = precheck_quick.report(section(log, on=False, **more), "o/r", None,
                                            lambda gh, g, sha, job, seen=answers: seen[sha])
                self.assertEqual(out[-1], line)
                self.assertIn(f"{10 if kind == 'default' else 0} default pushes)", out[-2])
        self.assertIn("1 on default pushes)", out[-2])


class FirstPush(Base):
    """A task job's first push under first_pushes: the runner's mode at each setting, safety by label and by path, and
    the push logged as a first push."""

    run_extra = Push.run_extra

    def setUp(self):
        super().setUp()
        self.start = git(self.repo, "rev-parse", "main")
        git(self.repo, "update-ref", "refs/remotes/origin/main", self.start)
        git(self.repo, "checkout", "-q", "-b", "dispatch/new", "main")
        self.first = {"kind": "task", "pr": None, "branch": "dispatch/new", "safety": False, "item": "n", "round": 0,
                      "retry": None, "base": None, "answer": None}

    def body(self, first=True, fix=True):
        out = section(self.log, on=fix)
        return {**out, "first_pushes": "quick"} if first else out

    def first_decide(self, hub, rec=None, first=True, fix=True):
        return dispatch_quick.write(self.cfg, self.lanes(self.body(first, fix)), rec or self.first, hub, self.hooks,
                                    self.repo)

    def test_first_pushes_full_is_the_full_precheck_and_reads_nothing(self):
        hub = Hub()
        self.assertEqual(self.first_decide(hub, first=False), "precheck: full, a job's first push")
        self.assertEqual(hub.asked, [])
        self.assertFalse(self.mode_file().exists())

    def test_first_pushes_quick_writes_the_mode_from_the_job_start(self):
        hub = Hub()
        said = self.first_decide(hub, fix=False)
        self.assertEqual(said, f"precheck: quick for dispatch/new's first push since {self.start[:12]}")
        self.assertEqual(hub.asked, ["dispatch/new"])
        data = json.loads(self.mode_file().read_text(encoding="utf-8"))
        self.assertEqual((data["push"], data["pr"], data["since"]), ("first", None, self.start))
        self.assertEqual(precheck_quick.read(str(self.repo)),
                         (precheck_quick.Quick(None, self.start, "dispatch/new", ("core/src/**",), "first"), ""))

    def test_fix_rounds_full_keeps_a_fix_round_full_while_first_pushes_is_quick(self):
        hub = Hub(self.pull())
        self.assertEqual(self.decide_fix_only_first(hub), "precheck: full, fix_rounds is full")
        self.assertEqual(hub.asked, [])
        self.assertFalse(self.mode_file().exists())

    def decide_fix_only_first(self, hub):
        return dispatch_quick.write(self.cfg, self.lanes(self.body(first=True, fix=False)), self.rec, hub, self.hooks,
                                    self.repo)

    def test_safety_by_label_is_full(self):
        cases = [({**self.first, "safety": True}, Hub(), "a safety task"),
                 (self.first, Hub(Pull({"number": 9, "labels": ["safety"]})), "already has #9 open")]
        for rec, hub, why in cases:
            with self.subTest(why=why):
                self.assertIn(why, self.first_decide(hub, rec))
                self.assertFalse(self.mode_file().exists())

    def test_unreadable_or_other_starts_are_full(self):
        cases = [(Hub(fail=HubError("gh pr list failed")), self.first, "pull requests cannot be read"),
                 (Hub(), {**self.first, "retry": "resume"}, "resumed or retried"),
                 (Hub(), {**self.first, "answer": "yes"}, "resumed or retried"),
                 (Hub(), {**self.first, "report": True, "batch": "b"}, "a report job"),
                 (Hub(), {**self.first, "kind": "review"}, "not a task job's first push")]
        for hub, rec, why in cases:
            with self.subTest(why=why):
                self.assertIn(why, self.first_decide(hub, rec))
                self.assertFalse(self.mode_file().exists())
        self.commit("early")
        self.assertIn("does not start at origin/main", self.first_decide(Hub()))
        self.assertIn("HEAD cannot be read", dispatch_quick.write(self.cfg, self.lanes(self.body()), self.first, Hub(),
                                                                  self.hooks, None))
        self.assertFalse(self.mode_file().exists())

    def batch_start(self, members, earlier):
        """The batch a-1 with the member records and one earlier item's commit of the file `earlier` on its branch, and
        the job's worktree at that branch's head, as a later member starts; the head."""
        shutil.rmtree(self.cfg.state_dir, ignore_errors=True)
        for rec in members:
            dispatch_state.write(self.cfg.state_dir, {"round": 0, "state": "batched", "batch": "a-1", **rec})
        git(self.repo, "checkout", "-q", "-B", "dispatch/batch-a-1", "main")
        (self.repo / earlier).parent.mkdir(parents=True, exist_ok=True)
        head = self.commit(earlier)
        git(self.repo, "update-ref", "refs/remotes/origin/dispatch/batch-a-1", head)
        git(self.repo, "checkout", "-q", "-B", "dispatch/new", head)
        self.mode_file().unlink(missing_ok=True)
        return head

    def test_a_batch_job_is_quick_only_when_no_item_is_safety_and_its_diff_holds_no_safety_path(self):
        self.cfg.state_dir = Path(self.dir.name) / "state"
        later = {**self.first, "batch": "a-1", "base": "dispatch/batch-a-1", "batch_with": ["m1"]}
        fix = {**self.rec, "batch": "a-1"}
        plain, safe = {"item": "m1", "safety": False}, {"item": "m1", "safety": True}
        cases = [("routine batch", later, [plain], "e.txt", Hub(), "precheck: quick for dispatch/new's first push since"),
                 ("a safety item", later, [safe], "e.txt", Hub(), "full, batch a-1 holds the safety item m1"),
                 ("a safety path", later, [plain], "core/src/e.cpp",
                  Hub(), "full, batch a-1's earlier items change core/src/e.cpp, on a safety path"),
                 ("an item with no record", later, [], "e.txt", Hub(), "full, batch a-1's item m1 has no record"),
                 ("a routine batch's fix round", fix, [plain], "e.txt", Hub(self.pull()), "quick for #7's fix round"),
                 ("a safety item's fix round", fix, [safe], "e.txt", Hub(self.pull()), "holds the safety item m1"),
                 ("a report job", {**later, "report": True}, [plain], "e.txt", Hub(), "full, a report job")]
        for name, rec, members, earlier, hub, said in cases:
            with self.subTest(name):
                self.batch_start(members, earlier)
                self.assertIn(said, self.first_decide(hub, rec))
                self.assertEqual(self.mode_file().exists(), "quick" in said)
        self.batch_start([], "e.txt")
        self.cfg.state_dir = None
        self.assertIn("full, batch a-1's records cannot be read", self.first_decide(Hub(), {**later, "batch_with": []}))

    def first_mode(self):
        self.mode_file().write_text(json.dumps({"mode": "quick", "push": "first", "pr": None, "branch": "dispatch/new",
                                                "since": self.start, "safety_globs": ["core/src/**"]}), encoding="utf-8")

    def test_a_quick_first_push_runs_its_suites_and_is_logged_as_a_first_push(self):
        self.first_mode()
        head = self.commit("d")
        steps = []
        got, calls = self.run_extra(self.body(fix=False), steps)
        self.assertEqual((steps, len(calls)), ([["mutate"]], 1))
        self.assertIn("quick push of dispatch/new's first push", got[0].detail[0])
        entry = json.loads(self.log.read_text(encoding="utf-8"))
        self.assertEqual((entry["sha"], entry["kind"], entry["push"], entry["pr"], entry["branch"]),
                         (head, "quick", "first", None, "dispatch/new"))

    def test_a_later_push_of_the_same_job_is_full_once_origin_holds_the_branch(self):
        self.first_mode()
        first = self.commit("d")
        steps = []
        self.run_extra(self.body(fix=False), steps)
        git(self.repo, "update-ref", "refs/remotes/origin/dispatch/new", first)
        second = self.commit("e")
        got, calls = self.run_extra(self.body(fix=False), steps)
        self.assertEqual((steps, len(calls)), ([["mutate"], ["coverage", "mutate"]], 0))
        self.assertEqual(got[0].detail, ["full precheck: origin already holds dispatch/new, so this is not the job's "
                                         "first push"])
        entries = [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(e["sha"], e["kind"], e.get("push")) for e in entries],
                         [(first, "quick", "first"), (second, "full", None)])

    def test_safety_by_path_anywhere_in_the_first_push_is_full(self):
        self.first_mode()
        (self.repo / "core" / "src").mkdir(parents=True)
        (self.repo / "core" / "src" / "b.cpp").write_text("b", encoding="utf-8")
        git(self.repo, "add", "core/src/b.cpp")
        git(self.repo, "commit", "-q", "-m", "safety")
        self.commit("after")
        steps = []
        got, calls = self.run_extra(self.body(), steps)
        self.assertEqual((steps, calls), ([["coverage", "mutate"]], []))
        self.assertIn("core/src/b.cpp, on a safety path", got[0].detail[0])

    def test_the_setting_turned_full_after_the_runner_wrote_the_mode_is_full(self):
        self.first_mode()
        self.commit("d")
        steps = []
        got, _ = self.run_extra(self.body(first=False), steps)
        self.assertEqual(steps, [["coverage", "mutate"]])
        self.assertIn("first_pushes is full", got[0].detail[0])

    def test_a_first_push_mode_with_a_number_or_a_fix_mode_without_one_is_malformed(self):
        for push, pr in (("first", 7), ("first", "7"), ("first", True), ("first", 0), ("fix", None), ("fix", "7"),
                         ("other", None)):
            with self.subTest(push=push):
                self.mode_file().write_text(json.dumps({"mode": "quick", "push": push, "pr": pr, "branch": "dispatch/new",
                                                        "since": self.start, "safety_globs": []}), encoding="utf-8")
                self.assertEqual(precheck_quick.read(str(self.repo)), (None, "the mode file is malformed"))

    def test_the_report_counts_first_pushes_and_fix_rounds_apart(self):
        self.log.parent.mkdir(parents=True)
        lines = [{"sha": "a" * 40, "kind": "full", "s": 600},
                 {"sha": "b" * 40, "kind": "quick", "push": "first", "pr": None, "branch": "dispatch/n",
                  "skipped": {"coverage": "diff-coverage"}, "s": 60},
                 {"sha": "c" * 40, "kind": "quick", "push": "first", "pr": None, "branch": "dispatch/m",
                  "skipped": {"coverage": "diff-coverage"}, "s": 60},
                 {"sha": "d" * 40, "kind": "quick", "push": "fix", "pr": 7, "skipped": {"coverage": "diff-coverage"},
                  "s": 60},
                 {"sha": "e" * 40, "kind": "quick", "pr": 8, "skipped": {"coverage": "diff-coverage"}, "s": 60}]
        self.log.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
        answers = {"b" * 40: "fail", "c" * 40: "pass", "d" * 40: "pass", "e" * 40: "fail"}
        out = precheck_quick.report(self.body(), "o/r", None, lambda gh, github, sha, job: answers[sha])
        self.assertEqual(out[:2], ["bbbbbbbbbb dispatch/n first push quick: skipped coverage (CI diff-coverage: fail)",
                                   "cccccccccc dispatch/m first push quick: skipped coverage (CI diff-coverage: pass)"])
        self.assertEqual(out[2], "dddddddddd #7 quick: skipped coverage (CI diff-coverage: pass)")
        self.assertEqual(out[-2], "4 quick pushes (2 first pushes, 2 fix rounds, 0 default pushes); 2 reds a skipped "
                                  "step would have caught (1 on first pushes, 1 on fix rounds, 0 on default pushes); "
                                  "36 minutes saved (median full push 10.0 min over 1)")
        self.assertEqual(out[-1], "trial: 4 of 10 judged pushes, 2 misses")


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
               ({"first_pushes": "fast"}, "first_pushes is full"),
               ({"first_pushes": "quick"}, "first_pushes quick needs fix_round_suites"),
               ({"default_pushes": "fast"}, "default_pushes is full"),
               ({"default_pushes": "quick"}, "default_pushes quick needs fix_round_suites"),
               ({"fix_round_ci": {"tests": "x"}}, "fix_round_ci maps"),
               ({"fix_round_ci": {"mutate": "mutation"}}, "cannot map mutate unless fix_round_ci_local names it"),
               ({"fix_round_ci_local": ["coverage"]}, "fix_round_ci_local names coverage; it names a step that stays"),
               ({"fix_round_ci_local": ["mutate"]}, "names mutate, which fix_round_ci maps to no CI job")]
        for body, why in bad:
            with self.subTest(why=why):
                with self.assertRaises(lane_config.LaneConfigError) as caught:
                    lane_config.precheck(self.lanes(body))
                self.assertIn(why, str(caught.exception))
        named = {"fix_round_ci": {"mutate": "mutation"}, "fix_round_ci_local": ["mutate"]}
        self.assertEqual(lane_config.precheck(self.lanes(named)), named)


if __name__ == "__main__":
    unittest.main()
