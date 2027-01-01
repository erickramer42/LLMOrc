"""agent_tools weekly-cleanup on a temp git project: the three finders, the mechanical fixes on one branch, the pull request body and each refusal (ADR-0152)."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import git_template  # noqa: E402
from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import drift_pr, prose_tells, weekly_cleanup  # noqa: E402

OLD_DATE = "2026-01-01T00:00:00"
EM, LQ, RQ, DOTS, ARROW = (chr(c) for c in (0x2014, 0x201C, 0x201D, 0x2026, 0x2192))
OLD_FILES = {"README.md": "# Doc\n", "scripts/real.py": "x = 1\n", "src/limits.py": 'MESSAGE = "retry limit reached"\n',
             "tests/test_limits.py": 'EXPECTED = "retry limit reached" + "' + chr(0xE9) + '"\n'}
README = "\r\n".join(["# Doc", f"She said {LQ}hi{RQ} and `{LQ}keep{RQ}` stays.", "A robust step.", f"Wait{EM}what.",
                      "See `scripts/gone.py`.", f"Trailing{DOTS}{ARROW}", ""])
RECENT_FILES = {"README.md": README, "src/limits.py": 'MESSAGE = "retry cap reached"\n'}
TODAY = date.today().isoformat()
BRANCH = f"cleanup/weekly/{TODAY}"


def git(cwd, *args, when: str = "") -> str:
    env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when} if when else None
    done = subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.autocrlf=false", *args],
                          capture_output=True, check=True, env=env)
    return done.stdout.decode("utf-8", "replace").strip()


def commit(root: Path, files: dict, message: str, when: str = "") -> str:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(text.encode("utf-8"))
    git(root, "add", "-A")
    git(root, "commit", "-qm", message, when=when)
    return git(root, "rev-parse", "HEAD")


TEMPLATE = {}


class FixedDate(date):
    """The date the module read at import, so a run that crosses midnight names one branch."""

    @classmethod
    def today(cls):
        return date.fromisoformat(TODAY)


def _build_proj(folder: Path):
    root = folder / "proj"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "t")
    git(root, "config", "user.email", "t@t")
    return commit(root, OLD_FILES, "feat(x): start", OLD_DATE), commit(root, RECENT_FILES, "feat(x): recent work")


class Project(unittest.TestCase):
    entry = {"root": "proj", "worktrees": ".wt", "weekly_cleanup": {"trunk": "main"}, "doc_check": {"docs": ["*.md"]}}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.root = self.dir / "proj"
        folder, (self.base, self.head) = git_template.build_once(TEMPLATE, "proj", _build_proj)
        git_template.copy_into(folder, self.dir)
        self.records = self.dir / "records"
        self.records.mkdir()
        records = mock.patch.dict(os.environ, {"LLMORCH_RECORDS_DIR": str(self.records)})
        records.start()
        self.addCleanup(records.stop)
        today = mock.patch.object(weekly_cleanup, "date", FixedDate)
        today.start()
        self.addCleanup(today.stop)
        self.configure(self.entry)

    def configure(self, entry: dict):
        (self.dir / "projects.json").write_text(json.dumps({"projects": {"p": entry}}), encoding="utf-8")
        patch = mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.dir / "projects.json")})
        patch.start()
        self.addCleanup(patch.stop)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.dispatch(cli.parse(["weekly-cleanup", "p", *argv]))
        return code, out.getvalue(), err.getvalue()

    def worktrees(self) -> int:
        return git(self.root, "worktree", "list").count("\n") + 1


NL, BS = chr(10), chr(92)


class FindingsTests(Project):
    def test_a_dry_run_reports_each_finder_and_changes_nothing(self):
        code, out, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines()[:2], [
            f"weekly-cleanup p {self.base[:12]}..{self.head[:12]} (7 days): 6 prose, 1 stale pins, 1 doc-check",
            "dry run: --apply makes the branch"])
        self.assertIn("### Prose rules (6)", out)
        self.assertIn("`README.md:3` marketing or generated-prose word", out)
        self.assertIn("### Stale pins (1)", out)
        self.assertIn("tests/test_limits.py:1: old 'retry limit reached' is still here", out)
        self.assertIn("### Doc check (1)", out)
        self.assertIn("README.md:5: path: `scripts/gone.py`", out)
        self.assertEqual((self.worktrees(), git(self.root, "rev-parse", "main"), git(self.root, "branch", "--list", "cleanup/*")),
                         (1, self.head, ""))

    def test_a_range_the_pin_finder_cannot_read_says_not_read_not_none(self):
        with mock.patch.object(weekly_cleanup.stale_pins, "find", return_value=weekly_cleanup.stale_pins.UNREAD):
            code, out, _ = self.run_cli("--json")
        self.assertEqual(code, 0)
        got = json.loads(out)
        self.assertIn("6 prose, stale pins not read, 1 doc-check", got["digest"][0])
        self.assertIn("### Stale pins (0)\n\nStale pins not read: git diff failed", got["body"])
        self.assertEqual((got["pins_unread"], got["pins"]), (True, [weekly_cleanup.stale_pins.NOT_READ]))

    def test_the_window_is_the_days_given(self):
        git(self.root, "commit", "-q", "--allow-empty", "-m", "feat(x): older", when="2026-06-01T00:00:00")
        code, out, _ = self.run_cli("--days", "1")
        self.assertEqual(code, 0)
        self.assertIn(f"{git(self.root, 'rev-list', '-1', '--before=2026-06-02', 'main')[:12]}..", out)

    def test_a_project_without_a_doc_check_block_skips_it_and_says_so(self):
        self.configure({k: v for k, v in self.entry.items() if k != "doc_check"})
        code, out, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertIn("(doc check not configured)", out)
        self.assertIn("Did not run: add a doc_check block", out)

    def test_the_body_passes_the_message_rules_though_the_findings_hold_odd_characters(self):
        _, out, _ = self.run_cli("--json")
        text = json.loads(out)["body"]
        self.assertIn("U+00E9", text)
        self.assertEqual(prose_tells.check_message(text, subject=False, git_comments=False), [])

    def test_a_long_list_is_cut_and_says_how_many_more(self):
        many = "".join(f"A robust line {n}.\n" for n in range(weekly_cleanup.LIST_CAP + 5))
        commit(self.root, {"more.md": many}, "docs(x): add lines")
        _, out, _ = self.run_cli("--body-file", str(self.dir / "body.md"))
        text = (self.dir / "body.md").read_text(encoding="utf-8")
        self.assertIn(f"### Prose rules ({6 + weekly_cleanup.LIST_CAP + 5})", text)
        self.assertIn(f"- ... {11} more: run the command with --json for each", text)
        self.assertNotIn("Prose rules", out)
        full = json.loads(self.run_cli("--json")[1])
        self.assertEqual((len(full["prose"]), len(full["pins"]), len(full["docs"])), (6 + weekly_cleanup.LIST_CAP + 5, 1, 1))
        self.assertIn("more.md:45", full["prose"][-1])


class ApplyTests(Project):
    def test_apply_commits_the_mechanical_fixes_on_a_branch_and_leaves_the_rest_for_the_body(self):
        code, out, err = self.run_cli("--apply", "--json")
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        wt = Path(data["worktree"])
        self.assertEqual((code, data["branch"], data["fixed"]), (0, BRANCH, {"README.md": 2, "tests/test_limits.py": 1}))
        self.assertEqual(git(wt, "rev-parse", "HEAD"), data["sha"])
        self.assertEqual(git(wt, "rev-parse", "HEAD~"), self.head)
        self.assertEqual(git(wt, "log", "-1", "--format=%B"), weekly_cleanup.BOTH_MESSAGE)
        self.assertEqual(prose_tells.check_message(weekly_cleanup.BOTH_MESSAGE), [])
        self.assertIn("retry cap reached", (wt / "tests/test_limits.py").read_text(encoding="utf-8"))
        self.assertNotIn("retry limit reached", (wt / "tests/test_limits.py").read_text(encoding="utf-8"))
        self.assertEqual(git(self.root, "rev-parse", "main"), self.head)
        text = (wt / "README.md").read_bytes().decode("utf-8")
        self.assertEqual(text.split("\r\n")[1], f'She said "hi" and `{LQ}keep{RQ}` stays.')
        self.assertEqual(text.split("\r\n")[5], f"Trailing...{ARROW}")
        self.assertEqual(text.count("\r\n"), 6)
        self.assertEqual(git(wt, "diff", "--name-only", "HEAD~", "HEAD"), "README.md" + NL + "tests/test_limits.py")
        self.assertIn("3 lines in 2 files: 2 characters a US keyboard cannot type replaced with their keyboard form; "
                      "1 a string a hunk renamed, followed in a test.", data["body"])
        self.assertIn("- `tests/test_limits.py:1` string 'retry limit reached' to 'retry cap reached'", data["body"])
        self.assertIn("- `README.md:2` keyboard", data["body"])
        self.assertIn("### Prose rules (3)", data["body"])
        self.assertNotIn("README.md:2", data["body"].split("## Left for a hand fix")[1])

    def test_apply_follows_a_gone_string_leaves_an_indexed_name_and_a_live_name_and_the_body_lists_the_diff(self):
        pins = 'click("connectRow_1")\nuse("DIAG_STATE_ANSWERED")\nuse("a frame count from 1 to 15")\n'
        commit(self.root, {"tests/test_pins.py": pins, "src/other.py": 'D = "DIAG_STATE_ANSWERED"\n',
                           "src/rows.py": 'A = "connectRow_1"\nB = "DIAG_STATE_ANSWERED"\nC = "a frame count from 1 to 15"\n'},
               "feat(x): rows", when="2026-06-01T00:00:00")
        commit(self.root, {"src/rows.py": 'A = "connectRow_2"\nB = "DIAG_STATE_REPLIED"\nC = "a frame count from 1 to 99"\n'},
               "feat(x): next rows")
        code, out, err = self.run_cli("--apply", "--json")
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        wt = Path(data["worktree"])
        self.assertEqual(data["fixed"], {"tests/test_pins.py": 1})
        self.assertEqual((wt / "tests/test_pins.py").read_text(encoding="utf-8"), pins.replace("1 to 15", "1 to 99"))
        self.assertEqual(git(wt, "diff", "--numstat", "HEAD~", "HEAD"), "1\t1\ttests/test_pins.py")
        fixed = data["body"].split("## Fixed on this branch")[1].split("## Left for a hand fix")[0]
        self.assertEqual(fixed.strip().splitlines(), [
            "1 lines in 1 files: 1 a string a hunk renamed, followed in a test.",
            "- `tests/test_pins.py:3` string 'a frame count from 1 to 15' to 'a frame count from 1 to 99'"])
        self.assertIn("tests/test_pins.py:1: old 'connectRow_1' is still here", data["body"])
        self.assertNotIn("DIAG_STATE_ANSWERED", data["body"].split("## Left for a hand fix")[1])

    def test_a_python_pin_is_followed_only_where_the_scope_binds_each_name_the_new_text_reads_and_the_rest_is_left_over(self):
        old, new = "retry {count} times before the cap", "retry {attempts} times before the cap"
        lines = ['def test_unbound(count=3):', f'    check(f"{old}")', '', '',
                 'def test_bound(attempts=3, count=3):', f'    check(f"{old}")', '', '',
                 'def test_plain():', f'    check("{old}")', '', '',
                 'def test_closure(attempts=3):', '    def inner(count=3):', f'        check(f"{old}")', '', '',
                 'class TestCase:', '    attempts = 3', '', '    def test_method(self, count=3):', f'        check(f"{old}")', '']
        pins = "\n".join(lines)
        commit(self.root, {"tests/test_retry.py": pins, "src/retry.py": f'def go(count):\n    raise ValueError(f"{old}")\n'},
               "feat(x): retry", when="2026-06-01T00:00:00")
        commit(self.root, {"src/retry.py": f'def go(attempts):\n    raise ValueError(f"{new}")\n'}, "feat(x): rename")
        code, out, err = self.run_cli("--apply", "--json")
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        got = (Path(data["worktree"]) / "tests/test_retry.py").read_text(encoding="utf-8").split("\n")
        self.assertEqual([n + 1 for n, (a, b) in enumerate(zip(lines, got)) if a != b], [6, 10, 15])
        self.assertEqual(got[5], f'    check(f"{new}")')
        refused = [f"`tests/test_retry.py:{n}` {old!r} to {new!r} left alone: it would read attempts, which the scope it "
                   "lands in does not bind" for n in (2, 22)]
        self.assertEqual(data["refused"], refused)
        self.assertIn("### Refused replacements (2)\n\n- " + "\n- ".join(refused), data["body"])
        self.assertIn(f"tests/test_retry.py:2: old {old!r} is still here", data["body"])

    def test_apply_without_a_mechanical_fix_makes_no_branch_and_removes_its_worktree(self):
        self.configure({**self.entry, "weekly_cleanup": {"trunk": "main", "exclude": ["tests/**"]}})
        commit(self.root, {"README.md": "# Doc\nA robust step.\n"}, "docs(x): plain")
        code, out, _ = self.run_cli("--apply")
        self.assertEqual(code, 0)
        self.assertIn("no branch: no finding had a mechanical fix", out)
        self.assertIn("Nothing: no finding had a mechanical fix.", out)
        self.assertEqual((self.worktrees(), git(self.root, "branch", "--list", "cleanup/*")), (1, ""))

    def test_a_failing_commit_is_refused_with_the_fix_and_leaves_no_worktree(self):
        hook = self.root / ".git" / "hooks" / "pre-commit"
        hook.write_bytes(b"#!/bin/sh\necho hook says no\nexit 1\n")
        hook.chmod(0o755)
        code, out, err = self.run_cli("--apply")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("the cleanup commit failed", err)
        self.assertIn("set git user.name and user.email", err)
        self.assertEqual((self.worktrees(), git(self.root, "branch", "--list", "cleanup/*")), (1, ""))
        hook.unlink()
        self.assertEqual(self.run_cli("--apply")[0], 0)

    def test_the_stop_writes_switch_refuses_the_branch_and_leaves_nothing(self):
        (self.records / "STOP_WRITES").write_text("", encoding="utf-8")
        code, out, err = self.run_cli("--apply")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("weekly-cleanup branch refused: STOP_WRITES is set", err)
        self.assertEqual((self.worktrees(), git(self.root, "branch", "--list", "cleanup/*")), (1, ""))

    def test_a_branch_of_the_day_is_refused_and_leaves_no_worktree(self):
        git(self.root, "branch", BRANCH)
        code, _, err = self.run_cli("--apply")
        self.assertEqual(code, 2)
        self.assertIn(f"branch {BRANCH} exists", err)
        self.assertIn("set weekly_cleanup.branch to another prefix", err)
        self.assertEqual(self.worktrees(), 1)

    def drift(self, **block):
        self.configure({**self.entry, "weekly_cleanup": {"trunk": "main", **block},
                        "coordination": {"lane_prefix": "l", "coordinator": "l1", "state_dir": "s", "safety_globs": ["core/src/*flash*"]}})
        commit(self.root, {"core/src/a_flash.md": f"Wait{DOTS}\n", "abi/x.md": f"Wait{DOTS}\n", "docs/ok.md": f"Wait{DOTS}\n",
                           "docs/two.md": f"Wait{DOTS}\n"}, "docs(x): more")
        code, out, err = self.run_cli("--apply", "--json")
        self.assertEqual((code, err), (0, ""))
        return json.loads(out)

    def test_a_fix_never_touches_a_safety_glob_or_an_excluded_path_and_each_is_reported(self):
        data = self.drift(exclude=["abi/**"])
        self.assertEqual(sorted(data["fixed"]), ["README.md", "docs/ok.md", "docs/two.md", "tests/test_limits.py"])
        self.assertEqual(data["dropped"], {"abi/x.md": "matches abi/**", "core/src/a_flash.md": "matches core/src/*flash*"})
        self.assertIn("- `abi/x.md`: matches abi/**", data["body"])
        self.assertEqual(git(Path(data["worktree"]), "diff", "--name-only", "HEAD~", "HEAD").split("\n"),
                         ["README.md", "docs/ok.md", "docs/two.md", "tests/test_limits.py"])

    def test_a_fix_stops_at_max_files_and_reports_the_rest(self):
        data = self.drift(max_files=2)
        self.assertEqual(sorted(data["fixed"]), ["README.md", "abi/x.md"])
        self.assertEqual(data["dropped"]["tests/test_limits.py"], "over the 2-file cap")
        self.assertEqual(data["dropped"]["docs/ok.md"], "over the 2-file cap")

    def test_install_prints_the_nightly_task_and_runs_nothing(self):
        code, out, _ = self.run_cli("--install", "--os", "linux")
        self.assertEqual(code, 0)
        self.assertIn("OnCalendar=*-*-* 02:00:00", out)
        self.assertIn("-m agent_tools weekly-cleanup p --days 1 --pr", out)
        self.assertNotIn("<python.exe>", out)
        self.assertEqual((self.worktrees(), git(self.root, "branch", "--list", "cleanup/*")), (1, ""))

    def test_install_on_windows_prints_the_drift_task_and_its_schtasks_line(self):
        code, out, _ = self.run_cli("--install", "--os", "windows")
        self.assertEqual(code, 0)
        self.assertIn('schtasks /Create /F /TN "llmorch drift-prs p" /XML llmorch_drift-prs_p.xml', out)
        self.assertIn("-m agent_tools weekly-cleanup p --days 1 --pr", out)

    def test_the_code_span_stays_when_a_line_has_both(self):
        self.assertEqual(weekly_cleanup.mechanical(f"{LQ}a{RQ} `{LQ}b{RQ}` {DOTS}"), '"a" `' + LQ + "b" + RQ + '` ...')


class PrTests(Project):
    entry = {**Project.entry, "github": "o/r"}

    def setUp(self):
        super().setUp()
        self.remote = self.dir / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(self.remote)], check=True)
        git(self.root, "remote", "add", "origin", str(self.remote))
        self.calls, self.notes, self.open_prs, self.create_code = [], [], [], 0
        fake = mock.Mock(run=self.gh)
        for patcher in (mock.patch.object(drift_pr, "subprocess", fake), mock.patch.object(drift_pr, "Board", lambda: "board"),
                        mock.patch.object(drift_pr.pr_notify, "note", lambda board, project, key, text: self.notes.append((key, text)) or "noted")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def gh(self, cmd, **kw):
        self.calls.append((cmd, kw.get("input")))
        if cmd[:3] == ["gh", "pr", "list"]:
            return mock.Mock(returncode=0, stdout=json.dumps(self.open_prs).encode(), stderr=b"")
        if cmd[:3] == ["gh", "pr", "create"]:
            return mock.Mock(returncode=self.create_code, stdout=b"https://github.com/o/r/pull/7\n" if not self.create_code else b"", stderr=b"boom")
        raise AssertionError(cmd)

    def creates(self):
        return [c for c in self.calls if c[0][:3] == ["gh", "pr", "create"]]

    def test_pr_pushes_opens_the_pull_request_unarmed_tells_the_inbox_once_and_removes_the_worktree(self):
        code, out, err = self.run_cli("--pr")
        self.assertEqual((code, err), (0, ""))
        self.assertIn(f"opened #7 from {BRANCH}", out)
        self.assertEqual(git(self.remote, "rev-parse", "--verify", BRANCH), git(self.root, "rev-parse", BRANCH))
        (cmd, body), = self.creates()
        self.assertEqual(cmd[cmd.index("--title") + 1], weekly_cleanup.BOTH_MESSAGE)
        self.assertEqual([cmd[cmd.index(f) + 1] for f in ("--repo", "--head", "--base")], ["o/r", BRANCH, "main"])
        self.assertFalse({"--label", "--auto", "--draft"} & set(cmd))
        self.assertIn(b"Weekly cleanup of p", body)
        (key, text), = self.notes
        self.assertEqual(key, "drift:7")
        self.assertIn("#7 https://github.com/o/r/pull/7: left for a hand fix: 3 prose, 0 stale pins, 1 doc-check", text)
        self.assertEqual(self.worktrees(), 1)

    def test_an_open_drift_pull_request_skips_the_run_and_makes_nothing(self):
        self.open_prs = [{"number": 3, "headRefName": "feature/x"}, {"number": 5, "headRefName": "cleanup/weekly/2026-12-01"}]
        code, out, _ = self.run_cli("--pr")
        self.assertEqual(code, 0)
        self.assertIn("skipped: drift pull request #5 is still open", out)
        self.assertEqual((self.creates(), self.notes, self.worktrees(), git(self.root, "branch", "--list", "cleanup/*")), ([], [], 1, ""))

    def test_another_branchs_pull_request_does_not_skip_the_run(self):
        self.open_prs = [{"number": 3, "headRefName": "feature/x"}]
        self.assertIn("opened #7", self.run_cli("--pr")[1])

    def test_a_failed_pull_request_keeps_the_pushed_branch_and_the_worktree_and_exits_2(self):
        self.create_code = 1
        code, out, err = self.run_cli("--pr")
        self.assertEqual((code, self.notes), (2, []))
        self.assertIn("the pull request was not opened", err)
        self.assertIn("is pushed", err)
        self.assertEqual(self.worktrees(), 2)

    def test_the_stop_writes_switch_refuses_the_branch_before_any_push_or_pull_request(self):
        (self.records / "STOP_WRITES").write_text("", encoding="utf-8")
        code, _, err = self.run_cli("--pr")
        self.assertEqual((code, self.creates()), (2, []))
        self.assertIn("STOP_WRITES is set", err)

    def test_a_project_with_no_github_repository_is_refused_before_any_branch(self):
        self.configure({k: v for k, v in self.entry.items() if k != "github"})
        code, _, err = self.run_cli("--pr")
        self.assertEqual(code, 2)
        self.assertIn("has no github repository", err)
        self.assertEqual((self.worktrees(), git(self.root, "branch", "--list", "cleanup/*")), (1, ""))


class RefusalTests(Project):
    def refuses(self, entry: dict, *argv: str) -> str:
        self.configure(entry)
        code, out, err = self.run_cli(*argv)
        self.assertEqual((code, out), (2, ""))
        return err

    def test_each_missing_or_bad_setting_is_refused_with_its_fix(self):
        full = self.entry
        cases = [("no block", {k: v for k, v in full.items() if k != "weekly_cleanup"}, "add \"weekly_cleanup\": {\"trunk\": \"origin/main\"}"),
                 ("an empty block", {**full, "weekly_cleanup": {}}, "has no weekly_cleanup.trunk"),
                 ("no worktrees folder", {k: v for k, v in full.items() if k != "worktrees"}, "add \"worktrees\": \"<folder>\""),
                 ("an unknown key", {**full, "weekly_cleanup": {"trunk": "main", "since": 3}}, "takes only branch, compile_cmd, compile_db, days, exclude, max_files, trunk"),
                 ("days of zero", {**full, "weekly_cleanup": {"trunk": "main", "days": 0}}, "whole number of days"),
                 ("days as true", {**full, "weekly_cleanup": {"trunk": "main", "days": True}}, "whole number of days"),
                 ("exclude not a list", {**full, "weekly_cleanup": {"trunk": "main", "exclude": "abi/**"}}, "weekly_cleanup.exclude is a list"),
                 ("max_files of zero", {**full, "weekly_cleanup": {"trunk": "main", "max_files": 0}}, "weekly_cleanup.max_files is a whole number"),
                 ("a bad branch prefix", {**full, "weekly_cleanup": {"trunk": "main", "branch": "a b"}}, "branch-name prefix"),
                 ("a trunk that is no ref", {**full, "weekly_cleanup": {"trunk": "origin/main"}}, "run git fetch there, or fix weekly_cleanup.trunk")]
        for name, entry, fix in cases:
            with self.subTest(name):
                self.assertIn(fix, self.refuses(entry))

    def test_a_trunk_with_no_commit_older_than_the_window_is_refused(self):
        self.assertIn("pass --days with a smaller number", self.refuses(self.entry, "--days", "20000"))

    def test_a_leftover_worktree_is_refused(self):
        (self.root / ".wt" / f"cleanup-{TODAY}").mkdir(parents=True)
        (self.root / ".wt" / f"cleanup-{TODAY}" / "x").write_text("x", encoding="utf-8")
        self.assertIn("remove a leftover worktree of that name", self.refuses(self.entry))

    def test_an_unknown_project_is_refused(self):
        self.configure(self.entry)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.dispatch(cli.parse(["weekly-cleanup", "nope"]))
        self.assertEqual((code, out.getvalue()), (2, ""))
        self.assertIn("no project 'nope'", err.getvalue())


if __name__ == "__main__":
    unittest.main()
