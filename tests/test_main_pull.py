import clean_env  # noqa: F401  # isort: skip
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("main_pull", ROOT / "scripts" / "main_pull.py")
main_pull = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(main_pull)
from tasks import pr_service  # noqa: E402

REAL_LIVE_RUNNERS = main_pull.live_runners

HEAD, TARGET = "a" * 40, "b" * 40
GREEN = [{"databaseId": 7, "status": "completed", "conclusion": "success", "headSha": TARGET}]
SERVER_IMPORTS = """
import pathlib, sys
import mcp_server.__main__, mcp_server.http_server, mcp_server.server, mcp_server.web
root = pathlib.Path.cwd().resolve()
for module in list(sys.modules.values()):
    path = getattr(module, "__file__", None)
    if path and pathlib.Path(path).resolve().is_relative_to(root):
        print(pathlib.Path(path).resolve().relative_to(root).as_posix())
"""
CLAIM = {"tasks": [{"task_id": "task_20261203_000000_abcdef", "worker": "stdio"}]}


class FakeRun:
    def __init__(self):
        self.replies = {
            ("git", "symbolic-ref"): (0, "dev"),
            ("git", "fetch"): (0, ""),
            ("git", "rev-parse", "HEAD"): (0, HEAD),
            ("git", "rev-parse", "origin/dev"): (0, TARGET),
            ("git", "merge-base"): (0, ""),
            ("git", "rev-list"): (0, TARGET),
            ("gh", "run"): (0, json.dumps(GREEN)),
            ("git", "diff"): (0, "README.md\ntasks/pr_watch.py"),
            ("tasks", "list"): (0, json.dumps({"tasks": []})),
            ("git", "merge", "--ff-only"): (0, ""),
        }
        self.calls = []

    def __call__(self, args, env=None):
        self.calls.append((args, env))
        key = tuple(args[2:4]) if args[0] == sys.executable else None
        for prefix, (code, out) in sorted(self.replies.items(), key=lambda kv: -len(kv[0])):
            if key == prefix or tuple(args[:len(prefix)]) == prefix:
                if isinstance(code, Exception):
                    raise code
                if isinstance(out, list):
                    out = out.pop(0) if len(out) > 1 else out[0]
                return subprocess.CompletedProcess(args, code, out, "boom" if code else "")
        raise AssertionError(f"unexpected command {args}")

    def ran(self, *prefix):
        return [env for args, env in self.calls if tuple(args[:len(prefix)]) == prefix]


class FakeHold:
    """Stands in for the pool locks: refuses as a running pass, or records
    the commands run while held."""

    def __init__(self, run, busy=False):
        self.run, self.busy, self.inside = run, busy, None

    @contextlib.contextmanager
    def __call__(self):
        if self.busy:
            raise main_pull.Refused("a worker-pool pass for havne is running")
        start = len(self.run.calls)
        yield
        self.inside = [args[:3] for args, _ in self.run.calls[start:]]


class RunTimeoutTests(unittest.TestCase):

    def test_a_git_or_gh_call_is_bounded_and_a_ci_watch_is_not(self):
        for argv, want in ((["git", "fetch", "origin", "dev"], main_pull.RUN_TIMEOUT_S),
                           (["gh", "run", "list"], main_pull.RUN_TIMEOUT_S),
                           (["gh", "run", "watch", "7"], None)):
            with mock.patch.object(subprocess, "run") as ran:
                main_pull._run(argv)
            self.assertEqual(ran.call_args.kwargs["timeout"], want, argv)

    def test_a_call_with_no_answer_is_refused_with_the_fix(self):
        def hung(args, env):
            raise subprocess.TimeoutExpired(args, main_pull.RUN_TIMEOUT_S)
        with self.assertRaises(main_pull.Refused) as caught:
            main_pull._out(hung, ["gh", "run", "list"])
        self.assertIn("gh auth status", str(caught.exception))
        self.assertIn("gh run list", str(caught.exception))


class MainPullTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(main_pull, "live_runners", return_value=[])
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_live_dispatch_runner_refuses_a_pull_and_defers_a_when_green(self):
        live = lambda: ["fix-3 of havne (runner pid 4242)", "doc-1 of toy (runner pid 77)"]  # noqa: E731
        run = FakeRun()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main_pull.main([], run, FakeHold(run), runners=live)
        self.assertEqual(code, 1)
        self.assertEqual(out.getvalue().count("\n"), 1)
        self.assertIn("refused: dispatch job fix-3 of havne (runner pid 4242), doc-1 of toy (runner pid 77) runs from this "
                      "checkout, not a pinned snapshot", out.getvalue())
        self.assertEqual(run.ran("git", "merge", "--ff-only"), [])
        run = FakeRun()
        run.replies[("gh", "run", "watch")] = (0, "")
        with mock.patch.dict(os.environ, {"LLMORC_MAIN_PULL": "1"}):
            line = main_pull.when_green(run, FakeHold(run), runners=live)
        self.assertTrue(line.startswith("deferred: dispatch job fix-3 of havne (runner pid 4242)"), line)
        self.assertEqual(run.ran("git", "merge", "--ff-only"), [])
        run = FakeRun()
        run.replies[("git", "rev-parse", "origin/dev")] = (0, HEAD)
        self.assertEqual(main_pull.pull(run, FakeHold(run), runners=live), f"up to date at {HEAD[:12]}")

    def write_projects(self, root):
        entry = {"root": str(root), "github": "o/r", "dispatch": {"client": "agent", "settings_flag": "--settings",
                                                                    "worktree_root": str(root / "trees")}}
        projects = root / "projects.json"
        projects.write_text(json.dumps({"projects": {"havne": entry, "toy": {"root": str(root)}}}), encoding="utf-8")
        return projects

    def write_jobs(self, root, rows):
        from tasks import dispatch_state
        for item, pid, status, runtime in rows:
            rec = dispatch_state.new_record(item, "fix", "t", "m", "e", False, None, 0)
            rec.update(runner_pid=pid, state=status, **({"runtime": runtime} if runtime else {}))
            dispatch_state.write(root / "dispatch" / "havne", rec)

    def test_live_runners_names_a_running_job_whose_runner_is_alive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            projects = self.write_projects(root)
            self.write_jobs(root, (("fix-3", os.getpid(), "running", None), ("old-1", 2 ** 22 + 7, "running", None),
                                   ("done-2", os.getpid(), "merged", None),
                                   ("pinned-4", os.getpid(), "running", str(root / "runtime" / "abc"))))
            with mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(projects), "LLMORCH_RECORDS_DIR": tmp}):
                self.assertEqual(REAL_LIVE_RUNNERS(), [f"fix-3 of havne (runner pid {os.getpid()})"])
                projects.write_text("{", encoding="utf-8")
                with self.assertRaisesRegex(main_pull.Refused, "projects.json could not be read for its dispatch runners"):
                    REAL_LIVE_RUNNERS()

    def test_a_running_job_on_its_pinned_snapshot_does_not_hold_the_pull(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            projects = self.write_projects(root)
            self.write_jobs(root, (("pinned-4", os.getpid(), "running", str(root / "runtime" / "abc")),))
            run = FakeRun()
            with mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(projects), "LLMORCH_RECORDS_DIR": tmp}):
                line = main_pull.pull(run, FakeHold(run), runners=REAL_LIVE_RUNNERS)
        self.assertTrue(line.startswith("pulled aaaaaaaaaaaa..bbbbbbbbbbbb"), line)
        self.assertEqual(len(run.ran("git", "merge", "--ff-only")), 1)

    def test_pulls_only_when_safe(self):
        mcp_change = (0, "mcp_server/task_tools.py\nllmorch/debate.py\nREADME.md")
        board_change = (0, "tasks/board.py")
        claimed = (0, json.dumps(CLAIM))
        cases = [
            ("plain pull", {}, "pulled aaaaaaaaaaaa..bbbbbbbbbbbb (2 files, CI run 7 passed); "
                               "no server restart"),
            ("restart named", {("git", "diff"): mcp_change},
             "restart the MCP servers for mcp_server/task_tools.py, llmorch/debate.py"),
            ("board reloads", {("git", "diff"): board_change},
             "board code changed (tasks/board.py): servers reload it"),
            ("claims ignored for other files", {("tasks", "list"): claimed}, "no server restart"),
            ("up to date", {("git", "rev-parse", "origin/dev"): (0, HEAD)},
             "up to date at aaaaaaaaaaaa"),
            ("refused: wrong branch", {("git", "symbolic-ref"): (0, "main")}, "is on main"),
            ("refused: fetch failed", {("git", "fetch"): (1, "")}, "git fetch origin failed: boom"),
            ("refused: diverged", {("git", "merge-base"): (1, "")}, "not a fast-forward"),
            ("refused: merge-base error", {("git", "merge-base"): (128, "")}, "exit 128"),
            ("refused: no run", {("gh", "run"): (0, "[]")}, "no push CI run"),
            ("refused: other sha", {("gh", "run"): (0, json.dumps([dict(GREEN[0], headSha=HEAD)]))},
             "no push CI run"),
            ("refused: running", {("gh", "run"): (0, json.dumps([dict(GREEN[0], status="in_progress",
                                                                     conclusion="")]))},
             "CI run 7 for bbbbbbbbbbbb is in_progress"),
            ("refused: rerun failed", {("gh", "run"): (0, json.dumps(
                GREEN + [dict(GREEN[0], databaseId=9, conclusion="failure")]))}, "CI run 9"),
            ("refused: gh failed", {("gh", "run"): (1, "")}, "gh run list failed"),
            ("refused: gh missing", {("gh", "run"): (OSError("no gh"), "")}, "gh run list could not run"),
            ("refused: gh garbage", {("gh", "run"): (0, "not json")}, "printed no JSON"),
            ("server claimed", {("git", "diff"): mcp_change, ("tasks", "list"): claimed},
             "claimed now: task_20261203_000000_abcdef (stdio): restart a server once its "
             "worker's claims end"),
            ("board claimed", {("git", "diff"): board_change, ("tasks", "list"): claimed},
             "servers reload it; claimed now: task_20261203_000000_abcdef (stdio): each worker "
             "claims again to answer under the new board code"),
            ("refused: board in a pool pass", {("git", "diff"): board_change},
             "a worker-pool pass for havne is running"),
            ("refused: claims unreadable", {("git", "diff"): board_change,
                                            ("tasks", "list"): (1, "")}, "list failed"),
            ("refused: claims malformed", {("git", "diff"): board_change,
                                           ("tasks", "list"): (0, "{}")}, "no tasks field"),
            ("refused: merge failed", {("git", "merge", "--ff-only"): (1, "")}, "git merge --ff-only"),
        ]
        for name, over, expected in cases:
            with self.subTest(name):
                run = FakeRun()
                run.replies.update(over)
                hold = FakeHold(run, busy=name == "refused: board in a pool pass")
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = main_pull.main([], run, hold)
                line = out.getvalue()
                self.assertEqual(line.count("\n"), 1, line)
                self.assertIn(expected, line)
                refused = name.startswith("refused")
                self.assertEqual(code, 1 if refused else 0)
                merges = run.ran("git", "merge", "--ff-only")
                tried = name == "refused: merge failed" or not refused and name != "up to date"
                self.assertEqual([e["LLMORC_MAIN_PULL"] for e in merges], ["1"] if tried else [])
                if name in ("board reloads", "board claimed"):
                    self.assertEqual(hold.inside[-1], ["git", "merge", "--ff-only"])
                else:
                    self.assertIsNone(hold.inside)

    def test_pulls_to_the_newest_commit_whose_run_passed(self):
        shas = ["c" * 40, "d" * 40, TARGET]
        pend = ("in_progress", "")
        cases = [
            ("newest pending", ("code", "code", "pending"), shas[1], None),
            ("red then a tested green clears it", ("code", "red", "code"), shas[2], None),
            ("all pending", ("pending", "pending", "pending"), None, "CI run 12 for bbbbbbbbbbbb is in_progress"),
            ("newest passed", ("code", "code", "code"), shas[2], None),
            ("cancelled then a tested green clears it", ("cancelled", "none", "code"), shas[2], None),
            ("newest red leaves the older green", ("code", "code", "red"), shas[1], None),
            ("only red", ("red", "pending", "pending"), None, "CI run 10 for cccccccccccc is failure"),
            ("none yet", ("none", "code", "none"), shas[1], None),
            ("pending code then docs only", ("code", "pending", "docs"), shas[0], None),
            ("unrun code then docs only", ("code", "none", "docs"), shas[0], None),
            ("cancelled code then docs only", ("code", "cancelled", "docs"), shas[0], None),
            ("red code then docs only", ("code", "red", "docs"), shas[0], None),
            ("docs only with nothing open", ("code", "docs", "docs"), shas[2], None),
            ("cancelled alone", ("cancelled", "cancelled", "cancelled"), None, "CI run 12 for bbbbbbbbbbbb is cancelled"),
        ]
        runs = {"code": ("completed", "success"), "docs": ("completed", "success"), "red": ("completed", "failure"),
                "pending": pend, "cancelled": ("completed", "cancelled")}
        for name, heads, want, refused in cases:
            with self.subTest(name):
                rows = {sha: [{"databaseId": 10 + i, "status": runs[state][0], "conclusion": runs[state][1],
                               "headSha": sha}]
                        for i, (sha, state) in enumerate(zip(shas, heads)) if state in runs}
                core = {str(10 + i): ("success" if state == "code" else "skipped") for i, state in enumerate(heads)}
                run = FakeRun()
                run.replies[("git", "rev-list")] = (0, "\n".join(shas))
                inner = run.__call__

                def gh(args, env=None, rows=rows, inner=inner, core=core):
                    if args[:3] == ["gh", "run", "list"]:
                        return subprocess.CompletedProcess(args, 0, json.dumps(rows.get(args[4], [])), "")
                    if args[:3] == ["gh", "run", "view"]:
                        jobs = [{"name": "changes", "conclusion": "success"},
                                {"name": "core (3.13)", "conclusion": core[args[3]]}]
                        return subprocess.CompletedProcess(args, 0, json.dumps({"jobs": jobs}), "")
                    return inner(args, env)
                if refused:
                    with self.assertRaises(main_pull.Refused) as caught:
                        main_pull.pull(gh, FakeHold(run))
                    self.assertIn(refused, str(caught.exception))
                    self.assertEqual(run.ran("git", "merge", "--ff-only"), [])
                else:
                    line = main_pull.pull(gh, FakeHold(run))
                    merged = [args[-1] for args, _ in run.calls if args[:3] == ["git", "merge", "--ff-only"]]
                    self.assertEqual(merged, [want])
                    self.assertTrue(line.startswith(f"pulled aaaaaaaaaaaa..{want[:12]} "), line)
                    self.assertEqual(f"origin/dev is at {TARGET[:12]}" in line, want != TARGET)

    def test_the_summary_names_the_origin_commit_state(self):
        cases = [
            ("passed", {"databaseId": 9, "status": "completed", "conclusion": "success"}, "has CI run 9 passed, but an earlier commit"),
            ("red", {"databaseId": 9, "status": "completed", "conclusion": "failure"}, "has CI run 9 failure"),
            ("running", {"databaseId": 9, "status": "in_progress", "conclusion": ""}, "has CI run 9 in_progress"),
            ("none", None, "has no push CI run"),
        ]
        for name, row, want in cases:
            with self.subTest(name):
                rows = [dict(row, headSha=TARGET)] if row else []
                run = lambda args, env=None, rows=rows: subprocess.CompletedProcess(args, 0, json.dumps(rows), "")
                text = main_pull._summary(HEAD, "c" * 40, 5, [], [], [], [], TARGET, main_pull.origin_state(run, TARGET))
                self.assertIn(f"origin/dev is at {TARGET[:12]}, which {want}", text)
                self.assertNotIn("still without", text)

    def test_when_green_waits_once_and_pulls_only_green_and_unclaimed(self):
        running = json.dumps([dict(GREEN[0], status="in_progress", conclusion="")])
        red = json.dumps([dict(GREEN[0], conclusion="failure")])
        cases = [
            ("pulled", {}, None, "pulled: pulled aaaaaaaaaaaa..bbbbbbbbbbbb", 0),
            ("pulled after the wait", {("gh", "run", "list"): (0, [running, json.dumps(GREEN)])},
             None, "pulled: pulled", 1),
            ("red", {("gh", "run", "list"): (0, [running, red])}, None,
             "red: CI run 7 for bbbbbbbbbbbb concluded failure", 1),
            ("claimed", {("tasks", "list"): (0, json.dumps(CLAIM))}, None,
             "deferred: claims in flight: task_20261203_000000_abcdef (stdio)", 0),
            ("still running", {("gh", "run", "list"): (0, [running])}, None,
             "deferred: CI for bbbbbbbbbbbb is in_progress after the wait", 1),
            ("no run yet", {("gh", "run", "list"): (0, "[]")}, None,
             "deferred: no push CI run for bbbbbbbbbbbb yet", 0),
            ("gate unset", {}, "0", "deferred: LLMORC_MAIN_PULL=1 is not set", 0),
        ]
        for name, over, gate, expected, watches in cases:
            with self.subTest(name):
                run = FakeRun()
                run.replies.update({("gh", "run", "watch"): (0, ""), **over})
                sent = []
                out = io.StringIO()
                with mock.patch.dict(os.environ, {"LLMORC_MAIN_PULL": gate or "1"}),                         contextlib.redirect_stdout(out):
                    code = main_pull.main(["--when-green", "--session", "inbox.json"], run,
                                          FakeHold(run), lambda where, text: sent.append(text) or "")  # noqa: B023
                self.assertEqual(sent, [out.getvalue().strip()])
                self.assertTrue(sent[0].startswith(expected), sent[0])
                self.assertEqual(len(run.ran("gh", "run", "watch")), watches)
                pulled = name.startswith("pulled")
                self.assertEqual(len(run.ran("git", "merge", "--ff-only")), int(pulled))
                self.assertEqual(code, 0 if pulled else 1)
                if gate:
                    self.assertEqual(run.calls, [])

    def test_the_pool_locks_refuse_a_pull_while_a_pass_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            projects = Path(tmp) / "projects.json"
            projects.write_text(json.dumps({"projects": {"havne": {"pool": {"workers": "p-"}},
                                                         "toy": {"root": "."}}}), encoding="utf-8")
            folder = Path(tmp) / "worker_pool"
            with mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(projects),
                                              "LLMORCH_RECORDS_DIR": tmp}):
                with main_pull.hold_pools():
                    self.assertEqual(sorted(p.name for p in folder.iterdir()), ["havne.lock"])
                with pr_service.lock(folder / "havne.lock"):
                    with self.assertRaisesRegex(main_pull.Refused, "pass for havne is running"):
                        with main_pull.hold_pools():
                            pass

    def test_board_code_matches_the_board_hash(self):
        from tasks import board
        read = []
        real = Path.read_bytes

        def record(path):
            read.append(path.resolve().relative_to(ROOT).as_posix())
            return real(path)

        with mock.patch.object(Path, "read_bytes", record):
            board._code_hash()
        self.assertEqual(sorted(read), sorted(main_pull.BOARD_CODE))

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "the MCP SDK is not installed")
    def test_restart_files_are_what_the_server_imports_and_does_not_reload(self):
        done = subprocess.run([sys.executable, "-c", SERVER_IMPORTS], cwd=ROOT, capture_output=True,
                              text=True, encoding="utf-8", check=True)
        from mcp_server import board_code
        reloaded = {name.replace(".", "/") + ".py" for name in board_code.MODULES
                    if name.startswith("tasks.")}
        self.assertEqual(sorted(set(done.stdout.split()) - reloaded),
                         sorted(main_pull.RESTART_FILES))


if __name__ == "__main__":
    unittest.main()
