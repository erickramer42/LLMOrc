"""The sanctioned paths that cut a dispatcher job's denied calls, and the denials-per-job line of dispatch status."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path

from plugin.hooks import deny_rules
from tasks import (
    dispatch_ci_note,
    dispatch_clone_precheck,
    dispatch_deny,
    dispatch_job,
    dispatch_run,
    dispatch_state,
    scratch_run,
)
from tests.coord_support import EXAMPLE_DENY
from tests.dispatch_fakes import make_config

REPO_ROOT = Path(__file__).resolve().parent.parent
PROFILE_DENY = REPO_ROOT / "profiles" / "llmorch" / "dispatch-deny.json"
TREE = "D:/wt/dispatch-demo-0"
SCRATCH = "D:/wt/.scratch/dispatch-demo-0"
RUNNER = "python D:/orc/runtime/0123456789ab/scripts/run_tasks.py"


class SanctionedCalls(unittest.TestCase):
    """What the brief's scratch line tells a job to run passes every rule of its merged deny file; the look-alikes stay denied."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cfg = make_config(Path(cls.tmp.name), deny_file=PROFILE_DENY)
        job = deny_rules.load_rules(dispatch_deny.write(cfg, Path(cls.tmp.name) / "deny.json", branch="dispatch/demo"))
        cls.rules = job + deny_rules.load_rules(EXAMPLE_DENY)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def ids(self, command, tool="Bash"):
        return [r.id for r in deny_rules.hits(self.rules, {"tool_name": tool, "tool_input": {"command": command}})]

    def test_the_scratch_script_runner_command_passes_where_a_heredoc_or_a_python_c_with_a_dollar_sign_does_not(self):
        self.assertEqual(self.ids(f"{RUNNER} scratch-run {SCRATCH}/check.py --flag 3"), [])
        self.assertIn("script-in-shell-string", self.ids("python - <<'EOF'\nprint('$x')\nEOF\ngrep -n x f"))
        self.assertIn("script-in-shell-string", self.ids('python -c "print(1)\\n$x"'))

    def test_a_python_with_no_script_and_nothing_feeding_its_stdin_is_denied(self):
        bare = "job-python-stdin-bare"
        for command, want in [
            ("python - 2>/dev/null; awk '{print $1}' f", [bare]),
            ("python - < /dev/null", [bare]),
            ("python3", [bare]),
            ("git status && python3.exe -u - x > out.txt", [bare]),
            ("cmd || D:/py/python -I", [bare]),
            ("cmd | python -", []),
            ("cmd |& python3 -", []),
            ("python - < script.py", []),
            ("python -V", []),
            ("python -m tasks dispatch status", []),
            ("python tool.py -", []),
            ("python - <<< 'print(1)'", ["script-in-shell-string"]),
            ("python - <<EOF\nprint(1)\nEOF", ["script-in-shell-string"]),
            ("cat a | X=1 python -u - 2>/dev/null", []),
        ]:
            with self.subTest(command):
                self.assertEqual(self.ids(command), want)

    def test_the_parent_check_worktree_is_added_and_removed_in_the_scratch_folder(self):
        self.assertEqual(self.ids(f"git -C {TREE} worktree add -q --detach {SCRATCH}/parent HEAD~1"), [])
        for remove in (f"git -C {TREE} worktree remove --force {SCRATCH}/parent", f"git worktree remove {SCRATCH}/parent",
                       f"git -C . worktree remove --force {SCRATCH}/parent"):
            with self.subTest(remove=remove):
                self.assertEqual(self.ids(remove), [])

    def test_a_worktree_removal_anywhere_else_or_chained_is_still_denied(self):
        for remove in (f"git -C {TREE} worktree remove --force {TREE}", "git worktree remove --force ../other",
                       f"git -C {TREE} worktree remove --force {SCRATCH}/../../dispatch-other-0",
                       f"git -C {TREE} worktree remove --force D:/wt/.scratch/a/b/c",
                       f"git -C {TREE} worktree remove --force {SCRATCH}/parent; git branch -D dispatch/other",
                       f"git -C {TREE} worktree remove --force {SCRATCH}/parent {TREE}",
                       f"git -C {TREE} worktree remove --force {TREE} && git worktree remove --force {SCRATCH}/parent",
                       f"W={SCRATCH}/parent; git -C {TREE} worktree remove --force $W", f"git -C {TREE} worktree prune",
                       f"git -C {TREE} branch -D dispatch/other"):
            with self.subTest(remove=remove):
                self.assertIn("job-no-branch-delete", self.ids(remove))

    def test_the_pull_request_opens_from_the_body_file_and_an_inline_body_is_denied(self):
        body = f"{TREE}/{dispatch_job.BODY_FILE}"
        self.assertEqual(self.ids(f'gh pr create --draft --base dev --head dispatch/demo --title "fix(x): y" --body-file {body}'), [])
        self.assertIn("pr-body-inline", self.ids('gh pr create --draft --base dev --head dispatch/demo --title "t" --body "text $5"'))


class PrTextGate(unittest.TestCase):
    """A project whose repository checks a pull request's text in CI has its jobs post that text through pr-create only."""

    CREATE = 'gh pr create --draft --base dev --title "fix(x): y" --body-file body.md'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def cfg(self, workflow=True):
        repo = self.root / "repo"
        if workflow:
            (repo / ".github" / "workflows").mkdir(parents=True)
            (repo / ".github" / "workflows" / "pr-text.yml").write_text("name: PR text\n", encoding="utf-8")
        else:
            repo.mkdir()
        return make_config(self.root, repo=repo)

    def ids(self, cfg, command, **kw):
        rules = deny_rules.load_rules(dispatch_deny.write(cfg, self.root / "deny.json", **kw))
        return [r.id for r in deny_rules.hits(rules, {"tool_name": "Bash", "tool_input": {"command": command}})]

    def test_a_create_or_an_edit_through_gh_is_denied_with_the_pr_create_fix(self):
        cfg = self.cfg()
        for command in (self.CREATE, "gh pr edit 7 --body-file body.md", "gh pr edit --title t", "gh -R o/r pr create --fill",
                        "cd x && gh pr create --body-file b", "GH_TOKEN=x gh.exe pr edit 7 --title t", "git log | xargs gh pr edit 7"):
            with self.subTest(command):
                self.assertIn("job-pr-text-gate", self.ids(cfg, command))
        message = next(r["message"] for r in dispatch_deny.merged(cfg)["rules"] if r["id"] == "job-pr-text-gate")
        self.assertIn("agent_tools pr-create", message)

    def test_pr_create_and_a_read_of_a_pull_request_pass(self):
        cfg = self.cfg()
        for command in ('python -m agent_tools pr-create --title "fix(x): y" --body-file b.md -- --draft --base dev',
                        "python -m agent_tools pr-create --edit 7 --title t --body-file b.md", "gh pr view 7", "gh pr checks 7",
                        'python /rt/agent_tools pr-create --repo /w --title "fix(x): deny gh pr create and gh pr edit" --body-file b',
                        'python -m agent_tools pr-create --edit --title "fix(x): stop a gh pr edit" --body-file b.md'):
            with self.subTest(command):
                self.assertNotIn("job-pr-text-gate", self.ids(cfg, command))

    def test_a_project_with_no_pr_text_workflow_sees_no_change(self):
        cfg = self.cfg(workflow=False)
        self.assertFalse(dispatch_deny.pr_text_gated(cfg))
        self.assertNotIn("job-pr-text-gate", [r["id"] for r in dispatch_deny.merged(cfg)["rules"]])
        self.assertNotIn("job-pr-text-gate", self.ids(cfg, self.CREATE))

    def test_a_job_whose_runner_opens_the_pull_request_has_its_own_create_rule_only(self):
        cfg = self.cfg()
        for kw in ({"safety": True}, {"batch": True}, {"report": True}):
            with self.subTest(kw):
                self.assertNotIn("job-pr-text-gate", [r["id"] for r in dispatch_deny.merged(cfg, **kw)["rules"]])

    def test_the_brief_names_pr_create_for_a_gated_project_and_gh_for_any_other(self):
        tree = self.root / "trees" / "job-0"
        tree.mkdir(parents=True)
        rec = {"safety": False, "kind": "task", "item": "x", "branch": "dispatch/x"}
        gated = dispatch_run.job_notes(self.cfg(), rec, tree)
        self.assertIn(f"python {scratch_run.REPO_ROOT.as_posix()}/agent_tools pr-create --repo {tree.as_posix()} --title", gated)
        self.assertNotIn("python -m agent_tools", gated)
        self.assertIn("gh pr create and gh pr edit are denied", gated)
        self.assertNotIn("gh pr create --body-file", gated)
        self.assertIn("gh pr create --body-file", dispatch_run.job_notes(make_config(self.root / "other"), rec, tree))


class Runner(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tree = Path(self.tmp.name).resolve() / "trees" / "job-0"
        self.tree.mkdir(parents=True)
        subprocess.run(["git", "-C", str(self.tree), "init", "-q"], check=True)
        (self.tree / "mine.py").write_text("VALUE = 7\n", encoding="utf-8")
        self.scratch = scratch_run.prepare(self.tree)

    def run_script(self, text, name="check.py", args=(), cwd=None, script=None):
        (self.scratch / name).write_text(text, encoding="utf-8")
        err = io.StringIO()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = scratch_run.command(script or str(self.scratch / name), list(args), cwd or self.tree, err=err)
        return code, err.getvalue()

    def test_the_scratch_folder_sits_beside_the_worktree_outside_the_repository(self):
        self.assertEqual(self.scratch, self.tree.parent / ".scratch" / "job-0")
        top = subprocess.run(["git", "-C", str(self.scratch), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
        self.assertNotEqual(top.returncode, 0)

    def test_prepare_empties_what_an_earlier_run_left(self):
        (self.scratch / "old.py").write_text("x = 1\n", encoding="utf-8")
        self.assertEqual(list(scratch_run.prepare(self.tree).iterdir()), [])

    def test_a_script_runs_with_the_worktree_as_its_directory_and_on_the_import_path(self):
        probe = self.tree.parent / "probe.txt"
        code, err = self.run_script("import os, sys\nfrom pathlib import Path\nimport mine\n"
                                    f"Path(r'{probe}').write_text(f'{{os.getcwd()}}|{{mine.VALUE}}|{{sys.argv[1:]}}')\n"
                                    "sys.exit(3)\n", args=["a", "--b"])
        self.assertEqual((code, err), (3, ""))
        cwd, value, argv = probe.read_text(encoding="utf-8").split("|")
        self.assertEqual((Path(cwd).resolve(), value, argv), (self.tree, "7", "['a', '--b']"))

    def test_a_script_outside_the_scratch_folder_or_not_python_is_refused(self):
        for script in (str(self.tree / "mine.py"), str(self.tree.parent / "other.py"), str(self.scratch / ".." / "mine.py"),
                       str(self.scratch / "note.txt"), str(self.scratch / "missing.py")):
            (self.scratch / "note.txt").write_text("x", encoding="utf-8")
            with self.subTest(script=script):
                code, err = self.run_script("x = 1\n", script=script)
                self.assertEqual(code, 2)
                self.assertIn("scratch-run: runs only a .py file in your scratch folder", err)

    def test_a_relative_script_path_reads_from_the_working_directory(self):
        code, err = self.run_script("raise SystemExit(0)\n", script="../.scratch/job-0/check.py")
        self.assertEqual((code, err), (0, ""))

    def test_a_working_directory_in_no_worktree_is_refused(self):
        code, err = self.run_script("x = 1\n", cwd=Path(self.tmp.name))
        self.assertEqual((code, err), (2, "scratch-run: run it from your worktree\n"))


class Brief(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tree = Path(self.tmp.name) / "trees" / "job-0"
        self.tree.mkdir(parents=True)

    def test_the_scratch_line_names_the_folder_the_runner_command_and_the_body_file(self):
        note = scratch_run.note(self.tree, root="X:/tools/runtime/abc")
        folder = (self.tree.parent / ".scratch" / "job-0").as_posix()
        self.assertTrue((self.tree.parent / ".scratch" / "job-0").is_dir())
        for part in (f"Your scratch folder is {folder}", f"python X:/tools/runtime/abc/scripts/run_tasks.py scratch-run {folder}/<name>.py",
                     f"git -C {self.tree.as_posix()} worktree add -q --detach {folder}/parent HEAD~1",
                     f"worktree remove --force {folder}/parent", "Read and Grep tools", "eval_harness, orchestrator",
                     f"--body-file {self.tree.as_posix()}/{dispatch_job.BODY_FILE}", "never an inline --body"):
            with self.subTest(part=part):
                self.assertIn(part, note)

    def test_a_job_whose_runner_opens_the_pull_request_is_not_told_to_open_one(self):
        note = scratch_run.note(self.tree, opens_pr=False)
        self.assertNotIn("gh pr create", note)
        self.assertIn("scratch-run", note)

    def test_the_job_notes_follow_the_ci_note_and_leave_a_sandbox_and_a_report_job_their_share(self):
        cfg, rec = make_config(Path(self.tmp.name)), {"safety": False, "kind": "task", "item": "x", "branch": "dispatch/x"}
        both = dispatch_run.job_notes(cfg, rec, self.tree)
        self.assertTrue(both.startswith(dispatch_ci_note.ci_note(cfg, rec)))
        self.assertIn("Your scratch folder is", both)
        self.assertIn("gh pr create --body-file", both)
        for changed in ({"safety": True}, {"batch": "b"}, {"kind": "fix"}):
            self.assertNotIn("gh pr create", dispatch_run.job_notes(cfg, {**rec, **changed}, self.tree))
        self.assertEqual(dispatch_run.job_notes(cfg, {**rec, "report": True}, self.tree), dispatch_ci_note.ci_note(cfg, {**rec, "report": True}))
        sandbox = dispatch_run.job_notes(cfg._replace(run_in="host"), rec, self.tree)
        self.assertEqual(sandbox, f"{dispatch_run.RELAY_NOTE}\n\n{dispatch_clone_precheck.note(cfg, self.tree)}")
        self.assertNotIn("ci-wait --project", sandbox)
        self.assertEqual(dispatch_run.job_notes(cfg._replace(run_in="host"), {**rec, "report": True}, self.tree), "")


class DenialLine(unittest.TestCase):
    def job(self, n, denied, ended=True):
        return {"item": f"i{n}", "started": f"2026-12-27T{n // 60:02d}:{n % 60:02d}:00-06:00", "denials": denied,
                "ended": "2026-12-27T23:00:00-06:00" if ended else None}

    def test_the_line_gives_the_rate_over_every_ended_job_and_over_the_last_twenty(self):
        records = [self.job(n, 3) for n in range(10)] + [self.job(10 + n, 0) for n in range(20)] + [self.job(40, 9, ended=False)]
        self.assertEqual(dispatch_state.denial_line(records),
                         "denials: 30 in 30 jobs, 1.00 per job; last 20: 0 in 20 jobs, 0.00 per job (under the 0.5 target)")

    def test_a_rate_at_or_over_the_target_says_over(self):
        records = [self.job(n, 1) for n in range(4)]
        self.assertEqual(dispatch_state.denial_line(records),
                         "denials: 4 in 4 jobs, 1.00 per job; last 4: 4 in 4 jobs, 1.00 per job (over the 0.5 target)")

    def test_no_ended_job_gives_no_line(self):
        self.assertEqual(dispatch_state.denial_line([self.job(1, 5, ended=False)]), "")
        self.assertEqual(dispatch_state.denial_line([]), "")


if __name__ == "__main__":
    unittest.main()
