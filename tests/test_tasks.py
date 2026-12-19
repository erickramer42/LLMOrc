"""Tests of the task board (ADR-0006) on a temporary git repository with a worktree."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import adjudication  # noqa: E402
import config  # noqa: E402
from tasks import __main__ as cli  # noqa: E402
from tasks import board_records  # noqa: E402
from tasks.board import Board, TaskError  # noqa: E402
from tasks.projects import ProjectError, _frontmatter_paths, _glob, load_project  # noqa: E402

BASE = "int count = 0;\nvoid tick() { count++; }\n"
CHANGED = "int count = 0;\nvoid tick() { if (count < 10) count++; }\n"
RULE = '---\npaths:\n  - "core/**"\n---\n# Core\nEvery counter is bounded by its limit check.\n'


def _git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "core.autocrlf=false", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def make_project(tmp: Path):
    """A repository whose rules and denylist are git-ignored, a worktree at
    a second commit, and a projects.json naming it. (projects file, base
    commit, work commit, worktree path)"""
    root = tmp / "proj"
    (root / "core").mkdir(parents=True)
    (root / "rules").mkdir()
    (root / "local").mkdir()
    (root / ".gitignore").write_text("rules/\nlocal/\n", encoding="utf-8")
    (root / "core" / "a.cpp").write_text(BASE, encoding="utf-8")
    (root / "README.md").write_text("A counter.\n", encoding="utf-8")
    (root / "rules" / "core.md").write_text(RULE, encoding="utf-8")
    (root / "local" / "deny.txt").write_text("# private\n\\bzanzibar\\b\n", encoding="utf-8")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "base")
    base = _git(root, "rev-parse", "HEAD")
    work = tmp / "wt"
    _git(root, "worktree", "add", "-q", "-b", "feat/x", str(work))
    (work / "core" / "a.cpp").write_text(CHANGED, encoding="utf-8")
    _git(work, "commit", "-q", "-am", "bound the counter")
    head = _git(work, "rev-parse", "HEAD")
    projects = tmp / "projects.json"
    projects.write_text(json.dumps({"projects": {"demo": {
        "root": str(root), "rules": "rules", "always": ["README.md"],
        "denylist": "local/deny.txt", "never": ["local/"]}}}), encoding="utf-8")
    return projects, base, head, work


FINDING = {"claim": "tick() increments count with no bound", "file": "core/a.cpp"}


def item(**kw):
    out = {"finding": 0, "verdict": "refuted", "file": "core/a.cpp",
           "quote": "void tick() { if (count < 10) count++; }",
           "reason": "tick() checks count against 10 before the increment."}
    out.update(kw)
    return out


class BoardTestCase(unittest.TestCase):

    def setUp(self):
        self.enterContext(mock.patch.object(config, "HOSTED_CHECK", False))
        self.enterContext(mock.patch.object(config, "SHADOW_CHECKERS", ()))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.projects, self.base, self.head, self.work = make_project(self.tmp)
        self.board = Board(self.tmp / "records" / "tasks", self.projects)
        self.addCleanup(self._remove_worktree)

    def _remove_worktree(self):
        with contextlib.suppress(Exception):
            _git(self.tmp / "proj", "worktree", "remove", "--force", str(self.work))

    def post(self, findings=None, commit=None):
        return self.board.submit("second_read", "demo", commit or self.head,
                                 {"findings": findings or [FINDING]})["task_id"]

    def record(self, task_id):
        return json.loads((self.board.dir / f"{task_id}.json").read_text(encoding="utf-8"))

    def stamp_claim(self, task_id, code):
        """As if the claim was made by a process on other board code."""
        task = self.record(task_id)
        task["claim"]["code"] = code
        (self.board.dir / f"{task_id}.json").write_text(json.dumps(task), encoding="utf-8")

    def retry_pending(self):
        task_id = self.post([FINDING, dict(FINDING, claim="count is never reset")])
        self.board.claim(task_id, "lumo")
        retry = self.board.submit_result(task_id, "lumo", [
            item(), item(finding=1, verdict="supported", reason="It might never be reset.")])
        self.assertEqual(retry["status"], "retry")
        return task_id


class EnvironmentTests(unittest.TestCase):

    def test_a_board_test_ignores_the_environment_s_hosted_and_shadow_checks(self):
        code = "\n".join([
            "import sys, unittest",
            "sys.path[:0] = sys.argv[1:3]",
            "import config, test_tasks",
            "class Probe(test_tasks.BoardTestCase):",
            "    def runTest(self):",
            "        print(config.HOSTED_CHECK, config.SHADOW_CHECKERS)",
            "unittest.TextTestRunner(stream=sys.stderr).run(Probe())",
            "print(config.HOSTED_CHECK, config.SHADOW_CHECKERS)"])
        env = {**os.environ, "LLMORCH_HOSTED_CHECK_COMMAND": '["check", "{system_file}"]',
               "LLMORCH_SHADOW_CHECKERS": "local"}
        done = subprocess.run([sys.executable, "-c", code, str(REPO_ROOT), str(REPO_ROOT / "tests")],
                              capture_output=True, text=True, env=env, check=True)
        self.assertEqual(done.stdout.splitlines()[:2], ["False ()", "True ('local',)"])


class ProjectTests(BoardTestCase):

    def test_globs_follow_the_rules_paths_syntax(self):
        self.assertTrue(_glob("core/**").fullmatch("core/src/x.cpp"))
        self.assertTrue(_glob("app/x.*").fullmatch("app/x.cpp"))
        self.assertFalse(_glob("app/x.*").fullmatch("app/sub/x.cpp"))
        self.assertTrue(_glob("**/*.md").fullmatch("README.md"))
        self.assertEqual(_frontmatter_paths(RULE), ["core/**"])
        self.assertEqual(_frontmatter_paths("# no frontmatter\n"), [])

    def test_a_task_lists_cited_always_submitted_and_matching_rule_files(self):
        out = self.board.submit("second_read", "demo", self.head, {"findings": [FINDING]})
        self.assertEqual(out["files"], ["core/a.cpp", "README.md", "rules/core.md"])
        self.assertEqual(self.record(out["task_id"])["commit"], self.head)
        out = self.board.submit("second_read", "demo", self.head,
                                {"findings": [FINDING], "files": ["core/a_test.cpp"]})
        self.assertEqual(out["files"], ["core/a.cpp", "core/a_test.cpp", "README.md",
                                        "rules/core.md"])
        for files, why in ((["local/deny.txt"], "never list"), ("core/a.cpp", "a list"),
                           ([""], "non-empty")):
            with self.subTest(why=why), self.assertRaisesRegex(TaskError, why):
                self.board.submit("second_read", "demo", self.head,
                                  {"findings": [FINDING], "files": files})

    def test_submissions_a_task_cannot_take_are_refused(self):
        cases = [
            ({"findings": []}, "non-empty list"),
            ({"findings": [{"claim": "x", "file": "local/deny.txt"}]}, "never list"),
            ({"findings": [{"claim": "x", "file": "../etc/passwd"}]}, "inside the project"),
            ({"findings": [{"claim": "Zanzibar is named", "file": "core/a.cpp"}]}, "denylist"),
        ]
        for payload, why in cases:
            with self.subTest(why=why), self.assertRaisesRegex(TaskError, why):
                self.board.submit("second_read", "demo", self.head, payload)
        with self.assertRaisesRegex(TaskError, "not a commit"):
            self.board.submit("second_read", "demo", "HEAD~1", {"findings": [FINDING]})
        with self.assertRaisesRegex(TaskError, "no project"):
            self.board.submit("second_read", "nope", self.head, {"findings": [FINDING]})
        self.assertEqual(self.board.list(), [])

    def test_a_git_run_past_its_timeout_is_a_project_error(self):
        proj = load_project("demo", self.projects)

        def hang(args, **kw):
            raise subprocess.TimeoutExpired(args, kw["timeout"])
        with mock.patch("tasks.projects.subprocess.run", hang), \
                self.assertRaisesRegex(ProjectError, "git worktree add timed out after 300 s"):
            proj.git("worktree", "add", "x")

    def test_a_missing_denylist_or_projects_file_is_named(self):
        with self.assertRaisesRegex(ProjectError, "no projects.json"):
            load_project("demo", self.tmp / "projects.json.absent")
        (self.tmp / "proj" / "local" / "deny.txt").unlink()
        with self.assertRaisesRegex(TaskError, "denylist is missing"):
            self.post()


class ClaimTests(BoardTestCase):

    def test_a_claim_names_the_worktree_at_the_commit_and_hashes_ignored_files(self):
        bundle = self.board.claim(self.post(), "lumo")
        self.assertEqual(Path(bundle["checkout"]).resolve(), self.work.resolve())
        reads = {f["path"]: Path(f["read_from"]).resolve() for f in bundle["files"]}
        self.assertEqual(reads["core/a.cpp"], (self.work / "core" / "a.cpp").resolve())
        self.assertEqual(reads["rules/core.md"],
                         (self.tmp / "proj" / "rules" / "core.md").resolve())
        claim = self.record(bundle["task_id"])["claim"]
        self.assertEqual(set(claim["working_hashes"]), {"rules/core.md"})
        self.assertIn("second read", bundle["instructions"].lower())
        self.assertEqual(bundle["findings"][0]["index"], 0)

    def test_a_rule_file_gone_or_changed_since_the_post_withdraws_the_task(self):
        rule = self.tmp / "proj" / "rules" / "core.md"
        for moved, change in (("is gone", rule.unlink),
                              ("changed", lambda: rule.write_text(RULE + "More.\n", "utf-8"))):
            with self.subTest(moved=moved):
                rule.write_text(RULE, encoding="utf-8")
                task_id = self.post()
                change()
                with self.assertRaisesRegex(TaskError, f"rules/core.md {moved} .*pr-submit --fresh"):
                    self.board.claim(task_id, "lumo")
                task = self.record(task_id)
                self.assertEqual((task["state"], task["claim"]), ("withdrawn", None))
                self.assertIn("rules/core.md", task["withdrawn"]["reason"])

    def test_a_task_posted_before_rules_were_recorded_claims_without_them(self):
        task_id = self.post()
        task = self.record(task_id)
        del task["rules"]
        (self.board.dir / f"{task_id}.json").write_text(json.dumps(task), encoding="utf-8")
        (self.tmp / "proj" / "rules" / "core.md").unlink()
        self.board.claim(task_id, "lumo")
        self.assertEqual(self.board.peek(task_id)["missing_files"], ["rules/core.md"])

    def test_no_checkout_at_the_commit_refuses_the_claim_and_leaves_the_task_open(self):
        at_base = self.post(commit=self.base)
        self.board.claim(at_base, "main-clone-at-base")
        task_id = self.post()
        _git(self.work, "checkout", "-q", "--detach", self.base)
        with self.assertRaisesRegex(TaskError, "no checkout"):
            self.board.claim(task_id, "lumo")
        self.assertEqual(self.record(task_id)["state"], "open")

    def test_a_claim_with_no_checkout_makes_a_detached_worktree_when_the_project_names_a_folder(self):
        data = json.loads(self.projects.read_text(encoding="utf-8"))
        data["projects"]["demo"]["worktrees"] = "trees"
        self.projects.write_text(json.dumps(data), encoding="utf-8")
        task_id = self.post()
        _git(self.work, "checkout", "-q", "--detach", self.base)
        bundle = self.board.claim(task_id, "lumo")
        tree = Path(bundle["checkout"])
        self.assertEqual((tree.parent.name, _git(tree, "rev-parse", "HEAD")),
                         ("trees", self.head))
        self.assertEqual(self.record(task_id)["claim"]["worktree"], str(tree))
        self.assertEqual(self.board.claim(task_id, "lumo")["checkout"], str(tree))
        self.assertEqual(self.board.claim_worktree(task_id), str(tree))

    def test_no_checkout_at_the_commit_refuses_the_submission(self):
        # A branch moves on after its cold read; the worker would fail every claim.
        _git(self.work, "checkout", "-q", "--detach", self.base)
        with self.assertRaisesRegex(TaskError, "no checkout of .* is at"):
            self.post()
        self.assertEqual(self.board.list(), [])

    def test_uncommitted_changes_to_a_listed_file_refuse_the_claim(self):
        (self.work / "core" / "a.cpp").write_text(BASE, encoding="utf-8")
        with self.assertRaisesRegex(TaskError, "changes to core/a.cpp"):
            self.board.claim(self.post(), "lumo")

    def test_a_dirty_checkout_at_the_commit_gives_the_claim_its_own_worktree(self):
        data = json.loads(self.projects.read_text(encoding="utf-8"))
        data["projects"]["demo"]["worktrees"] = "trees"
        self.projects.write_text(json.dumps(data), encoding="utf-8")
        task_id = self.post()
        (self.work / "core" / "a.cpp").write_text(BASE, encoding="utf-8")
        tree = Path(self.board.claim(task_id, "lumo")["checkout"])
        self.assertEqual((tree.name, _git(tree, "status", "--porcelain")),
                         (f"board-claim-{self.head[:12]}", ""))
        self.assertEqual(self.board.claim(task_id, "lumo")["checkout"], str(tree))
        self.assertEqual((self.work / "core" / "a.cpp").read_text(encoding="utf-8"), BASE)

    def test_only_one_worker_holds_a_claim(self):
        task_id = self.post()
        first = self.board.claim(task_id, "lumo")
        self.assertEqual(self.board.claim(task_id, "lumo")["task_id"], first["task_id"])
        with self.assertRaisesRegex(TaskError, "another worker"):
            self.board.claim(task_id, "other")

    def test_concurrent_claims_give_the_task_to_one_worker(self):
        task_id = self.post()
        results = []

        def claim(worker):
            try:
                self.board.claim(task_id, worker)
                results.append(worker)
            except TaskError:
                pass
        threads = [threading.Thread(target=claim, args=(f"w{i}",)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(results), 1)
        self.assertEqual(self.record(task_id)["claim"]["worker"], results[0])


class AnswerTests(BoardTestCase):

    def claimed(self, findings=None, worker="lumo"):
        task_id = self.post(findings)
        self.board.claim(task_id, worker)
        return task_id

    def test_a_quoted_answer_is_done_and_only_checked_items_come_back(self):
        task_id = self.claimed([FINDING, {"claim": "README is empty", "file": "README.md"}])
        out = self.board.submit_result(task_id, "lumo", [
            item(), item(finding=1, verdict="unclear", file="", quote="",
                         reason="The listed files hold no README check.")])
        self.assertEqual(out["state"], "done")
        self.assertEqual([i["finding"] for i in out["result"]["refuted"]], [0])
        self.assertEqual([i["finding"] for i in out["result"]["unclear"]], [1])
        self.assertEqual(out["result"]["unverified"], [])

    def test_a_bare_unclear_item_or_a_quote_from_an_unlisted_file_comes_back(self):
        for answer, why in (([{"finding": 0, "verdict": "unclear"}], "unclear item needs a reason"),
                            ([item(file="core/b.cpp")], "not one of the task's files")):
            retry = self.board.submit_result(self.claimed(worker=why), why, answer)
            self.assertEqual(retry["status"], "retry", why)
            self.assertIn(why, retry["rejected"][0]["why"])

    def test_a_quote_of_the_old_code_comes_back_once_then_is_unverified(self):
        # The base's line is not in the file at the task's commit.
        task_id = self.claimed()
        stale = item(verdict="supported", quote="void tick() { count++; }",
                     reason="tick() increments count with no check.")
        retry = self.board.submit_result(task_id, "lumo", [stale])
        self.assertEqual(retry["status"], "retry")
        self.assertIn("not in core/a.cpp", retry["rejected"][0]["why"])
        self.assertEqual(self.board.claim(task_id, "lumo")["rejected"],
                         [dict(r, item=stale) for r in retry["rejected"]])
        out = self.board.submit_result(task_id, "lumo", [stale])
        self.assertEqual(out["state"], "done")
        self.assertEqual(out["result"]["supported"], [])
        self.assertEqual(out["result"]["unverified"][0]["finding"], 0)

    def test_a_retry_fixes_the_rejected_item_and_keeps_the_passed_ones(self):
        task_id = self.claimed([FINDING, dict(FINDING, claim="count is never reset")])
        first = self.board.submit_result(task_id, "lumo", [
            item(), item(finding=1, verdict="supported", reason="It might never be reset.")])
        self.assertEqual([r["finding"] for r in first["rejected"]], [1])
        self.assertEqual(first["rejected"][0]["why"], "the reason hedges")
        out = self.board.submit_result(task_id, "lumo", [
            item(finding=1, verdict="supported", quote="int count = 0;",
                 reason="count is set to 0 only where it is declared.")])
        self.assertEqual([i["finding"] for i in out["result"]["refuted"]], [0])
        self.assertEqual([i["finding"] for i in out["result"]["supported"]], [1])

    def test_a_quote_from_an_ignored_rule_passes_until_the_rule_changes(self):
        task_id = self.claimed([FINDING, dict(FINDING, claim="the rule allows unbounded counters")])
        rule_item = item(finding=1, file="rules/core.md",
                         quote="Every counter is bounded by its limit check.",
                         reason="The core rule requires a bound on every counter.")
        (self.tmp / "proj" / "rules" / "core.md").write_text(RULE + "Edited.\n",
                                                             encoding="utf-8")
        retry = self.board.submit_result(task_id, "lumo", [item(), rule_item])
        self.assertIn("changed since the claim", retry["rejected"][0]["why"])
        (self.tmp / "proj" / "rules" / "core.md").write_text(RULE, encoding="utf-8")
        out = self.board.submit_result(task_id, "lumo", [rule_item])
        self.assertEqual([i["finding"] for i in out["result"]["refuted"]], [0, 1])

    def test_an_answer_with_no_usable_item_twice_fails_the_task(self):
        task_id = self.claimed()
        self.assertEqual(self.board.submit_result(task_id, "lumo", "nope")["status"], "retry")
        out = self.board.submit_result(task_id, "lumo", [{"verdict": "maybe"}])
        self.assertEqual(out["state"], "failed")
        self.assertNotIn("result", out)

    def test_a_result_matching_the_denylist_fails_without_a_result(self):
        task_id = self.claimed()
        out = self.board.submit_result(task_id, "lumo", [item(
            reason="tick() checks count against 10 before the increment, unlike Zanzibar.")])
        self.assertEqual(out["state"], "failed")
        self.assertIn("denylist", out["failure"])
        self.assertIsNone(self.record(task_id)["result"])

    def test_a_wrong_worker_is_refused_with_the_fix_and_not_the_holder(self):
        task_id = self.claimed()
        with self.assertRaises(TaskError) as refused:
            self.board.submit_result(task_id, "other", [item()])
        said = str(refused.exception)
        for fix in ("not claimed by this worker", "exact worker name you claimed it with",
                    "new_worker_name gave you for this claim", "never a new one",
                    "call claim_task for this task with that name"):
            self.assertIn(fix, said)
        self.assertNotIn("lumo", said)

    def test_a_pair_posts_two_held_copies_that_name_each_other(self):
        out = self.board.submit_pair("second_read", "demo", self.head, {"findings": [FINDING]},
                                     [["havne-sub-*"], ["stdio"]])
        a, b = (t["task_id"] for t in out["tasks"])
        self.assertEqual(out["pair"], a)
        self.assertEqual(self.board.peek(b)["pair"], {"id": a, "side": "B", "other": a})
        self.assertEqual(self.record(a)["pair"], {"id": a, "side": "A", "other": b})
        self.assertEqual([(r["task_id"], r["workers"], r["side"])
                          for r in self.board.list("open", worker="stdio")], [(b, ["stdio"], "B")])
        self.assertEqual(self.board.peek(a)["workers"], ["havne-sub-*"])
        with self.assertRaisesRegex(TaskError, "held for workers matching havne-sub-"):
            self.board.claim(a, "stdio")
        self.assertNotIn(a, json.dumps(self.board.claim(b, "stdio")))
        with self.assertRaisesRegex(TaskError, "two sides"):
            self.board.submit_pair("second_read", "demo", self.head, {"findings": [FINDING]},
                                   [["havne-sub-*"], []])

    def test_a_worker_step_is_refused_once_the_board_code_on_disk_changed(self):
        task_id = self.claimed()
        with mock.patch("tasks.board.LOADED_CODE", "0" * 16):
            for call in (lambda: self.board.claim(task_id, "lumo"),
                         lambda: self.board.submit_result(task_id, "lumo", [item()])):
                with self.assertRaisesRegex(TaskError, "changed since this process started"):
                    call()
        self.assertEqual(self.record(task_id)["attempts"], [])
        self.board.submit_result(task_id, "lumo", [item()])

    def test_an_answer_to_a_claim_from_other_board_code_waits_for_a_new_claim(self):
        task_id = self.retry_pending()
        self.stamp_claim(task_id, "0" * 16)
        with self.assertRaisesRegex(TaskError, r"changed since your claim \(claimed under 0{16}"):
            self.board.submit_result(task_id, "lumo", [item(finding=1)])
        with self.assertRaisesRegex(TaskError, "claimed by another worker"):
            self.board.claim(task_id, "other")
        bundle = self.board.claim(task_id, "lumo")
        self.assertEqual((bundle["attempt"], bundle["rejected"]), (1, []))
        record = self.record(task_id)
        self.assertEqual((record["attempts"], len(record["superseded_claims"][0]["attempts"])),
                         ([], 1))
        view = self.board.submit_result(task_id, "lumo", [item(), item(finding=1)])
        self.assertEqual((view["state"], len(view["result"]["refuted"])), ("done", 2))
        self.assertEqual([(c["worker"], c["code"]) for c in view["superseded_claims"]],
                         [("lumo", "0" * 16)])

    def test_a_reserved_task_is_listed_and_claimed_only_by_matching_workers(self):
        task_id = self.post()
        self.board.reserve(task_id, ["havne-sub-*"])
        self.assertEqual(self.board.list("open", worker="stdio"), [])
        self.assertEqual(len(self.board.list("open", worker="havne-sub-7")), 1)
        with self.assertRaisesRegex(TaskError, "held for workers matching havne-sub-"):
            self.board.claim(task_id, "stdio")
        self.assertEqual(self.record(task_id)["state"], "open")
        self.board.claim(task_id, "havne-sub-7")
        with self.assertRaisesRegex(TaskError, "is claimed"):
            self.board.reserve(task_id, ["other"])

    def test_a_withdrawn_task_takes_no_claim_or_answer_and_keeps_its_reason(self):
        task_id = self.claimed()
        with self.assertRaisesRegex(TaskError, "say why"):
            self.board.withdraw(task_id, " ")
        view = self.board.withdraw(task_id, "the branch moved on")
        self.assertEqual((view["state"], view["withdrawn"]["reason"]),
                         ("withdrawn", "the branch moved on"))
        for call in (lambda: self.board.claim(task_id, "lumo"),
                     lambda: self.board.submit_result(task_id, "lumo", [item()]),
                     lambda: self.board.withdraw(task_id, "again")):
            with self.assertRaisesRegex(TaskError, "is withdrawn"):
                call()
        with mock.patch("tasks.board.time", wraps=time, **{"sleep.side_effect": AssertionError("waited")}):
            self.board.wait(task_id, 60)
        self.assertEqual(self.board.list("open"), [])

    def test_the_record_counts_what_the_submitter_spent(self):
        task_id = self.claimed()
        self.board.submit_result(task_id, "lumo", [item()])
        view = self.board.get(task_id, caller_tokens=1500)
        cost = self.record(task_id)["cost"]
        self.assertEqual(cost["caller_tokens"], 1500)
        self.assertEqual(cost["result_chars"], len(json.dumps(view, ensure_ascii=False)))
        self.assertGreater(cost["submit_chars"], 0)
        self.assertEqual(self.record(task_id)["judge_version"], adjudication.JUDGE_VERSION)


T0 = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


def at(minutes):
    """The board's clock, the given minutes after T0."""
    return mock.patch("tasks.board._utc", return_value=T0 + timedelta(minutes=minutes))


def stamp(minutes):
    return f"{T0 + timedelta(minutes=minutes):%Y-%m-%dT%H:%M:%SZ}"


class LeaseTests(BoardTestCase):

    def test_finished_tasks_list_by_when_they_finished_and_who_posted_them(self):
        ids = {}
        with at(0):
            for name in ("done", "withdrawn", "open", "old"):
                ids[name] = self.board.submit("second_read", "demo", self.head,
                                              {"findings": [FINDING]}, caller=f"pr-{name}")["task_id"]
            self.board.claim(ids["done"], "lumo")
            self.board.submit_result(ids["done"], "lumo", [item()])
            self.board.claim(ids["old"], "lumo")
        with at(10):
            self.board.withdraw(ids["withdrawn"], "the branch moved on")
        with at(20):
            self.board.submit_result(ids["old"], "lumo", [item()])
        old = self.record(ids["old"])
        del old["finished_utc"]
        (self.board.dir / f"{ids['old']}.json").write_text(json.dumps(old), encoding="utf-8")
        with at(30):
            def since(minutes, poster=None):
                return {r["task_id"]: (r["state"], r["poster"], r["finished_utc"])
                        for r in self.board.list(finished_since=stamp(minutes), poster=poster)}
            self.assertEqual(since(10), {
                ids["withdrawn"]: ("withdrawn", "pr-withdrawn", stamp(10)),
                ids["old"]: ("done", "pr-old", stamp(20))})
            self.assertEqual(set(since(0)), {ids["done"], ids["withdrawn"], ids["old"]})
            self.assertEqual(set(since(0, "pr-[do]*")), {ids["done"], ids["old"]})
            self.assertEqual(since(21), {})
            self.assertEqual(self.board.peek(ids["done"])["finished_utc"], stamp(0))
            self.assertNotIn("finished_utc", self.board.peek(ids["open"]))
            with self.assertRaisesRegex(TaskError, "not UTC"):
                self.board.list(finished_since="2026-12-03")

    def test_a_worker_sees_pull_request_reads_first_until_another_read_ages(self):
        posts = [("pr-5", 1), ("pr-6", 3), ("m36-fast", 0), ("m36-fast", 2)]
        ids = []
        with mock.patch("tasks.board.secrets.token_hex", side_effect=map("{:06x}".format,
                                                                          range(1, 99))):
            for poster, minute in posts:
                with at(minute):
                    ids.append(self.board.submit("second_read", "demo", self.head,
                                                 {"findings": [FINDING]}, caller=poster)["task_id"])
        pr_old, pr_new, run_old, run_new = ids
        aging = board_records.AGING_MINUTES
        for minute, order in ((4, [pr_old, pr_new, run_old, run_new]),
                              (aging + 1, [run_old, pr_old, pr_new, run_new]),
                              (aging + 2, [run_old, pr_old, run_new, pr_new])):
            with self.subTest(minute=minute), at(minute):
                self.assertEqual([r["task_id"] for r in self.board.list("open", worker="stdio")],
                                 order)
        with at(4):
            self.assertEqual([r["task_id"] for r in self.board.list("open", 1, worker="stdio")],
                             [pr_old])

    def test_a_post_stamp_that_does_not_parse_never_ages(self):
        task = {"caller": "m36-fast", "created_utc": "yesterday", "task_id": "t"}
        self.assertTrue(board_records._claim_order(task, T0)[0])

    def test_a_claim_with_no_answer_in_its_lease_reopens_with_its_hold_and_pair(self):
        out = self.board.submit_pair("second_read", "demo", self.head, {"findings": [FINDING]},
                                     [["havne-sub-*"], ["stdio"]])
        a, b = (t["task_id"] for t in out["tasks"])
        with at(0):
            self.board.claim(b, "stdio")
        with at(59):
            self.assertEqual(self.board.peek(b)["state"], "claimed")
        with at(60):
            view = self.board.peek(b)
            row = self.board.list(worker="stdio")[0]
        self.assertEqual((view["state"], view["pair"]["other"]), ("open", a))
        self.assertEqual(view["expired_claims"],
                         [{"worker": "stdio", "claimed_utc": stamp(0), "expired_utc": stamp(60)}])
        self.assertEqual((row["task_id"], row["expired_claims"]), (b, 1))
        with at(61):
            with self.assertRaisesRegex(TaskError, "held for workers matching stdio"):
                self.board.claim(b, "havne-sub-1")
            with self.assertRaisesRegex(TaskError, f"expired at {stamp(60)}; claim it again"):
                self.board.submit_result(b, "stdio", [item()])
            self.board.claim(b, "stdio")
            self.assertEqual(self.board.submit_result(b, "stdio", [item()])["state"], "done")

    def test_a_lease_after_an_answer_finishes_on_it_and_refuses_a_late_one(self):
        task_id = self.post([FINDING, dict(FINDING, claim="count is never reset")])
        with at(0):
            self.board.claim(task_id, "lumo")
        with at(30):
            retry = self.board.submit_result(task_id, "lumo", [
                item(), item(finding=1, verdict="supported", reason="It might never be reset.")])
        self.assertEqual(retry["status"], "retry")
        with at(89):
            self.assertEqual(self.board.peek(task_id)["state"], "claimed")
        with at(90):
            view = self.board.get(task_id)
            with self.assertRaisesRegex(TaskError, f"expired at {stamp(90)}; the task is done"):
                self.board.submit_result(task_id, "lumo", [item(finding=1)])
        self.assertEqual((view["state"], view["claim_expired_utc"]), ("done", stamp(90)))
        self.assertEqual([i["finding"] for i in view["result"]["refuted"]], [0])
        self.assertEqual(view["result"]["unverified"], [{"finding": 1, "why": "the reason hedges"}])

    def test_a_lapsed_claim_from_other_board_code_reopens_without_finishing(self):
        with at(0):
            task_id = self.retry_pending()
        self.stamp_claim(task_id, "0" * 16)
        with at(60):
            view = self.board.peek(task_id)
        record = self.record(task_id)
        self.assertEqual((view["state"], record["attempts"]), ("open", []))
        self.assertEqual(len(record["claims"][0]["attempts"]), 1)

    def test_a_project_sets_its_own_lease(self):
        data = json.loads(self.projects.read_text(encoding="utf-8"))
        for bad in (0, "60", True, 1.5):
            data["projects"]["demo"]["claim_minutes"] = bad
            self.projects.write_text(json.dumps(data), encoding="utf-8")
            with self.subTest(bad=bad), self.assertRaisesRegex(ProjectError, "claim_minutes"):
                load_project("demo", self.projects)
        data["projects"]["demo"]["claim_minutes"] = 5
        self.projects.write_text(json.dumps(data), encoding="utf-8")
        task_id = self.post()
        with at(0):
            self.board.claim(task_id, "lumo")
        with at(5):
            self.board.claim(task_id, "other")
            with self.assertRaisesRegex(TaskError, "another worker holds it now"):
                self.board.submit_result(task_id, "lumo", [item()])


class CliTests(BoardTestCase):

    def run_cli(self, *argv):
        env = {"LLMORCH_RECORDS_DIR": str(self.tmp / "records"),
               "LLMORCH_PROJECTS_FILE": str(self.projects)}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out):
            code = cli.main(list(argv))
        return code, json.loads(out.getvalue())

    def test_rules_lists_the_rule_files_that_cover_each_path(self):
        code, out = self.run_cli("rules", "--project", "demo", "core/a.cpp", ".\\core\\b.h",
                                 "README.md", "core/a.cpp")
        self.assertEqual(code, 0)
        self.assertEqual(out["rules"], [{"rule": "rules/core.md",
                                         "read_from": str(self.tmp / "proj" / "rules" / "core.md"),
                                         "paths": ["core/a.cpp", "core/b.h"]}])
        self.assertEqual(out["unmatched"], ["README.md"])
        code, out = self.run_cli("rules", "--project", "demo", "../other/x.cpp")
        self.assertEqual((code, out["error"]),
                         (1, "not a path inside the project: '../other/x.cpp'"))

    def test_a_task_runs_end_to_end_through_the_cli(self):
        findings = self.tmp / "findings.json"
        findings.write_text(json.dumps([FINDING]), encoding="utf-8")
        answer = self.tmp / "items.json"
        answer.write_text(json.dumps([item()]), encoding="utf-8")
        code, sub = self.run_cli("submit", "--project", "demo", "--commit", self.head,
                                 "--findings", str(findings), "--workers", "w*")
        self.assertEqual(code, 0)
        tid = sub["task_id"]
        self.assertEqual(self.run_cli("list", "--state", "open")[1]["tasks"][0]["workers"], ["w*"])
        self.assertEqual(self.run_cli("list", "--claimable-by", "lumo")[1]["tasks"], [])
        self.assertEqual(self.run_cli("list", "--claimable-by", "w")[1]["tasks"][0]["task_id"], tid)
        self.assertEqual(self.run_cli("claim", tid, "--worker", "w")[0], 0)
        self.assertEqual(self.run_cli("submit-result", tid, str(answer), "--worker", "w")[0], 0)
        code, got = self.run_cli("get", tid, "--caller-tokens", "900")
        self.assertEqual((code, got["state"]), (0, "done"))
        since = ("list", "--finished-since", got["finished_utc"])
        self.assertEqual([t["task_id"] for t in self.run_cli(*since, "--poster", "cli")[1]["tasks"]],
                         [tid])
        self.assertEqual(self.run_cli(*since, "--poster", "pr-*")[1]["tasks"], [])

    def test_withdraw_takes_each_task_it_can_and_exits_1_naming_the_rest(self):
        tid = self.post()
        code, out = self.run_cli("withdraw", tid, "task_20260101_000000_abcdef",
                                 "--reason", "stale")
        self.assertEqual((code, out["withdrawn"]), (1, [tid]))
        self.assertIn("no task", out["refused"][0]["error"])

    def test_a_refusal_exits_1_with_its_reason(self):
        code, out = self.run_cli("get", "task_20260101_000000_abcdef")
        self.assertEqual(code, 1)
        self.assertIn("no task", out["error"])


class BoundaryTests(unittest.TestCase):

    def test_the_board_never_imports_mcp(self):
        code = "import sys, tasks.board, tasks.__main__; print(any(m == 'mcp' or m.startswith('mcp.') for m in sys.modules))"
        out = subprocess.run([sys.executable, "-c", code], cwd=REPO_ROOT, capture_output=True,
                             text=True, check=True).stdout.strip()
        self.assertEqual(out, "False")

    def test_file_sources_keep_lines_without_hunk_breaks(self):
        sources = adjudication.file_sources({"a.cpp": "int  x;\n\n  y();\n"})
        self.assertEqual(sources, {"a.cpp": ["int x;", "y();"]})


if __name__ == "__main__":
    unittest.main()
