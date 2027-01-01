"""The pre-push pass a push's other URLs reuse: its key, its time window and when precheck stores it, on real git repos."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import os
import shutil
import subprocess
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

from agent_tools import cli_precheck, precheck, precheck_hook, precheck_pass, precheck_quick  # noqa: E402
from tasks import dispatch_env, dispatch_job  # noqa: E402
from tests.dispatch_fakes import make_config  # noqa: E402

NOW = 1_800_000_000.0
ZERO = precheck_hook.ZERO


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class Stand:
    """A stand-in for precheck's checks: counts its calls and answers a fixed status and output."""

    def __init__(self, status=0, output=(), during=None):
        self.status, self.output, self.during, self.calls = status, list(output), during, 0

    def __call__(self, lines):
        self.calls += 1
        if self.during:
            self.during()
        return self.status, list(self.output)


class Repo(unittest.TestCase):
    """A repository with origin/main one commit behind the checked-out feat branch."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.repo = Path(self.dir.name) / "main"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        self.commit("a")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.repo, "checkout", "-q", "-b", "feat")
        self.head = self.commit("b")
        self.repo = str(self.repo)

    def commit(self, name):
        (Path(self.repo) / name).write_text(name, encoding="utf-8")
        git(self.repo, "add", name)
        git(self.repo, "commit", "-q", "-m", name)
        return git(self.repo, "rev-parse", "HEAD")

    def line(self, sha=None, remote="c" * 40, ref="refs/heads/feat"):
        return f"{ref} {sha or self.head} {ref} {remote}"

    def run_push(self, lines, stand, clock=NOW, repo=None):
        return precheck_pass.guarded(repo or self.repo, lines, stand, clock=lambda: clock)

    def reused(self, lines, clock=NOW, repo=None):
        return precheck_pass.reuse(repo or self.repo, lines, clock=lambda: clock)

    def stored(self):
        folder = Path(git(self.repo, "rev-parse", "--path-format=absolute", "--git-common-dir")) / precheck_pass.FOLDER
        return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


class Store(Repo):
    def test_a_pass_is_reused_within_15_minutes_for_any_ref_at_the_same_head_and_base(self):
        cases = [("the next URL at once", 0, [self.line()], True),
                 ("14 minutes on", 14 * 60, [self.line()], True),
                 ("another remote sha", 60, [self.line(remote=ZERO)], True),
                 ("past 15 minutes", 901, [self.line()], False),
                 ("a clock behind the pass", -60, [self.line()], False),
                 ("another remote ref", 60, [f"refs/heads/feat {self.head} refs/heads/other {'c' * 40}"], True),
                 ("another local ref", 60, [self.line(ref="refs/heads/x")], True),
                 ("git push origin HEAD", 60, [f"HEAD {self.head} refs/heads/feat {ZERO}"], True),
                 ("a ref at another sha", 60, [self.line(sha="e" * 40)], False)]
        for name, later, second, want in cases:
            with self.subTest(name):
                stand = Stand()
                self.assertEqual(self.run_push([self.line()], stand), (0, []))
                self.assertEqual(self.reused(second, NOW + later), want)
                self.assertEqual(stand.calls, 1)

    def test_a_pass_stored_under_another_project_config_or_tool_is_not_reused(self):
        checks = {"checks": [{"name": "nobad", "run": "python nobad.py"}]}
        real = precheck_pass.scope("havne", checks, "", str(REPO_ROOT))
        cases = [("the same checker", real, True),
                 ("another project with no checks", precheck_pass.scope("rvweak", {}, "", str(REPO_ROOT)), False),
                 ("the same name, no checks", precheck_pass.scope("havne", {}, "", str(REPO_ROOT)), False),
                 ("another compile database", precheck_pass.scope("havne", checks, "b/compile_commands.json",
                                                                  str(REPO_ROOT)), False),
                 ("another tool root", precheck_pass.scope("havne", checks, "", self.dir.name), False),
                 ("another parity mode", precheck_pass.scope("havne", checks, "", str(REPO_ROOT),
                                                             {"parity": "block", "quick": None, "skip": False}), False),
                 ("no checker named", None, False)]
        for name, stored, want in cases:
            with self.subTest(name):
                precheck_pass.guarded(self.repo, [self.line()], Stand(), clock=lambda: NOW, scope=stored)
                self.assertEqual(precheck_pass.reuse(self.repo, [self.line()], clock=lambda: NOW, scope=real),
                                 want)
                for path in precheck_pass.where(self.repo, [self.line()], checker=stored).parent.iterdir():
                    path.unlink()

    def test_a_failing_first_run_stores_nothing_and_removes_an_older_pass(self):
        self.run_push([self.line()], Stand())
        self.assertTrue(self.reused([self.line()]))
        stand = Stand(1, ["docs_size: fail"])
        self.assertEqual(self.run_push([self.line()], stand)[0], 1)
        self.assertFalse(self.reused([self.line()]))
        self.assertEqual(self.stored(), [])

    def test_a_run_that_did_not_check_every_ref_stores_nothing(self):
        other = "e" * 40
        cases = [("a ref that is not HEAD", [self.line(), self.line(sha=other, ref="refs/heads/y")], []),
                 ("a deleted ref", [f"(delete) {ZERO} refs/heads/y {other}"], []),
                 ("an unread ref line", [f"HEAD@{{0 minutes ago}} {self.head} refs/heads/x {ZERO}"], []),
                 ("no refs at all", [], []),
                 ("a not checked note", [self.line()], ["refs/heads/y is not the checkout's HEAD: its range was not checked"]),
                 ("a not prechecked note", [self.line()], ["this push was not prechecked"])]
        for name, lines, output in cases:
            with self.subTest(name):
                self.run_push(lines, Stand(0, output))
                self.assertEqual(self.stored(), [])
                self.assertFalse(self.reused(lines))

    def test_a_worktree_that_differs_from_head_neither_stores_nor_reuses(self):
        bad = Path(self.repo) / "b"
        bad.unlink()
        self.run_push([self.line()], Stand())
        self.assertEqual(self.stored(), [])
        git(self.repo, "checkout", "--", "b")
        self.assertFalse(self.reused([self.line()]))
        self.run_push([self.line()], Stand())
        (Path(self.repo) / "untracked").write_text("x", encoding="utf-8")
        self.assertFalse(self.reused([self.line()]))

    def test_no_origin_main_stores_nothing(self):
        git(self.repo, "update-ref", "-d", "refs/remotes/origin/main")
        self.run_push([self.line()], Stand())
        self.assertEqual(self.stored(), [])

    def test_a_head_or_base_that_moves_during_the_checks_stores_nothing(self):
        def head():
            self.commit("c")

        def base():
            git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")

        for name, move in (("HEAD", head), ("origin/main", base)):
            with self.subTest(name):
                self.run_push([self.line()], Stand(during=move))
                self.assertEqual(self.stored(), [])
                self.head = git(self.repo, "rev-parse", "HEAD")

    def test_a_moved_base_reruns(self):
        self.run_push([self.line()], Stand())
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertFalse(self.reused([self.line()]))

    def test_another_worktree_at_the_same_head_does_not_reuse_the_pass(self):
        lane = Path(self.dir.name) / "lane"
        git(self.repo, "worktree", "add", "-q", "--detach", str(lane), self.head)
        self.run_push([self.line()], Stand())
        self.assertTrue(self.reused([self.line()]))
        self.assertFalse(self.reused([self.line()], repo=str(lane)))

    def test_a_pass_file_without_a_time_in_the_window_is_not_a_pass(self):
        self.run_push([self.line()], Stand())
        [name] = self.stored()
        path = precheck_pass.where(self.repo, [self.line()])
        self.assertEqual(path.name, name)
        for text, want in ((f"pass {int(NOW)}\n", True), ("pass\n", False), (f"fail {int(NOW)}\n", False),
                           (f"pass {int(NOW) + 3 * 86400}\n", False), ("pass soon\n", False), ("", False)):
            with self.subTest(text):
                path.write_text(text, encoding="utf-8")
                self.assertEqual(self.reused([self.line()]), want)

    def test_a_store_run_prunes_passes_out_of_the_day_and_keeps_the_rest(self):
        self.run_push([self.line()], Stand())
        folder = precheck_pass.where(self.repo, [self.line()]).parent
        bodies = {"old": f"pass {int(NOW) - 86401}\n", "recent": f"pass {int(NOW) - 3600}\n",
                  "future": f"pass {int(NOW) + 3600}\n", "junk": "pass\n"}
        for name, body in bodies.items():
            (folder / name).write_text(body, encoding="utf-8")
        self.run_push([self.line()], Stand())
        self.assertEqual(sorted(p.name for p in folder.iterdir() if len(p.name) < 64), ["recent"])


class ServesThePush(Repo):
    """A standalone `precheck` stores the pass the pre-push hook's `--reuse-only` step reads, through the commands."""

    SECTION = {"checks": [{"name": "nobad", "argv": ["python", "nobad.py"]}]}

    def setUp(self):
        super().setUp()
        git(self.repo, "remote", "add", "origin", self.dir.name)
        self.calls, self.section, self.fail = 0, dict(self.SECTION), False
        proj = SimpleNamespace(name="p", github="", github_host="github.com", profile=None, root=Path(self.repo))
        for target, value in ((cli_precheck, {"_precheck_project": lambda args: proj, "_blast_radius": lambda *a: []}),
                              (cli_precheck.lane_config, {"precheck": lambda p: self.section}),
                              (cli_precheck.precheck, {"check": self.check}),
                              (cli_precheck.precheck_adr, {"results": lambda *a, **k: []}),
                              (cli_precheck.open_claims, {"precheck_results": lambda *a, **k: []})):
            for name, stand in value.items():
                patcher = mock.patch.object(target, name, stand)
                patcher.start()
                self.addCleanup(patcher.stop)

    def check(self, *args, **kwargs):
        self.calls += 1
        return [precheck.Result("nobad", "fail" if self.fail else "pass", [])]

    def command(self, range_=None, push_line=None, kept=False, since=0, reuse=True):
        """The standalone precheck, or with a `push_line` the hook's `--reuse-only` step (its full step with `reuse` off)."""
        args = SimpleNamespace(project="p", repo=self.repo, install_hook=False, owner_skip=None,
                               owner_skip_clear=False, why=None, compile_db=None, pre_push=push_line is not None,
                               reuse_only=push_line is not None and reuse,
                               remote="origin" if push_line is not None else None, parity_report=False,
                               fix_round_report=False, range=range_, json=False, kept=kept, since=since)
        with mock.patch.object(precheck_hook, "main_stdin", lambda: [push_line]), \
                contextlib.redirect_stdout(io.StringIO()):
            return cli_precheck.precheck_command(args)

    def test_a_push_after_a_passed_precheck_at_the_same_head_runs_no_check(self):
        def section():
            self.section = {"checks": [{"name": "nobad", "argv": ["python", "other.py"]}]}

        def dirty():
            (Path(self.repo) / "untracked").write_text("x", encoding="utf-8")

        def failed():
            self.fail = True

        def nothing():
            pass

        git(self.repo, "update-ref", "refs/remotes/origin/dev", "HEAD")
        folder = Path(git(self.repo, "rev-parse", "--path-format=absolute", "--git-common-dir")) / precheck_pass.FOLDER
        batch = f"refs/heads/feat {self.head} refs/heads/feat {ZERO}"
        cases = [("the job's push", None, nothing, nothing, f"HEAD {self.head} refs/heads/feat {ZERO}", 0),
                 ("the runner's batch push", None, nothing, nothing, batch, 0),
                 ("a changed checker section", None, nothing, section, batch, 1),
                 ("a dirty tree", None, nothing, dirty, batch, 1),
                 ("a failed precheck", None, failed, nothing, batch, 1),
                 ("a precheck from another base", "origin/dev..HEAD", nothing, nothing, batch, 1)]
        for name, range_, before, between, line, want in cases:
            with self.subTest(name):
                shutil.rmtree(folder, ignore_errors=True)
                self.calls, self.section, self.fail = 0, dict(self.SECTION), False
                before()
                self.command(range_)
                self.assertEqual(self.calls, 1)
                between()
                self.assertEqual(self.command(push_line=line), want)
                (Path(self.repo) / "untracked").unlink(missing_ok=True)

    @unittest.skipUnless(shutil.which("sh"), "needs sh to run the hook's root line")
    def test_a_resumed_jobs_push_reuses_its_own_precheck_and_a_quick_pass_a_moved_head_or_base_runs_again(self):
        """The job's precheck runs from the runner's root (the brief's tools_dir); its push runs the hook installed in the
        project's checkout, whose root line reads LLMORC_DIR from the job's environment, else the checkout it names."""
        installed = (Path(self.dir.name) / "main-checkout").as_posix()
        line = precheck_hook.ROOT_LINE.search(precheck_hook.hook_text("p", installed)).group(0)
        base = {k: v for k, v in os.environ.items() if k != "LLMORC_DIR"}
        files = dispatch_env.Files(Path(self.dir.name) / "s.json", None, Path(self.dir.name) / "d.json")
        job = dispatch_job.env(make_config(Path(self.dir.name)), "dispatch1", files, base)
        hook_root = subprocess.run([shutil.which("sh"), "-c", f'{line}\nprintf %s "$LLMORC_DIR"'], env=job,
                                   capture_output=True, text=True, check=True).stdout
        job_root = dispatch_env.REPO_ROOT.as_posix()
        start = git(self.repo, "rev-parse", "refs/remotes/origin/main")
        self.head = self.commit("b2")
        quick = {"checks": self.SECTION["checks"], "first_pushes": "quick", "fix_round_suites": ["python", "-m", "pytest"]}
        folder = Path(git(self.repo, "rev-parse", "--path-format=absolute", "--git-common-dir")) / precheck_pass.FOLDER

        def decide(section, repo, *args, **kwargs):
            if self.quick:
                return precheck_quick.Quick(None, start, "feat", (), precheck_quick.FIRST), ""
            return None, "no runner's mode file (a push the runner kept full, or no dispatcher job)"

        def head():
            return self.commit("c")

        def moved_base():
            git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD~1")
            return self.head

        def pre_push(*args, **kwargs):
            self.calls += 1
            return 0, ["nobad: pass"]

        cases = [("a resumed job's push at the same head", dict(self.SECTION), lambda: self.head, 1),
                 ("a quick pass before a full push", quick, lambda: self.head, 2),
                 ("a moved head", dict(self.SECTION), head, 2),
                 ("a moved base", dict(self.SECTION), moved_base, 2)]
        for name, section, between, want in cases:
            with self.subTest(name), \
                    mock.patch.object(cli_precheck.precheck_quick, "decide", decide), \
                    mock.patch.object(cli_precheck.precheck_quick, "suites",
                                      lambda *a, **k: precheck.Result(precheck_quick.SUITES, "pass", [])), \
                    mock.patch.object(precheck_hook, "pre_push", pre_push), \
                    mock.patch.object(cli_precheck.push_notice, "client_pid", lambda: 0), \
                    mock.patch.object(cli_precheck.push_notice, "after", lambda *a, **k: None):
                shutil.rmtree(folder, ignore_errors=True)
                git(self.repo, "reset", "-q", "--hard", self.head)
                git(self.repo, "update-ref", "refs/remotes/origin/main", start)
                self.calls, self.section, self.quick = 0, section, True
                with mock.patch.object(precheck_hook, "own_root", lambda: job_root):
                    self.assertEqual(self.command(), 0)
                self.assertEqual(self.calls, 1)
                pushed, self.quick = between(), False
                push = f"HEAD {pushed} refs/heads/feat {ZERO}"
                with mock.patch.object(precheck_hook, "own_root", lambda: hook_root):
                    self.assertEqual(self.command(push_line=push) and self.command(push_line=push, reuse=False), 0)
                self.assertEqual(self.calls, want)

    def test_kept_reads_a_pass_past_the_window_while_it_is_kept_and_since_one_stamped_at_or_after_it(self):
        """The last column reads with --since 30 seconds ago: a lost round's start, which an older pass never serves."""
        folder = Path(git(self.repo, "rev-parse", "--path-format=absolute", "--git-common-dir")) / precheck_pass.FOLDER
        line = f"HEAD {self.head} refs/heads/feat {ZERO}"
        cases = [("in the window, after since", 10, 0, 0, 0), ("in the window, before since", 60, 0, 0, 1),
                 ("past the window", precheck_pass.WINDOW + 60, 1, 0, 1), ("past the keep", precheck_pass.KEEP + 60, 1, 1, 1)]
        for name, age, plain, kept, since in cases:
            with self.subTest(name):
                shutil.rmtree(folder, ignore_errors=True)
                self.command()
                (stored,) = list(folder.iterdir())
                now = time.time()
                precheck_pass._keep(stored, now - age)
                self.assertEqual((self.command(push_line=line), self.command(push_line=line, kept=True),
                                  self.command(push_line=line, kept=True, since=now - 30)), (plain, kept, since))

    def test_a_pass_under_block_serves_a_push_that_warns_and_never_the_reverse(self):
        """An auto parity mode past its warn days: the side that reads its evidence blocks, the side that cannot warns."""
        parity = {"mode": "auto", "since": "2000-01-01", "warn_days": 1, "min_pairs": 1, "max_false_alarms": 0}
        folder = Path(git(self.repo, "rev-parse", "--path-format=absolute", "--git-common-dir")) / precheck_pass.FOLDER
        cases = [("read by the precheck, unread by the push", True, 0),
                 ("unread by the precheck, read by the push", False, 1)]
        for name, online_reads, want in cases:
            def evidence(section, github, gh, online_reads=online_reads):
                reads = (gh is not cli_precheck._offline) == online_reads
                return cli_precheck.parity_config.Evidence(1 if reads else 0, 0, not reads)
            with self.subTest(name), mock.patch.object(cli_precheck.parity, "evidence", evidence), \
                    mock.patch.object(cli_precheck.parity, "for_range", lambda *a, **k: []):
                shutil.rmtree(folder, ignore_errors=True)
                self.calls, self.section = 0, {**self.SECTION, "parity": parity}
                self.command()
                self.assertEqual(self.calls, 1)
                self.assertEqual(self.command(push_line=f"HEAD {self.head} refs/heads/feat {ZERO}"), want)


class Unread(unittest.TestCase):
    def test_a_pushed_ref_line_that_does_not_parse_fails_the_push(self):
        head, base = "a" * 40, "b" * 40
        cases = [("a ref expression with spaces", f"HEAD@{{0 minutes ago}} {head} refs/heads/x {ZERO}"),
                 ("a short remote sha", f"refs/heads/x {head} refs/heads/x 0"),
                 ("three fields", f"refs/heads/x {head} refs/heads/x")]
        for name, line in cases:
            with self.subTest(name):
                ranges, notes = precheck_hook.pushed_ranges([line, f"refs/heads/y {head} refs/heads/y {base}"], head)
                self.assertEqual(ranges, [f"origin/main..{head}"])
                self.assertEqual(len(notes), 1)
                self.assertIn("cannot read the pushed ref line", notes[0])
                status, out = precheck_hook.pre_push(".", [line], run=lambda argv, cwd, env: (0, head + "\n"),
                                                     check=lambda *a, **kw: [])
                self.assertEqual(status, 1)
                self.assertIn("push refused", out[-1])


if __name__ == "__main__":
    unittest.main()
