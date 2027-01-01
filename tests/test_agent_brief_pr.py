"""agent_tools brief --pr with fake gh and git answers, review records and a temp project: no network, no writes."""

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
from urllib.parse import unquote

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import brief, brief_pr, lane_config  # noqa: E402

PR = 254
BRANCH = "fix/no-22-rows"
HEAD = "d23b83eb" + "b" * 32
MAIN_SHA = "8265ca9f" + "c" * 32
TREE = "D:/src/app/.trees/no-22-rows"
PORCELAIN = f"worktree D:/src/app\nHEAD {MAIN_SHA}\ndetached\n\nworktree {TREE}\nHEAD {HEAD}\nbranch refs/heads/{BRANCH}\n"
PORCELAIN_FREE = f"worktree D:/src/app\nHEAD {MAIN_SHA}\ndetached\n"
TEMPLATE = ["lane {lane}", "task {task}", "tools {tools_dir}"]
SILENT = ("You are {lane}. SILENT TERMINAL from your first turn (owner): print nothing in your terminal: "
          "no plans, no progress, no \"waiting\" lines, no CI results, no recap, no reply to callbacks "
          "or harness nudges (end such turns with no text at all). Status goes to havne1 by "
          "SendMessage only (one line when waiting >15 min on CI or blocked). Your only terminal text "
          "ever is the last line: `Reported to havne1: <branch>@<sha>.`")


def run_row(name: str, conclusion: str, sha: str, run_id: int) -> dict:
    return {"id": run_id, "workflow_id": 1, "name": name, "status": "completed", "conclusion": conclusion,
            "head_sha": sha, "created_at": "2026-12-12T16:00:00Z", "event": "push"}


def job_row(job_id: int, name: str) -> dict:
    return {"id": job_id, "name": name, "status": "completed", "conclusion": "failure",
            "steps": [{"name": "Run", "conclusion": "failure"}]}


class FakeRepo:
    commit = HEAD

    def at(self, commit):
        return self

    def lines(self, path):
        return None if path == "gone.cpp" else ["int x;", "the quoted code", "int y;"]


class Fake:
    """subprocess.run for gh pr view, gh api GET and git worktree list and status; anything else fails the test."""

    def __init__(self, state="OPEN", porcelain=PORCELAIN, fail="", pr_jobs=None, main_red=True, main_jobs=None):
        self.state, self.porcelain, self.fail, self.calls = state, porcelain, fail, []
        self.pr_jobs = pr_jobs if pr_jobs is not None else [(71, "clang-tidy"), (72, "linux build")]
        self.main_red = main_red
        self.main_jobs = main_jobs if main_jobs is not None else [(81, "clang-tidy")]

    def __call__(self, args, **_):
        self.calls.append(list(args))
        if self.fail and self.fail in " ".join(args):
            return self._out(b"", 1, b"HTTP 502")
        if args[:3] == ["gh", "pr", "view"]:
            return self._ok({"headRefName": BRANCH, "headRefOid": HEAD, "state": self.state,
                             "isCrossRepository": False, "title": "Handle zero-row operations"})
        if args[0] == "git" and args[3:] == ["worktree", "list", "--porcelain"]:
            return self._out(self.porcelain.encode(), 0)
        if args[0] == "git" and args[3:] == ["status", "--porcelain"]:
            return self._out(b"", 0)
        if args[1:4] != ["api", "-X", "GET"]:
            raise AssertionError(f"read only: {args}")
        return self._api(unquote(args[4].split("repos/{owner}/{repo}/", 1)[1]))

    def _api(self, path: str):
        if path.startswith("pulls/"):
            return self._ok({"number": PR, "state": "open", "head": {"ref": BRANCH, "sha": HEAD}})
        if path.startswith("actions/runs?branch=main"):
            return self._ok({"workflow_runs": [run_row("CI", "failure" if self.main_red else "success",
                                                       MAIN_SHA, 5)]})
        if path.startswith("actions/runs?branch="):
            return self._ok({"workflow_runs": [run_row("CI", "failure", HEAD, 301)]})
        if path.endswith("/jobs?per_page=100"):
            jobs = self.pr_jobs if "/301/" in path else self.main_jobs
            return self._ok({"jobs": [job_row(i, n) for i, n in jobs]})
        if path.startswith("actions/jobs/") and path.endswith("/logs"):
            job_id = path.split("/")[2]
            return self._out(f"##[group]Run\n##[error]error in job {job_id}\n".encode(), 0)
        raise AssertionError(f"unexpected gh call {path}")

    def _ok(self, answer):
        return self._out(json.dumps(answer).encode(), 0)

    @staticmethod
    def _out(out: bytes, code: int, err: bytes = b""):
        return SimpleNamespace(returncode=code, stdout=out, stderr=err)


def standing(file: str, severity: str = "blocker", claim: str = "") -> dict:
    return {"severity": severity, "file": file, "quote": "the quoted code", "claim": claim or f"claim about {file}"}


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "proj" / "state").mkdir(parents=True)
        (self.dir / "profile").mkdir()
        self.records = self.dir / "records"
        self.write_template(TEMPLATE)
        (self.dir / "proj" / "state" / "coordination.md").write_text(
            "## Sessions\n\n| Session | Model | Task |\n|---|---|---|\n| havne3 | Opus | on #254 |\n", encoding="utf-8")
        (self.dir / "projects.json").write_text(json.dumps({"projects": {"havne": {
            "root": "proj", "github": "o/p", "profile": "profile"}}}), encoding="utf-8")
        self.write_items([standing("app/bt.cpp", "concern"), standing("gone.cpp"), standing("core/rows.cpp")])
        for target in (mock.patch.object(brief_pr.review, "repo_at", lambda proj, head: FakeRepo()),
                       mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.dir / "projects.json"),
                                                    "LLMORCH_RECORDS_DIR": str(self.records)})):
            target.start()
            self.addCleanup(target.stop)

    def write_template(self, template: list[str]):
        (self.dir / "profile" / "lanes.json").write_text(json.dumps({"template": template, "board": {
            "file": "state/coordination.md", "section": "## Sessions", "max_lines": 40,
            "max_line_chars": 400}}), encoding="utf-8")

    def write_items(self, items: list[dict]):
        folder = self.records / "pr_reviews"
        folder.mkdir(parents=True, exist_ok=True)
        data = {"repo": "o/p", "pr": PR, "head": HEAD, "standing": items,
                "review": {"event": "REQUEST_CHANGES", "posted_utc": "2026-12-12T10:00:00Z"}}
        (folder / f"o__p_pr{PR}_{HEAD[:12]}.json").write_text(json.dumps(data), encoding="utf-8")

    def brief(self, *argv, fake=None):
        fake = fake or Fake()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("subprocess.run", fake), mock.patch("agent_tools.bounded.run", fake), (
                contextlib.redirect_stdout(out)), contextlib.redirect_stderr(err):
            try:
                status = cli.main(["brief", "--project", "havne", "--lane", "havne3", *(argv or ("--pr", str(PR)))])
            except SystemExit as exc:
                status = exc.code
        return status, out.getvalue(), err.getvalue(), fake

    def task(self, **kw) -> str:
        status, out, err, _ = self.brief(fake=Fake(**kw))
        self.assertEqual((status, err), (0, ""))
        return out.split("\n", 1)[1].removeprefix("task ").rsplit("\ntools ", 1)[0]


class TaskTest(Case):
    def test_the_task_is_the_pull_requests_facts_with_holding_items_and_red_jobs(self):
        self.assertEqual(self.task().splitlines(), [
            f"fix pull request #{PR} Handle zero-row operations (branch {BRANCH}, head d23b83eb).",
            f"worktree: {TREE} (on the branch at d23b83eb, clean)",
            f"fix: git refuses a second checkout of {BRANCH}: work in {TREE}, or name the lane to stop and "
            "release it (havne3); never remove a locked or dirty worktree",
            "review items holding at the head (2):",
            "- blocker core/rows.cpp:2: claim about core/rows.cpp",
            "- concern app/bt.cpp:2: claim about app/bt.cpp",
            "ci red now:",
            "- clang-tidy: error in job 71 [also red on main at 8265ca9f]",
            "- linux build: error in job 72"])

    def test_a_job_red_on_the_pull_request_only_carries_no_main_mark(self):
        text = self.task(main_red=False)
        self.assertIn("- clang-tidy: error in job 71", text.splitlines())
        self.assertNotIn("main", text)

    def test_a_branch_no_worktree_holds_has_no_fix_line(self):
        text = self.task(porcelain=PORCELAIN_FREE)
        self.assertIn("worktree: no holder", text)
        self.assertNotIn("fix:", text)

    def test_an_unreadable_part_says_so_and_the_rest_stands(self):
        for fail, part in (("branch=main", "(main not read: "), ("jobs?per_page", "ci: not read (")):
            with self.subTest(fail=fail):
                text = self.task(fail=fail)
                self.assertIn(part, text)
                self.assertIn("review items holding at the head (2):", text)
        (self.records / "pr_reviews" / f"o__p_pr{PR}_{HEAD[:12]}.json").unlink()
        self.assertIn("review items: not read (no posted review of #254 in the records)", self.task())

    def test_a_merged_pull_request_or_one_gh_cannot_read_is_refused_with_the_reason(self):
        status, out, err, _ = self.brief(fake=Fake(state="MERGED"))
        self.assertEqual((status, out), (2, ""))
        self.assertIn("pull request #254 is merged: there is nothing to fix", err)
        status, out, err, _ = self.brief(fake=Fake(fail="pr view"))
        self.assertEqual((status, out), (2, ""))
        self.assertIn("cannot read pull request #254: ", err)


class SizeTest(Case):
    def test_the_task_stays_under_its_cap_however_much_the_pull_request_has(self):
        self.write_items([standing(f"core/file{i}.cpp", claim="a long claim " * 20) for i in range(40)])
        jobs = [(1000 + i, f"job number {i} " + "x" * 80) for i in range(12)]
        with mock.patch.object(brief_pr, "ITEMS_SHOWN", 40), mock.patch.object(brief_pr, "JOBS_SHOWN", 12):
            text = self.task(pr_jobs=jobs)
        self.assertLessEqual(len(text.encode("utf-8")), brief_pr.TASK_BYTES)
        self.assertIn("more", text)
        self.assertIn("ci 254", text)


class ExclusiveTest(Case):
    def test_task_file_and_pr_are_one_or_the_other(self):
        task = self.dir / "t.txt"
        task.write_text("do it", encoding="utf-8")
        for argv in (["--pr", str(PR), "--task-file", str(task)], []):
            with self.subTest(argv=argv):
                err = io.StringIO()
                with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as raised:
                    cli.main(["brief", "--project", "havne", "--lane", "havne3", *argv])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("--pr", err.getvalue())
        with self.assertRaisesRegex(lane_config.LaneConfigError, "the task once"):
            brief.build(cli._lane_project("havne"), "havne3", str(task), PR)

    def test_a_task_file_footer_is_byte_identical(self):
        task = self.dir / "t.txt"
        task.write_text("fix/x: leftovers\n", encoding="utf-8")
        fake = Fake()
        status, out, err, _ = self.brief("--task-file", str(task), fake=fake)
        self.assertEqual((status, err, fake.calls), (0, "", []))
        self.assertEqual(out, f"lane havne3\ntask fix/x: leftovers\ntools {REPO_ROOT.as_posix()}\n")


class ProfileBriefTest(Case):
    GROWTH = ("Extend an existing case or table first: kill a mutant with an assertion in an existing case, "
              "and add a new case only where none fits.")

    def test_each_profiles_job_brief_and_fix_brief_carry_the_test_growth_line_last(self):
        task = self.dir / "t.txt"
        task.write_text("fix/x: leftovers\n", encoding="utf-8")
        for profile in ("llmorch", "havne"):
            self.write_template(json.loads((REPO_ROOT / "profiles" / profile / "lanes.json").read_text(encoding="utf-8"))["template"])
            for kind, argv in (("job", ("--task-file", str(task))), ("fix", ())):
                with self.subTest(profile=profile, kind=kind):
                    status, out, err, _ = self.brief(*argv)
                    self.assertEqual((status, err), (0, ""))
                    self.assertEqual(out.splitlines()[-1], self.GROWTH)
                    self.assertIn("SILENT TERMINAL", out.splitlines()[0])


class ProfileTest(unittest.TestCase):
    def test_the_havne_template_prechecks_before_landing_and_keeps_the_silent_terminal_text(self):
        config = json.loads((REPO_ROOT / "profiles" / "havne" / "lanes.json").read_text(encoding="utf-8"))
        head, read, tools, _growth = config["template"]
        self.assertEqual(head, SILENT)
        self.assertIn("do this one task: {task}", read)
        self.assertLess(tools.index("precheck (bare = origin/main..HEAD)"), tools.index("land.sh pr"))
        self.assertIn("owner <PR>", tools)
        self.assertIn("round for", tools)


if __name__ == "__main__":
    unittest.main()
