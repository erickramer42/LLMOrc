"""`ci-wait --block` waits in the command for a commit's CI and prints its line, for a session with no inbox."""

import clean_env  # noqa: F401  # isort: skip
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import ci_block, dispatch_ci_note, dispatch_job, dispatch_run, dispatch_state  # noqa: E402
from tasks.board import TaskError  # noqa: E402
from tests import dispatch_fakes  # noqa: E402
from tests.dispatch_fakes import completed, make_config  # noqa: E402

SHA = "a" * 40
OTHER = "b" * 40
T0 = datetime(2026, 12, 23, 1, 0, tzinfo=timezone.utc)


def run(rid, status="completed", conclusion="success", sha=SHA, created="2026-12-23T00:59:00Z"):
    return {"id": rid, "workflow_id": 1, "name": "CI", "head_sha": sha, "status": status,
            "conclusion": conclusion if status == "completed" else None, "created_at": created, "run_attempt": 1, "event": "push"}


class Gh:
    def __init__(self, *passes):
        self.passes, self.reads = list(passes), 0

    def branch_runs(self, branch, etag, event=None):
        self.reads += 1
        return None, self.passes.pop(0) if len(self.passes) > 1 else self.passes[0]

    def red_jobs(self, run_id):
        return [{"name": "build (linux)"}]


class PullGh(Gh):
    """Gh that also answers for the branch's pull request: committed is the head's age in seconds, mergeable what GitHub says."""

    def __init__(self, *passes, committed=600, mergeable=None, pull=True):
        super().__init__(*passes)
        self.committed, self.mergeable, self.pull, self.asked = committed, mergeable, pull, []

    def commit_date(self, sha):
        return (T0 - timedelta(seconds=self.committed)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def branch_pull(self, branch):
        self.asked.append(branch)
        return {"number": 7, "base_ref": "dev", "mergeable": self.mergeable} if self.pull else None


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += timedelta(seconds=seconds)


class Block(unittest.TestCase):
    def wait(self, gh, **kw):
        clock = Clock()
        return ci_block.block(lambda: gh, "dispatch/x", SHA, sleep=clock.sleep, clock=clock, **kw), clock

    def test_it_waits_until_the_runs_finish_and_exits_by_the_verdict(self):
        cases = [("success", 0, "green"), ("failure", 1, "red: build (linux)")]
        for conclusion, code, tail in cases:
            with self.subTest(conclusion):
                gh = Gh([run(1, "in_progress")], [run(1, "in_progress")], [run(1, conclusion=conclusion)])
                (got, line), clock = self.wait(gh)
                self.assertEqual((got, gh.reads), (code, 3))
                self.assertEqual(line, f"CI 1 dispatch/x@{SHA[:12]}: {tail}")
                self.assertEqual(clock.now, T0 + timedelta(seconds=2 * ci_block.POLL_S))

    def test_it_gives_up_at_the_timeout_and_says_how_to_keep_waiting(self):
        (got, line), clock = self.wait(Gh([run(1, "in_progress")]), timeout_min=2)
        self.assertEqual(got, ci_block.OPEN_CODE)
        self.assertIn("no finished run in 2 min", line)
        self.assertEqual(clock.now, T0 + timedelta(minutes=2))

    def test_a_head_with_no_run_reads_its_pull_request_and_a_conflicted_one_ends_the_wait_at_once(self):
        conflict = f"CI dispatch/x@{SHA[:12]}: no CI runs while the branch conflicts with dev; merge the base in, resolve, and push"
        other = [run(1, "in_progress", sha=OTHER)]
        cases = [
            ("conflicted, head old", dict(mergeable=False), [], ci_block.CONFLICT_CODE, conflict),
            ("conflicted, runs only at another commit", dict(mergeable=False), other, ci_block.CONFLICT_CODE, conflict),
            ("mergeable unknown keeps waiting", dict(mergeable=None), [], ci_block.OPEN_CODE, "no finished run in 2 min"),
            ("clean with no run yet keeps waiting", dict(mergeable=True), [], ci_block.OPEN_CODE, "no finished run in 2 min"),
            ("conflicted but the head is young", dict(mergeable=False, committed=0), [], ci_block.OPEN_CODE, "no finished run in 2 min"),
            ("conflicted, no open pull request", dict(mergeable=False, pull=False), [], ci_block.OPEN_CODE, "no finished run in 2 min"),
            ("a dispatch wait on a conflicted, old head keeps waiting", dict(mergeable=False, dispatch=True), [], ci_block.OPEN_CODE,
             "no finished run in 2 min"),
            ("a wait on a given run on a conflicted, old head keeps waiting", dict(mergeable=False, run_id=9), [], ci_block.OPEN_CODE,
             "no finished run in 2 min"),
        ]
        for name, kw, runs, want_code, want in cases:
            with self.subTest(name):
                wait_kw = {k: kw.pop(k) for k in ("dispatch", "run_id") if k in kw}
                gh = PullGh(runs, **kw)
                (got, line), clock = self.wait(gh, timeout_min=2, **wait_kw)
                self.assertEqual(got, want_code)
                self.assertIn(want, line)
                self.assertEqual(clock.now, T0 + (timedelta(0) if want_code == ci_block.CONFLICT_CODE else timedelta(minutes=2)))

    def test_a_run_at_the_head_is_waited_for_even_when_the_pull_request_is_conflicted(self):
        gh = PullGh([run(1, "in_progress")], [run(1, conclusion="success")], mergeable=False)
        (got, line), _ = self.wait(gh)
        self.assertEqual((got, gh.asked), (0, []))
        self.assertTrue(line.endswith("green"))

    def test_a_later_commits_run_ends_the_wait_and_an_unreadable_github_is_not_a_verdict(self):
        later = [run(1, "in_progress"), run(2, "in_progress", sha=OTHER, created="2026-12-23T01:00:30Z")]
        (got, line), _ = self.wait(Gh(later))
        self.assertEqual(got, ci_block.OPEN_CODE)
        self.assertIn("a later commit's run started", line)

        class Down(Gh):
            def branch_runs(self, branch, etag, event=None):
                raise TaskError("gh api GET failed: 502")

        (got, line), _ = self.wait(Down())
        self.assertEqual(got, ci_block.OPEN_CODE)
        self.assertIn("could not be read: gh api GET failed: 502", line)


class JobNote(unittest.TestCase):
    def test_a_job_that_pushes_is_told_the_blocking_command_and_a_report_job_is_not(self):
        cfg = type("Cfg", (), {"project": "demo", "end_at_push": False})()
        text = dispatch_ci_note.ci_note(cfg, {"branch": "dispatch/x"})
        for part in ("scripts/run_tasks.py ci-wait --project demo --branch dispatch/x", "--block", "has no inbox"):
            with self.subTest(part=part):
                self.assertIn(part, text)
        self.assertEqual(dispatch_ci_note.ci_note(cfg, {"branch": "dispatch/x", "report": True}), "")
        self.assertTrue(dispatch_job.prompt("Task: x", (), None, text).endswith(text))

    def test_the_runner_gives_the_client_the_note_in_its_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_config(Path(tmp))
            rec = dispatch_state.new_record("x", "task", "do x", "sonnet", "high", False, None)
            rec["lane"] = "dispatch1"
            seen = []

            def client(cfg_, rec_, lane, tree, text, *a, **k):
                seen.append(text)
                return dispatch_job.Client(0, None, 5)

            with mock.patch("tasks.dispatch_run.dispatch_env.build", return_value=mock.Mock()), \
                    mock.patch("tasks.dispatch_run.dispatch_job.make_worktree", return_value=Path(tmp) / "t"), \
                    mock.patch("tasks.dispatch_run.dispatch_job.footer", return_value="You are dispatch1."), \
                    mock.patch("tasks.dispatch_run.dispatch_job.run_client", side_effect=client), \
                    mock.patch("tasks.dispatch_run.dispatch_job.dirty", return_value=False), \
                    mock.patch("tasks.dispatch_run.dispatch_job.free_gb", return_value=None), \
                    mock.patch("tasks.dispatch_run.dispatch_gate.probe", return_value=None), \
                    mock.patch("tasks.dispatch_run._finish", return_value={"state": "draft"}), \
                    mock.patch("tasks.dispatch_run._pushed", return_value=None):
                dispatch_run.run_job(cfg, mock.Mock(), rec, mock.Mock(), lambda key, text: text, run=lambda cmd, **k: completed("1"),
                                     fill=lambda: None)
        self.assertEqual(len(seen), 1)
        self.assertIn("ci-wait --project demo --branch dispatch/x", seen[0])


def setUpModule():
    dispatch_fakes.unguarded()


if __name__ == "__main__":
    unittest.main()
