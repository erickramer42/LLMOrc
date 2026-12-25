"""agent_tools prs with fake gh answers, temp PR review records, holds and projects.json."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import io
import json
import os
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
from agent_tools import prs  # noqa: E402
from tasks import dispatch_state, pr_escalate  # noqa: E402
from tasks.pr_github import Checks  # noqa: E402

GITHUB = "owner/app"
HEAD7, HEAD9, OLD = "a1" * 20, "b2" * 20, "c3" * 20


def check_run(name: str, conclusion: str | None, run_id: int, suite: int) -> dict:
    return {"id": run_id, "name": name, "status": "completed" if conclusion else "in_progress",
            "conclusion": conclusion, "check_suite": {"id": suite},
            "app": {"slug": "github-actions"}, "started_at": f"2026-12-06T10:00:{run_id:02d}Z"}


RUNS = {HEAD7: [check_run("build", "success", 1, 11), check_run("tidy", "failure", 2, 11),
                check_run("macOS build", "cancelled", 3, 12)],
        HEAD9: [check_run("build", "success", 4, 13), check_run("tests", None, 5, 13)]}


class FakeGh:
    """subprocess.run for gh: the open pull requests, each head's check runs,
    no statuses and no workflow runs; a canceled job never had a runner."""

    def __init__(self, pulls=None, fail=None):
        self.pulls = pulls if pulls is not None else [
            {"number": 9, "headRefOid": HEAD9, "isDraft": False, "mergeStateStatus": "BLOCKED"},
            {"number": 7, "headRefOid": HEAD7, "isDraft": False, "mergeStateStatus": "DIRTY"}]
        self.fail, self.calls = fail, []

    def __call__(self, args, **_):
        self.calls.append(args)
        if self.fail and self.fail in " ".join(args):
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"HTTP 502")
        if args[1:3] == ["pr", "list"]:
            return self._ok(self.pulls)
        path = args[4].split(f"repos/{GITHUB}/", 1)[1]
        if path.partition("?")[0].endswith("/status"):
            return self._ok({"statuses": []})
        if "/check-runs?" in path:
            runs = RUNS.get(path.split("/")[1], [])
            return self._ok({"check_runs": runs, "total_count": len(runs)})
        if path.startswith("actions/runs?"):
            return self._ok({"workflow_runs": [], "total_count": 0})
        if path.startswith("actions/jobs/"):
            return self._ok({"runner_name": None, "steps": []})
        raise AssertionError(f"unexpected gh call {args}")

    @staticmethod
    def _ok(answer) -> SimpleNamespace:
        return SimpleNamespace(returncode=0, stdout=json.dumps(answer).encode(), stderr=b"")


def record(folder: Path, number: int, head: str, event: str, **review_) -> None:
    out = folder / "pr_reviews"
    out.mkdir(parents=True, exist_ok=True)
    data = {"repo": GITHUB, "pr": number, "head": head,
            "review": {"event": event, "posted_utc": "2026-12-06T09:00:00Z"} | review_}
    (out / f"owner__app_pr{number}_{head[:12]}.json").write_text(json.dumps(data),
                                                                 encoding="utf-8")


class Run(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.records = self.dir / "records"
        self.records.mkdir()
        self.projects = self.dir / "projects.json"
        self.projects.write_text(json.dumps({"projects": {"app": {
            "root": str(self.dir), "github": GITHUB, "unrun_cancels": ["macOS"]}}}),
            encoding="utf-8")
        env = {"LLMORCH_RECORDS_DIR": str(self.records),
               "LLMORCH_PROJECTS_FILE": str(self.projects)}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_prs(self, *argv, gh=None):
        gh = gh or FakeGh()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(prs.subprocess, "run", gh), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            status = cli.main(["prs", *argv])
        return status, out.getvalue(), err.getvalue(), gh


class LinesTest(Run):
    def test_one_line_per_open_pull_request_move_and_merge_state_after_the_head(self):
        record(self.records, 7, OLD, "REQUEST_CHANGES")
        record(self.records, 9, HEAD9, "APPROVE")
        (self.records / "pr_holds.json").write_text(
            json.dumps({"app": {"7": "waiting on a design call"}}), encoding="utf-8")
        status, out, _, _ = self.run_prs()
        self.assertEqual(status, 0)
        self.assertEqual(out.splitlines()[1:], [
            "#7 a1a1a1a1 move: author DIRTY | red 1: tidy | 0 pending, 1 excused | "
            "review REQUEST_CHANGES at c3c3c3c3 (not the head) | hold: waiting on a design call",
            "#9 b2b2b2b2 move: owner BLOCKED | red 0 | 1 pending | review APPROVE at the head"])

    def test_a_review_held_for_its_text_reads_as_held_and_not_posted_with_its_text_hold(self):
        record(self.records, 9, HEAD9, "REQUEST_CHANGES", text_held=True, id=4)
        (self.records / "text_holds.json").write_text(json.dumps({"app": {
            "7": {"head": HEAD7, "what": "the comment", "digest": "d", "released": "d", "waits": "checks failed"},
            "9": {"head": HEAD9, "what": "the REQUEST_CHANGES review", "digest": "e"}}}), encoding="utf-8")
        _, out, _, _ = self.run_prs("--project", "app")
        seven, nine = out.splitlines()[1:]
        self.assertIn("| hold: text check: the comment held for a person at a1a1a1a1a1a1", seven)
        self.assertIn("move: reviewer", nine)
        self.assertIn("review REQUEST_CHANGES held for its text at the head, not posted | hold: text check: the "
                      "REQUEST_CHA", nine)

    def test_the_project_excuses_its_unrun_cancels_and_a_bare_repo_excuses_none(self):
        _, out, _, _ = self.run_prs("--project", "app")
        self.assertIn("red 1: tidy | 0 pending, 1 excused", out)
        self.projects.write_text(json.dumps({"projects": {}}), encoding="utf-8")
        _, out, _, _ = self.run_prs("--repo", GITHUB)
        self.assertIn("red 2: tidy, macOS build | 0 pending |", out)
        self.assertIn("no project names it", out.splitlines()[0])

    def test_a_pull_request_with_a_live_dispatch_job_says_fix_round_running(self):
        state_dir = self.dir / "dispatch"
        for item, pr, state in (("fix-seven", 7, "running"), ("fix-nine", 9, "finished")):
            rec = dispatch_state.new_record(item, "fix", "t", "m", "low", False, None) | {
                "pr": pr, "state": state, "runner_pid": os.getpid()}
            dispatch_state.write(state_dir, rec)
        with mock.patch.object(prs.dispatch_config, "load", return_value=SimpleNamespace(state_dir=state_dir)):
            _, out, _, _ = self.run_prs("--project", "app")
            _, js, _, _ = self.run_prs("--project", "app", "--json")
        lines = out.splitlines()
        self.assertTrue(lines[1].endswith("| fix round running"), lines[1])
        self.assertNotIn("fix round running", lines[2])
        self.assertEqual({p["pr"]: p["fix_running"] for p in json.loads(js)["pulls"]}, {7: True, 9: False})

    def test_gh_is_only_asked_to_read(self):
        _, _, _, gh = self.run_prs()
        api = [c for c in gh.calls if c[1] == "api"]
        self.assertTrue(api)
        self.assertTrue(all(c[2:4] == ["-X", "GET"] for c in api), api)
        with self.assertRaises(prs.TaskError):
            prs.Gh(GITHUB, run=gh)._api("pulls/7/reviews", "POST", {"event": "APPROVE"})

    def test_json_gives_every_check_and_the_review(self):
        record(self.records, 9, HEAD9, "COMMENT", for_owner=True)
        status, out, _, _ = self.run_prs("--json")
        self.assertEqual(status, 0)
        pulls = {p["pr"]: p for p in json.loads(out)["pulls"]}
        self.assertEqual(pulls[7]["red"], ["tidy=failure"])
        self.assertEqual(pulls[7]["excused"], ["macOS build"])
        self.assertIsNone(pulls[7]["review"])
        self.assertEqual((pulls[9]["move"], pulls[9]["review"]["at_head"]), ("owner", True))

    def test_what_cannot_be_answered_exits_two_and_says_why(self):
        status, out, err, _ = self.run_prs(gh=FakeGh(fail="pr list"))
        self.assertEqual((status, out), (2, ""))
        self.assertIn("gh pr list failed: HTTP 502", err)
        status, _, err, _ = self.run_prs(gh=FakeGh(fail="check-runs"))
        self.assertEqual(status, 2)
        self.assertIn("check-runs", err)
        (self.records / "pr_reviews").mkdir()
        (self.records / "pr_reviews" / f"owner__app_pr7_{HEAD7[:12]}.json").write_text(
            "{", encoding="utf-8")
        status, _, err, _ = self.run_prs()
        self.assertEqual(status, 2)

    def test_the_digest_stays_near_1_kb_and_counts_what_it_cut(self):
        many = [{"number": n, "headRefOid": HEAD7, "isDraft": False, "mergeStateStatus": "CLEAN"}
                for n in range(1, 31)]
        _, out, _, _ = self.run_prs(gh=FakeGh(pulls=many))
        self.assertLessEqual(len(out.encode("utf-8")), 1100)
        self.assertRegex(out.splitlines()[-1], r"^\.\.\. \d+ more pull requests: --json lists all$")


def pull(event=None, at_head=True, failed=(), pending=(), passed=("build=success",),
         hold=None, draft=False, failed_read=False, auto_merge=False, **review_) -> prs.Pull:
    rec = None if event is None else {
        "head": HEAD7 if at_head else OLD, **{k: v for k, v in review_.items() if k == "attribution_hold"},
        "review": {"event": event, "posted_utc": "x",
                   **{k: v for k, v in review_.items() if k != "attribution_hold"}}}
    return prs.Pull(7, HEAD7, draft, "CLEAN", Checks(list(passed), list(pending), list(failed), []),
                    rec, hold, failed_read, auto_merge)


class WhoseTest(unittest.TestCase):
    def test_whose_move(self):
        cases = [
            ("a draft", pull(draft=True), "author"),
            ("red, even approved at the head", pull("APPROVE", failed=["tidy=failure"]), "author"),
            ("held for the owner", pull(hold=pr_escalate.HOLD + "decide it"), "owner"),
            ("held otherwise", pull("APPROVE", hold="a design call"), "reviewer"),
            ("an approval held for its text", pull("APPROVE", text_held=True), "reviewer"),
            ("approved at the head", pull("APPROVE"), "owner"),
            ("approved with auto-merge set", pull("APPROVE", auto_merge=True), "checks"),
            ("changes requested at the head", pull("REQUEST_CHANGES"), "author"),
            ("refused text after the approval", pull("APPROVE", attribution_hold={"d": 1}),
             "author"),
            ("concerns for the owner", pull("COMMENT", for_owner=True), "owner"),
            ("a read in part", pull("COMMENT", read_in_part=True), "reviewer"),
            ("a failed read", pull("COMMENT", failed_read=True), "reviewer"),
            ("a COMMENT to answer", pull("COMMENT"), "author"),
            ("a review of an older head, checks running",
             pull("REQUEST_CHANGES", at_head=False, pending=["tests=in_progress"]), "checks"),
            ("no checks at all", pull(passed=()), "checks"),
            ("green with no review at the head", pull("APPROVE", at_head=False), "reviewer"),
        ]
        for why, case, move in cases:
            with self.subTest(why):
                self.assertEqual(prs.whose(case), move)


if __name__ == "__main__":
    unittest.main()
