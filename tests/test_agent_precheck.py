"""The agent tools' precheck on a project's ci.yml lines recorded from Havne (docs/fixtures/agent_precheck) and a fake process runner."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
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

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import cli_precheck, precheck  # noqa: E402

FIXTURES = REPO_ROOT / "docs" / "fixtures" / "agent_precheck"
HAVNE_CI = REPO_ROOT.parent / "qttune" / ".github" / "workflows" / "ci.yml"


def havne_main_ci() -> str:
    """Havne's ci.yml on its origin/main, read from the clone beside this one; empty without one."""
    done = subprocess.run(["git", "-C", str(HAVNE_CI.parents[2]), "show", "origin/main:.github/workflows/ci.yml"],
                          capture_output=True, check=False) if HAVNE_CI.parents[2].is_dir() else None
    return done.stdout.decode("utf-8") if done is not None and done.returncode == 0 else ""
BASE, HEAD, FRESH = "b" * 40, "a" * 40, "d" * 40
SURROGATE = "docs/surrogate.md"
PIN = "clang-tidy==22.1.8 \\\n    --hash=sha256:00\n"
ADR_JOB = ("\n  comments:\n    steps:\n      - run: |\n          python scripts/adr_check.py ${TRUNK:+--trunk \"$TRUNK\"} || "
           "{ echo \"::error::fix each line above\"; exit 1; }\n")


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def git(root, *args):
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                   capture_output=True, check=True)


class FakeRun:
    """A runner: git answers the range and the changed files, scripts and clang-tidy answer from a table."""

    def __init__(self, changed=(), head=HEAD, scripts=None, tidy_version="22.1.8", tidy_out=None, behind=None, patch="",
                 grep="", live=False, common=""):
        self.behind, self.patch, self.grep, self.live, self.common = behind, patch, grep, live, common
        self.changed, self.head, self.scripts = list(changed), head, scripts or {}
        self.tidy_version, self.tidy_out, self.calls = tidy_version, tidy_out or {}, []

    def __call__(self, argv, cwd, env):
        self.calls.append(argv)
        if argv[0] == "git":
            args = argv[4:]
            if args[0] == "rev-parse" and "--quiet" in args:
                ref = args[-1]
                if self.behind is not None and ref in ("refs/heads/base", "refs/remotes/origin/base"):
                    return 0, ("l" * 40 if ref.startswith("refs/heads") else FRESH) + "\n"
                return 1, ""
            if args[0] == "merge-base":
                return 0, ""
            if args[0] == "rev-list":
                return 0, f"{self.behind}\n"
            if args[0] == "rev-parse" and "--git-common-dir" in args and self.common:
                return 0, f"{self.common}\n"
            if args[0] == "rev-parse":
                ref = args[2].split("^")[0]
                known = {"base": BASE, "head": HEAD, "origin/base": FRESH, BASE: BASE, HEAD: HEAD}
                return 0, (self.head if ref == "HEAD" else known.get(ref, "?")) + "\n"
            if args[0] == "diff" and "-U0" in args:
                return 0, self.patch
            if args[0] == "grep":
                if "-q" in args:
                    return (0, "") if self.live else (1, "")
                return (0, self.grep) if self.grep else (1, "")
            if args[0] == "diff":
                return 0, "".join(f"{p}\0" for p in self.changed)
        if argv[0].endswith("clang-tidy"):
            if argv[1] == "--version":
                return 0, f"LLVM version {self.tidy_version}\n"
            return self.tidy_out.get(argv[-1], (0, ""))
        for needle, answer in self.scripts.items():
            if needle in " ".join(argv):
                return answer
        return 0, ""


class WithWorktrees(FakeRun):
    """FakeRun, except `git worktree list` asks the real git."""

    def __call__(self, argv, cwd, env):
        if argv[0] == "git" and argv[4:6] == ["worktree", "list"]:
            return precheck.run_process(argv, cwd, env)
        return super().__call__(argv, cwd, env)


class Ratchet(FakeRun):
    """FakeRun whose size ratchet answers `answer` and keeps what it was given: its mode words and the size, checked
    and note files' lines."""

    def __init__(self, answer=(0, ""), **kw):
        super().__init__(**kw)
        self.answer, self.given = answer, None

    def __call__(self, argv, cwd, env):
        if argv[:2] != ["bash", "scripts/tidy-size-ratchet.sh"]:
            return super().__call__(argv, cwd, env)
        self.calls.append(argv)
        lines = [Path(argv[i]).read_text(encoding="utf-8").splitlines() for i in (2, 4, 7)]
        self.given = dict(zip(("size", "checked", "notes"), lines), baseline=argv[3], mode=argv[5:7])
        return self.answer


class Repo:
    def __init__(self, tidy=True, database=("core/src/a.cpp", "core/src/b.cpp", "app/c.cpp"),
                 sources=None, ratchet=False):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name)
        self.write(".github/workflows/ci.yml", fixture("ci_excerpt.yml"))
        self.write("scripts/tidy.sh", fixture("tidy_filter.sh"))
        for _, script in precheck.SELECT:
            self.write(f"scripts/{script}", "")
        self.write(".github/clang-tidy-requirements.txt", PIN)
        for name, body in (sources or {}).items():
            self.write(name, body)
        if database is not None:
            root = self.path.resolve().as_posix()
            entries = [{"directory": f"{root}/build-tidy-qt", "file": f"{root}/{n}"} for n in database]
            self.write("build-tidy-qt/compile_commands.json", json.dumps(entries))
        self.tidy = self.path / "bin" / "clang-tidy"
        if ratchet:
            self.write("scripts/tidy-size-ratchet.sh", "exit 0\n")
        if tidy:
            self.write("bin/clang-tidy", "")

    def write(self, rel, text):
        target = self.path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def check(self, fake, env=None):
        env = {"CLANG_TIDY": str(self.tidy)} if env is None else env
        return precheck.check(str(self.path), "base..head", fake, env)

    def close(self):
        self.dir.cleanup()


class CiLines(unittest.TestCase):
    def test_commands_come_from_the_recorded_jobs(self):
        found, lost = precheck.ci_commands(fixture("ci_excerpt.yml"), BASE, HEAD)
        self.assertEqual(lost, [])
        self.assertEqual([(n, a[1:]) for n, a in found], [
            ("docs_size selftest", ["-P", "scripts/docs_size.py", "selftest"]),
            ("docs_size check", ["-P", "scripts/docs_size.py", "check"]),
            ("filelength_check", ["-I", "scripts/filelength_check.py"]),
            ("docs_lint lint", ["-P", "scripts/docs_lint.py", "lint"]),
            ("docs_only lint", ["-P", "scripts/docs_only.py", "lint"]),
            ("docs_map selftest", ["-P", "scripts/docs_map.py", "selftest"]),
            ("docs_map lint", ["-P", "scripts/docs_map.py", "lint"]),
            ("docs_map gaps", ["-P", "scripts/docs_map.py", "gaps", "--baseline"]),
            ("comment_check check", ["-P", "scripts/comment_check.py", "check", BASE, HEAD])])

    def test_a_line_ci_dropped_fails_the_check_and_names_the_table(self):
        text = fixture("ci_excerpt.yml").replace("scripts/docs_lint.py", "scripts/docs_lint2.py")
        found, lost = precheck.ci_commands(text, BASE, HEAD)
        self.assertEqual([r.name for r in lost], ["docs_lint.py"])
        self.assertIn("update SELECT in agent_tools/precheck.py", lost[0].detail[0])
        self.assertNotIn("docs_lint lint", [n for n, _ in found])

    def test_a_script_the_repo_lacks_is_not_required_and_one_it_has_is_found_in_any_job_without_python3(self):
        text = "jobs:\n  other:\n    steps:\n      - run: python scripts/docs_size.py check || { echo \"python scripts/docs_size.py x\"; }\n"
        found, lost = precheck.ci_commands(text, BASE, HEAD, lambda script: script == "docs_size.py")
        self.assertEqual(lost, [])
        self.assertEqual([(n, a[1:]) for n, a in found], [("docs_size check", ["scripts/docs_size.py", "check"])])

    def test_an_unknown_shell_variable_is_refused(self):
        text = fixture("ci_excerpt.yml").replace('"$base" HEAD', '"$other" HEAD')
        with self.assertRaisesRegex(precheck.PrecheckError, r"\$other"):
            precheck.ci_commands(text, BASE, HEAD)

    def test_the_adr_check_runs_when_a_doc_changed_and_takes_the_trunk_only_for_its_base(self):
        text = fixture("ci_excerpt.yml") + ADR_JOB
        cases = [("a doc changed, the trunk is set", text, ["docs/decisions/x.md"], "origin/dev",
                  [sys.executable, "scripts/adr_check.py", "--trunk", "origin/dev"]),
                 ("a doc changed, no trunk", text, ["README.md"], "", [sys.executable, "scripts/adr_check.py"]),
                 ("no doc changed", text, ["tasks/x.py"], "origin/dev", None),
                 ("a ci.yml with no ADR line", fixture("ci_excerpt.yml"), ["docs/x.md"], "origin/dev", None)]
        for name, ci, changed, trunk, argv in cases:
            with self.subTest(name):
                found, lost = precheck.ci_commands(ci, BASE, HEAD, changed=changed, trunk=trunk)
                self.assertEqual(lost, [])
                adr = [a for n, a in found if n.startswith("adr_check")]
                self.assertEqual(adr, [argv] if argv else [])

    @unittest.skipUnless(havne_main_ci(), "no Havne clone beside this one")
    def test_every_selected_script_is_still_in_havne_ci(self):
        found, lost = precheck.ci_commands(havne_main_ci(), BASE, HEAD)
        self.assertEqual(lost, [])
        self.assertGreaterEqual(len(found), len(precheck.SELECT))


class Scripts(unittest.TestCase):
    def setUp(self):
        self.repo = Repo()
        self.addCleanup(self.repo.close)

    def test_all_pass_and_nothing_to_tidy_is_skipped(self):
        results = self.repo.check(FakeRun(changed=["docs/x.md"]))
        self.assertEqual([r.status for r in results], ["pass"] * 9 + ["skipped"])
        self.assertFalse(precheck.failed(results))
        self.assertIn("clang-tidy: skipped (no changed C or C++ under core/, surrogate/, cli/, app/)",
                      precheck.describe(results))

    def test_a_doc_form_slip_in_a_docs_change_fails_the_precheck_and_a_code_change_skips_the_adr_check(self):
        self.repo.write("scripts/adr_check.py", "")
        self.repo.write(".github/workflows/ci.yml", fixture("ci_excerpt.yml") + ADR_JOB)
        cases = [("label-agreement-1: a doc past the size cap", "docs_size check", "docs_size.py check",
                  "docs/usage.md: 306 lines, limit 300"),
                 ("a duplicate ADR number", "adr_check", "adr_check.py", "ADR-0178 is taken on dev")]
        for name, check, needle, line in cases:
            with self.subTest(name):
                results = self.repo.check(FakeRun(changed=["docs/usage.md"], scripts={needle: (1, line)}))
                bad = [r for r in results if r.status == "fail"]
                self.assertEqual([(r.name, r.detail) for r in bad], [(check, [line])])
                self.assertTrue(precheck.failed(results))
        quiet = self.repo.check(FakeRun(changed=["tasks/x.py"], scripts={"adr_check.py": (1, "never run")}))
        self.assertFalse(any(r.name.startswith("adr_check") for r in quiet))

    def test_the_adr_check_reads_the_given_trunk_whatever_base_the_range_was_typed_with(self):
        self.repo.write("scripts/adr_check.py", "")
        self.repo.write(".github/workflows/ci.yml", fixture("ci_excerpt.yml") + ADR_JOB)
        for spec, trunk, want in [("origin/main..HEAD", "origin/dev", ["--trunk", "origin/dev"]), ("dev..HEAD", "origin/dev", ["--trunk", "origin/dev"]),
                                  ("origin/main..HEAD", "", [])]:
            with self.subTest(spec, trunk=trunk):
                fake = FakeRun(changed=["docs/x.md"])
                precheck.check(str(self.repo.path), spec, fake, {"CLANG_TIDY": str(self.repo.tidy)}, trunk=trunk)
                adr = [c for c in fake.calls if any(a.endswith("adr_check.py") for a in c)]
                self.assertEqual([c[c.index("scripts/adr_check.py") + 1:] for c in adr], [want])

    def test_the_trunk_ref_is_origins_copy_of_a_dispatch_trunk_that_is_not_main(self):
        for name, trunk, code, want in [("dev with a copy", "dev", 0, "origin/dev"), ("dev with none", "dev", 1, ""),
                                        ("main", "main", 0, ""), ("not named", "", 0, "")]:
            with self.subTest(name):
                self.assertEqual(precheck.trunk_ref(lambda argv, cwd, env, code=code: (code, ""), ".", trunk), want)

    def test_a_failing_script_shows_its_first_lines_and_fails_the_run(self):
        noisy = "\n".join(f"line {i}" for i in range(9))
        fake = FakeRun(scripts={"docs_size.py check": (1, noisy)})
        results = self.repo.check(fake)
        text = precheck.describe(results)
        self.assertTrue(precheck.failed(results))
        self.assertIn("docs_size check: fail", text)
        self.assertIn("  line 0", text)
        self.assertIn("  ... 3 more lines", text)
        self.assertNotIn("  line 8", text)

    def test_a_nonzero_exit_is_an_error_only_when_it_left_nothing_to_read(self):
        cases = [("no output", (1, ""), "error", ["did not run: exit 1; no output"], True),
                 ("blank lines only", (3, "\n  \n"), "error", ["did not run: exit 3; no output"], True),
                 ("stderr text", (2, "Traceback: no module named x\n"), "fail", ["Traceback: no module named x"], True),
                 ("a real finding", (1, "docs/a.md:3: bad\n"), "fail", ["docs/a.md:3: bad"], True),
                 ("a pass", (0, ""), "pass", [], False)]
        for name, got, status, detail, failed in cases:
            with self.subTest(name):
                result = precheck.script_result("docs_lint", *got)
                self.assertEqual((result.status, result.detail), (status, detail))
                self.assertEqual(precheck.failed([result]), failed)

    def test_a_script_that_exits_nonzero_silently_never_passes_the_run(self):
        results = self.repo.check(FakeRun(scripts={"docs_size.py check": (1, "")}))
        self.assertTrue(precheck.failed(results))
        self.assertIn("docs_size check: error", precheck.describe(results))

    def test_a_test_line_holding_a_removed_literal_warns_and_does_not_fail(self):
        patch = "\n".join(["diff --git a/core/p.h b/core/p.h", "--- a/core/p.h", "+++ b/core/p.h", "@@ -1 +1 @@",
                           '-w = "a time in ms from 0 to 1000";', '+w = "a time in ms from 0 to 60000";', ""])
        row = f'{HEAD}:tests/test_socketcan_clock.cpp:159:    EXPECT_NE(c.detail.find("a time in ms from 0 to 1000"), 1)\n'
        for name, fake, warned in (("a pin left", FakeRun(patch=patch, grep=row), True),
                                   ("a source still defines it", FakeRun(patch=patch, grep=row, live=True), False),
                                   ("no test holds it", FakeRun(patch=patch), False),
                                   ("nothing removed", FakeRun(grep=row), False)):
            with self.subTest(name):
                results = self.repo.check(fake)
                self.assertFalse(precheck.failed(results))
                self.assertEqual(any(r.status == "warn" for r in results), warned)
        text = precheck.describe(self.repo.check(FakeRun(patch=patch, grep=row)))
        self.assertIn("stale-pins: warn", text)
        self.assertTrue(any(line.startswith("  tests/test_socketcan_clock.cpp:159: old 'a time in ms from 0 to 1000'")
                            for line in text))

    def test_the_scripts_run_from_the_checkout_and_the_range_reaches_comment_check(self):
        fake = FakeRun()
        self.repo.check(fake)
        argv = next(a for a in fake.calls if "comment_check.py" in " ".join(a))
        self.assertEqual(argv[2:], ["scripts/comment_check.py", "check", BASE, HEAD])

    def test_a_head_that_is_not_the_checkouts_is_refused(self):
        with self.assertRaisesRegex(precheck.PrecheckError, "not the checkout's HEAD"):
            self.repo.check(FakeRun(head="c" * 40))

    def test_a_local_base_behind_its_remote_is_read_from_the_remote_and_says_so(self):
        fake = FakeRun(behind=7)
        results = self.repo.check(fake)
        self.assertEqual(results[0].name, "range")
        self.assertIn("base is 7 commits behind origin/base: read origin/base as the base", results[0].detail[0])
        argv = next(a for a in fake.calls if "comment_check.py" in " ".join(a))
        self.assertEqual(argv[-2:], [FRESH, HEAD])
        self.assertFalse(precheck.failed(results))
        self.assertTrue(precheck.describe(results)[0].startswith("range: base is 7 commits behind"))

    def test_a_base_with_no_newer_remote_gets_no_note(self):
        results = self.repo.check(FakeRun())
        self.assertNotIn("range", [r.name for r in results])

    def test_a_range_without_two_ends_is_refused(self):
        with self.assertRaisesRegex(precheck.PrecheckError, "not a range"):
            precheck.check(str(self.repo.path), "base", FakeRun(), {})


class Tidy(unittest.TestCase):
    def repo(self, **kw):
        repo = Repo(**kw)
        self.addCleanup(repo.close)
        return repo

    def tidy(self, repo, fake, env=None):
        return repo.check(fake, env)[-1]

    def test_a_changed_source_runs_with_its_tree_and_passes(self):
        repo, fake = self.repo(), FakeRun(changed=["core/src/a.cpp", "README.md"])
        result = self.tidy(repo, fake)
        self.assertEqual(result.status, "pass")
        runs = [a for a in fake.calls if a[0].endswith("clang-tidy") and a[1] == "-p"]
        self.assertEqual([a[2:] for a in runs], [["build-tidy-qt", "--quiet", "core/src/a.cpp"]])

    def test_a_warning_fails_and_a_size_line_does_not(self):
        warn = "core/src/a.cpp:3:1: warning: bad [bugprone-x]\n"
        size = "core/src/b.cpp:9:1: warning: too long [readability-function-size]\n"
        fake = FakeRun(changed=["core/src/a.cpp", "core/src/b.cpp"],
                       tidy_out={"core/src/a.cpp": (1, warn), "core/src/b.cpp": (1, size)})
        result = self.tidy(self.repo(), fake)
        self.assertEqual(result.status, "fail")
        self.assertEqual([d for d in result.detail if "warning" in d], [warn.strip()])
        self.assertIn("size checks not judged here (1 lines)", result.detail[-1])

    def test_the_projects_size_ratchet_judges_the_checked_sources_as_one_ci_shard(self):
        size = "core/src/a.cpp:9:1: warning: function 'run' exceeds recommended size/complexity thresholds " \
               "[readability-function-size]"
        note = "core/src/a.cpp:9:1: note: 120 lines including whitespace and comments (threshold 80)"
        stale = (1, "tidy        FAIL  1 line(s) of scripts/tidy-size-baseline.txt no longer apply:\n"
                    "  core/src/a.cpp  run  (within the thresholds, or gone)\n")
        grown = (1, "tidy        FAIL  1 listed function(s) of scripts/tidy-size-baseline.txt grew:\n"
                    "  core/src/a.cpp  run  100/- -> 120/-\n")
        fix = "fix: run scripts/tidy.sh --update-size-baseline (it judges the whole tree) and commit " \
              "scripts/tidy-size-baseline.txt"
        header = "core/src/low.h: a header's size baseline lines are judged by an unsharded tidy run alone: left to CI"
        sources = {"core/src/a.cpp": '#include "low.h"\n', "core/src/low.h": "\n"}
        cases = [("a stale baseline line", "core/src/a.cpp", "", stale, "fail", [], [stale[1].splitlines()[0], fix]),
                 ("a grown function", "core/src/a.cpp", f"{size}\n{note}\n", grown, "fail", [size],
                  grown[1].splitlines()),
                 ("all allowed", "core/src/a.cpp", f"{size}\n{note}\n", (0, ""), "pass", [size], []),
                 ("a changed header", "core/src/low.h", "", (0, ""), "pass", [], [header])]
        for name, changed, out, answer, status, sized, said in cases:
            with self.subTest(name):
                repo = self.repo(ratchet=True, sources=sources)
                root = repo.path.resolve()
                out = out.replace(size, f"{root.as_posix()}/{size}").replace(note, f"{root}{os.sep}{note}")
                fake = Ratchet(answer, changed=[changed], tidy_out={"core/src/a.cpp": (1 if out else 0, out)})
                result = next(r for r in repo.check(fake) if r.name == "clang-tidy")
                self.assertEqual(result.status, status)
                self.assertEqual(fake.given["mode"], ["1", "0"])
                self.assertEqual(fake.given["baseline"], "scripts/tidy-size-baseline.txt")
                self.assertEqual((fake.given["checked"], fake.given["size"]), (["core/src/a.cpp"], sized))
                self.assertEqual(fake.given["notes"], [note] if sized else [])
                for line in said:
                    self.assertIn(line.rstrip(), result.detail)
                self.assertEqual(fix in result.detail, name == "a stale baseline line")
                self.assertEqual(any(d.startswith("1 files; size checks judged here") for d in result.detail),
                                 status == "pass")
        newer = Ratchet(stale, changed=["core/src/a.cpp"], tidy_version="23.1.4")
        result = next(r for r in self.repo(ratchet=True).check(newer) if r.name == "clang-tidy")
        self.assertEqual((result.status, newer.given), ("pass", None))
        self.assertIn("this clang-tidy is newer than CI's, whose ratchet judges them", result.detail[-1])

    def test_a_newer_clang_tidy_judges_only_the_lines_the_range_changes(self):
        own = "E:/x/core/src/a.cpp:3:1: warning: bad [bugprone-x]"
        kept = "E:/x/core/src/a.cpp:40:1: warning: newer rule [portability-y]"
        other = "E:/x/core/src/h.h:173:1: warning: newer rule [portability-y]"
        patch = "\n".join(["diff --git a/core/src/a.cpp b/core/src/a.cpp", "--- a/core/src/a.cpp",
                           "+++ b/core/src/a.cpp", "@@ -2,0 +3,2 @@", "+int x;", "+int y;", ""])
        cases = [("CI's version judges every line", "22.1.8", [own, kept, other], False),
                 ("a newer one only the changed lines", "23.1.4", [own], True)]
        for name, version, failing, noted in cases:
            with self.subTest(name):
                fake = FakeRun(changed=["core/src/a.cpp"], tidy_version=version, patch=patch,
                               tidy_out={"core/src/a.cpp": (1, f"{own}\n{kept}\n{other}\n")})
                result = self.tidy(self.repo(), fake)
                self.assertEqual(result.status, "fail")
                self.assertEqual(sorted(d for d in result.detail if ": warning: " in d), sorted(failing))
                self.assertEqual(any("2 diagnostics on lines the range does not change" in d for d in result.detail),
                                 noted)

    def test_a_linked_worktree_without_a_database_uses_the_main_worktrees_and_says_so(self):
        entry = "core/src/a.cpp"
        cases = [("the database only in main", True, False, "pass", True),
                 ("the worktree's own wins", True, True, "pass", False),
                 ("none anywhere", False, False, "skipped", False)]
        for name, in_main, in_lane, status, borrowed in cases:
            with self.subTest(name):
                tmp = Path(tempfile.mkdtemp()).resolve()
                self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
                main, lane = tmp / "main", tmp / "lane"
                main.mkdir()
                git(main, "init", "-q", "-b", "main")
                for rel, text in (("scripts/tidy.sh", fixture("tidy_filter.sh")), (".github/clang-tidy-requirements.txt", PIN),
                                  (entry, "\n")):
                    (main / rel).parent.mkdir(parents=True, exist_ok=True)
                    (main / rel).write_text(text, encoding="utf-8")
                git(main, "add", "-A")
                git(main, "commit", "-q", "-m", "base")
                git(main, "worktree", "add", "-q", "-b", "lane", str(lane))
                for flag, root in ((in_main, main), (in_lane, lane)):
                    if flag:
                        db = root / "build-tidy-qt" / "compile_commands.json"
                        db.parent.mkdir()
                        db.write_text(json.dumps([{"directory": str(root), "file": f"{root.as_posix()}/{entry}"}]),
                                      encoding="utf-8")
                fake = WithWorktrees(changed=[entry])
                result = precheck.tidy_check(str(lane), BASE, HEAD, fake, {"CLANG_TIDY": str(tmp / "clang-tidy")})
                self.assertEqual(result.status, status)
                ran = [a for a in fake.calls if a[0].endswith("clang-tidy") and a[1] == "-p"]
                if not (in_main or in_lane):
                    self.assertEqual(ran, [])
                    self.assertIn("-DCMAKE_EXPORT_COMPILE_COMMANDS=ON", result.detail[0])
                    continue
                tree = (main if borrowed else lane) / "build-tidy-qt"
                self.assertEqual([(Path(a[2]), a[3:]) for a in ran], [(tree if borrowed else Path("build-tidy-qt"),
                                                                         ["--quiet", entry])])
                said = [d for d in result.detail if "main worktree" in d]
                self.assertEqual(len(said), 1 if borrowed else 0)
                if borrowed:
                    self.assertIn(tree.as_posix(), said[0])
                    self.assertIn("a header changed only in this worktree is read from main's copy", said[0])

    def test_a_borrowed_database_that_errors_skips_the_file_and_an_own_one_fails(self):
        real = "core/src/b.cpp:3:1: warning: bad [bugprone-x]"
        shapes = {"compile error": (1, "core/src/a.h:9:1: error: unknown type name 'x' [clang-diagnostic-error]\n"),
                  "file not found": (1, "core/src/a.cpp:1:10: fatal error: 'gtest/gtest.h' file not found\n"),
                  "exit without a diagnostic": (1, "boom")}
        for shape, answer in shapes.items():
            for borrowed, status in ((True, "skipped"), (False, "fail")):
                with self.subTest(shape, borrowed=borrowed):
                    fake = FakeRun(tidy_out={"core/src/a.cpp": answer})
                    result = precheck._run_tidy("repo", "clang-tidy", {"core/src/a.cpp": "t"}, ["core/src/a.cpp"], [],
                                                ["compile database is the main worktree's"], fake, None, borrowed)
                    self.assertEqual(result.status, status)
                    if borrowed:
                        self.assertIn("core/src/a.cpp: skipped, the main worktree's compile database cannot build it",
                                      result.detail[0])
                        self.assertIn("compile database is the main worktree's", result.detail)
        mixed = Ratchet(tidy_out={"core/src/a.cpp": shapes["compile error"], "core/src/b.cpp": (1, real + "\n")})
        repo = self.repo(ratchet=True)
        result = precheck._run_tidy(str(repo.path), "clang-tidy", {"core/src/a.cpp": "t", "core/src/b.cpp": "t"},
                                    ["core/src/a.cpp", "core/src/b.cpp"], [], [], mixed, None, True)
        self.assertEqual(result.status, "fail")
        self.assertEqual([d for d in result.detail if "warning" in d], [real])
        self.assertTrue(any(d.startswith("core/src/a.cpp: skipped") for d in result.detail))
        self.assertIn("1 files;", result.detail[-1])
        self.assertEqual(mixed.given["checked"], ["core/src/b.cpp"])

    def test_a_linked_worktree_without_the_venv_uses_the_main_worktrees(self):
        tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        main, lane = tmp / "main", tmp / "lane"
        main.mkdir()
        git(main, "init", "-q", "-b", "main")
        git(main, "commit", "-q", "--allow-empty", "-m", "base")
        git(main, "worktree", "add", "-q", "-b", "lane", str(lane))
        venv = main / precheck.VENV_TIDY[1]
        venv.parent.mkdir(parents=True)
        venv.write_text("", encoding="utf-8")
        found = precheck._tidy_binary(str(lane), {"PATH": ""}, precheck.run_process)
        self.assertEqual(Path(found or "").resolve(), venv.resolve())
        pinned = {"PATH": "", "CLANG_TIDY": "pinned"}
        self.assertEqual(precheck._tidy_binary(str(lane), pinned, precheck.run_process), "pinned")

    def test_a_crash_without_a_diagnostic_fails(self):
        fake = FakeRun(changed=["core/src/a.cpp"], tidy_out={"core/src/a.cpp": (3, "boom")})
        result = self.tidy(self.repo(), fake)
        self.assertEqual(result.status, "fail")
        self.assertIn("clang-tidy exited 3", result.detail[0])

    def test_a_source_missing_from_the_database_is_skipped_with_a_note_and_never_fails(self):
        warn = "core/src/a.cpp:3:1: warning: bad [bugprone-x]\n"
        cases = [
            ("only the missing file", ["cli/new.cpp"], {}, "pass"),
            ("missing beside a clean one", ["cli/new.cpp", "core/src/a.cpp"], {}, "pass"),
            ("missing beside a finding", ["cli/new.cpp", "core/src/a.cpp"], {"core/src/a.cpp": (1, warn)}, "fail"),
        ]
        for name, changed, out, status in cases:
            with self.subTest(name):
                fake = FakeRun(changed=changed, tidy_out=out)
                result = self.tidy(self.repo(), fake)
                self.assertEqual(result.status, status)
                self.assertIn("cli/new.cpp: not in the compile database, skipped "
                              "(a platform CI's tidy does not compile)", result.detail)
                ran = [a[-1] for a in fake.calls if a[0].endswith("clang-tidy") and a[1] == "-p"]
                self.assertNotIn("cli/new.cpp", ran)

    def test_no_clang_tidy_fails_and_says_how_to_get_it(self):
        result = self.tidy(self.repo(tidy=False), FakeRun(changed=["core/src/a.cpp"]), {"PATH": ""})
        self.assertEqual(result.status, "fail")
        self.assertIn("clang-tidy is not installed", result.detail[0])
        self.assertIn("clang-tidy-requirements.txt", result.detail[0])

    def test_another_version_fails_unless_asked_for(self):
        fake = FakeRun(changed=["core/src/a.cpp"], tidy_version="19.1.0")
        repo = self.repo()
        result = self.tidy(repo, fake)
        self.assertEqual(result.status, "fail")
        self.assertIn("is 19.1.0; CI pins 22.1.8", result.detail[0])
        env = {"CLANG_TIDY": str(repo.tidy), "CLANG_TIDY_ANY": "1"}
        self.assertEqual(self.tidy(repo, fake, env).status, "pass")

    def test_no_compile_database_is_skipped_with_the_hint_never_a_failure(self):
        result = self.tidy(self.repo(database=None), FakeRun(changed=["core/src/a.cpp"]))
        self.assertEqual(result.status, "skipped")
        self.assertIn("no compile_commands.json under", result.detail[0])
        self.assertIn("-DCMAKE_EXPORT_COMPILE_COMMANDS=ON", result.detail[0])

    def test_a_database_in_another_build_folder_is_found(self):
        repo = self.repo(database=None)
        root = repo.path.resolve().as_posix()
        repo.write("build/compile_commands.json", json.dumps([{"directory": root, "file": f"{root}/core/src/a.cpp"}]))
        fake = FakeRun(changed=["core/src/a.cpp"])
        self.assertEqual(self.tidy(repo, fake).status, "pass")
        run = next(a for a in fake.calls if a[0].endswith("clang-tidy") and a[1] == "-p")
        self.assertEqual(run[2], "build")

    def test_the_tidy_trees_win_over_other_build_folders(self):
        repo = self.repo()
        root = repo.path.resolve().as_posix()
        repo.write("build/compile_commands.json", json.dumps([{"directory": root, "file": f"{root}/core/src/a.cpp"}]))
        fake = FakeRun(changed=["core/src/a.cpp"])
        self.tidy(repo, fake)
        run = next(a for a in fake.calls if a[0].endswith("clang-tidy") and a[1] == "-p")
        self.assertEqual(run[2], "build-tidy-qt")

    def test_a_newer_major_runs_with_a_warning_and_an_older_one_fails(self):
        repo = self.repo()
        newer = self.tidy(repo, FakeRun(changed=["core/src/a.cpp"], tidy_version="23.1.4"))
        self.assertEqual(newer.status, "pass")
        self.assertIn("23.1.4 is newer than CI's 22.1.8: a pass here is not proof CI passes", newer.detail[0])
        older = self.tidy(repo, FakeRun(changed=["core/src/a.cpp"], tidy_version="21.9.9"))
        self.assertEqual(older.status, "fail")

    def test_a_database_from_another_checkout_is_not_used(self):
        repo = self.repo(database=None)
        entry = [{"directory": "/elsewhere", "file": "/elsewhere/core/src/a.cpp"}]
        repo.write("build-tidy/compile_commands.json", json.dumps(entry))
        result = self.tidy(repo, FakeRun(changed=["core/src/a.cpp"]))
        self.assertIn("no compile_commands.json under", result.detail[0])
        self.assertIn("-DCMAKE_EXPORT_COMPILE_COMMANDS=ON", result.detail[0])

    def test_a_changed_header_runs_the_sources_that_reach_it_through_other_headers(self):
        sources = {"core/src/a.cpp": '#include "mid.h"\n', "core/src/b.cpp": '#include "other.h"\n',
                   "core/src/mid.h": '#include "low.h"\n', "core/src/low.h": "\n"}
        fake = FakeRun(changed=["core/src/low.h"])
        result = self.tidy(self.repo(sources=sources), fake)
        ran = [a[-1] for a in fake.calls if a[0].endswith("clang-tidy") and a[1] == "-p"]
        self.assertEqual((result.status, ran), ("pass", ["core/src/a.cpp"]))

    def test_a_header_no_source_reaches_is_named_and_runs_nothing(self):
        fake = FakeRun(changed=["core/src/lonely.h"])
        result = self.tidy(self.repo(sources={"core/src/lonely.h": "\n"}), fake)
        self.assertIn("core/src/lonely.h: no source in the compile database includes it", result.detail)

    def test_a_widely_included_header_runs_a_capped_set_and_says_so(self):
        names = [f"core/src/s{i:02d}.cpp" for i in range(precheck.MAX_PER_HEADER + 3)]
        sources = {n: '#include "wide.h"\n' for n in names} | {"core/src/wide.h": "\n"}
        repo = self.repo(database=names, sources=sources)
        fake = FakeRun(changed=["core/src/wide.h"])
        result = self.tidy(repo, fake)
        ran = [a for a in fake.calls if a[0].endswith("clang-tidy") and a[1] == "-p"]
        self.assertEqual(len(ran), precheck.MAX_PER_HEADER)
        self.assertIn(f"core/src/wide.h: {precheck.MAX_PER_HEADER} of {len(names)} sources including it",
                      result.detail)

    def test_a_tidy_script_without_a_folder_filter_fails(self):
        repo = self.repo()
        repo.write("scripts/tidy.sh", "echo none\n")
        result = self.tidy(repo, FakeRun(changed=["core/src/a.cpp"]))
        self.assertEqual(result.status, "fail")
        self.assertIn("update tidy_dirs", result.detail[0])


class CommandLine(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.main(list(argv))
        return status, out.getvalue(), err.getvalue()

    def test_a_missing_checkout_is_a_refusal_with_status_2(self):
        with tempfile.TemporaryDirectory() as empty:
            status, _, err = self.run_cli("precheck", "a..b", "--repo", empty)
        self.assertEqual(status, 2)
        self.assertIn("cannot precheck", err)

    def test_the_range_has_no_default_until_the_trunk_is_read(self):
        self.assertIsNone(cli.parse(["precheck"]).range)

    def test_with_no_repo_the_checkout_here_is_read_when_it_is_the_projects(self):
        tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        main, outside = tmp / "main", tmp / "outside"
        for path in (main, outside):
            path.mkdir()
        git(main, "init", "-q", "-b", "main")
        git(main, "commit", "-q", "--allow-empty", "-m", "base")
        git(main, "worktree", "add", "-q", "-b", "lane", str(tmp / "lane"))
        (tmp / "lane" / "docs").mkdir()
        (tmp / "lane" / SURROGATE).write_text("x\n" * 304, encoding="utf-8")
        git(tmp / "lane", "add", "-A")
        git(tmp / "lane", "commit", "-q", "-m", "doc")
        for name, origin in (("clone", "git@github.com:O/R.git"), ("other", "https://github.com/o/other")):
            (tmp / name / "docs").mkdir(parents=True)
            git(tmp / name, "init", "-q", "-b", "main")
            git(tmp / name, "remote", "add", "origin", origin)
            (tmp / name / SURROGATE).write_text("x\n", encoding="utf-8")
        cases = (("lane", tmp / "lane", tmp / "lane", 1), ("lane/docs", tmp / "lane" / "docs", tmp / "lane", 1),
                 ("a clone of the origin", tmp / "clone", tmp / "clone", 1),
                 ("another repository", tmp / "other", main, 0), ("no checkout", outside, main, 0))
        for label, here, read, status in cases:
            with self.subTest(label), self.chdir(here):
                got, out, err = self.run_default(main)
                self.assertEqual((got, out.splitlines()[0]), (status, f"repo: {read.as_posix()}"), err)

    @contextlib.contextmanager
    def chdir(self, path):
        old = os.getcwd()
        os.chdir(path)
        try:
            with mock.patch.dict(os.environ, {"GIT_CEILING_DIRECTORIES": str(path.parent.parent)}):
                yield
        finally:
            os.chdir(old)

    def run_default(self, root):
        def check(repo, spec, compile_db="", test_paths=(), generated=None, checks=None, ui_sources=None, ui_flows=None, screens=None, caps=None, trunk="", host="github.com"):
            over = (Path(repo) / SURROGATE).is_file()
            return [precheck.Result("docs-size", "fail" if over else "pass", [SURROGATE] if over else [])]
        proj = SimpleNamespace(root=root, github="o/r", github_host="github.com", name="havne", profile=None)
        with mock.patch.object(cli.review, "project", return_value=proj), \
                mock.patch.object(cli_precheck.precheck, "check", side_effect=check), \
                mock.patch.object(cli.open_claims, "precheck_results", return_value=[]):
            return self.run_cli("precheck", "--project", "havne", "--compile-db", "x")

    def test_json_and_the_exit_status_follow_the_results(self):
        results = [precheck.Result("x", "pass", []), precheck.Result("clang-tidy", "skipped", ["no C++"])]
        self.assertEqual(precheck.as_json(results)["ok"], True)
        results.append(precheck.Result("y", "fail", ["why"]))
        payload = precheck.as_json(results)
        self.assertEqual((payload["ok"], payload["checks"][2]["detail"]), (False, ["why"]))


if __name__ == "__main__":
    unittest.main()
