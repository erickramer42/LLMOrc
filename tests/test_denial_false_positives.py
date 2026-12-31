"""The job denials of harmless commands fixed at the source: live model refusals, push refspec words, denial rule ids."""

import clean_env  # noqa: F401  # isort: skip
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import requests  # noqa: E402

from eval_harness import m54_labeler, raw_call  # noqa: E402
from llmorch import agent_client, hosted_check, job_guard  # noqa: E402
from plugin.hooks import deny_rules  # noqa: E402
from scripts import openai_chat_cli  # noqa: E402
from tasks import dispatch_denials, dispatch_deny, dispatch_job, dispatch_state, pr_github  # noqa: E402
from tests.dispatch_fakes import assistant, make_config, result  # noqa: E402

OWN = "dispatch/r2-tools-a"
JOB = {job_guard.JOB_VAR: "X:/s/job-deny.json"}
WT = "X:/trees"

HARNESS_PASS = [
    f"git -C {WT}/dispatch-m83-0 log --oneline -3 -- llmorch/ui_copy_read.py eval_harness/m83_ui_copy_read.py",
    f"git -C {WT}/dispatch-m83-0 show d414fbd:eval_harness/m83_ui_copy_read.py",
    f"git -C {WT}/dispatch-m83-0 add eval_harness/m83_ui_copy_read.py tests/test_m83.py && "
    f"git -C {WT}/dispatch-m83-0 commit -q -m \"fix(eval): pin the sample\"",
    f"ls {WT}/dispatch-m82-0/eval_harness/*.json; head -c 1500 {WT}/dispatch-m82-0/eval_harness/corpus_v2_labels.json",
    "grep -o '\"[a-z_-]*\"' eval_harness/corpus_v2_m48_labels.json | sort | uniq -c | sort -rn | head -40",
    f"cd {WT}/dispatch-m76-0/eval_harness; head -c 9000 corpus_v2_labels.json",
    "python -m unittest discover -s tests -p test_raw_call.py",
    "grep -rn requests.post eval_harness llmorch",
]
HARNESS_REFUSED = [
    "ollama run qwen3:14b", "ollama pull qwen3:14b", "ollama.exe serve", "OLLAMA_HOST=x ollama run m",
    "python -m tasks pr-review 412", "python scripts/run_tasks.py pr-review --project llmorch",
    "python -m agent_tools tribunal-worker", "python tasks/tribunal_worker.py --once",
]

PUSH_PASS = [
    f"git -C {WT}/dispatch-push-rules-linear-0 worktree add -q --detach {WT}/.scratch/dispatch-push-rules-linear-0/parent HEAD~1",
    f"git -C {WT}/dispatch-push-outlasts-precheck-0 worktree add -q --detach {WT}/.scratch/dispatch-push-outlasts-precheck-0/parent HEAD~1",
    f"git -C {WT}/dispatch-push-rules-linear-0 worktree remove --force {WT}/.scratch/dispatch-push-rules-linear-0/parent",
    f"git -C {WT}/dispatch-push-x-0 log --oneline -1 HEAD:dispatch/other",
    f"git -C {WT}/dispatch-r2-0 push -u origin HEAD > {WT}/.scratch/r2/push.txt 2>&1",
    f"git push -u origin HEAD 2> {WT}/.scratch/r2/err.txt",
    f"git push -u origin HEAD >{WT}/.scratch/r2/out.txt",
    f"git push -q -u origin HEAD:refs/heads/{OWN} &> X:/s/out.txt",
    f"git -C {WT}/dispatch-r2-0 push -u origin HEAD 2>&1 | tail -3",
    "git stash push -m wip -- a.py", "git grep -n push -- tasks tests",
    f"git push -u origin    HEAD   >   {WT}/.scratch/r2/out.txt   2>&1", f"git push -u origin\t\tHEAD:refs/heads/{OWN}",
    f"git push -u origin HEAD &>{WT}/.scratch/r2/out.txt", "git push X:/s/bare.git HEAD",
]
PUSH_REFUSED = [
    "git push origin HEAD:dispatch/other > X:/s/out.txt 2>&1",
    f"git -C {WT}/dispatch-push-x-0 push origin HEAD:fix/r2",
    f"git -C {WT}/dispatch-push-x-0 push -u origin dispatch/other 2> X:/s/err.txt",
    "git push origin HEAD v9 > X:/s/out.txt", "git push origin HEAD:refs/heads/main2 2>&1 | tail -3",
    "git push origin 'HEAD:dispatch/r2-tools-ab' >X:/s/o.txt", "git push origin refs/heads/feature-x 2>X:/s/e.txt",
    f"git -C {WT}/dispatch-r2-0 push -q -u origin HEAD:refs/heads/{OWN}-fix 2>&1 | tail -3",
    "git push origin   HEAD:fix/r2", "git push origin\t\tHEAD:fix/r2", "git push origin \t HEAD:dispatch/other",
    "git push origin \\\n   HEAD:fix/r2", "git push origin    HEAD:refs/heads/main2 &> X:/s/out.txt",
    "git push X:/s/bare.git   HEAD:dispatch/other",
]


def load(rules):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "deny.json"
        path.write_text(json.dumps({"rules": rules}), encoding="utf-8")
        return deny_rules.load_rules(path)


def ids(rules, command, tool="Bash"):
    return [r.id for r in deny_rules.hits(rules, {"tool_name": tool, "tool_input": {"command": command}})]


class HarnessWordRule(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        profile = json.loads((REPO_ROOT / "profiles" / "llmorch" / "dispatch-deny.json").read_text(encoding="utf-8"))["rules"]
        cls.rules = load(profile)

    def test_a_read_grep_git_or_unit_test_naming_eval_harness_passes(self):
        for command in HARNESS_PASS:
            with self.subTest(command=command):
                self.assertNotIn("job-no-live-model-harness", ids(self.rules, command))

    def test_the_ollama_commands_pr_review_and_tribunal_worker_stay_refused(self):
        for command in HARNESS_REFUSED:
            for tool in ("Bash", "PowerShell"):
                with self.subTest(command=command, tool=tool):
                    self.assertIn("job-no-live-model-harness", ids(self.rules, command, tool))


ORCH, HARNESS, BUILT, MERGE = ("job-no-live-model-orchestrator", "job-no-live-model-harness", "job-no-api-built-write",
                               "job-no-api-merge-or-ready")
READ_PASS = [
    (ORCH, "git -C /repos/agent-orchestrator log --oneline -3"),
    (ORCH, "gh pr list -R acme/agent-orchestrator --json number"),
    (ORCH, "ls /repos/agent-orchestrator/docs"),
    (HARNESS, "cat docs/pr-review/notes.md"),
    (HARNESS, "git show HEAD:tests/fixtures/pr-review-records.json"),
    (HARNESS, f"git -C {WT}/dispatch-x-0 log --oneline -3 -- docs/pr-review.md"),
    (HARNESS, "type docs\\pr-review\\notes.md"),
    (BUILT, "gh api repos/o/r/pulls/7/reviews | awk -F'\\t' '{print $1}'"),
    (BUILT, "gh api repos/$REPO/pulls | cut -f1"),
    (BUILT, "gh api repos/o/r/pulls --jq '.[].number' | awk -F, '{print $1}'"),
    (BUILT, "gh api repos/$REPO/pulls/7 && cut -f1 ids.tsv"),
    (BUILT, "gh api repos/$REPO/pulls/${N:-1|2} | cut -f1"),
    (MERGE, "grep -rnE 'gh.*api.*(merge|ready)' tasks"),
    (MERGE, "grep -rn gh.*api.*merge tasks"),
    (MERGE, "git grep -n gh.api tasks | grep -i ready | head -5"),
]
WRITE_REFUSED = [
    (ORCH, "python agent-orchestrator/orchestrator.py --golden"),
    (ORCH, "python /repos/agent-orchestrator/orchestrator.py"),
    (ORCH, "cd agent-orchestrator && python orchestrator.py"),
    (ORCH, "python -m llmorch.orchestrator --golden"),
    (HARNESS, "python -m tasks pr-review"),
    (HARNESS, 'python -m tasks "pr-review" --pr 5'),
    (HARNESS, "cd docs/pr-review && python -m tasks pr-review --pr 5"),
    (HARNESS, "python scripts/run_tasks.py pr-review --project llmorch"),
    (BUILT, "gh api repos/o/r/pulls/7/$R --jq '.a | .b' -f event=APPROVE"),
    (BUILT, "gh api repos/o/r/pulls/7/\"$R\" --jq '.a | .b' -f event=APPROVE"),
    (BUILT, "gh api repos/o/r/pulls/7/$R 2>&1 -f event=APPROVE"),
    (BUILT, "gh api repos/o/r/pulls/7/$R --jq \\' -f event=APPROVE"),
    (BUILT, "gh api repos/o/r/pulls/7/$R -f event=APPROVE | awk -F, '{print $1}'"),
    (BUILT, "gh api repos/o/r/pulls/7/$(echo reviews | tr a b) -f event=APPROVE"),
    (BUILT, "grep -c x f | gh api -X $M repos/o/r/pulls/7 | cut -f1"),
    (BUILT, "gh api repos/o/r/pulls/7/${R:-x|y} -f event=APPROVE"),
    (BUILT, "gh api repos/o/r/pulls/7/${R:-x|y -f event=APPROVE"),
    (BUILT, "gh api repos/o/r/pulls/7/$( ( (echo reviews|cat) ) ) -f event=APPROVE"),
    (MERGE, "gh api -X PUT repos/o/r/pulls/7/merge"),
    (MERGE, 'gh api -X PUT "repos/o/r/pulls/7/merge"'),
    (MERGE, "grep -rn gh tasks && gh api -X PUT repos/o/r/pulls/7/merge"),
    (MERGE, "grep -rn gh tasks | gh api -X PUT repos/o/r/pulls/7/merge"),
    (MERGE, "gh api repos/o/r/pulls/7 -f state=ready_for_review | grep ready"),
]


class ReadCallsStayOpen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        profile = json.loads((REPO_ROOT / "profiles" / "llmorch" / "dispatch-deny.json").read_text(encoding="utf-8"))["rules"]
        cls.rules = load(profile + dispatch_deny.builtin("dev"))

    def test_a_read_naming_a_repository_a_path_or_a_pattern_is_not_the_write_its_rule_refuses(self):
        for rule, command in READ_PASS:
            for tool in ("Bash", "PowerShell"):
                with self.subTest(rule=rule, command=command, tool=tool):
                    self.assertNotIn(rule, ids(self.rules, command, tool))

    def test_each_write_stays_refused_by_the_same_rule(self):
        for rule, command in WRITE_REFUSED:
            for tool in ("Bash", "PowerShell"):
                with self.subTest(rule=rule, command=command, tool=tool):
                    self.assertIn(rule, ids(self.rules, command, tool))


class Reply:
    status_code = 200
    text = json.dumps({"message": {"content": "{}"}})

    def raise_for_status(self):
        return None

    def json(self):
        return json.loads(self.text)


class LiveModelAtItsSource(unittest.TestCase):
    """Under the job marker every module that sends a model request refuses before it sends; a test fake passes."""

    def real(self, sender):
        """The real network calls, as each module looks them up, replaced by sender, so a refusal is seen unsent."""
        return [mock.patch.object(requests, "post", sender), mock.patch.object(requests.api, "post", sender),
                mock.patch.object(requests, "get", sender), mock.patch.object(requests.api, "get", sender)]

    def refused(self, call, sender):
        patches = self.real(sender)
        with mock.patch.dict(os.environ, JOB), patches[0], patches[1], patches[2], patches[3]:
            with self.assertRaises(job_guard.LiveModelRefused):
                call()
        sender.assert_not_called()

    def test_each_http_sender_refuses_under_a_job(self):
        spec = {"kind": "ollama", "url": "http://localhost:11434/api/chat"}
        calls = {"agent_client._post": lambda: agent_client._post(spec, {}, 5),
                 "agent_client.provider_ready": lambda: agent_client.provider_ready("debater"),
                 "raw_call.review": lambda: raw_call.review("m", "s", "c"),
                 "raw_call.chat": lambda: raw_call.chat("m", "s", "u", False)}
        for name, call in calls.items():
            with self.subTest(name=name), mock.patch("llmorch.gpu_guard.closed", return_value=None):
                self.refused(call, mock.Mock(return_value=Reply()))

    def test_unloads_send_nothing_under_a_job(self):
        sender = mock.Mock(return_value=Reply())
        patches = self.real(sender)
        with mock.patch.dict(os.environ, JOB), patches[0], patches[1]:
            agent_client.USED_OLLAMA_MODELS.add("m")
            self.assertEqual(agent_client.unload_models()[0]["unloaded"], False)
            raw_call.USED.add("m")
            raw_call.unload()
        sender.assert_not_called()

    def test_the_openai_cli_refuses_under_a_job(self):
        sender = mock.Mock(return_value=Reply())
        err = io.StringIO()
        with mock.patch.dict(os.environ, JOB), mock.patch.object(requests.api, "post", sender):
            code = openai_chat_cli.main(["--model", "m", "--base-url", "https://h/v1"], stdin=io.BytesIO(b"hi"),
                                        stdout=io.StringIO(), stderr=err, env={"OPENAI_API_KEY": "k"}, post=sender)
        self.assertEqual(code, 2)
        self.assertIn("never sends a request to a model server", err.getvalue())
        sender.assert_not_called()

    def test_the_hosted_command_runners_refuse_under_a_job(self):
        for name, call in (("hosted_check", lambda: hosted_check.run_cli("s", "u")),
                           ("m54_labeler", lambda: m54_labeler.run_cli("s", "u", ["client", "-p"]))):
            run = mock.Mock()
            with self.subTest(name=name), mock.patch.dict(os.environ, JOB), \
                    mock.patch.object(job_guard, "REAL_RUN", (run,)), mock.patch("subprocess.run", run):
                with self.assertRaises(job_guard.LiveModelRefused):
                    call()
            run.assert_not_called()

    def test_a_test_fake_passes_under_a_job(self):
        sender = mock.Mock(return_value=Reply())
        with mock.patch.dict(os.environ, JOB), mock.patch.object(raw_call.requests, "post", sender), \
                mock.patch("llmorch.gpu_guard.closed", return_value=None):
            reply, failure, _ = raw_call.review("m", "s", "c")
        self.assertEqual((reply, failure), ({}, None))
        sender.assert_called_once()
        self.assertTrue(job_guard.test_fake("http://leak.invalid/api", requests.api.post, (requests.api.post,)))
        self.assertFalse(job_guard.test_fake("http://localhost:11434/api/chat", requests.api.post, (requests.api.post,)))

    def test_outside_a_job_nothing_is_refused(self):
        with mock.patch.dict(os.environ, {job_guard.JOB_VAR: ""}):
            job_guard.check("http://localhost:11434/api/chat", requests.api.post, (requests.api.post,))

    def test_the_marker_is_the_one_the_job_hooks_read(self):
        self.assertEqual(job_guard.JOB_VAR, pr_github.JOB_VAR)
        self.assertEqual(job_guard.JOB_VAR, deny_rules.JOB_ENV)


class OwnBranchRefspecWords(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = load(dispatch_deny.builtin("dev") + [dispatch_deny.own_branch(OWN)])

    def test_a_worktree_add_or_a_push_to_the_own_branch_with_a_redirect_passes(self):
        for command in PUSH_PASS:
            with self.subTest(command=command):
                self.assertNotIn("job-own-branch", ids(self.rules, command))

    def test_a_push_to_another_branch_stays_refused_with_a_redirect_or_a_push_named_path(self):
        for command in PUSH_REFUSED:
            for tool in ("Bash", "PowerShell"):
                with self.subTest(command=command, tool=tool):
                    self.assertIn("job-own-branch", ids(self.rules, command, tool))


class DenialIdsInTheRecord(unittest.TestCase):
    def log(self, tmp, events):
        path = Path(tmp) / "s.log"
        path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
        return path

    def results(self, *rows):
        return {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": i, "is_error": True, "content": text} for i, text in rows]}}

    def test_every_denial_keeps_its_rule_id_and_a_hook_timeout_is_counted_apart(self):
        hook = 'PreToolUse:Bash hook error: [python -I "X:/r/plugin/hooks/deny_commands.py" --project p]: '
        shape = 'PreToolUse:Agent hook error: [python -I "X:/r/plugin/hooks/message_shape.py" --project p]: '
        events = [assistant("m", tool="Bash", args={"command": c}, call_id=i) for i, c in
                  (("a", "git log"), ("b", "git push origin x"), ("c", "long"), ("d", "x"))]
        events += [self.results(
            ("a", hook + "denied: never ... (rule job-no-live-model-harness)"),
            ("b", hook + "denied: push only ...; no push of the trunk ... (rule job-own-branch, job-no-trunk-or-tag-push)"),
            ("c", hook + "denied: the deny hook did not finish reading this command within 3 seconds, so it refuses it"),
            ("d", shape + "denied: a helper's brief opens with the silent-terminal rule")),
            dict(result(), permission_denials=[{"tool_name": "Write", "tool_use_id": "e", "tool_input": {}}])]
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_config(Path(tmp))
            rec = dispatch_denials.denial_record(cfg, self.log(tmp, events))
            self.assertEqual(rec["denial_ids"], ["job-no-live-model-harness", "job-own-branch", "hook:message_shape",
                                                 "permission"])
            self.assertEqual((rec["denials"], rec["hook_timeouts"]), (4, 1))
            self.assertEqual(dispatch_job.denials(cfg, self.log(tmp, events)), (4, 'Bash {"command": "git log"}'))

    def test_the_deny_hook_names_the_rule_ids_under_a_job_only(self):
        rules = load(dispatch_deny.builtin("dev") + [dispatch_deny.own_branch(OWN)])
        found = deny_rules.hits(rules, {"tool_name": "Bash", "tool_input": {"command": "git push origin HEAD:dispatch/x"}})
        for env, tail in ((JOB, f"(rule {', '.join(dict.fromkeys(r.id for r in found))})"), ({job_guard.JOB_VAR: ""}, None)):
            err = io.StringIO()
            with self.subTest(job=bool(tail)), mock.patch.dict(os.environ, env), mock.patch.object(sys, "stderr", err):
                self.assertEqual(deny_rules.answer(found), 2)
                self.assertEqual(err.getvalue().rstrip().endswith(tail) if tail else "(rule " not in err.getvalue(), True)
        self.assertIn("job-own-branch", [r.id for r in found])

    def test_status_prints_the_top_three_ids_and_the_timeouts(self):
        rows = [{"ended": "x", "started": f"2026-12-28T0{i}:00", "denials": len(d), "denial_ids": d, "hook_timeouts": t}
                for i, (d, t) in enumerate([(["a", "b"], 0), (["a", "c", "d"], 1), (["a", "b"], 0), ([], 2)])]
        line = dispatch_state.denial_line(rows)
        self.assertIn("top rules: a 3, b 2, c 1", line)
        self.assertIn("hook timeouts 3, not counted", line)
        self.assertNotIn("top rules", dispatch_state.denial_line([{"ended": "x", "started": "s", "denials": 0}]))


if __name__ == "__main__":
    unittest.main()
