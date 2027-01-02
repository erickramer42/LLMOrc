"""The precheck pre-push hook: install into a temp git repo, the pushed ranges, a compile database outside the checkout."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import lane_config, precheck, precheck_hook, precheck_tidy  # noqa: E402
from tests.test_agent_precheck import BASE, HEAD, FakeRun, Repo  # noqa: E402


def git_repo(root: Path) -> str:
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return str(root)


class Install(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.repo = git_repo(Path(self.dir.name))
        self.hook = Path(self.repo) / ".git" / "hooks" / "pre-push"

    def test_a_dry_run_prints_the_hook_and_writes_nothing(self):
        done = precheck_hook.install(self.repo, "havne", apply=False)
        self.assertFalse(self.hook.exists())
        self.assertFalse(done.written)
        self.assertIn("--pre-push --project havne", done.text)
        self.assertIn("pass --apply", done.note)

    def test_apply_writes_an_executable_hook_with_the_installing_checkout_as_default_root(self):
        done = precheck_hook.install(self.repo, "havne", apply=True)
        self.assertTrue(done.written)
        text = self.hook.read_text(encoding="utf-8")
        self.assertEqual(text, done.text)
        self.assertTrue(text.startswith("#!/bin/sh\n"))
        self.assertIn(f"${{LLMORC_DIR:-{REPO_ROOT.as_posix()}}}", text)
        self.assertNotIn(self.dir.name, text)
        self.assertTrue(self.hook.stat().st_mode & 0o100 or sys.platform == "win32")

    def test_a_foreign_hook_is_chained_not_overwritten(self):
        self.hook.parent.mkdir(parents=True, exist_ok=True)
        mine = b"#!/bin/sh\r\necho mine\n"
        self.hook.write_bytes(mine)
        local = self.hook.with_name("pre-push.local")
        dry = precheck_hook.install(self.repo, "havne", apply=False)
        self.assertIn("moves the existing hook to pre-push.local", dry.note)
        self.assertEqual(self.hook.read_bytes(), mine)
        done = precheck_hook.install(self.repo, "havne", apply=True)
        self.assertEqual((done.written, local.read_bytes()), (True, mine))
        self.assertIn("pre-push.local", self.hook.read_text(encoding="utf-8"))

    def test_a_rerun_never_chains_itself_or_touches_the_local_hook(self):
        self.hook.parent.mkdir(parents=True, exist_ok=True)
        self.hook.write_bytes(b"#!/bin/sh\necho mine\n")
        precheck_hook.install(self.repo, "havne", apply=True)
        local = self.hook.with_name("pre-push.local")
        for _ in range(2):
            precheck_hook.install(self.repo, "other", apply=True)
        self.assertEqual(local.read_bytes(), b"#!/bin/sh\necho mine\n")
        self.assertNotIn(precheck_hook.MARKER, local.read_text(encoding="utf-8"))

    def test_a_foreign_hook_beside_an_existing_local_one_is_refused(self):
        self.hook.parent.mkdir(parents=True, exist_ok=True)
        self.hook.write_bytes(b"#!/bin/sh\necho a\n")
        self.hook.with_name("pre-push.local").write_bytes(b"#!/bin/sh\necho b\n")
        for apply in (False, True):
            with self.assertRaisesRegex(precheck.PrecheckError, "already exists"):
                precheck_hook.install(self.repo, "havne", apply=apply)
        self.assertEqual(self.hook.read_bytes(), b"#!/bin/sh\necho a\n")

    def test_installing_twice_is_quiet_and_a_managed_hook_is_replaced(self):
        precheck_hook.install(self.repo, "havne", apply=True)
        again = precheck_hook.install(self.repo, "havne", apply=True)
        self.assertEqual((again.written, again.note.startswith("already installed")), (False, True))
        other = precheck_hook.install(self.repo, "other", apply=True)
        self.assertTrue(other.written)
        self.assertIn("--project other", self.hook.read_text(encoding="utf-8"))
        self.assertFalse(self.hook.with_name("pre-push.local").exists())

    def test_a_project_name_that_is_not_shell_safe_is_refused(self):
        with self.assertRaisesRegex(precheck.PrecheckError, "cannot go in a hook"):
            precheck_hook.install(self.repo, "a b; rm", apply=True)

    def test_core_hooks_path_is_followed(self):
        custom = Path(self.dir.name) / "myhooks"
        subprocess.run(["git", "-C", self.repo, "config", "core.hooksPath", str(custom)], check=True)
        precheck_hook.install(self.repo, "havne", apply=True)
        self.assertTrue((custom / "pre-push").is_file())
        self.assertFalse(self.hook.exists())


class Keepalive(Install):
    def setUp(self):
        super().setUp()
        empty = Path(self.dir.name) / "empty.gitconfig"
        empty.write_text("", encoding="utf-8")
        patch = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(empty), "GIT_CONFIG_NOSYSTEM": "1"})
        patch.start()
        self.addCleanup(patch.stop)

    def ssh(self) -> str:
        done = subprocess.run(["git", "-C", self.repo, "config", "--get", "core.sshCommand"],
                              capture_output=True, text=True)
        return done.stdout.strip()

    def test_the_ssh_keepalive_is_set_only_when_unset_and_applied(self):
        mine = "ssh -i key"
        cases = (("unset", "", False, "", "would set core.sshCommand"),
                 ("unset", "", True, precheck_hook.KEEPALIVE, "set core.sshCommand to ssh -o ServerAliveInterval=15"),
                 ("set", mine, False, mine, "left alone"),
                 ("set", mine, True, mine, "left alone"))
        for name, before, apply, after, note in cases:
            with self.subTest(name, apply=apply):
                subprocess.run(["git", "-C", self.repo, "config", "--unset-all", "core.sshCommand"])
                if before:
                    subprocess.run(["git", "-C", self.repo, "config", "core.sshCommand", before], check=True)
                done = precheck_hook.install(self.repo, "havne", apply=apply)
                self.assertEqual(self.ssh(), after)
                self.assertIn(note, done.note)
                if before:
                    self.assertIn("ServerAliveInterval=15", done.note)


class Flags(unittest.TestCase):
    def test_the_hook_flags_default_to_a_dry_run(self):
        from agent_tools import __main__ as cli
        args = cli.parse(["precheck", "--install-hook", "--project", "havne"])
        self.assertEqual((args.install_hook, args.apply, args.pre_push), (True, False, False))


@unittest.skipUnless(shutil.which("sh"), "no sh")
class RunsUnderSh(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        root = Path(self.dir.name)
        self.tool = root / "tool" / "agent_tools"
        self.tool.mkdir(parents=True)
        for name in ("__init__", "precheck", "precheck_hook"):
            (self.tool / f"{name}.py").write_text("", encoding="utf-8")
        (self.tool / "__main__.py").write_text(
            "import os, sys\n"
            "if '--reuse-only' in sys.argv:\n"
            "    reuse = sys.argv[0] + '.reuse'\n"
            "    sys.exit(int(open(reuse).read()) if os.path.exists(reuse) else 1)\n"
            "open(sys.argv[0] + '.in', 'w').write(sys.stdin.read())\nopen(sys.argv[0] + '.calls', 'a').write('x\\n')\nsys.exit(int(open(sys.argv[0] + '.code').read()))\n",
            encoding="utf-8")
        self.hooks = root / "hooks"
        self.hooks.mkdir()
        self.root = (root / "tool").as_posix()

    def run_hook(self, local_code, tool_code, env_root=None, mode=0o755, args=("origin", "url"), cwd=None,
                 lines="refs/heads/x a refs/heads/x b\n"):
        text = precheck_hook.hook_text("havne", self.root)
        (self.hooks / "pre-push").write_text(text, encoding="utf-8", newline="\n")
        (self.hooks / "pre-push.local").write_text(
            f'#!/bin/sh\ncat > "$0.in"\necho x >> "$0.calls"\nexit {local_code}\n', encoding="utf-8", newline="\n")
        (self.hooks / "pre-push.local").chmod(mode)
        (self.tool / "__main__.py.code").write_text(str(tool_code), encoding="utf-8")
        env = dict(os.environ)
        env.pop("LLMORC_DIR", None)
        if env_root:
            env["LLMORC_DIR"] = env_root
        return subprocess.run(["sh", str(self.hooks / "pre-push"), *args], input=lines,
                              text=True, capture_output=True, env=env, cwd=cwd or self.dir.name, check=False)

    def repo(self):
        return str(Path(git_repo(Path(tempfile.mkdtemp(dir=self.dir.name)))))

    def calls(self):
        def count(path):
            return len(path.read_text(encoding="utf-8").split()) if path.exists() else 0

        return count(self.hooks / "pre-push.local.calls"), count(self.tool / "__main__.py.calls")

    def test_the_local_hook_runs_on_every_url_and_only_precheck_is_reused(self):
        cases = [("a pass is reused", 0, 0, 5, 0, (1, 0)), ("the local hook refuses a reused push", 3, 0, 0, 3, (1, 0)),
                 ("no pass: precheck runs", 0, 1, 5, 5, (1, 1)), ("no pass, local refuses", 3, 1, 0, 3, (1, 1))]
        for name, local, reuse, tool, want, counts in cases:
            with self.subTest(name):
                for leftover in [*self.hooks.glob("pre-push.local.*"), *self.tool.glob("__main__.py.*")]:
                    leftover.unlink()
                (self.tool / "__main__.py.reuse").write_text(str(reuse), encoding="utf-8")
                done = self.run_hook(local, tool)
                self.assertEqual(done.returncode, want, done.stderr)
                self.assertEqual(self.calls(), counts)

    def test_the_hook_never_writes_a_pass_itself(self):
        repo = self.repo()
        text = precheck_hook.hook_text("havne", self.root)
        self.assertNotIn("precheck-verdicts", text)
        for env_root in (None, str(Path(self.dir.name) / "nowhere")):
            self.assertEqual(self.run_hook(0, 0, env_root=env_root, cwd=repo).returncode, 0)
        self.assertFalse((Path(repo) / ".git" / "precheck-verdicts").exists())

    def test_stdin_reaches_both_hooks_and_either_failure_fails_the_push(self):
        for local, tool, want in ((0, 0, 0), (3, 0, 3), (0, 5, 5)):
            with self.subTest(local=local, tool=tool):
                done = self.run_hook(local, tool)
                self.assertEqual(done.returncode, want, done.stderr)
                line = "refs/heads/x a refs/heads/x b\n"
                self.assertEqual((self.hooks / "pre-push.local.in").read_text(encoding="utf-8"), line)
                self.assertEqual((self.tool / "__main__.py.in").read_text(encoding="utf-8"), line)

    def test_a_local_hook_without_its_execute_bit_refuses_the_push(self):
        done = self.run_hook(0, 0, mode=0o644)
        if os.access(self.hooks / "pre-push.local", os.X_OK):
            self.skipTest("this filesystem reports every file executable")
        self.assertNotEqual(done.returncode, 0)

    def test_llmorc_dir_overrides_the_default_root(self):
        done = self.run_hook(0, 0, env_root=str(Path(self.dir.name) / "nowhere"))
        self.assertEqual(done.returncode, 0)
        self.assertIn("no llmOrchestrator checkout at", done.stderr)

    def test_a_checkout_that_lacks_precheck_or_cannot_import_it_refuses_the_push(self):
        def lacks():
            (self.tool / "precheck.py").unlink()

        def broken():
            (self.tool / "precheck_hook.py").write_text("raise ImportError('boom')\n", encoding="utf-8")

        for what, damage, why in (("no precheck module", lacks, "has no agent_tools/precheck.py"),
                                  ("a module that cannot import", broken, "cannot import precheck")):
            with self.subTest(what):
                damage()
                done = self.run_hook(0, 0)
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertIn("llmOrchestrator checkout broken: ", done.stderr)
                self.assertIn(why, done.stderr)
                self.assertFalse((self.tool / "__main__.py.in").exists())
                (self.tool / "precheck.py").write_text("", encoding="utf-8")
                (self.tool / "precheck_hook.py").write_text("", encoding="utf-8")


SHARED_MAIN = """import sys
for name in [n for n in sys.modules if n == "agent_tools" or n.startswith("agent_tools.")]:
    del sys.modules[name]
sys.path.insert(0, {root!r})
from agent_tools import precheck_pass
lines = sys.stdin.read().splitlines()
if "--reuse-only" in sys.argv:
    sys.exit(0 if precheck_pass.reuse(".", lines) else 1)
def stand(pushed):
    open(sys.argv[0] + ".calls", "a").write("x\\n")
    return int(open(sys.argv[0] + ".code").read()), []
sys.exit(precheck_pass.guarded(".", lines, stand)[0])
"""


@unittest.skipUnless(shutil.which("sh"), "no sh")
class SharedPass(unittest.TestCase):
    GITHUB = "git@github.com:o/havne.git"
    BACKUP = "backup@backup.example:git/havne.git"

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        root = Path(self.dir.name)
        self.tool = root / "tool" / "agent_tools"
        self.tool.mkdir(parents=True)
        for name in ("__init__", "precheck", "precheck_hook"):
            (self.tool / f"{name}.py").write_text("", encoding="utf-8")
        (self.tool / "__main__.py").write_text(SHARED_MAIN.format(root=str(REPO_ROOT)), encoding="utf-8")
        self.root = (root / "tool").as_posix()

    def fresh_repo(self):
        repo = Path(tempfile.mkdtemp(dir=self.dir.name))
        git_repo(repo)
        hooks = repo / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        (hooks / "pre-push").write_text(precheck_hook.hook_text("havne", self.root), encoding="utf-8", newline="\n")
        (hooks / "pre-push.local").write_text(
            '#!/bin/sh\necho "$2" >> "$0.calls"\ncase "$2" in *github*) exit "$(cat "$0.github")";; esac\nexit 0\n',
            encoding="utf-8", newline="\n")
        (hooks / "pre-push.local").chmod(0o755)
        for args in (["commit", "-q", "--allow-empty", "-m", "a"], ["update-ref", "refs/remotes/origin/main", "HEAD"],
                     ["checkout", "-q", "-b", "feat"], ["commit", "-q", "--allow-empty", "-m", "b"]):
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True)
        return repo

    def push(self, repo, url, tool, github_local=0):
        hooks = repo / ".git" / "hooks"
        (hooks / "pre-push.local.github").write_text(str(github_local), encoding="utf-8")
        (self.tool / "__main__.py.code").write_text(str(tool), encoding="utf-8")
        head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
        env = {k: v for k, v in os.environ.items() if k != "LLMORC_DIR"}
        line = f"refs/heads/feat {head} refs/heads/feat {precheck_hook.ZERO}\n"
        return subprocess.run(["sh", str(hooks / "pre-push"), "origin", url], input=line, text=True,
                              capture_output=True, env=env, cwd=str(repo), check=False)

    def counts(self, repo):
        def lines(path):
            return len(path.read_text(encoding="utf-8").split()) if path.exists() else 0

        return lines(repo / ".git" / "hooks" / "pre-push.local.calls"), lines(self.tool / "__main__.py.calls")

    def test_every_order_of_push_urls_checks_once_on_a_pass_and_again_after_a_failure(self):
        orders = [("github then backup", (self.GITHUB, self.BACKUP)), ("backup then github", (self.BACKUP, self.GITHUB)),
                  ("github twice in two spellings", (self.GITHUB, "https://github.com/o/havne"))]
        runs = [("pass then reuse", 0, 5, 0, (2, 1)), ("fail then fail again", 5, 5, 5, (2, 2)),
                ("fail then pass", 5, 0, 0, (2, 2))]
        for name, urls in orders:
            for what, first_tool, second_tool, want, counts in runs:
                with self.subTest(name, what=what):
                    (self.tool / "__main__.py.calls").unlink(missing_ok=True)
                    repo = self.fresh_repo()
                    first = self.push(repo, urls[0], first_tool)
                    self.assertEqual(first.returncode, first_tool, first.stderr)
                    second = self.push(repo, urls[1], second_tool)
                    self.assertEqual(second.returncode, want, second.stderr)
                    self.assertEqual(self.counts(repo), counts)

    def test_a_local_hook_that_refuses_github_refuses_it_after_a_backup_pass(self):
        for name, urls in (("github then backup", (self.GITHUB, self.BACKUP)),
                           ("backup then github", (self.BACKUP, self.GITHUB))):
            with self.subTest(name):
                (self.tool / "__main__.py.calls").unlink(missing_ok=True)
                repo = self.fresh_repo()
                done = {url: self.push(repo, url, 0, github_local=4).returncode for url in urls}
                self.assertEqual(done, {self.GITHUB: 4, self.BACKUP: 0})
                self.assertEqual(self.counts(repo), (2, 1))


class Pushed(unittest.TestCase):
    def test_table_of_pushed_refs(self):
        zero = precheck_hook.ZERO
        cases = [
            ("update reads from origin/main", f"refs/heads/x {HEAD} refs/heads/x {BASE}", [f"origin/main..{HEAD}"], []),
            ("new branch reads from origin/main", f"refs/heads/x {HEAD} refs/heads/x {zero}",
             [f"origin/main..{HEAD}"], []),
            ("delete", f"(delete) {zero} refs/heads/x {BASE}", [], []),
            ("not checked out", f"refs/heads/y {'c' * 40} refs/heads/y {BASE}", [],
             ["refs/heads/y is not the checkout's HEAD: its range was not checked"]),
        ]
        for name, line, ranges, notes in cases:
            with self.subTest(name):
                self.assertEqual(precheck_hook.pushed_ranges([line], HEAD), (ranges, notes))


class MergedMain(unittest.TestCase):
    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@t", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, name, body):
        (Path(self.repo) / name).parent.mkdir(parents=True, exist_ok=True)
        (Path(self.repo) / name).write_text(body, encoding="utf-8")
        self.git("add", name)
        self.git("commit", "-q", "-m", name)

    def test_files_a_merge_brought_in_from_main_are_not_the_change(self):
        cases = [("pushed after merging main", False), ("main moved on after the merge", True)]
        for name, moved in cases:
            with self.subTest(name), tempfile.TemporaryDirectory() as root:
                self.repo = git_repo(Path(root))
                self.git("checkout", "-q", "-b", "main")
                self.commit("app/x.h", "1\n")
                self.git("checkout", "-q", "-b", "pr")
                self.commit(".github/workflows/ci.yml", "jobs: {}\n")
                old = self.git("rev-parse", "HEAD")
                self.git("checkout", "-q", "main")
                self.commit("app/x.h", "2\n")
                self.git("checkout", "-q", "pr")
                self.git("merge", "-q", "--no-edit", "main")
                if moved:
                    self.git("checkout", "-q", "main")
                    self.commit("app/x.h", "3\n")
                    self.git("checkout", "-q", "pr")
                self.git("update-ref", "refs/remotes/origin/main", "main")
                head = self.git("rev-parse", "HEAD")
                [spec], _ = precheck_hook.pushed_ranges([f"refs/heads/pr {head} refs/heads/pr {old}"], head)
                base, head, _ = precheck.resolve_range(precheck.run_process, self.repo, spec)
                self.assertEqual(precheck.changed_files(precheck.run_process, self.repo, base, head),
                                 [".github/workflows/ci.yml"])


class Hook(unittest.TestCase):
    def run_hook(self, repo, fake, lines=None, **kw):
        lines = lines or [f"refs/heads/x {HEAD} refs/heads/x {BASE}"]
        return precheck_hook.pre_push(str(repo.path), lines, run=fake, env={"CLANG_TIDY": str(repo.tidy)}, **kw)

    def test_the_generated_section_reaches_the_check_of_each_pushed_range(self):
        repo = Repo()
        self.addCleanup(repo.close)
        seen = []
        section = {"files": []}
        self.run_hook(repo, FakeRun(), check=lambda *a, **kw: seen.append(kw["generated"]) or [], generated=section)
        self.assertEqual(seen, [section])

    def test_the_dispatch_trunk_reaches_the_check_of_each_range_whatever_its_base_when_origin_has_it(self):
        repo = Repo()
        self.addCleanup(repo.close)
        cases = [("dev on origin", "dev", 0, {"trunk": "origin/dev"}), ("dev not on origin", "dev", 1, {}),
                 ("a main trunk", "main", 0, {}), ("no trunk named", "", 0, {})]
        for name, trunk, code, want in cases:
            with self.subTest(name):
                seen = []

                def run(argv, cwd, env, code=code):
                    if "refs/remotes/origin/dev" in argv:
                        return code, ""
                    return FakeRun()(argv, cwd, env)

                self.run_hook(repo, run, trunk=trunk, check=lambda *a, seen=seen, **kw: seen.append(kw.get("trunk")) or [])
                self.assertEqual(seen, [want.get("trunk")])

    def test_a_failed_cheap_check_blocks_the_push(self):
        repo = Repo()
        self.addCleanup(repo.close)
        status, out = self.run_hook(repo, FakeRun(scripts={"docs_size.py check": (1, "too long")}))
        self.assertEqual(status, 1)
        self.assertIn("docs_size check: fail", out)
        self.assertIn("push refused", out[-1])

    def test_a_tidy_that_cannot_run_warns_with_its_fix_and_counts_the_pushes_it_skipped(self):
        cases = [("no compile database", {"database": None}, None, "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON"),
                 ("no clang-tidy", {"tidy": False}, {"PATH": ""}, "pip install --require-hashes -r")]
        for name, shape, env, fix in cases:
            with self.subTest(name):
                repo = Repo(**shape)
                self.addCleanup(repo.close)
                common = repo.path / "common"
                common.mkdir()
                fake = FakeRun(changed=["core/src/a.cpp"], common=str(common))
                lines = [f"refs/heads/x {HEAD} refs/heads/x {BASE}"]
                for _ in range(2):
                    status, out = precheck_hook.pre_push(str(repo.path), lines, run=fake,
                                                         env=env or {"CLANG_TIDY": str(repo.tidy)})
                self.assertEqual(status, 0)
                at = out.index("clang-tidy: warn")
                self.assertIn(fix, out[at + 1])
                self.assertIn("skipped on 2 pre-push runs of this clone since", out[at + 2])
                repo.write("bin/clang-tidy", "")
                repo.write("build-tidy-qt/compile_commands.json", json.dumps(
                    [{"directory": f"{repo.path.resolve().as_posix()}/build-tidy-qt",
                      "file": f"{repo.path.resolve().as_posix()}/core/src/a.cpp"}]))
                self.assertEqual(self.run_hook(repo, fake)[0], 0)
                self.assertFalse((common / precheck_tidy.SKIPS).exists())

    def test_the_same_missing_database_skips_a_plain_precheck_and_fails_nothing(self):
        repo = Repo(database=None)
        self.addCleanup(repo.close)
        results = repo.check(FakeRun(changed=["core/src/a.cpp"]))
        self.assertEqual(results[-1].status, "skipped")
        self.assertFalse(precheck.failed(results))

    def test_a_tidy_warning_still_blocks_in_the_hook(self):
        repo = Repo()
        self.addCleanup(repo.close)
        fake = FakeRun(changed=["core/src/a.cpp"], tidy_out={"core/src/a.cpp": (1, "core/src/a.cpp:3:1: warning: bad [x]\n")})
        self.assertEqual(self.run_hook(repo, fake)[0], 1)


class ExternalDatabase(unittest.TestCase):
    def setUp(self):
        self.repo = Repo(database=None)
        self.addCleanup(self.repo.close)
        self.repo.write("core/src/a.cpp", "\n")
        self.wsl = tempfile.TemporaryDirectory()
        self.addCleanup(self.wsl.cleanup)
        entries = [{"directory": "/srv/wsl/build", "file": "/srv/wsl/core/src/a.cpp"}]
        self.db = Path(self.wsl.name) / "compile_commands.json"
        self.db.write_text(json.dumps(entries), encoding="utf-8")

    def test_a_database_outside_the_checkout_is_used_with_its_folder_for_p(self):
        fake = FakeRun(changed=["core/src/a.cpp"])
        results = precheck.check(str(self.repo.path), "base..head", fake, {"CLANG_TIDY": str(self.repo.tidy)},
                                 compile_db=str(self.db))
        self.assertEqual(results[-1].status, "pass")
        run = next(a for a in fake.calls if a[0].endswith("clang-tidy") and a[1] == "-p")
        self.assertEqual(run[2:], [self.wsl.name, "--quiet", "core/src/a.cpp"])

    def test_a_configured_database_that_is_missing_names_the_config_key(self):
        results = precheck.check(str(self.repo.path), "base..head", FakeRun(changed=["core/src/a.cpp"]),
                                 {"CLANG_TIDY": str(self.repo.tidy)}, compile_db=str(self.db) + ".gone", soft=True)
        self.assertEqual(results[-1].status, "skipped")
        self.assertIn("compile_db", results[-1].detail[0])


class Config(unittest.TestCase):
    class Proj:
        def __init__(self, profile):
            self.profile, self.name = profile, "p"

    def section(self, body):
        with tempfile.TemporaryDirectory() as tmp:
            if body is not None:
                (Path(tmp) / "lanes.json").write_text(json.dumps(body), encoding="utf-8")
            return lane_config.precheck(self.Proj(Path(tmp)))

    def test_table(self):
        self.assertEqual(self.section(None), {})
        self.assertEqual(self.section({"template": []}), {})
        self.assertEqual(self.section({"precheck": {"compile_db": "b/compile_commands.json"}}),
                         {"compile_db": "b/compile_commands.json"})
        self.assertEqual(self.section({"precheck": {"test_paths": ["spec/**", "**/*_spec.rb"]}}),
                         {"test_paths": ["spec/**", "**/*_spec.rb"]})
        for bad in ({"precheck": {"compile_db": ""}}, {"precheck": {"other": "x"}}, {"precheck": []},
                    {"precheck": {"test_paths": "spec/**"}}, {"precheck": {"test_paths": []}},
                    {"precheck": {"test_paths": ["spec/**", ""]}}):
            with self.subTest(bad), self.assertRaises(lane_config.LaneConfigError):
                self.section(bad)


class Installed(unittest.TestCase):
    def test_the_root_and_project_of_a_written_hook_read_back_and_any_other_hook_is_none(self):
        for root in ("/r/llm orc", "C:/Code/LLMOrchestrator"):
            with self.subTest(root):
                self.assertEqual(precheck_hook.installed(precheck_hook.hook_text("havne", root)), (root, "havne"))
        older = precheck_hook.hook_text("havne", "/r").replace(" --reuse-only", "")
        for text in ("#!/bin/sh\nexit 0\n", older, ""):
            self.assertIsNone(precheck_hook.installed(text))


if __name__ == "__main__":
    unittest.main()
