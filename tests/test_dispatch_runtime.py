"""A job's pinned snapshot: one per sha, kept across a pull while a job reads it, pruned once unused, and the runner and hooks run from it."""

import clean_env  # noqa: F401  # isort: skip
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tasks import dispatch_env, dispatch_run, dispatch_runtime, dispatch_state  # noqa: E402
from tests.dispatch_fakes import completed, make_config  # noqa: E402


def running(rec):
    return rec["state"] == "running"


class Snapshots(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.orc = self.root / "orc"
        (self.orc / "tasks").mkdir(parents=True)
        self.git("init", "-q", "-b", "dev")
        self.git("config", "user.email", "t@example.invalid")
        self.git("config", "user.name", "t")
        self.commit("A")
        self.cfg = make_config(self.root)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.orc), *args], capture_output=True, text=True, check=True).stdout

    def commit(self, text):
        (self.orc / "tasks" / "code.py").write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", text)

    def job(self, item, tree, state="running"):
        rec = dispatch_state.new_record(item, "task", "t", "sonnet", "low", False, None)
        rec.update(state=state, runtime=str(tree))
        return rec

    def test_a_job_started_before_the_pull_keeps_reading_its_snapshot(self):
        old = dispatch_runtime.pin(self.cfg, root=self.orc)
        self.assertEqual((old / "tasks" / "code.py").read_text(encoding="utf-8"), "A")
        self.assertTrue((old / dispatch_env.MARKER).is_file())
        self.assertEqual(dispatch_runtime.pin(self.cfg, root=self.orc), old)
        self.commit("B")
        new = dispatch_runtime.pin(self.cfg, root=self.orc)
        self.assertNotEqual(new, old)
        self.assertEqual((old / "tasks" / "code.py").read_text(encoding="utf-8"), "A")
        self.assertEqual((new / "tasks" / "code.py").read_text(encoding="utf-8"), "B")
        jobs = [self.job("a", old), self.job("b", new)]
        self.assertEqual(dispatch_runtime.prune(self.cfg, jobs, root=self.orc, live=running), [])
        self.assertTrue(old.is_dir() and new.is_dir())

    def test_a_snapshot_is_pruned_once_no_live_job_uses_it(self):
        old = dispatch_runtime.pin(self.cfg, root=self.orc)
        self.commit("B")
        new = dispatch_runtime.pin(self.cfg, root=self.orc)
        jobs = [self.job("a", old, "merged"), self.job("b", new)]
        self.assertEqual(dispatch_runtime.prune(self.cfg, jobs, root=self.orc, live=running), [old])
        self.assertFalse(old.exists())
        self.assertTrue(new.is_dir())
        self.assertNotIn(old.name, self.git("worktree", "list"))
        self.assertEqual(dispatch_runtime.prune(self.cfg, [], root=self.orc, keep=[new], live=running), [])
        self.assertEqual(dispatch_runtime.prune(self.cfg, [], root=self.orc, live=running), [new])
        self.assertEqual(list(dispatch_runtime.folder(self.cfg).iterdir()), [])

    def test_a_half_made_snapshot_is_made_again_and_a_failed_git_refuses_the_pin(self):
        sha = self.git("rev-parse", "HEAD").strip()
        half = dispatch_runtime.folder(self.cfg) / sha[:12]
        half.mkdir(parents=True)
        self.assertEqual(dispatch_runtime.pin(self.cfg, root=self.orc), half)
        self.assertEqual((half / "tasks" / "code.py").read_text(encoding="utf-8"), "A")
        with self.assertRaisesRegex(dispatch_runtime.PinError, "could not read HEAD"):
            dispatch_runtime.pin(self.cfg, run=lambda *a, **k: completed("", code=128), root=self.orc)


class Runner(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root)
        self.rec = dispatch_state.new_record("x", "task", "t", "sonnet", "low", False, None)

    def test_the_runner_starts_in_its_snapshot_with_the_checkouts_projects_file_and_records(self):
        tree = self.root / "runtime" / "abc"
        popen = mock.Mock(return_value=mock.Mock(pid=5))
        self.assertEqual(dispatch_run.spawn(self.cfg, self.rec, popen, pin=lambda cfg: tree), 5)
        kw = popen.call_args.kwargs
        self.assertEqual((kw["cwd"], self.rec["runtime"]), (str(tree), str(tree)))
        self.assertEqual(kw["env"]["LLMORCH_PROJECTS_FILE"], str(self.cfg.projects_file))
        self.assertEqual(kw["env"]["LLMORCH_RECORDS_DIR"], str(dispatch_run.records_dir()))
        rec = dict(self.rec, runtime=None)
        dispatch_run.spawn(self.cfg, rec, popen)
        self.assertEqual(popen.call_args.kwargs["cwd"], str(dispatch_run.REPO_ROOT))
        self.assertNotIn("LLMORCH_RECORDS_DIR", popen.call_args.kwargs["env"])

    def test_a_snapshot_git_cannot_make_blocks_the_start_for_its_one_retry(self):
        with mock.patch.object(dispatch_runtime, "pin", side_effect=dispatch_runtime.PinError("git said no")) as pin:
            with self.assertRaises(dispatch_runtime.PinError):
                dispatch_run.spawn(self.cfg, self.rec, subprocess.Popen)
            pin.assert_called_once_with(self.cfg)
            with mock.patch.object(dispatch_run, "spawn", side_effect=lambda cfg, rec, popen: dispatch_runtime.pin(cfg)):
                self.assertFalse(dispatch_run.launch(self.cfg, self.rec, mock.Mock()))
        got = dispatch_state.read_all(self.cfg.state_dir)[0]
        self.assertEqual((got["state"], got["transient"]), ("blocked", True))
        self.assertIn("git said no", got["note"])

    def test_the_jobs_hooks_run_from_the_snapshot_the_runner_runs_from(self):
        tree = self.root / "runtime" / "abc"
        (tree / "plugin" / "hooks").mkdir(parents=True)
        (tree / "plugin" / "hooks" / "deny_commands.py").write_text("", encoding="utf-8")
        (tree / dispatch_env.MARKER).write_text("abc\n", encoding="utf-8")
        with mock.patch.object(dispatch_env, "REPO_ROOT", tree):
            files = dispatch_env.build(self.cfg, self.rec, lambda *a, **k: completed(""))
        data = json.loads(files.settings.read_text(encoding="utf-8"))
        commands = [h["command"] for g in data["hooks"]["PreToolUse"] for h in g["hooks"]]
        self.assertTrue(commands and all(tree.as_posix() in c for c in commands if "deny_commands.py" in c), commands)


if __name__ == "__main__":
    unittest.main()
