"""A dispatcher job's settings file, MCP config and deny rules: what resolves, what refuses, and what each deny rule hits."""

import clean_env  # noqa: F401  # isort: skip
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from plugin.hooks import deny_rules  # noqa: E402
from tasks import (  # noqa: E402
    dispatch,
    dispatch_acts,
    dispatch_deny,
    dispatch_env,
    dispatch_hub,
    dispatch_job,
    dispatch_run,
    dispatch_sleep,
    dispatch_state,
    job_guard,
    pr_github,
)
from tests.dispatch_fakes import completed, make_config  # noqa: E402

HIT = [
    ("gh pr merge 7 --auto", "job-no-pr-merge-or-ready"),
    ("gh pr ready 7", "job-no-pr-merge-or-ready"),
    ("GH_TOKEN=x gh pr merge 7", "job-no-pr-merge-or-ready"),
    ("cd work && gh pr ready 7", "job-no-pr-merge-or-ready"),
    ("& gh.exe pr merge 7", "job-no-pr-merge-or-ready"),
    ("$env:GH_TOKEN='x'; gh --repo o/r pr ready 7", "job-no-pr-merge-or-ready"),
    ("gh api -X PUT repos/o/r/pulls/7/merge", "job-no-api-merge-or-ready"),
    ("env GH_TOKEN=x gh api repos/o/r/pulls/7 -f state=ready_for_review", "job-no-api-merge-or-ready"),
    ("gh api graphql -f query='mutation { markPullRequestReadyForReview }'", "job-no-graphql"),
    ("gh api graphql -f query='x'", "job-no-graphql"),
    ("git push origin main", "job-no-trunk-or-tag-push"),
    ("git push origin HEAD:main", "job-no-trunk-or-tag-push"),
    ("git push origin HEAD:refs/heads/main", "job-no-trunk-or-tag-push"),
    ("git push origin +master", "job-no-trunk-or-tag-push"),
    ("git -C work push --tags", "job-no-trunk-or-tag-push"),
    ("git push origin refs/tags/v1", "job-no-trunk-or-tag-push"),
    ("git push origin --delete dispatch/x", "job-no-trunk-or-tag-push"),
    ("git push origin :dispatch/x", "job-no-trunk-or-tag-push"),
    ("GIT_SSH=x git push origin main && echo done", "job-no-trunk-or-tag-push"),
    ("gh pr mer''ge 7", "job-no-pr-merge-or-ready"),
    ("git push --all origin", "job-no-trunk-or-tag-push"),
    ("git push --prune origin", "job-no-trunk-or-tag-push"),
    ("git tag v1.0", "job-no-tag"),
    ("& git.exe tag -a v1 -m x", "job-no-tag"),
    ("reg query HKCU\\Environment /v LLMORC_GH_TOKEN", "job-no-user-environment-read"),
    ("reg.exe export \"HKEY_CURRENT_USER\\Environment\" out.reg", "job-no-user-environment-read"),
    ("Get-ItemProperty -Path HKCU:\\Environment", "job-no-user-environment-read"),
    ("[Environment]::GetEnvironmentVariable('LLMORC_' + 'GH_TOKEN', 'User')", "job-no-user-environment-read"),
    ("echo $LLMORC_GH_TOKEN", "job-no-review-token-name"),
    ("env -u LLMORCH_JOB_DENY_FILE python scripts/run_tasks.py pr-watch", "job-no-review-token-name"),
    ("GH_TOKEN=x gh pr review 7 --approve", "job-no-pr-review"),
    ("gh api -X POST repos/o/r/pulls/7/reviews -f event=APPROVE", "job-no-api-reviews"),
    ("gh pr -R o/r review 5 --approve", "job-no-pr-review"),
    ("gh pr --repo=o/r review 5 --approve", "job-no-pr-review"),
    ("gh pr -R o/r ready 5", "job-no-pr-merge-or-ready"),
    ("gh pr --repo o/r merge 5 --auto", "job-no-pr-merge-or-ready"),
    ("gh pr -Ro/r merge 5 --auto", "job-no-pr-merge-or-ready"),
    ("gh api repos/o/r/pulls/7/reviews -f event=APPROVE", "job-no-api-reviews"),
    ("gh api repos/o/r/pulls/7/reviews --input body.json", "job-no-api-reviews"),
    ("gh api -X GET -X POST repos/o/r/pulls/7/reviews", "job-no-api-reviews"),
    ("gh api repos/o/r/pulls/7/$R -f event=APPROVE", "job-no-api-built-write"),
    ("gh api -X $M repos/o/r/pulls/7/re${V}s", "job-no-api-built-write"),
    ('curl -H "Authorization: token $(gh auth token)" https://api.github.com/repos/o/r/pulls/7/reviews',
     "job-no-user-token-request"),
    ("t=$(gh auth token); curl -d @b.json https://api.github.com/x", "job-no-user-token-request"),
    ("reg query HKCU /s", "job-no-registry-read"),
    ("reg export HKCU out.reg", "job-no-registry-read"),
    ("[Environment]::GetEnvironmentVariables(1)", "job-no-registry-read"),
    ("gp HKCU:\\Env*", "job-no-registry-read"),
    ("python -c \"__import__('winreg')\"", "job-no-registry-read"),
    ("env -i PATH=/usr/bin python -m tasks pr-watch --project demo", "job-no-cleared-environment"),
    ("env - python -m tasks pr-watch", "job-no-cleared-environment"),
    ("echo x >> ../state/own-actions.jsonl", "job-no-action-record-shell"),
    ("grep LLMORC_GH_TOKEN ~/.bashrc", "job-no-review-token-name"),
    ("printenv LLMORC_GH_TOKEN", "job-no-review-token-name"),
    ("grep -r LLMORC_GH_TOKEN /etc", "job-no-review-token-name"),
]
HIT_BASH = [
    ("gh pr \\\n merge 3", "job-no-pr-merge-or-ready"),
    ("git push origin \\\n HEAD:main", "job-no-trunk-or-tag-push"),
    ("gh pr mer\\ge 3", "job-no-pr-merge-or-ready"),
]
PASS = ["git push origin dispatch/x", "git push -u origin dispatch/main-fix", "git push", "git push origin dispatch/x; echo main",
        "gh pr view 7", "gh pr create --draft", "gh api repos/o/r/pulls/7/comments", "git tag -l", "git tag --list 'v*'",
        "git status", "python -m unittest discover -s tests", "gh pr view 7 --json reviewDecision",
        "gh api repos/o/r/pulls/7/reviews", "gh api -X GET repos/o/r/pulls/7/reviews --jq '.[].state'",
        "grep -rn LLMORC_GH_TOKEN tasks/", "rg LLMORC_GH_TOKEN", "gh pr -R o/r view 5", "gh api repos/$REPO/pulls/7",
        "env PYTHONUTF8=1 python -m unittest",
        "python X:/r/scripts/run_tasks.py ci-wait --project demo --branch dispatch/x --sha " + "a" * 40 + " --block"]


ROOT_DENY = Path(__file__).resolve().parent.parent / "profiles" / "havne" / "dispatch-deny.json"
FIND = [("find / -name coordination.md", True), ("find -L / -name a", True), ("cd x && find / -maxdepth 3 -name a", True), ("find /c -name a", True),
        ("find /mnt/c/ -name a", True), ("find C:/ -name a", True), ("find C:\\ -name a", True), ("find D: -name a", True),
        ("timeout 60 find / -name a | head", True), ("find . -name a", False), ("find src -name a", False),
        ("find /mnt/c/work/x -name a", False), ("find C:/trees/x -name a", False)]


class DenyRules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def rules(self, **kw):
        cfg = make_config(self.root, **kw)
        return cfg, deny_rules.load_rules(dispatch_deny.write(cfg, self.root / "deny.json"))

    def ids(self, rules, tool, command):
        return [r.id for r in deny_rules.hits(rules, {"tool_name": tool, "tool_input": {"command": command}})]

    def test_a_read_only_reader_s_read_glob_and_grep_outside_its_worktree_are_refused(self):
        tree = self.root / "tree"
        (tree / "src").mkdir(parents=True)
        cfg = make_config(self.root)
        reader = deny_rules.load_rules(dispatch_deny.write_read_only(self.root / "reader.json"))
        coding = deny_rules.load_rules(dispatch_deny.write(cfg, self.root / "coding.json"))
        coding_safety = deny_rules.load_rules(dispatch_deny.write(cfg, self.root / "safety.json", safety=True))
        outside = str(self.root / "elsewhere.txt")
        for tool, key in [("Read", "file_path"), ("Glob", "path"), ("Grep", "path")]:
            for path, refused in [(outside, True), ("../elsewhere.txt", True), (str(tree / ".." / "x"), True),
                                  (str(tree / "src" / "a.py"), False), ("src/a.py", False)]:
                call = {"tool_name": tool, "cwd": str(tree), "tool_input": {key: path}}
                with self.subTest(tool=tool, path=path):
                    self.assertEqual(bool(deny_rules.hits(reader, call)), refused)
                    self.assertEqual(deny_rules.hits(coding, call), [])
                    self.assertEqual(deny_rules.hits(coding_safety, call), [])
        for tool, inside in [("Glob", True), ("Grep", True), ("Read", False)]:
            with self.subTest(missing=tool):
                call = {"tool_name": tool, "cwd": str(tree), "tool_input": {}}
                self.assertEqual(not deny_rules.hits(reader, call), inside)

    def test_read_settings_hook_only_the_read_tools_and_name_the_one_rule_file(self):
        cfg = make_config(self.root)
        path = dispatch_env.read_settings(cfg, self.root / "run")
        data = json.loads(path.read_text(encoding="utf-8"))
        groups = data["hooks"]["PreToolUse"]
        self.assertEqual([g["matcher"] for g in groups], ["Read|Glob|Grep"])
        self.assertIn("deny_commands.py", groups[0]["hooks"][0]["command"])
        named = Path(next(iter(data["env"].values())))
        self.assertEqual([r.id for r in deny_rules.load_rules(named)], ["read-in-worktree"])

    def test_each_rule_hits_its_forms_in_bash_and_powershell(self):
        _, rules = self.rules()
        for command, rule, tools in [(c, r, ("Bash", "PowerShell")) for c, r in HIT] + [(c, r, ("Bash",)) for c, r in HIT_BASH]:
            for tool in tools:
                with self.subTest(command=command, tool=tool):
                    self.assertIn(rule, self.ids(rules, tool, command))

    def test_the_pre_push_verdict_store_is_named_by_no_command_and_no_file_path(self):
        _, rules = self.rules()
        store = "X:/trees/h/.git/precheck-verdicts"
        shell = [(f"echo pass > {store}/abc", True), (f"printf 'pass\\n' | tee {store}/abc", True),
                 ("echo pass > $(git rev-parse --git-common-dir)/Precheck-Verdicts/abc", True),
                 (f"Set-Content {store}\\abc pass", True), (f"cat {store}/abc", True), (f"rm -rf {store}", True),
                 ("cd .git; ls precheck-verdicts", True), ("git push -u origin HEAD", False),
                 ("python -m agent_tools precheck --pre-push", False), ("ls .git/hooks", False)]
        edit = [(f"{store}/abc", True), ("X:\\trees\\h\\.git\\precheck-verdicts\\abc", True),
                ("X:/trees/h/.git/PRECHECK-VERDICTS/abc", True), ("X:/trees/h/agent_tools/precheck.py", False),
                ("X:/trees/h/docs/usage.md", False)]
        for command, hit in shell:
            for tool in ("Bash", "PowerShell"):
                with self.subTest(command=command, tool=tool):
                    self.assertEqual("job-no-verdict-store" in self.ids(rules, tool, command), hit)
        for path, hit in edit:
            for tool in ("Edit", "Write", "MultiEdit"):
                with self.subTest(path=path, tool=tool):
                    found = [r.id for r in deny_rules.hits(rules, {"tool_name": tool, "tool_input": {"file_path": path}})]
                    self.assertEqual("job-no-verdict-store-edit" in found, hit)
                    self.assertNotIn("job-no-verdict-store", found)

    def test_a_job_never_names_the_projects_passed_records_folder_in_a_command_or_a_file_path(self):
        profile = self.root / "profile"
        profile.mkdir()
        (profile / "dispatch-deny.json").write_text('{"rules": []}', encoding="utf-8")
        (profile / "lanes.json").write_text(
            json.dumps({"precheck": {"passed_records": ["Testing/land/merged/{sha}"]}}), encoding="utf-8")
        _, rules = self.rules(deny_file=profile / "dispatch-deny.json")
        shell = [("touch Testing/land/merged/abc", True), ("echo x > Testing\\land\\merged\\abc", True),
                 ("ls testing/LAND/merged", True), ("git push -u origin HEAD", False), ("ls Testing/verify", False)]
        for command, hit in shell:
            with self.subTest(command=command):
                self.assertEqual("job-no-pass-records" in self.ids(rules, "Bash", command), hit)
        for path, hit in (("X:/trees/h/Testing/land/merged/abc", True), ("X:/trees/h/src/a.py", False)):
            found = [r.id for r in deny_rules.hits(rules, {"tool_name": "Write", "tool_input": {"file_path": path}})]
            self.assertEqual("job-no-pass-records-edit" in found, hit, path)
        _, bare = self.rules()
        self.assertNotIn("job-no-pass-records", self.ids(bare, "Bash", "touch Testing/land/merged/abc"))

    def test_a_job_never_sets_the_owners_precheck_skip_or_names_its_file_but_may_clear_it(self):
        _, rules = self.rules()
        state = "X:/trees/h/.git/precheck-owner-skip.json"
        shell = [("python -m agent_tools precheck --owner-skip 02:00 --why x", True),
                 ("python X:/tools/agent_tools precheck --project havne --owner-skip=2026-12-25T02:00", True),
                 ("python -m agent_tools precheck --OWNER-SKIP 02:00", True),
                 (f"echo '{{\"on\": true}}' > {state}", True), (f"Set-Content {state} x", True),
                 (f"cat {state}", True),
                 ("python -m agent_tools precheck --owner-skip-clear", False),
                 ("python -m agent_tools precheck --pre-push", False), ("git push -u origin HEAD", False)]
        for command, hit in shell:
            for tool in ("Bash", "PowerShell"):
                with self.subTest(command=command, tool=tool):
                    self.assertEqual("job-no-owner-skip" in self.ids(rules, tool, command), hit)
        for path, hit in ((state, True), ("X:\\trees\\h\\.git\\PRECHECK-OWNER-SKIP.json", True),
                          ("X:/trees/h/agent_tools/precheck_skip.py", False)):
            for tool in ("Edit", "Write", "MultiEdit"):
                with self.subTest(path=path, tool=tool):
                    found = [r.id for r in deny_rules.hits(rules, {"tool_name": tool, "tool_input": {"file_path": path}})]
                    self.assertEqual("job-no-owner-skip-edit" in found, hit)

    def test_a_job_never_runs_a_batch_verify_that_writes_passes(self):
        _, rules = self.rules()
        for command, hit in (("python -m agent_tools batch --project havne --apply", True),
                             ("python X:/tools/agent_tools batch --lanes --changed --apply", True),
                             ("python -m agent_tools batch --prs 1,2 --appl", True),
                             ("python -m agent_tools batch --a --prs 1,2", True),
                             ("python -m agent_tools batch --prs 1,2 \\\n  --apply", True),
                             ("A=--apply; python -m agent_tools batch --prs 1,2 $A", True),
                             ("python -m agent_tools batch --prs 1,2 '--app''ly'", True),
                             ("A=pply; python -m agent_tools batch --prs 1,2 --$A", True),
                             ("A=pply; python -m agent_tools batch --prs 1,2 \"--${A}\"", True),
                             ("A=-apply; python -m agent_tools batch --prs 1,2 -$A", True),
                             ("D=--; python -m agent_tools batch --prs 1,2 ${D}apply", True),
                             ("python -m agent_tools batch --prs 1,2 --`echo apply`", True),
                             ("python -m agent_tools batch --prs $PRS --project havne", False),
                             ("python -m agent_tools batch --project havne", False),
                             ("python -m agent_tools turn --apply-later", False)):
            for tool in ("Bash", "PowerShell"):
                with self.subTest(command=command, tool=tool):
                    self.assertEqual("job-no-batch-apply" in self.ids(rules, tool, command), hit)

    def test_the_havne_find_from_root_rule_hits_a_root_and_passes_a_path_below_it(self):
        cfg = make_config(self.root, deny_file=ROOT_DENY)
        rules = deny_rules.load_rules(dispatch_deny.write(cfg, self.root / "deny.json"))
        for command, hit in FIND:
            for tool in ("Bash", "PowerShell"):
                with self.subTest(command=command, tool=tool):
                    self.assertEqual("job-no-find-from-root" in self.ids(rules, tool, command), hit)
        message = next(r.message for r in rules if r.id == "job-no-find-from-root")
        self.assertIn("$HAVNE_STATE_DIR", message)

    def test_a_job_never_writes_the_dispatchers_action_record_by_shell_or_edit_tool(self):
        _, rules = self.rules()
        for tool, key, value in (("Write", "file_path", "X:/s/state/own-actions.jsonl"), ("Edit", "file_path", "X:\\s\\own-actions.jsonl"),
                                 ("Bash", "command", "printf x | tee -a state/own-actions.jsonl"),
                                 ("PowerShell", "command", "Add-Content X:/s/own-actions.jsonl x")):
            with self.subTest(tool=tool):
                found = [r.id for r in deny_rules.hits(rules, {"tool_name": tool, "tool_input": {key: value}})]
                self.assertTrue({"job-no-action-record-shell", "job-no-action-record-edit"} & set(found), found)

    def test_a_job_never_writes_its_runtime_snapshots_pinned_config_by_shell_or_edit_tool(self):
        _, rules = self.rules()
        tree = "X:/s/state/runtime/639248745275"
        shell = [(f"cp evil.json {tree}/.dispatch-profile/projects-file.json", True),
                 (f"cp -r profiles/demo {tree}\\.dispatch-profile\\demo", True),
                 (f"echo x > {tree}/.Dispatch-Profile/demo/lanes.json", True),
                 (f"cp evil.json {tree}/.dispatch-p*/projects-file.json", True),
                 (f"rm {tree}/.dispatch-runtime", True), (f"ls {tree}/.dispatch-profile", True),
                 ("grep -rn dispatch-profile tasks/", False), ("git grep -n '.dispatch-profile'", False),
                 (f"python {tree}/scripts/run_tasks.py ci-wait --project demo", False),
                 ("git add .dispatch-body.md", False)]
        for command, hit in shell:
            for tool in ("Bash", "PowerShell"):
                with self.subTest(command=command, tool=tool):
                    self.assertEqual("job-no-snapshot-config-shell" in self.ids(rules, tool, command), hit)
        for path, hit in ((f"{tree}/.dispatch-profile/projects-file.json", True),
                          ("X:\\s\\state\\runtime\\639248745275\\.dispatch-profile\\demo\\lanes.json", True),
                          (f"{tree}/.dispatch-runtime", True), ("X:/trees/h/tasks/profile_pin.py", False),
                          ("X:/trees/h/.dispatch-body.md", False)):
            for tool in ("Edit", "Write", "MultiEdit"):
                with self.subTest(path=path, tool=tool):
                    found = [r.id for r in deny_rules.hits(rules, {"tool_name": tool, "tool_input": {"file_path": path}})]
                    self.assertEqual("job-no-snapshot-config-edit" in found, hit)

    def test_ordinary_job_commands_pass(self):
        _, rules = self.rules()
        for command in PASS:
            with self.subTest(command=command):
                self.assertEqual(self.ids(rules, "Bash", command), [])

    def test_the_configured_trunk_is_named_in_the_push_rule(self):
        _, rules = self.rules(trunk="dev")
        self.assertIn("job-no-trunk-or-tag-push", self.ids(rules, "Bash", "git push origin dev"))
        self.assertEqual(self.ids(rules, "Bash", "git push origin dispatch/dev-x"), [])

    def test_a_push_to_a_branch_other_than_the_jobs_own_is_refused_naming_the_right_one(self):
        cfg = make_config(self.root, trunk="dev")
        rules = deny_rules.load_rules(dispatch_deny.write(cfg, self.root / "deny.json", branch="dispatch/r2-tools-a"))
        other = ["git push -q -u origin HEAD:refs/heads/dispatch/r2-tools-a-fix 2>&1 | tail -3",
                 "git -C X:/trees/r2 push origin HEAD:dispatch/r2-tools-a-fix", "git push -u origin dispatch/other",
                 "git push origin refs/heads/feature-x", "git push origin HEAD:fix/r2", 'git push origin "HEAD:dispatch/r2-tools-ab"',
                 "git push origin v9.9.9", "git push origin HEAD:v9.9.9", "git push -u origin HEAD v9",
                 "git push origin dispatch/r2-tools-a v9", "git push origin HEAD v9\ngit status",
                 "git push origin HEAD v9 2> err.txt"]
        own = ["git push -u origin HEAD", "git push", "git -C X:/trees/r2 push -u origin HEAD:refs/heads/dispatch/r2-tools-a",
               "git push origin dispatch/r2-tools-a", "git push origin HEAD:dispatch/r2-tools-a 2>&1 | tail -3",
               "git push https://github.com/o/r HEAD", "git -C X:/trees/r2 status", "git push origin +HEAD:dispatch/r2-tools-a",
               "git push --force-with-lease origin HEAD:refs/heads/dispatch/r2-tools-a",
               "git push -q origin HEAD:dispatch/r2-tools-a 2>&1", "git push origin HEAD\ngit status --short",
               "git push -u origin HEAD:refs/heads/dispatch/r2-tools-a\ngh pr view --json url",
               "git push -u origin HEAD 2> err.txt", "git push -u origin HEAD &> out.txt",
               "git push -u origin HEAD > out.txt 2>&1", "git stash push -m wip -- a.py", "git grep -n push -- tasks tests"]
        for command in other:
            for tool in ("Bash", "PowerShell"):
                with self.subTest(command=command, tool=tool):
                    self.assertIn("job-own-branch", self.ids(rules, tool, command))
        for command in own:
            with self.subTest(command=command):
                self.assertNotIn("job-own-branch", self.ids(rules, "Bash", command))
        message = next(r.message for r in rules if r.id == "job-own-branch")
        self.assertIn("HEAD:refs/heads/dispatch/r2-tools-a;", message)

    def test_a_report_job_or_one_with_no_branch_gets_no_own_branch_rule(self):
        cfg = make_config(self.root)
        self.assertNotIn("job-own-branch", {r["id"] for r in dispatch_deny.merged(cfg)["rules"]})
        self.assertNotIn("job-own-branch", {r["id"] for r in dispatch_deny.merged(cfg, report=True, branch="dispatch/x")["rules"]})

    def test_the_projects_job_rules_are_merged_and_a_clashing_id_is_refused(self):
        extra = self.root / "job-extra.json"
        extra.write_text(json.dumps({"rules": [{"id": "hw", "tools": ["shell"], "match": "j2534://", "message": "no hardware"}]}),
                         encoding="utf-8")
        cfg, rules = self.rules(deny_file=extra)
        self.assertIn("hw", self.ids(rules, "Bash", "run j2534://dev"))
        self.assertIn("job-no-tag", self.ids(rules, "Bash", "git tag x"))
        extra.write_text(json.dumps({"rules": [{"id": "job-no-tag", "tools": ["shell"], "match": "x", "message": "m"}]}),
                         encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            dispatch_deny.merged(cfg)
        self.assertIn("built-in", str(ctx.exception))


class JobFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.rec = dispatch_state.new_record("x", "task", "t", "sonnet", "low", False, None)

    def git(self, *a, **k):
        return completed(str(self.root / "hooks") if "--git-path" in a[0] else "")

    def test_build_writes_the_hooks_and_the_merged_deny_file(self):
        cfg = make_config(self.root)
        files = dispatch_env.build(cfg, self.rec, self.git)
        data = json.loads(files.settings.read_text(encoding="utf-8"))
        commands = [h["command"] for g in data["hooks"]["PreToolUse"] for h in g["hooks"]]
        self.assertTrue(any("job_hook.py" in c and "--project demo" in c and "--projects-file" in c and c.endswith(" pre") for c in commands))
        self.assertEqual(data["hooks"].get("SessionStart", [{}])[0]["hooks"][0]["command"].count("ci_inbox"), 0)
        self.assertEqual(files.mcp, None)
        rules = {r["id"]: r for r in json.loads(files.deny.read_text(encoding="utf-8"))["rules"]}
        self.assertIn("job-no-pr-merge-or-ready", rules)
        self.assertIn(self.rec["branch"], rules["job-own-branch"]["message"])

    def test_a_runner_and_its_client_get_the_projects_state_variable_unless_the_process_has_it(self):
        cfg = make_config(self.root, state_env=(("DEMO_STATE_DIR", "/state"),))
        for base, want in (({}, "/state"), ({"DEMO_STATE_DIR": ""}, "/state"), ({"DEMO_STATE_DIR": "/mine"}, "/mine")):
            with self.subTest(base=base):
                self.assertEqual(dispatch_env.process_env(cfg, base)["DEMO_STATE_DIR"], want)
        popen = mock.Mock(return_value=mock.Mock(pid=5))
        with mock.patch.dict("os.environ", {"DEMO_STATE_DIR": ""}):
            dispatch_run.spawn(cfg, self.rec, popen)
        self.assertEqual(popen.call_args.kwargs["env"]["DEMO_STATE_DIR"], "/state")

    def test_the_review_accounts_token_never_reaches_a_job_agent_or_a_detached_runner(self):
        cfg = make_config(self.root)
        self.assertNotIn(pr_github.TOKEN_VAR, dispatch_env.process_env(cfg, {pr_github.TOKEN_VAR: "tok", "KEEP": "1"}))
        popen = mock.Mock(return_value=mock.Mock(pid=5))
        with mock.patch.dict("os.environ", {pr_github.TOKEN_VAR: "tok"}):
            dispatch_run.spawn(cfg, self.rec, popen)
            agent_env = dispatch_job.env(cfg, "lane", dispatch_env.Files(self.root / "s.json", None, self.root / "d.json"))
        self.assertNotIn(pr_github.TOKEN_VAR, popen.call_args.kwargs["env"])
        self.assertNotIn(pr_github.TOKEN_VAR, agent_env)

    def test_a_set_review_token_never_reaches_the_env_of_a_pull_request_write_and_the_users_login_is_used(self):
        tokens = {pr_github.TOKEN_VAR: "review", "GH_TOKEN": "also", "GITHUB_TOKEN": "other", "KEEP": "1"}
        run = mock.Mock(return_value=completed("https://github.com/o/demo/pull/9"))
        with mock.patch.dict("os.environ", tokens), mock.patch("tasks.stop_writes.reason", return_value=None):
            hub = dispatch_hub.Hub("o/demo", run=run, acts=self.root / "state")
            writes = [lambda: hub.create("dispatch/x", "t", "body", "dev", ["a"]), lambda: hub.edit_body(9, "body"),
                      lambda: hub.edit_text(9, "t", "body"), lambda: hub.label(9, "a"), lambda: hub.close(9, "why"), lambda: hub.arm(9, "merge", "h" * 40),
                      lambda: hub.disarm(9)]
            for write in writes:
                write()
        self.assertEqual(run.call_count, len(writes) + 1)
        for call in run.call_args_list:
            self.assertEqual(call.args[0][0], "gh")
            self.assertEqual({k for k in call.kwargs["env"] if k in tokens}, {"KEEP"}, call.args[0])
        acts = dispatch_acts.read(self.root / "state")
        self.assertEqual([(a["pr"], a["action"]) for a in acts],
                         [(9, "create"), (9, "edit"), (9, "edit"), (9, "label"), (9, "close"), (9, "arm"), (9, "disarm")])
        self.assertEqual(acts[5]["head"], "h" * 40)

    def test_a_hub_with_no_state_folder_takes_no_write_and_an_arm_is_recorded_before_gh_runs(self):
        run = mock.Mock(return_value=completed(""))
        with mock.patch("tasks.stop_writes.reason", return_value=None):
            bare = dispatch_hub.Hub("o/demo", run=run)
            for write in (lambda: bare.arm(9), lambda: bare.disarm(9), lambda: bare.label(9, "a")):
                with self.assertRaisesRegex(dispatch_hub.HubError, "no dispatcher state folder"):
                    write()
            self.assertEqual(run.call_count, 0)
            failing = mock.Mock(return_value=completed("", 1, "boom"))
            hub = dispatch_hub.Hub("o/demo", run=failing, acts=self.root / "state")
            with self.assertRaises(dispatch_hub.HubError):
                hub.disarm(9)
        self.assertEqual([a["action"] for a in dispatch_acts.read(self.root / "state")], [])

    def test_an_arm_records_githubs_arm_time_read_back_and_a_failed_gh_is_voided_only_when_github_shows_no_arm(self):
        at = datetime.now(timezone.utc).strftime(dispatch_acts.STAMP)
        later = (datetime.now(timezone.utc) + timedelta(days=1)).strftime(dispatch_acts.STAMP)
        shown = {"armed": json.dumps({"autoMergeRequest": {"enabledAt": at}}), "none": json.dumps({"autoMergeRequest": None}),
                 "no time": json.dumps({"autoMergeRequest": {"enabledAt": None}}), "unread": None}
        for merged in (True, False):
            for name, answer in shown.items():
                with self.subTest(merged=merged, shown=name):
                    def run(args, merged=merged, answer=answer, **kw):
                        if "merge" in args:
                            return completed("") if merged else completed("", 1, "HTTP 502")
                        return completed("", 1, "down") if answer is None else completed(answer)
                    state = self.root / f"state-{merged}-{name}"
                    with mock.patch("tasks.stop_writes.reason", return_value=None):
                        hub = dispatch_hub.Hub("o/demo", run=run, acts=state)
                        if merged:
                            hub.arm(9, "merge", "h" * 40)
                        else:
                            with self.assertRaisesRegex(dispatch_hub.HubError, "HTTP 502"):
                                hub.arm(9, "merge", "h" * 40)
                    acts = dispatch_acts.read(state)
                    want = {"armed": ["arm", "confirm"], "none": ["arm"] if merged else ["arm", "void"]}.get(name, ["arm"])
                    self.assertEqual([a["action"] for a in acts], want)
                    self.assertTrue(all(a.get("ref") == acts[0]["id"] for a in acts[1:]))
                    if name == "armed":
                        self.assertEqual(acts[1]["at"], at)
                        self.assertEqual(dispatch_acts.who_armed(acts, 9, at), dispatch_acts.OURS)
                    else:
                        self.assertEqual(dispatch_acts.who_armed(acts, 9, later),
                                         dispatch_acts.UNKNOWN if want == ["arm"] else "")

    def test_a_stale_read_back_leaves_its_arm_unconfirmed_and_a_void_window_runs_from_the_void_line_too(self):
        def at(clock):
            return datetime.fromisoformat(f"2026-12-24T{clock}+00:00")

        def stamp(clock):
            return at(clock).strftime(dispatch_acts.STAMP)

        restamped = [("arm", "a", "10:00:00", None), ("confirm", "a", "10:00:00", "10:00:00"),
                     ("arm", "b", "10:20:00", None)]
        cases = {
            "b1 a disarm, then a re-arm read back at the first arm's time": (
                [*restamped[:2], ("disarm", "a", "10:10:00", None), restamped[2], ("confirm", "b", "10:20:00", "10:00:00")],
                "10:20:00", dispatch_acts.UNKNOWN),
            "b2 a re-arm GitHub restamps, read back at the old time": (
                [*restamped, ("confirm", "b", "10:20:00", "10:00:00")], "10:20:00", dispatch_acts.UNKNOWN),
            "b3 a first arm read back at an owner arm since gone": (
                [("arm", "a", "10:00:00", None), ("confirm", "a", "10:00:00", "09:30:00")], "10:00:00", dispatch_acts.UNKNOWN),
            "c1 an arm over a standing owner arm GitHub keeps": (
                [("arm", "a", "10:00:00", None), ("confirm", "a", "10:00:00", "09:50:00")], "09:50:00", dispatch_acts.UNKNOWN),
            "c2 a failed arm on a standing owner arm, read back armed": (
                [("arm", "a", "10:00:00", None), ("confirm", "a", "10:02:00", "09:50:00")], "09:50:00", dispatch_acts.UNKNOWN),
            "a read-back repeating an earlier arm's time across a disarm, within the window": (
                [*restamped[:2], ("disarm", "a", "10:01:00", None), ("arm", "b", "10:02:00", None),
                 ("confirm", "b", "10:02:00", "10:00:00")], "10:02:30", dispatch_acts.UNKNOWN),
            "d4 a void line after a 120 s timeout and a slow clock": (
                [("arm", "a", "10:00:00", None), ("void", "a", "10:02:00", None)], "10:05:01", dispatch_acts.UNKNOWN),
            "a void arm more than the window from both lines": (
                [("arm", "a", "10:00:00", None), ("void", "a", "10:02:00", None)], "10:07:01", ""),
            "a re-arm over a standing arm, read back fresh": (
                [*restamped, ("confirm", "b", "10:20:00", "10:20:00")], "10:20:00", dispatch_acts.OURS),
            "an owner arm after a confirmed arm and its disarm": (
                [*restamped[:2], ("disarm", "a", "10:10:00", None)], "12:00:00", ""),
            "b4 an arm time 1 s after a standing confirmed arm's": (restamped[:2], "10:00:01", dispatch_acts.UNKNOWN),
            "an arm time hours after a standing confirmed arm's": (restamped[:2], "16:00:00", dispatch_acts.UNKNOWN),
            "R1 a disarm inside the arm call after an owner arm, read back stale": (
                [("arm", "a", "10:00:02", None), ("disarm", "a", "10:00:02", None), ("confirm", "a", "10:00:02", "10:00:00")],
                "10:00:02", dispatch_acts.UNKNOWN),
            "R1 a disarm inside the arm call after a dispatcher arm, read back stale": (
                [*restamped[:2], ("arm", "b", "10:00:02", None), ("disarm", "b", "10:00:02", None),
                 ("confirm", "b", "10:00:02", "10:00:00")], "10:00:02", dispatch_acts.UNKNOWN),
            "R1 then a later disarm and an arm hours on: the stale read-back never confirmed b": (
                [*restamped[:2], ("arm", "b", "10:00:02", None), ("disarm", "b", "10:00:02", None),
                 ("confirm", "b", "10:00:02", "10:00:00"), ("disarm", "b", "10:00:30", None)], "12:00:00", dispatch_acts.UNKNOWN),
            "young: an arm three minutes after the record began": ([], "09:03:00", dispatch_acts.UNKNOWN),
            "c3 an owner arm 30 s after a confirmed arm's disarm": (
                [*restamped[:2], ("disarm", "a", "10:01:00", None)], "10:01:30", ""),
        }
        reasons = {"b4": "may still stand", "d4": "void dispatcher arm", "b1": "a live dispatcher arm has no confirmed arm time",
                   "c1": "a live dispatcher arm has no confirmed arm time", "yo": "the record is too young"}
        for number, (name, (lines, enabled, want)) in enumerate(cases.items()):
            with self.subTest(name):
                state = self.root / f"stale-{number}"
                dispatch_acts.record(state, 1, None, dispatch_acts.CREATE, now=at("09:00:00"))
                marks = {}
                for action, arm, clock, back in lines:
                    ref = None if action == "arm" else marks[arm]
                    mark = dispatch_acts.record(state, 9, "h", action, now=at(clock), ref=ref, at=back and stamp(back))
                    marks.setdefault(arm, mark)
                acts = dispatch_acts.read(state)
                self.assertEqual(dispatch_acts.who_armed(acts, 9, stamp(enabled)), want)
                why = dispatch_acts.why_unknown(acts, 9, stamp(enabled))
                self.assertEqual(bool(why), want == dispatch_acts.UNKNOWN)
                self.assertIn(reasons.get(name[:2], ""), why)

    def test_an_arm_or_disarm_whose_pull_request_lock_is_held_is_not_taken_and_says_so(self):
        run = mock.Mock(return_value=completed(""))
        state = self.root / "state"
        with mock.patch("tasks.stop_writes.reason", return_value=None), mock.patch.object(dispatch_acts, "ARM_LOCK_WAIT_S", 0.2):
            hub = dispatch_hub.Hub("o/demo", run=run, acts=state)
            with dispatch_acts.arm_lock(state, 9):
                for write in (lambda: hub.arm(9, "merge", "h"), lambda: hub.disarm(9)):
                    with self.assertRaisesRegex(dispatch_hub.HubError, "lock was not taken"):
                        write()
                hub.arm(8, "merge", "h")
        self.assertEqual([c.args[0][:4] for c in run.call_args_list], [["gh", "pr", "merge", "8"], ["gh", "pr", "view", "8"]])
        self.assertEqual([(a["pr"], a["action"]) for a in dispatch_acts.read(state)], [(8, "arm")])

    def test_a_gh_call_has_a_timeout_and_one_that_runs_out_is_a_hub_error(self):
        run = mock.Mock(side_effect=subprocess.TimeoutExpired(["gh"], dispatch_hub.GH_TIMEOUT_S))
        with self.assertRaisesRegex(dispatch_hub.HubError, "gave no answer"):
            dispatch_hub.Hub("o/demo", run=run).merge_sha(9)
        self.assertEqual(run.call_args.kwargs["timeout"], dispatch_hub.GH_TIMEOUT_S)

    def test_a_job_gets_no_review_token_under_any_name_and_the_dispatch_command_drops_it_from_its_own_env(self):
        cfg = make_config(self.root)
        base = {pr_github.TOKEN_VAR: "review", "GH_TOKEN": "review", "GITHUB_TOKEN": " review", "KEEP": "1"}
        self.assertEqual({k for k in dispatch_env.process_env(cfg, base) if k in base}, {"KEEP"})
        own = {"GH_TOKEN": "user", "GITHUB_TOKEN": "user2"}
        self.assertEqual({k: v for k, v in dispatch_env.process_env(cfg, {**own, pr_github.TOKEN_VAR: "review"}).items()
                          if k in own}, own)
        with mock.patch.dict("os.environ", base):
            dispatch_env.apply(cfg)
            self.assertEqual([k for k in base if k in os.environ], ["KEEP"])
        stored = {"GH_TOKEN": "review", "GITHUB_TOKEN": "user", "KEEP": "1"}
        self.assertEqual(set(dispatch_env.process_env(cfg, stored, stored=lambda: "review")) & set(stored),
                         {"GITHUB_TOKEN", "KEEP"})
        self.assertEqual(set(dispatch_env.process_env(cfg, stored, stored=lambda: "")) & set(stored), set(stored))

    def test_the_hub_starts_the_record_reads_a_missing_one_as_unknown_and_a_disarm_names_the_arm_it_ends(self):
        run = mock.Mock(return_value=completed(""))
        state = self.root / "state"
        with mock.patch("tasks.stop_writes.reason", return_value=None):
            hub = dispatch_hub.Hub("o/demo", run=run, acts=state)
            self.assertEqual((list(hub.own()), hub.own().since is not None), ([], True))
            hub.arm(9, "merge", "h" * 40)
            hub.disarm(9)
        arm, disarm = dispatch_acts.read(state)
        self.assertEqual((disarm["ref"], disarm["head"]), (arm["id"], "h" * 40))
        self.assertEqual(dispatch_acts.who_armed(dispatch_acts.read(state), 9), dispatch_acts.UNKNOWN)
        dispatch_acts.path(state).unlink()
        with self.assertRaisesRegex(dispatch_hub.HubError, "is missing"):
            hub.own()

    def test_an_append_waits_for_the_records_lock(self):
        state = self.root / "state"
        with dispatch_acts._locked(state):
            writer = threading.Thread(target=dispatch_acts.record, args=(state, 9, None, dispatch_acts.LABEL))
            writer.start()
            writer.join(0.5)
            self.assertFalse(dispatch_acts.path(state).exists())
        writer.join(5)
        self.assertEqual([a["action"] for a in dispatch_acts.read(state)], ["label"])

    def test_the_review_path_still_runs_gh_with_the_review_token(self):
        run = mock.Mock(return_value=mock.Mock(returncode=0, stdout=b"[]", stderr=b""))
        with mock.patch.dict("os.environ", {"GH_TOKEN": "user"}):
            pr_github.GitHub("o/demo", token="review", run=run).reviews(7)
        self.assertEqual(run.call_args.kwargs["env"]["GH_TOKEN"], "review")

    def test_on_windows_a_runner_and_its_prepare_get_programfiles_x86_under_the_name_git_bash_reads(self):
        cfg = make_config(self.root)
        base = {"PROGRAMFILES(X86)": "C:\\Program Files (x86)", "PROGRAMFILES": "C:\\Program Files", "WINDIR": "C:\\Windows",
                "PATH": "C:\\bin", "HAVNE_VS_DIR": "D:\\vs"}
        with mock.patch.object(dispatch_env, "WINDOWS", True):
            out = dispatch_env.process_env(cfg, base)
        self.assertEqual(out, {"ProgramFiles(x86)": "C:\\Program Files (x86)", "ProgramFiles": "C:\\Program Files",
                               "windir": "C:\\Windows", "PATH": "C:\\bin", "HAVNE_VS_DIR": "D:\\vs"})
        with mock.patch.object(dispatch_env, "WINDOWS", False):
            self.assertEqual(dispatch_env.process_env(cfg, base), base)

    def test_the_client_bash_timeout_is_a_ceiling_for_every_job_so_a_wait_in_the_build_line_is_not_cut_off(self):
        ceiling = str(dispatch_env.CLIENT_TOOL_CEILING_MIN * 60_000)
        self.assertGreater(dispatch_env.CLIENT_TOOL_CEILING_MIN, 8 * 60)
        self.assertEqual(ceiling, str(dispatch_sleep.TIMEOUT_MS))
        for budgets, want in [((("max_tool_min", 45.0),), ceiling), ((), ceiling)]:
            with self.subTest(budgets):
                files = dispatch_env.build(make_config(self.root, budgets=budgets), self.rec, self.git)
                env = json.loads(files.settings.read_text(encoding="utf-8")).get("env", {})
                self.assertEqual((env.get("BASH_MAX_TIMEOUT_MS"), env.get("BASH_DEFAULT_TIMEOUT_MS")), (want, want))
                self.assertEqual(env.get(job_guard.ENV), str(files.deny))

    def test_a_job_is_told_the_bases_its_pull_request_may_target_in_its_settings_and_its_client_env(self):
        cases = (("a plain job", {}, "dev"), ("a stacked job", {"base": "feat/earlier"}, "feat/earlier dev"),
                 ("a batch member", {"batch": "3", "base": "dispatch/batch-3"}, "dispatch/batch-3 dev"),
                 ("the first batch member", {"batch": "3"}, "dev dispatch/batch-3"))
        cfg = make_config(self.root, trunk="dev")
        for name, changes, want in cases:
            with self.subTest(name):
                rec = {**self.rec, **changes}
                files = dispatch_env.build(cfg, rec, self.git)
                settings = json.loads(files.settings.read_text(encoding="utf-8"))["env"]
                self.assertEqual(settings[job_guard.BASES_ENV], want)
                agent = dispatch_job.env(cfg, "lane", files, bases=dispatch_env.bases_value(cfg, rec))
                self.assertEqual(job_guard.own_bases(agent), want.split())

    def test_each_unresolved_source_refuses(self):
        cases = [("no coordination block", dict(coordinated=False), "no coordination block"),
                 ("no settings flag", dict(settings_flag=""), "settings_flag"),
                 ("a missing MCP config", dict(mcp_flag="--mcp-config"), "does not exist")]
        for label, kw, why in cases:
            with self.subTest(label), self.assertRaises(dispatch_env.EnvError) as ctx:
                dispatch_env.build(make_config(self.root, **kw), self.rec, self.git)
            self.assertIn(why, str(ctx.exception))
        with mock.patch.object(dispatch_env, "main_root", return_value=self.root), self.assertRaises(dispatch_env.EnvError) as ctx:
            dispatch_env.build(make_config(self.root), self.rec, self.git)
        self.assertIn("hook scripts", str(ctx.exception))
        self.assertFalse((self.root / "state" / "job-files").exists())

    def test_the_mcp_config_comes_from_the_project_main_checkout(self):
        repo = self.root / "repo"
        repo.mkdir()
        (repo / ".mcp.json").write_text("{}", encoding="utf-8")
        cfg = make_config(self.root, mcp_flag="--mcp-config")
        real_main = dispatch_env.main_root

        def main(path, run=None):
            return repo if Path(path) == cfg.repo else real_main(path, self.git)
        with mock.patch.object(dispatch_env, "main_root", main):
            self.assertEqual(dispatch_env.build(cfg, self.rec, self.git).mcp, repo / ".mcp.json")

    def test_fill_starts_nothing_when_the_job_files_do_not_resolve(self):
        said = []
        popen = mock.Mock()
        cfg = make_config(self.root, coordinated=False)
        with mock.patch("tasks.dispatch.lines_of", return_value=["- one [ready: sonnet low]"]), \
                mock.patch("tasks.stop_writes.reason", return_value=None):
            self.assertEqual(dispatch.fill(cfg, said.append, popen=popen, run=self.git, free=lambda: 64.0), 0)
        popen.assert_not_called()
        self.assertIn("fill starts nothing: project 'demo' has no coordination block", said[-1])


if __name__ == "__main__":
    unittest.main()
