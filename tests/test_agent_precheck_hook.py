"""The precheck pre-push hook: install into a temp git repo, the pushed ranges, a compile database outside the checkout."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import lane_config, precheck, precheck_hook  # noqa: E402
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

    def test_apply_writes_an_executable_hook_with_no_machine_path(self):
        done = precheck_hook.install(self.repo, "havne", apply=True)
        self.assertTrue(done.written)
        text = self.hook.read_text(encoding="utf-8")
        self.assertEqual(text, done.text)
        self.assertTrue(text.startswith("#!/bin/sh\n"))
        self.assertNotIn(self.dir.name, text)
        self.assertNotIn(str(REPO_ROOT), text)
        self.assertIn("$LLMORC_DIR", text)
        self.assertTrue(self.hook.stat().st_mode & 0o100 or sys.platform == "win32")

    def test_a_foreign_hook_is_never_overwritten_apply_or_not(self):
        self.hook.parent.mkdir(parents=True, exist_ok=True)
        self.hook.write_text("#!/bin/sh\necho mine\n", encoding="utf-8")
        for apply in (False, True):
            with self.assertRaisesRegex(precheck.PrecheckError, "did not write"):
                precheck_hook.install(self.repo, "havne", apply=apply)
        self.assertEqual(self.hook.read_text(encoding="utf-8"), "#!/bin/sh\necho mine\n")

    def test_installing_twice_is_quiet_and_a_managed_hook_is_replaced(self):
        precheck_hook.install(self.repo, "havne", apply=True)
        again = precheck_hook.install(self.repo, "havne", apply=True)
        self.assertEqual((again.written, again.note.startswith("already installed")), (False, True))
        other = precheck_hook.install(self.repo, "other", apply=True)
        self.assertTrue(other.written)
        self.assertIn("--project other", self.hook.read_text(encoding="utf-8"))

    def test_a_project_name_that_is_not_shell_safe_is_refused(self):
        with self.assertRaisesRegex(precheck.PrecheckError, "cannot go in a hook"):
            precheck_hook.install(self.repo, "a b; rm", apply=True)

    def test_core_hooks_path_is_followed(self):
        custom = Path(self.dir.name) / "myhooks"
        subprocess.run(["git", "-C", self.repo, "config", "core.hooksPath", str(custom)], check=True)
        precheck_hook.install(self.repo, "havne", apply=True)
        self.assertTrue((custom / "pre-push").is_file())
        self.assertFalse(self.hook.exists())


class Flags(unittest.TestCase):
    def test_the_hook_flags_default_to_a_dry_run(self):
        from agent_tools import __main__ as cli
        args = cli.parse(["precheck", "--install-hook", "--project", "havne"])
        self.assertEqual((args.install_hook, args.apply, args.pre_push), (True, False, False))


class Pushed(unittest.TestCase):
    def test_table_of_pushed_refs(self):
        zero = precheck_hook.ZERO
        cases = [
            ("update", f"refs/heads/x {HEAD} refs/heads/x {BASE}", [f"{BASE}..{HEAD}"], []),
            ("new branch reads from origin/main", f"refs/heads/x {HEAD} refs/heads/x {zero}",
             [f"origin/main..{HEAD}"], []),
            ("delete", f"(delete) {zero} refs/heads/x {BASE}", [], []),
            ("not checked out", f"refs/heads/y {'c' * 40} refs/heads/y {BASE}", [],
             ["refs/heads/y is not the checkout's HEAD: its range was not checked"]),
        ]
        for name, line, ranges, notes in cases:
            with self.subTest(name):
                self.assertEqual(precheck_hook.pushed_ranges([line], HEAD), (ranges, notes))


class Hook(unittest.TestCase):
    def run_hook(self, repo, fake, lines=None, **kw):
        lines = lines or [f"refs/heads/x {HEAD} refs/heads/x {BASE}"]
        return precheck_hook.pre_push(str(repo.path), lines, run=fake, env={"CLANG_TIDY": str(repo.tidy)}, **kw)

    def test_a_failed_cheap_check_blocks_the_push(self):
        repo = Repo()
        self.addCleanup(repo.close)
        status, out = self.run_hook(repo, FakeRun(scripts={"docs_size.py check": (1, "too long")}))
        self.assertEqual(status, 1)
        self.assertIn("docs_size check: fail", out)
        self.assertIn("push refused", out[-1])

    def test_no_compile_database_skips_tidy_and_says_how_to_make_one(self):
        repo = Repo(database=None)
        self.addCleanup(repo.close)
        fake = FakeRun(changed=["core/src/a.cpp"])
        status, out = self.run_hook(repo, fake)
        self.assertEqual(status, 0)
        text = "\n".join(out)
        self.assertIn("clang-tidy: skipped", text)
        self.assertIn("-DCMAKE_EXPORT_COMPILE_COMMANDS=ON", text)

    def test_the_same_missing_database_fails_a_plain_precheck(self):
        repo = Repo(database=None)
        self.addCleanup(repo.close)
        results = repo.check(FakeRun(changed=["core/src/a.cpp"]))
        self.assertEqual(results[-1].status, "fail")

    def test_a_missing_clang_tidy_is_skipped_in_the_hook(self):
        repo = Repo(tidy=False)
        self.addCleanup(repo.close)
        status, out = precheck_hook.pre_push(str(repo.path), [f"refs/heads/x {HEAD} refs/heads/x {BASE}"],
                                             run=FakeRun(changed=["core/src/a.cpp"]), env={"PATH": ""})
        self.assertEqual(status, 0)
        self.assertTrue(any(line.startswith("clang-tidy: skipped") for line in out))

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
        for bad in ({"precheck": {"compile_db": ""}}, {"precheck": {"other": "x"}}, {"precheck": []}):
            with self.subTest(bad), self.assertRaises(lane_config.LaneConfigError):
                self.section(bad)


if __name__ == "__main__":
    unittest.main()
