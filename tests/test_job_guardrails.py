"""The job's refusals cut by what they teach and what they misread: the working form a refusal prints, the calls a rule reads wrongly (a grep naming a command, a read of the records, a sed -i on an untracked file, a body edit with reads around it, a redirect after a cd), the dangerous spelling of each still refused, and the job's hooks run as one process per event."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import ntpath
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from plugin import settings_hooks
from plugin.hooks import deny_rules, job_hints, job_hook, pr_text_ok, root_clutter
from tasks import dispatch_deny, scratch_run
from tests.coord_support import CoordCase
from tests.dispatch_fakes import make_config

REPO_ROOT = Path(__file__).resolve().parent.parent
PROFILES = REPO_ROOT / "profiles"
MAIN = "/".join(("", "home", "u", "Code" + "Projects", "LLMOrchestrator"))
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]


def rules_of(*names):
    return [r for path in names for r in deny_rules.load_rules(PROFILES / path)]


def ids(rules, command, cwd="", tool="Bash"):
    return [r.id for r in deny_rules.hits(rules, {"tool_name": tool, "tool_input": {"command": command}, "cwd": cwd})]


def tree_with(files, untracked=()):
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name).resolve() / "dispatch-demo-0"
    subprocess.run([*GIT, "init", "-q", str(root)], check=True, capture_output=True)
    for name in (*files, *untracked):
        (root / name).write_text("a b\n", encoding="utf-8")
    subprocess.run([*GIT, "-C", str(root), "add", *files], check=True, capture_output=True)
    subprocess.run([*GIT, "-C", str(root), "commit", "-q", "-m", "m"], check=True, capture_output=True)
    return tmp, root


class WorkingForm(unittest.TestCase):
    """The refusal of an inline script or a build outside verify-turn carries the form that passes."""

    def refusal(self, rules, command, cwd):
        data = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd}
        err = io.StringIO()
        with mock.patch.dict(os.environ, {deny_rules.JOB_ENV: "job-files/x-1/deny.json"}), contextlib.redirect_stderr(err):
            code = deny_rules.answer(deny_rules.hits(rules, data), "", data)
        self.assertEqual(code, 2)
        return err.getvalue()

    @classmethod
    def setUpClass(cls):
        cls.rules = rules_of("havne/coordination-deny.json")
        cls.tmp, cls.tree = tree_with(["a.py"])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_an_inline_script_is_told_where_to_write_it_and_how_to_run_it(self):
        scratch = (self.tree.parent / ".scratch" / self.tree.name).as_posix()
        job = deny_rules.load_rules(dispatch_deny.write(make_config(self.tree.parent), self.tree.parent / "job-deny.json"))
        for rules, command, rule in ((self.rules, "python -c \"import os; print(os.sep + '\\\\')\"", "script-in-shell-string"),
                                     (self.rules, "python - <<EOF\nprint(1)\nEOF", "script-in-shell-string"),
                                     (job, "python - < /dev/null", "job-python-stdin-bare")):
            with self.subTest(command=command):
                said = self.refusal(rules, command, str(self.tree))
                self.assertIn(f"{scratch}/<name>.py", said)
                self.assertIn(f"{REPO_ROOT.as_posix()}/scripts/run_tasks.py scratch-run {scratch}/<name>.py", said)
                self.assertIn(scratch_run.RUN_FIX, said)
                self.assertIn(f"(rule {rule})", said)

    def test_a_build_outside_verify_turn_is_told_the_command_that_passes(self):
        for command, want in (("ctest -R '^Frames[.]' --output-on-failure", "bash scripts/verify-turn.sh --tests-only -R '^Frames[.]'"),
                              ("cd build && ctest -j4", "bash scripts/verify-turn.sh --tests-only"),
                              ("ctest --tests-regex Frames", "bash scripts/verify-turn.sh --tests-only -R Frames"),
                              ("bash scripts/verify.sh --no-cross -R X", "bash scripts/verify-turn.sh --no-cross -R X"),
                              ("bash scripts/verify.sh -R X 2>&1 | tail -5", "bash scripts/verify-turn.sh -R X (verify.sh"),
                              ("bash scripts/verify.sh -R 'a>b' > log.txt", "bash scripts/verify-turn.sh -R 'a>b' (verify.sh")):
            with self.subTest(command=command):
                self.assertIn(want, self.refusal(self.rules, command, str(self.tree)))

    def test_outside_a_job_the_message_is_the_rules_own(self):
        data = {"tool_name": "Bash", "tool_input": {"command": "ctest -R X"}, "cwd": str(self.tree)}
        err = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=False), contextlib.redirect_stderr(err):
            os.environ.pop(deny_rules.JOB_ENV, None)
            deny_rules.answer(deny_rules.hits(self.rules, data), "", data)
        self.assertNotIn("verify-turn.sh --tests-only -R X", err.getvalue())
        self.assertIsNone(job_hints.hint("verify-and-ctest", data))

    def test_a_hint_that_cannot_be_made_leaves_the_refusal_as_it_was(self):
        with mock.patch.dict(os.environ, {deny_rules.JOB_ENV: "x"}), mock.patch.dict(job_hints.HINTS, {"sed-in-place": mock.Mock(side_effect=OSError)}):
            self.assertIsNone(job_hints.hint("sed-in-place", {}))

    def test_the_brief_and_the_hint_say_the_same_thing_about_a_script(self):
        self.assertIn(job_hints.RUN_FIX, scratch_run.SCRATCH_NOTE)


class ReadsARuleMisread(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp, cls.tree = tree_with(["a.py"], untracked=["body.md", "other.md"])
        (cls.tree / ".github" / "workflows").mkdir(parents=True)
        (cls.tree / ".github" / "workflows" / "pr-text.yml").write_text("name: PR text\n", encoding="utf-8")
        cls.rules = rules_of("havne/coordination-deny.json", "llmorch/dispatch-deny.json")
        cfg = make_config(Path(cls.tmp.name), repo=cls.tree)
        cls.gate = deny_rules.load_rules(dispatch_deny.write(cfg, Path(cls.tmp.name) / "deny.json", branch="dispatch/x"))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def hit(self, rule, command, rules=None, cwd=None):
        return rule in ids(rules or self.rules, command, str(cwd or self.tree))

    def test_a_pull_request_command_named_in_a_search_or_a_commit_message_passes_and_a_run_of_it_stays_refused(self):
        for command in ("grep -rn 'gh pr create' docs | head", "git commit -q -m 'docs: say gh pr create --body-file' && git push -u origin HEAD",
                        "cat docs/a.md | grep -c 'gh pr create'", "git log --oneline -S 'gh pr create' | head -3"):
            with self.subTest(command=command):
                self.assertFalse(self.hit("pr-body-inline", command))
        for command in ("gh pr create --title t --body \"$B\"", "sh -c 'gh pr create --title t --body x'", "echo 'gh pr create --body x' | sh",
                        "grep x f && gh pr create --body x", "cat <<EOF | sh\ngh pr create --body x\nEOF", "grep x $(gh pr create --body x)",
                        "git -c alias.p='!gh pr create --body x' p", "xargs -a f gh pr create --body x", "grep x f > out.txt; gh pr create --body y",
                        "git fetch --upload-pack=gh\\ pr\\ create\\ --body\\ x .", "git fetch --upload-pa=gh\\ pr\\ create\\ --body\\ x .",
                        "git push --receive-pack=gh\\ pr\\ create\\ --body\\ x origin HEAD",
                        "git push --exec=gh\\ pr\\ create\\ --body\\ x origin HEAD",
                        "GIT_PAGER='gh pr create --body x' git log", "env GIT_PAGER='gh pr create --body x' git log",
                        "GIT_PAGER=gh\\ pr\\ create\\ --body\\ x git log", "GIT_EXTERNAL_DIFF='gh pr create --body x'; git diff",
                        "export PAGER='gh pr create --body x'; git log"):
            with self.subTest(command=command):
                self.assertTrue(self.hit("pr-body-inline", command))

    def test_a_read_of_the_records_passes_and_git_against_the_main_checkout_stays_refused(self):
        records = f"{MAIN}/mcp_records/dispatch/llmorch"
        for command in (f"cd {records}/logs && ls | head -5", f"cd {MAIN}/coach_artifacts && ls | wc -l", f"cd {records} && grep -rn x jobs | head",
                        f"git -C {records}/runtime/abc123 log --oneline -3", f"git -C {MAIN}/mcp_records show HEAD:a.txt | head",
                        f"cd {MAIN}/mcp_records && git log -1 && ls",
                        f"cd {MAIN}/coach_artifacts && ls | sed -E 's/^(a|b)_([a-z]*)/\\1 \\2/' | sort | uniq -c; ls {MAIN}/scratch | head"):
            with self.subTest(command=command):
                self.assertFalse(self.hit("job-no-main-checkout-git", command))
        for command in (f"git -C {MAIN} checkout main", f"git -C {MAIN} log -1", f"cd {MAIN} && git checkout main",
                        f"cd {MAIN}/mcp_records && git checkout main", f"git -C {MAIN}/mcp_records push origin HEAD",
                        f"cd {MAIN} && python -m agent_tools precheck", f"cd {MAIN}/coach_artifacts && python x.py",
                        f"cd {MAIN}/mcp_records && ls > out.txt", f"cd {MAIN}/mcp_records && ls $(rm -rf x)", f"cd {MAIN}/mcp_records && git -c core.pager=x log",
                        f"git --git-dir={MAIN}/.git log", f"git -C {MAIN}/mcp_records log --output=/tmp/x", f"git -C {MAIN}/mcp_records diff --ext-d",
                        f"cd {MAIN}/mcp_records && git log; git -C {MAIN} status",
                        f"cd {MAIN}/mcp_records && sed -i 's/a/b/' x", f"cd {MAIN}/mcp_records && sed -E 's/a/b/w out' x",
                        f"cd {MAIN}/mcp_records && sort -o out x", f"cd {MAIN}/mcp_records && sort --output=out x",
                        f"cd {MAIN}/mcp_records && uniq in out", f"cd {MAIN}/mcp_records && sed -n '1e rm x' y",
                        f"cd {MAIN}/mcp_records && cd .. && git status", f"git -C {MAIN}/mcp_records/.. log -1",
                        f"cd {MAIN}/mcp_records/../ && git log -1", f"cd {MAIN}/mcp_records && git -C .. log -1",
                        f"git -C {MAIN}/mcp_records -C .. log -1", f"cd {MAIN}/mcp_records && cd sub && git log -1",
                        f"cd {MAIN}/mcp_records && git --work-tree=.. log -1", f"git -C {MAIN}/mcp_records --git-dir=../.git log -1",
                        f"cd {MAIN}/mcp_records && git --git-dir ../.git log -1", f"GIT_DIR=../.git git -C {MAIN}/mcp_records log -1"):
            with self.subTest(command=command):
                self.assertTrue(self.hit("job-no-main-checkout-git", command))

    def test_a_sed_in_place_on_a_file_git_does_not_track_passes_and_any_other_target_stays_refused(self):
        body = (self.tree / "body.md").as_posix()
        for command in ("sed -i 's/a/b/' body.md", f"sed -i 's/a/b/g' {body}", f"W={self.tree.as_posix()}; sed -i 's/a/b/' $W/body.md",
                        "sed -i '3d' other.md", "sed -i 's/a/b/' /dev/null", "sed -i 's/a/b/' body.md other.md"):
            with self.subTest(command=command):
                self.assertFalse(self.hit("sed-in-place", command))
        for command in ("sed -i 's/a/b/' a.py", "sed -i 's/a/b/' body.md a.py", "sed -i 's/a/b/' nothere.md", "sed -i 's/a/b/' *.md",
                        "sed -i 's/a/b/' $NOPE/body.md", "cd sub && sed -i 's/a/b/' body.md", "sed -i 's/a/b/e' body.md",
                        "sed -i 's/a/b/w x.txt' body.md", "sed -i -e 's/a/b/' body.md", "sed -i '1e rm -rf x' body.md", "sed -i 's/a/b/' ~/x",
                        "sed -i 's/a/b/' ../a.py", "sed --in-place 's/a/b/' a.py", "sed -ni 's/a/b/p' a.py", "sed -i 's/a/b/;s/c/d/' body.md",
                        "sh -c \"sed -i s/a/b/ a.py\"", "sed -i 's/a/b/' body.md; sed -i 's/a/b/' a.py"):
            with self.subTest(command=command):
                self.assertTrue(self.hit("sed-in-place", command))

    def test_a_sed_in_place_on_a_file_in_the_jobs_scratch_folder_passes_and_a_file_outside_any_repository_elsewhere_stays_refused(self):
        scratch = self.tree.parent / ".scratch" / self.tree.name
        scratch.mkdir(parents=True)
        elsewhere = self.tree.parent / "elsewhere"
        elsewhere.mkdir()
        for folder in (scratch, elsewhere):
            (folder / "note.txt").write_text("a b\n", encoding="utf-8")
        self.assertFalse(self.hit("sed-in-place", f"sed -i 's/a/b/' {scratch.as_posix()}/note.txt"))
        self.assertFalse(self.hit("sed-in-place", f"sed -i 's/a/b/g' {scratch.as_posix()}/note.txt {self.tree.as_posix()}/body.md"))
        self.assertTrue(self.hit("sed-in-place", f"sed -i 's/a/b/' {elsewhere.as_posix()}/note.txt"))
        self.assertTrue(self.hit("sed-in-place", f"sed -i 's/a/b/' {scratch.as_posix()}/nothere.txt"))
        self.assertTrue(self.hit("sed-in-place", f"sed -i 's/a/b/' {scratch.as_posix()}/../elsewhere/note.txt"))

    def test_a_body_edit_with_reads_around_it_passes_and_any_other_company_stays_refused(self):
        (self.tree / ".dispatch-body.md").write_text("Adds a refusal for a push to the trunk.\n\nDocs: none (test only)\n", encoding="utf-8")
        tree = self.tree.as_posix()
        with mock.patch.object(pr_text_ok, "_own", return_value=True), mock.patch.object(pr_text_ok, "_origin", return_value="o/r"):
            for command in ("gh pr edit --body-file .dispatch-body.md 2>&1 | tail -3; git -C . rev-parse HEAD",
                            f"cd {tree} && gh pr edit --body-file .dispatch-body.md 2>&1 | tail -3",
                            "gh pr edit 7 --repo o/r --body-file .dispatch-body.md 2>&1 | tail -2",
                            "gh pr edit 7 -R o/r --body-file .dispatch-body.md && gh pr view 7 --json body -q .body | grep -c 'a|b\\)'",
                            "gh pr edit --body-file .dispatch-body.md && git push -u origin HEAD 2>&1 | tail -3",
                            f"gh pr edit --body-file .dispatch-body.md; python {job_hints.ROOT}/scripts/run_tasks.py ci-wait --project p --block"):
                with self.subTest(command=command):
                    self.assertTrue(pr_text_ok.passes(command, tree), command)
            for command in ("gh pr edit --body-file .dispatch-body.md; git checkout main", "gh pr edit --body-file .dispatch-body.md; python x.py",
                            "gh pr edit --body-file .dispatch-body.md; rm -rf x", "gh pr edit --body-file .dispatch-body.md; gh pr create --body x",
                            "gh pr edit --body-file .dispatch-body.md; gh pr view 7 --web", "gh pr edit --body-file .dispatch-body.md; git -c core.pager=x log",
                            "gh pr edit --body-file .dispatch-body.md; python other.py ci-wait", "gh pr edit --body-file .dispatch-body.md; echo $(rm x)",
                            "gh pr edit --body-file .dispatch-body.md; git log --output=x", "gh pr edit --body-file .dispatch-body.md; cat x > y",
                            "gh pr edit --repo p/q --body-file .dispatch-body.md", "gh pr edit 7 --repo p/q --body-file .dispatch-body.md",
                            f"cd {tree}/.. && gh pr edit --body-file .dispatch-body.md", "cd sub && gh pr edit --body-file .dispatch-body.md",
                            "git add -A; gh pr edit --body-file .dispatch-body.md", "gh pr edit --body-file .dispatch-body.md 'a",
                            "gh pr edit --body-file .dispatch-body.md & gh pr create --body x", "gh pr edit --body-file .dispatch-body.md\\; rm x",
                            "gh pr edit --body-file .dispatch-body.md; git commit -m x", "gh pr edit --body-file .dispatch-body.md && git add -A"):
                with self.subTest(command=command):
                    self.assertFalse(pr_text_ok.passes(command, tree), command)

    def test_a_body_edit_after_a_cd_to_the_top_reads_the_body_branch_and_origin_from_the_top(self):
        tmp, top = tree_with(["a.py"])
        self.addCleanup(tmp.cleanup)
        (top / "sub").mkdir()
        sub = (top / "sub").as_posix()
        at_top = lambda folder: os.path.normcase(os.path.realpath(folder)) == os.path.normcase(str(top))  # noqa: E731
        text = "Adds a refusal for a push to the trunk.\n\nDocs: none (test only)\n"
        commands = [f"cd {top.as_posix()} && gh pr edit {rest}--body-file .dispatch-body.md" for rest in ("", "7 --repo o/r ")]
        with mock.patch.object(pr_text_ok, "_own", side_effect=lambda number, folder: at_top(folder)), \
                mock.patch.object(pr_text_ok, "_origin", side_effect=lambda folder: "o/r" if at_top(folder) else ""):
            for holder, want in ((top / "sub", False), (top, True)):
                for stale in (top, top / "sub"):
                    (stale / ".dispatch-body.md").unlink(missing_ok=True)
                (holder / ".dispatch-body.md").write_text(text, encoding="utf-8")
                for command in commands:
                    with self.subTest(body=holder.name, command=command):
                        self.assertEqual(pr_text_ok.passes(command, sub), want)

    def test_the_job_gate_clears_a_grep_naming_the_edit_and_still_refuses_the_edit_it_cannot_pass(self):
        self.assertFalse(self.hit("job-pr-text-gate", "grep -rn 'gh pr edit' docs | head -3", self.gate))
        self.assertTrue(self.hit("job-pr-text-gate", "gh pr edit --body x", self.gate))
        self.assertTrue(self.hit("job-pr-text-gate", "gh pr edit --body-file missing.md", self.gate))


class RootClutterAfterACd(CoordCase):
    def test_a_redirect_is_read_from_the_folder_a_cd_names(self):
        tmp, tree = tree_with(["a.py"])
        self.addCleanup(tmp.cleanup)
        scratch = tree.parent / ".scratch" / tree.name
        scratch.mkdir(parents=True)
        (tree / "sub").mkdir()
        self.configure(coordination={"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "scratch_dir": ".scratch"})
        for command in (f"cd {scratch.as_posix()} && printf x > body.md", f"cd {tree.as_posix()}/sub && printf x > notes.md",
                        f"printf x > {scratch.as_posix()}/body.md", "cd sub && cat a > log.txt", "printf x > sub/notes.md",
                        f"(cd {scratch.as_posix()} && printf x > body.md)"):
            with self.subTest(command=command):
                self.assertEqual(self.run_clutter(command, tree)[0], 0)
        for command in ("printf x > notes.md", f"cd {tree.as_posix()} && printf x > notes.md", "cd sub && cd .. && printf x > draft.txt",
                        "cd sub; cd ..; printf x > scratch.log", f"cd {scratch.as_posix()}; cd {tree.as_posix()} && printf x > tmp.out",
                        f"(cd {scratch.as_posix()} && true); printf x > notes.md", f"x=$(cd {scratch.as_posix()}; pwd); printf x > notes.md",
                        f"cd {scratch.as_posix()} && cd - && printf x > notes.md", "cd nothere; printf x > notes.md"):
            with self.subTest(command=command):
                self.assertEqual(self.run_clutter(command, tree)[0], 2)
        self.assertEqual(self.run_clutter("cd $W && printf x > notes.md", tree)[0], 0)

    def test_on_windows_a_shell_path_of_a_drive_is_read_as_that_drive_and_a_folder_it_cannot_place_leaves_the_base(self):
        base, job = "X:\\trees\\wt", "X:\\trees\\wt\\job"
        with mock.patch.object(root_clutter.sys, "platform", "win32"), mock.patch.object(root_clutter.os, "path", ntpath), \
                mock.patch.object(ntpath, "isdir", lambda path: path.lower() in (base.lower(), job.lower())):
            self.assertEqual(root_clutter.entered(base, "/x/trees/wt/job"), job)
            self.assertEqual(root_clutter.entered(base, "/X/trees/wt/job"), job)
            self.assertEqual(root_clutter.entered(base, "X:/trees/wt/job"), job)
            self.assertEqual(root_clutter.entered(base, "job"), job)
            self.assertEqual(root_clutter.entered(base, "/tmp/nowhere"), base)
        with mock.patch.object(root_clutter.sys, "platform", "linux"), tempfile.TemporaryDirectory() as there:
            self.assertEqual(root_clutter.entered("/a", there), os.path.abspath(there))
            self.assertEqual(root_clutter.entered("/a", os.path.join(there, "nothere")), "/a")

    def run_clutter(self, command, cwd):
        out, err = io.StringIO(), io.StringIO()
        data = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)}
        with mock.patch("sys.stdin", io.StringIO(json.dumps(data))), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            return root_clutter.main(self.argv()), err.getvalue()


def starts(hooks, event, tool):
    """The processes the client starts for a call of tool at the event: each hook whose matcher takes the tool."""
    return [h.script for h in hooks if h.event == event and (h.matcher is None or re.fullmatch(h.matcher, tool))]


class OneProcessPerEvent(CoordCase):
    ARGS = "--project demo --projects-file p.json"

    def test_a_job_starts_one_process_before_and_one_after_a_call_no_lane_gate_and_the_message_shape_on_a_message(self):
        old = settings_hooks.wanted("/r", self.ARGS, True, False)
        new = settings_hooks.job_wanted("/r", self.ARGS)
        counts = {tool: (len(starts(old, "PreToolUse", tool)), len(starts(old, "PostToolUse", tool)),
                         len(starts(new, "PreToolUse", tool)), len(starts(new, "PostToolUse", tool))) for tool in ("Bash", "Write", "Edit")}
        self.assertEqual(counts, {"Bash": (5, 2, 1, 1), "Write": (4, 2, 1, 1), "Edit": (3, 2, 1, 1)})
        for tool in ("SendMessage", "Agent", "Task"):
            self.assertEqual(starts(new, "PreToolUse", tool), ["message_shape"], tool)
        for gone in ("start_gate", "clear_gate", "model_gate"):
            self.assertNotIn(gone, [h.script for h in new])
        self.assertEqual(starts(new, "UserPromptSubmit", ""), [])

    def test_the_web_tools_reach_the_one_pre_process_under_the_web_guard(self):
        new = settings_hooks.job_wanted("/r", self.ARGS, matcher=settings_hooks.EDITS + "|WebSearch|WebFetch")
        self.assertEqual(starts(new, "PreToolUse", "WebFetch"), ["job_hook"])

    def test_settings_merge_and_remove_the_job_hook_as_one_of_ours(self):
        data, report = settings_hooks.merge({}, settings_hooks.job_wanted("/r", self.ARGS))
        self.assertEqual({r["state"] for r in report}, {"added"})
        gone, removed = settings_hooks.remove(data)
        self.assertEqual(gone, {})
        self.assertIn("job_hook", {r["hook"] for r in removed})

    def call(self, command, tool="Bash", cwd=None, rules=True):
        """The job_hook process's (exit code, stdout, stderr) on one call under the project's deny file."""
        deny = self.tmp / "deny.json"
        deny.write_text(json.dumps({"rules": [{"id": "no-rm", "tools": ["shell"], "match": r"\brm\b", "message": "no rm"}]}), encoding="utf-8")
        self.configure(coordination={"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "deny_file": str(deny)})
        data = {"tool_name": tool, "tool_input": {"command": command}, "cwd": str(cwd or self.tmp), "session_id": "s1"}
        done = subprocess.run([sys.executable, "-I", str(REPO_ROOT / "plugin" / "hooks" / "job_hook.py"), *self.argv(), "pre"],
                              input=json.dumps(data), capture_output=True, text=True, cwd=self.tmp, timeout=60,
                              env={**{k: v for k, v in os.environ.items() if k != deny_rules.JOB_ENV}, "HOME": str(self.tmp),
                                   "USERPROFILE": str(self.tmp)})
        return done.returncode, done.stdout, done.stderr

    def test_the_one_process_refuses_what_a_rule_refuses_and_passes_a_read(self):
        code, _, err = self.call("rm -rf x")
        self.assertEqual((code, "no rm" in err), (2, True))
        self.assertEqual(self.call("ls")[0], 0)

    def test_the_root_clutter_refusal_and_the_deny_refusal_come_in_one_answer(self):
        tmp, tree = tree_with(["a.py"])
        self.addCleanup(tmp.cleanup)
        code, _, err = self.call("rm x; printf x > notes.md", cwd=tree)
        self.assertEqual(code, 2)
        self.assertIn("no rm", err)
        self.assertIn("notes.md would be a new untracked file", err)

    def test_a_rule_that_crashes_refuses_the_call_and_a_hint_that_crashes_does_not(self):
        raw = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git push origin HEAD"}})
        err = io.StringIO()
        parts = [job_hook.Part("deny_commands", None), job_hook.Part("where_hint", ("Bash",), advises=True)]
        results = [job_hook.Result(-1, "", "RuntimeError: boom"), job_hook.Result(0, "", "")]
        with contextlib.redirect_stderr(err):
            self.assertEqual(job_hook.merge("PreToolUse", parts, results, raw), 2)
        self.assertIn("the deny_commands hook failed (RuntimeError: boom)", err.getvalue())
        err = io.StringIO()
        results = [job_hook.Result(0, "", ""), job_hook.Result(-1, "", "RuntimeError: boom")]
        with contextlib.redirect_stderr(err):
            self.assertEqual(job_hook.merge("PreToolUse", parts, results, raw), 1)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(job_hook.merge("PostToolUse", parts, [job_hook.Result(-1, "", "x"), job_hook.Result(0, "", "")], raw), 1)

    def test_a_refusal_with_no_words_still_refuses_and_names_its_hook(self):
        parts = [job_hook.Part("deny_commands", None), job_hook.Part("root_clutter", ("Bash",))]
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(job_hook.merge("PreToolUse", parts, [job_hook.Result(0, "", ""), job_hook.Result(2, "", " \n")], "{}"), 2)
        self.assertEqual(err.getvalue().strip(), "denied by the root_clutter hook")

    def test_a_crash_lets_a_plain_read_through_so_the_hook_can_be_looked_at(self):
        parts = [job_hook.Part("deny_commands", None)]
        for command, want in (("git status", 1), ("cat plugin/hooks/job_hook.py", 1), ("git push origin HEAD", 2), ("ls; rm x", 2)):
            raw = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
            with self.subTest(command=command), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(job_hook.merge("PreToolUse", parts, [job_hook.Result(-1, "", "boom")], raw), want)

    def test_the_notes_of_the_hooks_join_into_one(self):
        said = []
        note = lambda text: json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": text}})  # noqa: E731
        parts = [job_hook.Part("deny_commands", None), job_hook.Part("where_hint", None, advises=True)]
        results = [job_hook.Result(0, note("one") + "\n", ""), job_hook.Result(0, note("two") + "\n", "")]
        self.assertEqual(job_hook.merge("PreToolUse", parts, results, "{}", said.append), 0)
        self.assertEqual(json.loads(said[0])["hookSpecificOutput"]["additionalContext"], "one\ntwo")

    def test_a_call_names_the_event_or_is_refused(self):
        with mock.patch("sys.stdin", io.StringIO("{}")), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(job_hook.main(["--project", "demo"]), 2)


if __name__ == "__main__":
    unittest.main()
