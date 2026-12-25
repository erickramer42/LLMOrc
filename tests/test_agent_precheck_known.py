"""Pushes that need no precheck (deletes, recorded or held shas), their hook wiring and the background mirror push, on real git repos."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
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

from agent_tools import cli_precheck, lane_config, precheck_hook, precheck_known  # noqa: E402

ZERO = precheck_hook.ZERO
SHA = "a" * 40
OTHER = "b" * 40


def git(repo, *args, check=True):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          check=check, capture_output=True, text=True).stdout.strip()


def line(ref, local, remote=ZERO):
    return f"{ref} {local} {ref} {remote}"


class Known(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.repo = Path(self.dir.name) / "work"
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "a")
        self.sha = git(self.repo, "rev-parse", "HEAD")

    def test_only_deletes_need_no_precheck_and_a_mixed_push_does(self):
        gone = line("refs/heads/x", ZERO, SHA)
        cases = [("a delete", [gone], "only deletes"), ("two deletes", [gone, gone], "only deletes"),
                 ("a delete and a new sha", [gone, line("refs/heads/y", SHA)], None), ("nothing", [], None),
                 ("an unreadable line", [gone, "junk"], None)]
        for name, lines, want in cases:
            with self.subTest(name):
                self.assertEqual(precheck_known.known(str(self.repo), lines, "", []), want)

    def test_a_sha_with_a_record_in_the_main_checkout_only_is_known_and_a_worktrees_own_record_is_not(self):
        pushed = [line("refs/heads/main", self.sha)]
        records = ["Testing/land/merged/{sha}"]
        linked = self.repo.parent / "linked"
        git(self.repo, "worktree", "add", "-q", "-b", "side", str(linked))
        self.assertIsNone(precheck_known.known(str(linked), pushed, "origin", records))
        for folder, want in ((linked, False), (self.repo, True)):
            record = folder / "Testing" / "land" / "merged" / self.sha
            record.parent.mkdir(parents=True, exist_ok=True)
            record.write_text("", encoding="utf-8")
            self.assertEqual(bool(precheck_known.known(str(linked), pushed, "origin", records)), want, folder)
            self.assertIsNone(precheck_known.known(str(linked), pushed, "origin", []))
            record.unlink()

    def test_a_branch_the_remote_already_holds_at_that_sha_is_known_and_any_other_is_not(self):
        git(self.repo, "update-ref", "refs/remotes/origin/feat", self.sha)
        self.assertTrue(precheck_known.known(str(self.repo), [line("refs/heads/feat", self.sha)], "origin", []))
        for pushed, remote in (([line("refs/heads/other", self.sha)], "origin"),
                               ([line("refs/heads/feat", self.sha)], "sky"),
                               ([line("refs/heads/feat", self.sha)], ""),
                               ([line("refs/tags/feat", self.sha)], "origin")):
            self.assertIsNone(precheck_known.known(str(self.repo), pushed, remote, []))
        git(self.repo, "update-ref", "refs/remotes/origin/feat", git(self.repo, "rev-parse", "HEAD"))
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "b")
        moved = line("refs/heads/feat", git(self.repo, "rev-parse", "HEAD"))
        self.assertIsNone(precheck_known.known(str(self.repo), [moved], "origin", []))

    def test_a_passed_records_template_must_name_the_sha_and_stay_inside_the_checkout(self):
        for bad in ("Testing/merged", "../x/{sha}", "/abs/{sha}", "C:/x/{sha}", "a\\..\\{sha}"):
            with self.subTest(bad):
                self.assertTrue(lane_config._record_problem(bad))
        self.assertEqual(lane_config._record_problem("Testing/land/merged/{sha}"), "")

    def test_the_reuse_only_command_prints_why_and_exits_zero_for_a_known_push(self):
        gone = line("refs/heads/x", ZERO, SHA)
        before = precheck_hook.main_stdin
        precheck_hook.main_stdin = lambda: [gone]
        self.addCleanup(setattr, precheck_hook, "main_stdin", before)
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            self.assertEqual(cli_precheck._reuse(str(self.repo), {}, "origin", []), 0)
        self.assertIn("only deletes", shown.getvalue())

    def test_pre_push_reads_no_ci_over_the_network(self):
        proj = SimpleNamespace(name="p", github="o/p", profile=None, root=self.repo)
        seen = []
        original = cli_precheck._checks
        cli_precheck._checks = lambda *a, **k: seen.append(k.get("gh") or a[3:]) or original(*a, **k)
        self.addCleanup(setattr, cli_precheck, "_checks", original)
        cli_precheck.pre_push_check(proj, str(self.repo))
        self.assertEqual(seen[0][0]("gh")[0], 1)


@unittest.skipUnless(shutil.which("sh"), "no sh")
class HookWiring(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        root = Path(self.dir.name)
        self.tool = root / "tool" / "agent_tools"
        self.tool.mkdir(parents=True)
        for name in ("__init__", "precheck", "precheck_hook"):
            (self.tool / f"{name}.py").write_text("", encoding="utf-8")
        (self.tool / "__main__.py").write_text(
            "import sys\nopen(sys.argv[0] + '.calls', 'a').write(' '.join(sys.argv[1:]) + '\\n')\n", encoding="utf-8")
        self.gh, self.sky, self.work = root / "gh.git", root / "sky.git", root / "work"
        for bare in (self.gh, self.sky):
            subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.work)], check=True)
        git(self.work, "commit", "-q", "--allow-empty", "-m", "a")
        git(self.work, "remote", "add", "origin", self.gh.as_posix())
        git(self.work, "remote", "add", "sky", self.sky.as_posix())
        hook = self.work / ".git" / "hooks" / "pre-push"
        hook.write_text(precheck_hook.hook_text("havne", (root / "tool").as_posix()), encoding="utf-8", newline="\n")
        hook.chmod(0o755)
        (self.work / ".git" / "hooks" / "pre-push.local").write_text(
            '#!/bin/sh\necho x >> "$0.calls"\ncat > /dev/null\n', encoding="utf-8", newline="\n")
        (self.work / ".git" / "hooks" / "pre-push.local").chmod(0o755)

    def tool_calls(self):
        path = self.tool / "__main__.py.calls"
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def local_calls(self):
        path = self.work / ".git" / "hooks" / "pre-push.local.calls"
        return len(path.read_text(encoding="utf-8").split()) if path.exists() else 0

    def wait_for(self, check):
        for _ in range(100):
            if check():
                return True
            time.sleep(0.1)
        return check()

    def has(self, bare, ref):
        return subprocess.run(["git", "-C", str(bare), "rev-parse", "-q", "--verify", ref],
                              capture_output=True).returncode == 0

    def test_a_push_of_only_deletes_runs_the_local_hook_and_never_the_tool(self):
        git(self.work, "push", "-q", "origin", "main:feat")
        git(self.work, "push", "-q", "origin", "--delete", "feat")
        self.assertEqual((self.local_calls(), len(self.tool_calls())), (2, 1))

    def test_the_tool_is_told_which_remote_git_is_pushing_to(self):
        git(self.work, "push", "-q", "origin", "main:feat")
        self.assertIn("--remote origin", self.tool_calls()[0])

    def test_a_pushed_ref_and_a_later_delete_reach_the_mirror_after_origin_took_them(self):
        git(self.work, "config", "precheck.mirror", "sky")
        git(self.work, "push", "-q", "origin", "main:feat")
        self.assertTrue(self.wait_for(lambda: self.has(self.sky, "refs/heads/feat")))
        git(self.work, "push", "-q", "origin", "--delete", "feat")
        self.assertTrue(self.wait_for(lambda: not self.has(self.sky, "refs/heads/feat")))
        self.assertFalse(self.has(self.gh, "refs/heads/feat"))

    def test_the_mirror_forces_a_rewritten_side_branch_but_never_main_dev_the_default_branch_or_a_tag(self):
        names = ("main", "dev", "side", "trunk")
        for target in (self.gh, self.sky):
            git(self.work, "push", "-q", "--no-verify", target.as_posix(), *[f"main:{n}" for n in names if n != "main"], "main")
            git(self.work, "tag", "-f", "v1")
            git(self.work, "push", "-q", "--no-verify", "-f", target.as_posix(), "v1")
        git(self.work, "fetch", "-q", "origin")
        git(self.work, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
        old = git(self.work, "rev-parse", "HEAD")
        git(self.work, "commit", "-q", "--amend", "--allow-empty", "-m", "rewritten")
        new = git(self.work, "rev-parse", "HEAD")
        git(self.work, "tag", "-f", "v1")
        git(self.work, "config", "precheck.mirror", "sky")
        git(self.work, "push", "-q", "-f", "origin", *[f"main:{n}" for n in names], "v1")
        self.assertTrue(self.wait_for(lambda: git(self.sky, "rev-parse", "side") == new))
        time.sleep(1)
        for ref in ("main", "dev", "trunk", "v1"):
            self.assertEqual(git(self.sky, "rev-parse", ref), old, ref)
            self.assertEqual(git(self.gh, "rev-parse", ref), new, ref)

    def test_a_ref_origin_never_took_is_named_in_the_mirror_log_when_the_wait_ends(self):
        git(self.work, "config", "precheck.mirror", "sky")
        with mock.patch.dict("os.environ", {"PRECHECK_MIRROR_WAIT": "1"}):
            git(self.work, "push", "-q", self.gh.as_posix(), "main:lost")
            log = self.work / ".git" / "precheck-mirror.log"
            self.assertTrue(self.wait_for(lambda: log.exists() and "refs/heads/lost" in log.read_text(encoding="utf-8")))
        self.assertFalse(self.has(self.sky, "refs/heads/lost"))

    def test_nothing_reaches_the_mirror_when_the_hook_refuses_or_no_mirror_is_set(self):
        git(self.work, "push", "-q", "origin", "main:plain")
        time.sleep(1)
        self.assertFalse(self.has(self.sky, "refs/heads/plain"))
        git(self.work, "config", "precheck.mirror", "sky")
        local = self.work / ".git" / "hooks" / "pre-push.local"
        local.write_text('#!/bin/sh\ncat > /dev/null\nexit 1\n', encoding="utf-8", newline="\n")
        done = git(self.work, "push", "origin", "main:refused", check=False)
        time.sleep(1)
        self.assertFalse(self.has(self.sky, "refs/heads/refused"), done)
        self.assertFalse(self.has(self.gh, "refs/heads/refused"))

    def test_the_hook_text_never_pushes_to_the_remote_it_is_running_for(self):
        git(self.work, "config", "precheck.mirror", "origin")
        git(self.work, "push", "-q", "origin", "main:same")
        time.sleep(1)
        self.assertTrue(self.has(self.gh, "refs/heads/same"))
        self.assertFalse((self.work / ".git" / "precheck-mirror.log").exists())


if __name__ == "__main__":
    unittest.main()
