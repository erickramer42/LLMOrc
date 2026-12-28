"""Harmless commands a dispatcher job's deny rules refused, each from a logged spelling, passing with its dangerous neighbor refused."""

import clean_env  # noqa: F401  # isort: skip
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from agent_tools import clear_stale, reap_table
from plugin.hooks import deny_rules, pr_text_ok
from tasks import dispatch_deny, dispatch_job, scratch_run
from tests.coord_support import EXAMPLE_DENY
from tests.dispatch_fakes import make_config

REPO_ROOT = Path(__file__).resolve().parent.parent
PROFILES = REPO_ROOT / "profiles"
LOGS = "X:/logs/havne-logs/dispatch-area.app/verify/ctest.log"
WT = "X:/trees"
OWN = "dispatch/harmless"


def rules_of(path):
    return deny_rules.load_rules(path)


def ids(rules, command, tool="Bash", cwd=""):
    return [r.id for r in deny_rules.hits(rules, {"tool_name": tool, "tool_input": {"command": command}, "cwd": cwd})]


class CtestLogRead(unittest.TestCase):
    CTEST_PASS = [
        f'L="{LOGS}"; grep -c "Passed" "$L"; grep -n "Qml" "$L" | head -5',
        f"L={LOGS}; wc -l $L; grep -n -v \"Passed\\|Start\" $L | cut -c1-260 | head -90",
        f'cd X:/trees/dispatch-x-0 && L="{LOGS}"; grep -n -B2 -A12 "TheSchemas" "$L" | head -70',
        f'L="{LOGS}"; python X:/orc/agent_tools ctest "$L" 2>&1 | head -40',
        f'F={LOGS}; python X:/orc/agent_tools ctest $F 2>&1 | sed -n 2,30p | cut -c1-400',
        f"grep -n 'FAIL!' {LOGS} | head -40", f"head -c 3000 {LOGS}", f"cut -c1-200 {LOGS}",
        "grep -n ctest.log verify.txt", "ls build/Testing/Temporary/ctest-last.log", "cat ctest_costs.txt | head",
    ]
    CTEST_REFUSED = ["ctest -R Foo", "ctest --test-dir build", "cd build && ctest -R Foo", "L=1 ctest", "timeout 600 ctest -j4",
                     "env ctest", "sudo ctest", "./ctest", "build/ctest.exe -R X", "scripts/verify.sh --changed", "bash scripts/verify.sh",
                     "ls | xargs ctest"]

    @classmethod
    def setUpClass(cls):
        cls.rules = rules_of(PROFILES / "havne" / "coordination-deny.json")

    def test_a_read_of_a_log_whose_name_holds_ctest_passes(self):
        for command in self.CTEST_PASS:
            with self.subTest(command=command):
                self.assertNotIn("verify-and-ctest", ids(self.rules, command))

    def test_a_ctest_run_and_the_verify_script_stay_refused(self):
        for command in self.CTEST_REFUSED:
            for tool in ("Bash", "PowerShell"):
                with self.subTest(command=command, tool=tool):
                    self.assertIn("verify-and-ctest", ids(self.rules, command, tool))


class PushNamedFolder(unittest.TestCase):
    PASS = [
        f"git -C {WT}/dispatch-push-rules-linear-0 fetch -q origin dev",
        f"git -C {WT}/dispatch-push-outlasts-precheck-0 fetch origin main",
        f"git -C {WT}/dispatch-push-x-0 log --oneline -3 origin/main",
        f"git -C {WT}/dispatch-push-x-0 diff origin/dev --stat",
        f"git -C {WT}/dispatch-push-x-0 worktree add -q --detach {WT}/.scratch/dispatch-push-x-0/parent HEAD~1",
        f"git -C {WT}/dispatch-push-x-0 worktree remove --force {WT}/.scratch/dispatch-push-x-0/parent",
        f"git -C {WT}/dispatch-push-x-0 status --short; git -C {WT}/dispatch-push-x-0 rev-parse origin/main",
        "git fetch origin dev && git log origin/dev -1", "git log --grep=push origin/main",
    ]
    REFUSED = [
        "git push origin main", "git push origin dev", "git push --tags", "git push origin v1.2.3 :old", "git push --delete origin x",
        "git push -u origin refs/tags/v1", f"git -C {WT}/dispatch-push-x-0 push origin dev", "git -c user.name=x push origin master",
        "git --no-pager push origin HEAD:main", "env X=1 git push origin main", "cd a && git push -d origin x",
        "git fetch origin dev; git push origin main", "git   push\torigin\tmain", "git 'push' origin main",
    ]

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        path = Path(cls.tmp.name) / "deny.json"
        path.write_text(json.dumps({"rules": dispatch_deny.builtin("dev")}), encoding="utf-8")
        cls.rules = deny_rules.load_rules(path)
        report = Path(cls.tmp.name) / "report.json"
        report.write_text(json.dumps({"rules": [{"id": "job-report-no-push", "tools": ["shell"], "match": dispatch_deny.REPORT_PUSH,
                                                 "message": "m"}]}), encoding="utf-8")
        cls.report = deny_rules.load_rules(report)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_a_read_only_git_a_fetch_and_a_worktree_add_under_a_push_named_folder_pass(self):
        for command in self.PASS:
            with self.subTest(command=command):
                self.assertNotIn("job-no-trunk-or-tag-push", ids(self.rules, command))
                self.assertEqual(ids(self.report, command), [])

    def test_a_push_of_the_trunk_a_tag_or_a_deletion_stays_refused(self):
        for command in self.REFUSED:
            for tool in ("Bash", "PowerShell"):
                with self.subTest(command=command, tool=tool):
                    self.assertIn("job-no-trunk-or-tag-push", ids(self.rules, command, tool))
                    self.assertIn("job-report-no-push", ids(self.report, command, tool))


class ScratchRestoreAndRemove(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name).resolve()
        cls.tree = (root / "dispatch-demo-0").as_posix()
        cls.parent = (root / ".scratch" / "dispatch-demo-0" / "parent").as_posix()
        cls.theirs = (root / ".scratch" / "dispatch-other-0" / "parent").as_posix()
        cls.other = (root / "elsewhere").as_posix()
        cls.plain = f"{cls.tree}/.scratch/a/b"
        cls.beside = (root / ".scratch" / "dispatch-demo-0" / "plain").as_posix()
        Path(cls.other).mkdir(parents=True)
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*git, "init", "-q", cls.tree], check=True, capture_output=True)
        for name in ("a.py", "tests/a.py", "tasks/x.py"):
            (Path(cls.tree) / name).parent.mkdir(exist_ok=True)
            (Path(cls.tree) / name).write_text("x\n", encoding="utf-8")
        subprocess.run([*git, "-C", cls.tree, "add", "-A"], check=True, capture_output=True)
        subprocess.run([*git, "-C", cls.tree, "commit", "-q", "-m", "m"], check=True, capture_output=True)
        for name in ("a.py", "tests/a.py", "tasks/x.py"):
            (Path(cls.tree) / name).write_text("changed\n", encoding="utf-8")
        for folder in (cls.parent, cls.theirs):
            subprocess.run([*git, "-C", cls.tree, "worktree", "add", "-q", "--detach", folder], check=True, capture_output=True)
        (Path(cls.theirs) / "a.py").write_text("their work\n", encoding="utf-8")
        Path(cls.plain).mkdir(parents=True)
        Path(cls.beside).mkdir(parents=True)
        cls.rules = rules_of(EXAMPLE_DENY)
        cls.llmorch = rules_of(PROFILES / "llmorch" / "dispatch-deny.json")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def restore_ids(self, command):
        return [i for i in ids(self.rules, command, cwd=self.tree) if i == "restore-by-checkout"]

    def test_a_restore_in_a_tree_under_the_scratch_folder_passes(self):
        for command in (f"git -C {self.parent} checkout c6c37b1 -- tests/test_x.py tests/test_y.py",
                        f"git -C {self.parent} restore --source=HEAD~1 -- tests/test_x.py", f"git -C {self.parent} restore tests/a.py",
                        f"cd {self.parent} && git checkout -q origin/dev -- tasks/", f"git -C {self.parent} reset --hard HEAD~1"):
            with self.subTest(command=command):
                self.assertEqual(self.restore_ids(command), [])

    def test_a_restore_anywhere_else_stays_refused(self):
        for command in (f"git -C {self.other} restore tests/a.py", f"git -C {self.tree} checkout -- a.py", "git restore tests/a.py",
                        f"git -C {self.parent}/../../elsewhere restore a.py", f"git -C {self.parent}/../../../dispatch-demo-0 restore a.py",
                        f"git -C {self.tree} checkout HEAD~1 -- tasks/", f"git -C {self.parent} stash drop",
                        f"git -C {self.plain} reset --hard", f"git -C {self.plain} clean -f", f"git -C {self.plain} switch -f main",
                        f"cd {self.plain} && git reset --hard", f"git -C {self.theirs} reset --hard",
                        f"git -C {self.beside} restore a.py", f"git -C {self.tree} reset --hard"):
            with self.subTest(command=command):
                self.assertNotEqual(self.restore_ids(command) + [i for i in ids(self.rules, command, cwd=self.tree) if i == "stash-drop"], [])

    def test_a_worktree_remove_under_the_scratch_folder_passes_alone_or_chained(self):
        for command in (f"git -C {self.tree} worktree remove --force {self.parent}", f"git -C . worktree remove --force {self.parent} && echo removed",
                        f"git -C {self.tree} worktree remove --force {self.parent}; git -C {self.tree} worktree list | head -3",
                        f"git -C {self.tree} worktree remove {self.parent} 2>&1 | tail -2"):
            with self.subTest(command=command):
                self.assertNotIn("job-no-branch-delete", ids(self.llmorch, command))

    def test_any_other_worktree_removal_stays_refused(self):
        for command in (f"git -C {self.tree} worktree remove --force {self.tree}", f"git -C . worktree remove --force {self.other}",
                        "git -C . worktree remove --force ../parent-check-tmp", f"git worktree remove --force {self.parent}/../../x",
                        f"git worktree remove --force {self.parent} {self.other}", f"git worktree remove --force {self.other} && echo {self.parent}",
                        f"git -C {self.tree} worktree prune", f"git branch -D {OWN}", "git worktree remove -f $P"):
            with self.subTest(command=command):
                self.assertIn("job-no-branch-delete", ids(self.llmorch, command))


class AdapterNames(unittest.TestCase):
    PASS = [
        'cd X:/trees/dispatch-app-0 && grep -rn "j2534://" app/qml/*.qml | head -20; ls app/tests tests | head -40',
        'grep -rnE "j2534://[^\\"\' ]*fake" app tests docs 2>/dev/null | head', 'grep -rln "dvi://" app core | head -20',
        "cat changelog.d/chore-recorder-seam.txt; grep -rn 'j2534://Fake' tests/qml | head", "head -c 4000 docs/adapters.md | grep -n elm327://",
        "git grep -n 'elm327://' -- docs", "git -C X:/w/dispatch-a-0 log --oneline -5 -S 'dvi://'", "rg -n 'j2534://' docs | cut -c1-200",
        "grep -rn --text --include='*.qml' --exclude-dir=build 'j2534://' app", "git log --pretty=oneline --no-ext-diff -S 'dvi://'",
        "git diff --output-indicator-new=+ --stat -S 'elm327://'",
    ]
    ABBREVIATED = ["git log --outp=F -S 'dvi://'", "git log --out=F -S 'dvi://'", "git -C X:/w/a-0 diff --ext-d -S 'j2534://'",
                   "git diff --ext -S 'j2534://'", "git show --textc HEAD:docs/a.md | grep elm327://", "git grep --open-f 'j2534://'",
                   "git grep --op 'j2534://'", "rg --pr ./run.sh 'dvi://' docs", "rg --host=./x 'dvi://' docs", "git log --o=F -S 'dvi://'"]
    SPLIT = ["git log --out\"\"put=F -S 'dvi://'", "git log --out\\put=F -S 'dvi://'", "git log -\"-output\"=F -S 'dvi://'",
             "git log --'outp'=F -S 'dvi://'", "git grep -n\"O\" 'dvi://'", "git grep \"-O\" 'dvi://'", "rg -\\-pre ./run 'dvi://'"]
    REFUSED = ["python tools/open.py j2534://dev", "havne-cli --uri elm327://COM3", "grep -n x f; python -c 'open(1)' j2534://", "echo j2534://x > f",
               "cat docs/a.md | python - elm327://", "grep -rn x . | tee j2534://out", "grep --pre ./run.sh dvi:// f", "git grep -O./run dvi://",
               "grep x $(python y.py dvi://)", "grep x `dvi://`", "cat a < j2534://b", "ls dvi://; rm -rf x", "python run.py dvi://Dev1"]

    @classmethod
    def setUpClass(cls):
        cls.rules = rules_of(PROFILES / "havne" / "dispatch-deny.json")

    def test_an_adapter_name_in_a_grep_or_a_docs_read_passes(self):
        for command in self.PASS:
            with self.subTest(command=command):
                self.assertNotIn("job-no-real-adapter", ids(self.rules, command))

    def test_opening_an_adapter_stays_refused(self):
        for command in self.REFUSED:
            with self.subTest(command=command):
                self.assertIn("job-no-real-adapter", ids(self.rules, command))

    def test_an_option_that_writes_or_runs_a_file_is_refused_in_every_abbreviation_git_takes(self):
        for name in ("output", "ext-diff", "textconv", "open-files-in-pager", "pre", "hostname-bin"):
            for size in range(1, len(name) + 1):
                if name[:size] == "text":
                    continue
                command = f"git log --{name[:size]}=F -S 'dvi://'"
                with self.subTest(command=command):
                    self.assertIn("job-no-real-adapter", ids(self.rules, command))
        for command in self.ABBREVIATED:
            with self.subTest(command=command):
                self.assertIn("job-no-real-adapter", ids(self.rules, command))

    def test_an_option_split_by_a_quote_or_a_backslash_is_refused(self):
        for command in self.SPLIT:
            with self.subTest(command=command):
                self.assertIn("job-no-real-adapter", ids(self.rules, command))


class OwnPullRequestBody(unittest.TestCase):
    CLEAN = "Adds a refusal for a push to the trunk.\n\n## Tests\n\n- A table of the spellings.\n\nDocs: none (test only)\n"
    NARRATED = "I added a refusal for a push to the trunk, and I think it is right.\n"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tree = Path(self.tmp.name) / "tree"
        (self.tree / ".github" / "workflows").mkdir(parents=True)
        (self.tree / ".github" / "workflows" / "pr-text.yml").write_text("name: PR text\n", encoding="utf-8")
        (self.tree / ".dispatch-body.md").write_text(self.CLEAN, encoding="utf-8")
        (self.tree / "bad.md").write_text(self.NARRATED, encoding="utf-8")
        cfg = make_config(Path(self.tmp.name), repo=self.tree)
        self.rules = deny_rules.load_rules(dispatch_deny.write(cfg, Path(self.tmp.name) / "deny.json", branch=OWN))

    def hit(self, command):
        return "job-pr-text-gate" in ids(self.rules, command, cwd=str(self.tree))

    def test_a_body_file_edit_of_the_own_pull_request_passes_when_the_text_rules_pass_the_file(self):
        for command in ("gh pr edit --body-file .dispatch-body.md 2>&1 | tail -3", "gh pr edit --body-file=.dispatch-body.md",
                        f"gh pr edit -F {(self.tree / '.dispatch-body.md').as_posix()} | head -n 5",
                        "gh pr edit --body-file .dispatch-body.md 2>&1 | tail -3 | head -2"):
            with self.subTest(command=command):
                self.assertFalse(self.hit(command))

    def test_a_number_passes_only_when_gh_says_it_is_the_branchs_pull_request(self):
        command = "gh pr edit 428 --body-file .dispatch-body.md"
        with mock.patch.object(pr_text_ok, "_own", return_value=True) as own:
            self.assertFalse(self.hit(command))
            own.assert_called_with("428", str(self.tree))
        with mock.patch.object(pr_text_ok, "_own", return_value=False):
            self.assertTrue(self.hit(command))

    def test_any_other_form_or_a_text_a_rule_hits_stays_refused(self):
        for command in ("gh pr edit --body-file bad.md", "gh pr edit --body-file missing.md", "gh pr edit --title t --body-file .dispatch-body.md",
                        "gh pr edit --body x", "gh pr edit --body-file .dispatch-body.md --add-label x", "gh pr create --body-file .dispatch-body.md",
                        "gh pr edit --body-file .dispatch-body.md; gh pr create --body-file bad.md", "gh pr edit 428 --body-file .dispatch-body.md",
                        "gh pr edit --body-file $F", "gh pr edit --body-file .dispatch-body.md --repo o/r", "gh pr edit --web",
                        "gh pr edit --body-file .dispatch-body.md; gh pr -R o/r edit --title x --body y",
                        "gh pr edit --body-file .dispatch-body.md; gh pr --repo o/r edit --title x --body y",
                        "gh pr edit --body-file .dispatch-body.md && gh pr -R=o/r create --title x --body y",
                        "gh pr edit --body-file .dispatch-body.md; git rev-parse HEAD",
                        "gh pr edit --body-file .dispatch-body.md | tee out.txt",
                        "gh pr edit --body-file .dispatch-body.md | tail -3 > out.txt",
                        "gh pr edit --body-file .dispatch-body.md > out.txt",
                        "cp bad.md .dispatch-body.md && gh pr edit --body-file .dispatch-body.md",
                        "cp bad.md .dispatch-body.md; gh pr edit --body-file .dispatch-body.md",
                        "cd ../other-tree && gh pr edit --body-file .dispatch-body.md",
                        "cd ../other-tree && gh pr edit --body-file /abs/clean.md"):
            with self.subTest(command=command):
                self.assertTrue(self.hit(command))

    def test_the_message_names_the_one_form_and_pr_create(self):
        message = next(r.message for r in self.rules if r.id == "job-pr-text-gate")
        self.assertIn("gh pr edit [N] --body-file", message)
        self.assertIn("agent_tools pr-create", message)

    def test_a_rule_file_takes_the_flag_only_as_true_or_false(self):
        bad = Path(self.tmp.name) / "bad.json"
        bad.write_text(json.dumps({"rules": [{"id": "x", "tools": ["shell"], "match": "x", "message": "m", "unless_pr_text": "yes"}]}),
                       encoding="utf-8")
        with self.assertRaises(deny_rules.DenyFileError):
            deny_rules.load_rules(bad)


class ClearStale(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.tree = self.root / "tree"
        self.target = self.root / "builds" / "tree-1"
        self.target.mkdir(parents=True)
        (self.target / "keep.txt").write_text("x", encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(self.tree)], check=True)
        self.lock = self.tree / ".git" / "index.lock"

    def link(self, name="build-win32"):
        path = self.tree / name
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(path), str(self.target)], capture_output=True, check=True)
        else:
            os.symlink(self.target, path, target_is_directory=True)
        return path

    def proc(self, name="git.exe", command="git status", pid=4242):
        return reap_table.Proc(pid, 1, name, command, None, 0.0)

    def test_the_link_goes_and_the_files_it_points_at_stay(self):
        path = self.link()
        text, ok = clear_stale.clear_link(str(self.tree), "build-win32")
        self.assertTrue(ok)
        self.assertFalse(os.path.lexists(path))
        self.assertEqual((self.target / "keep.txt").read_text(encoding="utf-8"), "x")
        self.assertIn("untouched", text)

    def test_a_real_folder_a_missing_link_and_a_name_with_a_path_are_left_alone(self):
        (self.tree / "build-win32").mkdir()
        (self.tree / "build-win32" / "a.o").write_text("x", encoding="utf-8")
        text, ok = clear_stale.clear_link(str(self.tree), "build-win32")
        self.assertFalse(ok)
        self.assertTrue((self.tree / "build-win32" / "a.o").is_file())
        self.assertEqual(clear_stale.clear_link(str(self.tree), "build-none"), ("build-none: no link here", True))
        for name in ("..", "../x", "src", "build/x", "build-win32/.."):
            with self.subTest(name=name):
                self.assertFalse(clear_stale.clear_link(str(self.tree), name)[1])
        self.assertTrue((self.tree / ".git").is_dir())

    def test_a_stale_lock_goes_when_no_git_process_holds_it(self):
        self.lock.write_text("", encoding="utf-8")
        old = time.time() - 600
        os.utime(self.lock, (old, old))
        text, ok = clear_stale.clear_lock(str(self.tree), str(self.tree / ".git"), [])
        self.assertTrue(ok)
        self.assertFalse(self.lock.exists())
        self.assertIn("stale lock removed", text)

    def test_a_lock_a_git_process_may_hold_stays(self):
        gitdir, tree = str(self.tree / ".git"), str(self.tree)
        cases = {"names the worktree": ([self.proc(command=f"git -C {tree} add -A")], 600),
                 "an unreadable command line": ([self.proc(command=None)], 600),
                 "a young lock beside another tree's git process": ([self.proc(command="git -C X:/other/tree status")], 5),
                 "no process table": (None, 600)}
        for label, (procs, age) in cases.items():
            self.lock.write_text("", encoding="utf-8")
            old = time.time() - age
            os.utime(self.lock, (old, old))
            with self.subTest(label):
                text, ok = clear_stale.clear_lock(tree, gitdir, procs)
                self.assertFalse(ok)
                self.assertTrue(self.lock.exists())
                self.assertIn("left in place", text)

    def test_an_old_lock_beside_a_git_process_that_names_no_other_repository_stays(self):
        gitdir, tree = str(self.tree / ".git"), str(self.tree)
        for command in ('git commit -q -m "fix(x): a slow pre-commit hook"', '"C:\\Program Files\\Git\\cmd\\git.exe" commit -q',
                        "git diff --cached --name-only", "git -C . status", "git -C sub log -1", "git -C X:/other/tree -C sub status",
                        f"git --git-dir={gitdir} status", "git --work-tree=../tree status"):
            self.lock.write_text("", encoding="utf-8")
            old = time.time() - 3600
            os.utime(self.lock, (old, old))
            with self.subTest(command=command):
                text, ok = clear_stale.clear_lock(tree, gitdir, [self.proc(command=command)])
                self.assertFalse(ok)
                self.assertTrue(self.lock.exists())
                self.assertIn("left in place", text)

    def test_an_old_lock_beside_another_trees_git_process_goes(self):
        for command in ("git -C X:/other/tree status", "git --git-dir=/c/other/.git --work-tree=/c/other status",
                        "git -C 'X:\\other tree' fetch origin dev", f"git -C {self.root.as_posix()}/main fetch"):
            self.lock.write_text("", encoding="utf-8")
            old = time.time() - 600
            os.utime(self.lock, (old, old))
            with self.subTest(command=command):
                text, ok = clear_stale.clear_lock(str(self.tree), str(self.tree / ".git"), [self.proc(command=command)])
                self.assertTrue(ok)
                self.assertFalse(self.lock.exists())

    def test_the_command_runs_both_steps_in_the_worktree_and_exits_by_the_result(self):
        self.link()
        self.lock.write_text("", encoding="utf-8")
        old = time.time() - 600
        os.utime(self.lock, (old, old))
        out = io.StringIO()
        self.assertEqual(clear_stale.run(str(self.tree), "build-win32", read=lambda: [], out=out), 0)
        self.assertIn("link removed", out.getvalue())
        self.assertIn("stale lock removed", out.getvalue())
        self.assertEqual(clear_stale.run(str(self.root / "builds"), "build-win32", read=lambda: []), 2)

    def test_a_job_clears_only_its_own_worktree(self):
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(self.tree)]
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "m"], check=True, capture_output=True)
        job, other = self.root / "dispatch-own-0", self.root / "dispatch-other-0"
        for tree in (job, other):
            subprocess.run([*git, "worktree", "add", "-q", "--detach", str(tree)], check=True, capture_output=True)
        (job / "sub").mkdir()
        old = time.time() - 600
        locks = {tree: self.tree / ".git" / "worktrees" / tree.name / "index.lock" for tree in (job, other)}
        locks[self.tree] = self.lock
        for lock in locks.values():
            lock.write_text("", encoding="utf-8")
            os.utime(lock, (old, old))
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"LLMORCH_JOB_DENY_FILE": "job-files/x-1/deny.json"}), \
                mock.patch.object(clear_stale.os, "getcwd", return_value=str(job)), mock.patch.object(clear_stale.sys, "stderr", err):
            for repo in (self.tree, other):
                with self.subTest(repo=repo.name):
                    self.assertEqual(clear_stale.run(str(repo), "build-win32", read=lambda: [], out=io.StringIO()), 2)
            self.assertEqual(clear_stale.run(str(job / "sub"), "build-win32", read=lambda: [], out=io.StringIO()), 0)
        self.assertTrue(locks[self.tree].exists())
        self.assertTrue(locks[other].exists())
        self.assertFalse(locks[job].exists())
        self.assertIn("clears only its own worktree", err.getvalue())
        with mock.patch.object(clear_stale.os, "getcwd", return_value=str(job)):
            self.assertEqual(clear_stale.run(str(other), "build-win32", read=lambda: [], out=io.StringIO()), 0)
        self.assertFalse(locks[other].exists())


class OneInstruction(unittest.TestCase):
    def test_the_brief_and_the_refusals_of_inline_python_and_sed_say_the_same_thing(self):
        brief = dispatch_job.prompt("Task: x")
        self.assertIn(scratch_run.RUN_FIX, brief)
        self.assertIn(scratch_run.EDIT_FIX, brief)
        self.assertNotIn("quote a heredoc", brief)
        for path in (PROFILES / "havne" / "coordination-deny.json", EXAMPLE_DENY):
            by_id = {r.id: r.message for r in rules_of(path)}
            with self.subTest(path=path.name):
                self.assertIn(scratch_run.RUN_FIX, by_id["script-in-shell-string"])
                self.assertIn(scratch_run.EDIT_FIX, by_id["sed-in-place"])
        self.assertIn(scratch_run.RUN_FIX, scratch_run.SCRATCH_NOTE)
        self.assertIn(scratch_run.EDIT_FIX, scratch_run.SCRATCH_NOTE)


class HookAnswersInTime(unittest.TestCase):
    """Seven of the 13 calls the deny hook refused on its 3-second limit, each read by an LLMOrc job's rules (`deny_rules.hits`,
    the rule read alone: the hook's start and imports are not timed here) in under half a second, so no rule is the slow part."""
    LOGGED = [
        "D=/x/mcp_records/pr_reviews; ls $D | wc -l; f=$(ls $D | head -1); echo \"$f\"",
        "grep -rn \"Follow-ups (these\\|claim\" tasks/*.py | grep -v \"^tasks/pr_release\" | head -40; grep -n \"^from\" tasks/pr_release.py",
        'git add -A tasks tests docs && git commit -q -m "feat(review): post a review claim inert" 2>&1 | tail -15; git log --oneline -2',
        "python -m unittest tests.test_hosted_check tests.test_pr_hosted tests.test_pr_release tests.test_profiles tests.test_redteam "
        "tests.test_redteam_fixtures tests.test_repair tests.test_tribunal_shadow 2>&1 | tail -4; python -m flake8 --max-line-length 130 "
        "llmorch/adjudication.py llmorch/local_reader.py llmorch/retrieval.py llmorch/profiles.py tests/test_local_reader.py 2>&1 | head",
        f"git -C {WT}/dispatch-wrapper-discard-forms-0 worktree add -q --detach {WT}/.scratch/dispatch-wrapper-discard-forms-0/parent HEAD~1",
        "head -c 5000 X:/a/designs/design-a.md; echo; echo ======; grep -n \"^#\" X:/a/design-a.md X:/a/design-b.md | cut -c1-200",
        "cd X:/trees/dispatch-pr-561-1 && bash scripts/configure_tree.sh build-win32 x86 -DHAVNE_BUILD_CORE_ONLY=ON 2>&1 | tail -15",
    ]

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cfg = make_config(Path(cls.tmp.name), deny_file=PROFILES / "llmorch" / "dispatch-deny.json")
        cls.rules = deny_rules.load_rules(dispatch_deny.write(cfg, Path(cls.tmp.name) / "deny.json", branch=OWN))
        cls.rules += rules_of(EXAMPLE_DENY)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_each_logged_call_is_read_in_well_under_the_limit(self):
        for command in self.LOGGED:
            for tool in ("Bash", "PowerShell"):
                with self.subTest(command=command[:60], tool=tool):
                    start = time.perf_counter()
                    deny_rules.hits(self.rules, {"tool_name": tool, "tool_input": {"command": command}, "cwd": str(REPO_ROOT)})
                    self.assertLess(time.perf_counter() - start, 0.5)


if __name__ == "__main__":
    unittest.main()
