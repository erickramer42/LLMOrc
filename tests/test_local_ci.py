"""A plain git project's local CI result is green only at the one head, tree, command and image that ran; container and git faked."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import importlib.util
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tasks import change_record as cr
from tasks import dispatch_iso, hook_probe, local_ci
from tasks.__main__ import main

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("land_for_local_ci", ROOT / "scripts" / "land.py")
land = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(land)

H1, T1, H2, T2, BASE = "a" * 40, "b" * 40, "c" * 40, "d" * 40, "e" * 40
BRANCH = "dispatch/x"
TEST = {"argv": ["make", "test"], "timeout_s": 60}
DOCKER = {"docker": {"image": "job:1"}}
HOST = {"kind": "git", "remote": "ssh://git.example/r.git", "server_guard": "hook", "land": "ff"}


def done(code=0, out=b"", err=b""):
    return subprocess.CompletedProcess([], code, out, err)


class FakeBox:
    """git in the project root and docker: the container's clone prints before/after/exit under the nonce it read from stdin,
    as the script does; `before`, `after`, `exit` and `hang` shape one run."""

    def __init__(self, tree=T1):
        self.tree, self.before, self.after, self.exit, self.hang, self.log = tree, (H1, T1), (H1, T1), 0, False, "ok\n"
        self.calls = []

    def __call__(self, argv, **kw):
        self.calls.append((list(argv), kw))
        if argv[0] == "git":
            args = argv[3:]
            if args[0] == "rev-parse" and args[-1] == f"{H1}^{{tree}}":
                return subprocess.CompletedProcess(argv, 0, self.tree + "\n", "")
            if args[0] == "bundle":
                return done(0, b"# v2 git bundle\n")
            return done(0)
        if argv[:2] == ["docker", "run"]:
            if self.hang:
                raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
            nonce = kw["input"].split(b"\n", 1)[0].decode()
            lines = [f"{nonce} before {' '.join(self.before)}", f"{nonce} after {' '.join(self.after)}",
                     f"{nonce} exit {self.exit}", self.log]
            return done(0, "\n".join(lines).encode())
        if argv[:3] == ["docker", "image", "inspect"]:
            return subprocess.CompletedProcess(argv, 0, "sha256:1234\n", "")
        return done(0)

    def docker_run(self):
        return next(a for a, _ in self.calls if a[:2] == ["docker", "run"])


class LocalCiCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        (self.tmp / "repo").mkdir()
        self.records = self.tmp / "records"
        self.projects = self.tmp / "projects.json"
        self.write()
        self.box = FakeBox()

    def write(self, test=TEST, run_in=DOCKER, host=HOST):
        entry = {"root": "repo", "host": host, "dispatch": {"run_in": run_in} if run_in else {}}
        if test is not None:
            entry["test"] = test
        self.projects.write_text(json.dumps({"projects": {"demo": entry}}), encoding="utf-8")
        self.run_in = dispatch_iso.parse(run_in)

    def cfg(self):
        return SimpleNamespace(project="demo", projects_file=self.projects, records=self.records, run_in=self.run_in)

    def record(self, tree=T1):
        return cr.create(self.records, "demo", BRANCH, "main", BASE, H1, tree, "t", "b")

    def run_ci(self):
        return local_ci.run(self.cfg(), H1, run=self.box)

    def verdict(self):
        git = local_ci.git_project(self.projects, "demo")
        return local_ci.verdict(self.records, git[0], git[1], BRANCH, H1)

    def kept(self):
        return cr.read(self.records, "demo", 1)["result"]


class RunTable(LocalCiCase):
    def test_each_run_is_bound_to_the_head_and_tree_it_ran(self):
        rows = [
            ("exit 0", {}, T1, "passes", "green", None),
            ("exit 1", {"exit": 1}, T1, "fails", "red", None),
            ("head moves during the run", {"after": (H2, T2)}, T1, "error", "red", f"HEAD was {H2} after"),
            ("the clone's tree is another", {"before": (H1, T2)}, T1, "error", "red", f"tree was {T2} before"),
            ("the record's tree is another", {}, T2, "error", "pending", "the record's tree"),
            ("the command over its limit", {"exit": 124}, T1, "error", "red", "over 60 seconds"),
            ("the container past the backstop", {"hang": True}, T1, "error", "red", "the container ran over 660 seconds"),
        ]
        for name, change, tree, status, state, reason in rows:
            with self.subTest(name):
                self.setUp()
                self.record(tree)
                for key, value in change.items():
                    setattr(self.box, key, value)
                self.run_ci()
                got = self.kept()
                self.assertEqual((got["status"], got["head"], got["tree"]), (status, H1, T1))
                self.assertEqual(got["command_sha"], local_ci.command_sha(local_ci.load_project("demo", self.projects).test))
                if reason:
                    self.assertIn(reason, got["reason"])
                self.assertEqual(self.verdict()[0], state)
                if change.get("hang"):
                    self.assertTrue(any(a[:2] == ["docker", "kill"] for a, _ in self.box.calls))

    def test_a_result_for_another_command_or_image_is_not_green(self):
        rows = [("another argv", {**TEST, "argv": ["make", "check"]}, DOCKER),
                ("another timeout", {**TEST, "timeout_s": 61}, DOCKER),
                ("another image", {**TEST, "image": "other:2"}, DOCKER)]
        for name, test, run_in in rows:
            with self.subTest(name):
                self.setUp()
                self.record()
                self.run_ci()
                self.assertEqual(self.verdict()[0], "green")
                self.write(test, run_in)
                state, line = self.verdict()
                self.assertEqual(state, "pending", line)

    def test_a_result_the_record_moved_off_during_the_run_is_not_kept(self):
        self.record()

        def moved(argv, **kw):
            if argv[:2] == ["docker", "run"]:
                cr.set_head(self.records, "demo", 1, H2, T2)
            return self.box(argv, **kw)
        local_ci.run(self.cfg(), H1, run=moved)
        rec = cr.read(self.records, "demo", 1)
        self.assertIsNone(rec["result"])
        self.assertEqual(rec["events"][-1]["kind"], "result-stale")

    def test_a_refused_project_writes_nothing_and_is_never_green(self):
        rows = [("no test block", {"test": None}, "names no test command"),
                ("a distro project", {"run_in": {"distro": {"wsl": "d", "user": "job"}}}, "no network is not proven"),
                ("no run_in and no server hook", {"run_in": None, "host": {**HOST, "server_guard": "none"}},
                 "only behind a server hook"),
                ("no run_in behind a hook no probe has shown", {"run_in": None},
                 "no probe record .* git-hook-probe --project demo")]
        for name, change, why in rows:
            with self.subTest(name):
                self.setUp()
                self.record()
                self.write(**{"test": TEST, "run_in": DOCKER, "host": HOST, **change})
                with self.assertRaisesRegex(local_ci.LocalCiError, why):
                    self.run_ci()
                self.assertIsNone(self.kept())
                self.assertFalse(any(a[0] == "docker" for a, _ in self.box.calls))
        self.setUp()
        self.record()
        self.run_ci()
        self.write(test=None)
        self.assertEqual(self.verdict()[0], "red", "a passing result under no test block reads as green")

    def test_the_container_has_no_network_no_mount_no_variable_and_a_fresh_clone(self):
        self.record()
        self.run_ci()
        argv = self.box.docker_run()
        self.assertEqual(argv[argv.index("--network") + 1], "none")
        for flag in ("-e", "--env", "--mount", "-v", "--volume", "--env-file", "--privileged"):
            self.assertNotIn(flag, argv)
        self.assertEqual(argv[argv.index("--entrypoint") + 2:argv.index("--entrypoint") + 4], ["job:1", "-c"])
        self.assertEqual(argv[-3:], ["60", "make", "test"])
        self.assertNotIn("60", argv[argv.index("-c") + 1])
        env = next(kw["env"] for a, kw in self.box.calls if a[:2] == ["docker", "run"])
        self.assertFalse(set(env) - {k.upper() for k in dispatch_iso.KEEP_ENV} - set(dispatch_iso.KEEP_ENV))
        self.assertEqual(self.kept()["image"], "job:1")


@unittest.skipUnless(all(shutil.which(p) for p in ("sh", "git", "timeout")), "needs sh, git and timeout")
class RealScript(LocalCiCase):
    def test_a_command_past_its_limit_that_exits_0_does_not_pass(self):
        repo = self.tmp / "repo"
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        subprocess.run([*git, "init", "-q"], check=True, capture_output=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "c"], check=True, capture_output=True)
        head, tree = subprocess.run([*git, "rev-parse", "HEAD", "HEAD^{tree}"], check=True, capture_output=True,
                                    text=True).stdout.split()
        self.write({"argv": ["sh", "-c", "sleep 4; exit 0"], "timeout_s": 1})
        cr.create(self.records, "demo", BRANCH, "main", BASE, head, tree, "t", "b")

        def run(argv, **kw):
            if argv[:2] == ["docker", "run"]:
                return subprocess.run(["sh", *argv[argv.index("--entrypoint") + 3:]], **kw)
            if argv[:2] == ["docker", "image"]:
                return done(0, "sha256:1\n")
            return subprocess.run(argv, **kw)
        got = local_ci.run(self.cfg(), head, run=run)
        self.assertEqual((got["status"], got["exit"], got.get("reason")), ("error", 124, "over 1 seconds"), got)
        git_proj = local_ci.git_project(self.projects, "demo")
        self.assertEqual(local_ci.verdict(self.records, git_proj[0], git_proj[1], BRANCH, head)[0], "red")


class HostPath(LocalCiCase):
    def test_no_run_in_behind_a_hook_runs_in_repro_runner_s_worktree(self):
        rows = [("passes", (H1, T1), 0, "passes"), ("head moves", (H2, T2), 0, "error"), ("fails", (H1, T1), 1, "fails")]
        for name, after, code, status in rows:
            with self.subTest(name):
                self.setUp()
                self.write(run_in=None)
                hook_probe.write(self.records, {"format": hook_probe.FORMAT, "remote": HOST["remote"], "passed": True,
                                                "at": hook_probe.now().isoformat(timespec="seconds")})
                self.record()
                ran = self.host_run(after, code)
                self.assertEqual(ran[0][0], ["make", "test"])
                self.assertEqual(self.kept()["status"], status)
                self.assertFalse(any(a[0] == "docker" for a, _ in self.box.calls))

    def host_run(self, after, code):
        heads = iter([(H1, T1), after])
        where = self.tmp / "wt"
        ran = []

        def run(argv, **kw):
            if argv[:3] == ["git", "-C", str(where)]:
                return done(0, " ".join(next(heads)).encode())
            return self.box(argv, **kw)

        @contextlib.contextmanager
        def worktree(proj, head):
            yield head, where

        def execute(*a):
            ran.append(a)
            return {"status": "passes" if code == 0 else "fails", "exit": code, "log_tail": ""}
        with mock.patch.object(local_ci.repro_runner, "worktree", worktree):
            local_ci.run(self.cfg(), H1, run=run, execute=execute)
        return ran


class Readers(LocalCiCase):
    def test_ci_wait_and_land_read_the_local_result_for_a_git_project(self):
        self.record()
        self.run_ci()
        env = {"LLMORCH_RECORDS_DIR": str(self.records), "LLMORCH_PROJECTS_FILE": str(self.projects)}
        gh = mock.Mock(side_effect=AssertionError("GitHub was read"))
        with mock.patch.dict("os.environ", env), mock.patch("tasks.__main__.ci_block.block", gh), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            code = main(["ci-wait", "--project", "demo", "--branch", BRANCH, "--sha", H1, "--block", "--timeout-min", "0"])
        self.assertEqual(code, 0, out.getvalue())
        board = SimpleNamespace(projects_file=self.projects, dir=self.records / "tasks")
        lander = land.Lander(board, "demo", run=mock.Mock(side_effect=AssertionError("gh was run")))
        self.assertEqual(lander.ci_state(BRANCH, H1)[0], "green")
        self.assertEqual(lander.ci_state(BRANCH, H2)[0], "pending")
        self.box.exit = 1
        self.run_ci()
        self.assertEqual(lander.ci_state(BRANCH, H1)[0], "red")
        with mock.patch.dict("os.environ", env), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["ci-wait", "--project", "demo", "--branch", BRANCH, "--sha", H1, "--block"]), 1)

    def test_a_github_project_still_reads_github(self):
        self.projects.write_text(json.dumps({"projects": {"demo": {"root": "repo", "github": "o/demo"}}}), encoding="utf-8")
        self.assertIsNone(local_ci.git_project(self.projects, "demo"))
        board = SimpleNamespace(projects_file=self.projects, dir=self.records / "tasks")
        rows = json.dumps([{"databaseId": 1, "status": "completed", "conclusion": "success", "headSha": H1}])
        lander = land.Lander(board, "demo", run=lambda args, env=None: subprocess.CompletedProcess(args, 0, rows, ""))
        self.assertEqual(lander.ci_state(BRANCH, H1)[0], "green")


if __name__ == "__main__":
    unittest.main()
