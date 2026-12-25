import clean_env  # noqa: F401  # isort: skip
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from plugin.hooks import deny_rules, dispatch_live
from tests.coord_support import CoordCase, run_hook

HAVNE_DENY = Path(__file__).resolve().parent.parent / "profiles" / "havne" / "coordination-deny.json"
DISPATCH = {"client": "agent", "settings_flag": "--settings", "worktree_root": "trees"}


class LivePushTests(CoordCase):

    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("LLMORCH_JOB_DENY_FILE", None)
        self.jobs = self.tmp / "dispatch-state" / "jobs"
        self.jobs.mkdir(parents=True)

    def project(self, dispatch="default"):
        block = {**DISPATCH, "state_dir": str(self.tmp / "dispatch-state")} if dispatch == "default" else dispatch
        extra = {} if block is None else {"dispatch": block}
        self.configure({"lane_prefix": "lane", "coordinator": "lane1", "state_dir": "state", "deny_file": str(HAVNE_DENY)},
                       github="o/r", **extra)

    def job(self, item="fix-a", state="running", rnd=0, **fields):
        rec = {"item": item, "round": rnd, "state": state, "branch": f"dispatch/{item}", "runner_pid": os.getpid(), "runner_start": None,
               **fields}
        (self.jobs / f"{item}-{rnd}.json").write_text(json.dumps(rec), encoding="utf-8")

    def push(self, command):
        code, _, err = run_hook(deny_rules, self.argv(), {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(self.tmp)})
        return code, err

    def test_a_push_to_a_branch_is_refused_only_while_a_job_is_live_on_it(self):
        self.project()
        self.job()
        self.job("done-b", state="stopped")
        self.job("other-c", state="running", runner_pid=0)
        for command, refused in [
            ("git push origin dispatch/fix-a", True),
            ("git push -u origin HEAD:dispatch/fix-a", True),
            ("git push origin HEAD:refs/heads/dispatch/fix-a", True),
            ("git push origin main dispatch/fix-a", True),
            ("git push origin dispatch/done-b", False),
            ("git push origin HEAD:refs/heads/dispatch/done-b", False),
            ("git push origin dispatch/other-c", False),
            ("git push origin dispatch/never-ran", False),
            ("git push origin feat/x", False),
        ]:
            with self.subTest(command):
                code, err = self.push(command)
                self.assertEqual(code, 2 if refused else 0, err)
                if refused:
                    self.assertIn("job fix-a round 0 is live on dispatch/fix-a", err)
                    self.assertIn("python -m tasks dispatch stop fix-a --project demo --why <text>", err)

    def test_every_force_or_delete_form_is_refused_with_no_live_job(self):
        self.project()
        for command in [
            "git push --force origin dispatch/x", "git push origin dispatch/x --force", "git push -f origin dispatch/x",
            "git push -fu origin dispatch/x", "git push --force-with-lease origin dispatch/x",
            "git push --force-with-lease=dispatch/x:abc123 origin dispatch/x", "git push --force-if-includes origin dispatch/x",
            "git push origin +dispatch/x", "git push origin +HEAD:dispatch/x", "git push origin +HEAD:refs/heads/dispatch/x",
            "git push origin --delete dispatch/x", "git push -d origin dispatch/x", "git push origin :dispatch/x",
            "git push origin :refs/heads/dispatch/x", "git push origin 'dispatch/x' --force",
            "git push --mirror origin dispatch/x", "git push origin --mirror dispatch/x", "git push --prune origin dispatch/x",
        ]:
            with self.subTest(command):
                code, err = self.push(command)
                self.assertEqual(code, 2, err)
                self.assertIn("never force, rewrite or delete a dispatch/* branch", err)

    def test_a_plain_push_to_a_branch_with_no_live_job_is_allowed(self):
        self.project()
        for command in ["git push origin dispatch/x", "git push origin HEAD:dispatch/x", "git push -u origin HEAD:dispatch/x", "git push origin HEAD:refs/heads/dispatch/x",
                        "git push origin feat/x -u", "git push origin dispatch/x && ls -d ."]:
            with self.subTest(command):
                self.assertEqual(self.push(command)[0], 0, command)

    def test_state_that_cannot_be_read_refuses_the_push(self):
        self.project()
        (self.jobs / "bad-0.json").write_text("{", encoding="utf-8")
        code, err = self.push("git push origin dispatch/x")
        self.assertEqual(code, 2)
        self.assertIn("job records cannot be read, so the push is refused", err)
        (self.jobs / "bad-0.json").write_text(json.dumps({"item": "bad"}), encoding="utf-8")
        self.assertEqual(self.push("git push origin dispatch/x")[0], 2)
        (self.jobs / "bad-0.json").unlink()
        self.assertEqual(self.push("git push origin dispatch/x")[0], 0)
        self.project({"client": "agent"})
        code, err = self.push("git push origin dispatch/x")
        self.assertEqual(code, 2)
        self.assertIn("cannot be read, so the push is refused", err)

    def test_a_project_with_no_dispatcher_has_no_live_job(self):
        self.project(None)
        self.assertEqual(self.push("git push origin dispatch/x")[0], 0)
        self.assertEqual(self.push("git push --force origin dispatch/x")[0], 2)

    def test_a_call_with_no_dispatcher_to_ask_refuses(self):
        rules = deny_rules.load_rules(HAVNE_DENY)
        data = {"tool_name": "Bash", "tool_input": {"command": "git push origin dispatch/x"}, "cwd": str(self.tmp)}
        self.assertIn("push-dispatch-branch", [r.id for r in deny_rules.hits(rules, data)])
        self.assertEqual([r.id for r in deny_rules.hits(rules, data, lambda named: None)], [])

    def test_the_branches_a_push_names(self):
        for text, named in [("git push origin dispatch/a", ["dispatch/a"]),
                            ("git push origin HEAD:refs/heads/dispatch/a", ["dispatch/a"]),
                            ("git push origin dispatch/a:refs/heads/dispatch/b", ["dispatch/a", "dispatch/b"]),
                            ("echo dispatch/z; git push origin dispatch/a", ["dispatch/a"]),
                            ("git push origin not-dispatch/a", [])]:
            with self.subTest(text):
                self.assertEqual(dispatch_live.branches(text), named)


if __name__ == "__main__":
    unittest.main()
