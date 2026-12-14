"""agent_tools lane-status on temp git repos, a temp coordination file and recorded verify-turn and precheck state files: no network."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import lane_status, owner, precheck_hook  # noqa: E402

DATE = "2026-12-13T10:00:00+00:00"
STAMP = int(datetime.fromisoformat(DATE).timestamp())
LOCK_LINE = "/e/src/app/.trees/dump-close-clear "
ENV = dict(os.environ, GIT_AUTHOR_DATE=DATE, GIT_COMMITTER_DATE=DATE)


def git(root, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "init.defaultBranch=main", *args],
                          capture_output=True, check=True, env=ENV).stdout.decode().strip()


def msys(path: Path) -> str:
    text = path.resolve().as_posix()
    return f"/{text[0].lower()}{text[2:]}" if os.name == "nt" else text


def board(rows: list[str]) -> str:
    return "\n".join(["# Coordination", "", "## Sessions", "", "| Session | Model | Task |", "|---|---|---|",
                      *rows, "", "## Owner", ""]) + "\n"


class Repo:
    """A project with a bare origin and one worktree per push state."""

    def __init__(self, base: Path):
        self.base, self.root, self.trees = base, base / "proj", base / "trees"
        git(base, "init", "-q", "--bare", "origin.git")
        self.root.mkdir()
        git(self.root, "init", "-q")
        git(self.root, "commit", "-q", "--allow-empty", "-m", "base")
        git(self.root, "remote", "add", "origin", str(base / "origin.git"))
        git(self.root, "push", "-q", "origin", "main")
        self.add("wt-pushed", "fix/pushed", push="-u")
        self.add("wt-ahead", "fix/ahead", push="-u", after=1)
        self.add("wt-behind", "fix/behind", push="-u")
        git(self.trees / "wt-behind", "commit", "-q", "--allow-empty", "-m", "dropped")
        git(self.trees / "wt-behind", "push", "-q")
        git(self.trees / "wt-behind", "reset", "-q", "--hard", "HEAD~1")
        self.add("wt-origin-only", "fix/origin-only", push="plain")
        self.add("wt-no-upstream", "feat/no-upstream")
        git(self.root, "worktree", "add", "-q", "--detach", str(self.trees / "wt-detached"), "main")
        self.detached = git(self.trees / "wt-detached", "rev-parse", "HEAD")

    def add(self, folder: str, branch: str, push: str = "", after: int = 0) -> None:
        path = self.trees / folder
        git(self.root, "worktree", "add", "-q", "-b", branch, str(path), "main")
        git(path, "commit", "-q", "--allow-empty", "-m", branch)
        if push == "-u":
            git(path, "push", "-q", "-u", "origin", branch)
        elif push == "plain":
            git(path, "push", "-q", "origin", branch)
        for n in range(after):
            git(path, "commit", "-q", "--allow-empty", "-m", f"after {n}")


SHARED = {}


def setUpModule():
    SHARED["tmp"] = tempfile.TemporaryDirectory()
    SHARED["repo"] = Repo(Path(SHARED["tmp"].name))


def tearDownModule():
    SHARED.pop("tmp").cleanup()


class Case(unittest.TestCase):
    def setUp(self):
        self.repo = SHARED["repo"]
        self.dir = self.repo.base
        self.state = Path(tempfile.mkdtemp(dir=self.dir))
        self.verify = self.state / "verify-turn"
        (self.state / "profile").mkdir()
        self.lanes({"verify_dir": str(self.verify)})
        self.rows = [
            "| havne1 | Opus | coordinator; restarted 12-13 18:20 |",
            "| havne2 | Sonnet medium | working: fix/pushed review (started 12-13) |",
            "| havne3 | Opus medium | working in wt-ahead: dump-close checks |",
            f"| havne4 | Opus | cleared; its #12 @{self.repo.detached[:8]} CI pending |",
            "| havne5 | Opus | working: #77 merge main |",
            "| havne6 | Opus medium | owner-assigned ecu-private work (12-13) |",
            "| havne7 | Opus | fix/origin-only |",
            "| havne8 | Opus | fix/behind |",
            "| laptop-claude [5f44d4] | Opus | waits on #12 |",
        ]
        self.write_board()
        (self.state / "projects.json").write_text(json.dumps({"projects": {"havne": {
            "root": str(self.repo.root), "github": "o/p", "profile": "profile"}}}), encoding="utf-8")
        patch = mock.patch.dict(os.environ, {"LLMORCH_PROJECTS_FILE": str(self.state / "projects.json")})
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.clear_markers)

    def lanes(self, status: dict | None):
        config = {"template": ["{lane} {task}"],
                  "board": {"file": "state.md", "section": "## Sessions", "max_lines": 40, "max_line_chars": 400}}
        if status is not None:
            config["status"] = status
        (self.state / "profile" / "lanes.json").write_text(json.dumps(config), encoding="utf-8")

    def write_board(self):
        (self.repo.root / "state.md").write_text(board(self.rows), encoding="utf-8")

    def clear_markers(self):
        for path in self.repo.trees.iterdir():
            where = lane_status.git_dir(path)
            if where is not None and (where / lane_status.MARKER).exists():
                (where / lane_status.MARKER).unlink()

    def project(self):
        return cli.review.project("havne")

    def find(self, lane: str, branch_of=None, is_alive=lane_status.alive):
        status = lane_status.find(self.project(), lane, branch_of=branch_of or {77: "feat/no-upstream"}.get,
                                  now=STAMP + 3700, is_alive=is_alive)
        return status, lane_status.describe(status, STAMP + 3700)

    def call(self, *argv: str, pull=None) -> tuple:
        out, err = io.StringIO(), io.StringIO()
        pull = pull or mock.Mock(side_effect=owner.OwnerError("gh pr view 77 failed: HTTP 502"))
        with mock.patch.object(owner, "pull", pull), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            status = cli.main(["lane-status", *argv, "--project", "havne"])
        return status, out.getvalue(), err.getvalue()

    def marker(self, folder: str, pid: int, kind: str = "push", started: str = DATE, text: str | None = None):
        where = lane_status.git_dir(self.repo.trees / folder)
        (where / lane_status.MARKER).write_text(text if text is not None else json.dumps(
            {"pid": pid, "kind": kind, "range": "origin/main..HEAD", "started": started}), encoding="utf-8")


class LaneTest(Case):
    def test_each_lane_finds_its_worktree_and_its_push_state(self):
        table = [
            ("havne2", "fix/pushed in", "(by branch)", "pushed (origin/fix/pushed)"),
            ("havne3", "fix/ahead in", "(by folder)", "ahead 1 of origin/fix/ahead"),
            ("havne4", f"detached at {self.repo.detached[:8]} in", "(by @sha)", "no upstream (detached)"),
            ("havne5", "feat/no-upstream in", "(by #77)", "| no upstream |"),
            ("havne7", "fix/origin-only in", "(by branch)", "pushed (origin/fix/origin-only)"),
            ("havne8", "fix/behind in", "(by branch)", "behind 1 of origin/fix/behind"),
        ]
        for lane, branch, how, pushed in table:
            with self.subTest(lane=lane):
                status, line = self.find(lane)
                self.assertTrue(line.startswith(f"{lane}: {branch} "), line)
                self.assertIn(how, line)
                self.assertIn(f"| {pushed}" if not pushed.startswith("|") else pushed, line)
                self.assertIn("| last commit 1h01m ago |", line)

    def test_a_worktree_inside_the_project_is_shown_from_its_root_else_whole(self):
        status, _ = self.find("havne2")
        self.assertEqual(status.shown_path, (self.repo.trees / "wt-pushed").resolve().as_posix())
        self.assertEqual(lane_status._shown(self.repo.root, str(self.repo.root / ".trees" / "x")),
                         ".trees/x")

    def test_a_lane_whose_row_names_nothing_a_worktree_holds_has_no_worktree(self):
        for lane in ("havne1", "havne6"):
            with self.subTest(lane=lane):
                status, line = self.find(lane)
                self.assertIsNone(status.tree)
                self.assertEqual(line, f"{lane}: {lane_status.NOT_FOUND}")

    def test_a_pull_request_gh_cannot_resolve_finds_nothing(self):
        status, _ = self.find("havne5", branch_of=lambda n: None)
        self.assertIsNone(status.tree)

    def test_a_lane_is_its_key_or_the_key_before_its_ref(self):
        status, _ = self.find("laptop-claude")
        self.assertEqual(status.lane, "laptop-claude [5f44d4]")

    def test_an_unknown_lane_is_refused_with_the_lanes(self):
        status, out, err = self.call("havne99")
        self.assertEqual((status, out), (2, ""))
        self.assertIn("no lane 'havne99' under ## Sessions: the lanes are havne1, havne2", err)

    def test_the_main_checkout_and_a_folder_named_inside_a_longer_word_are_not_matches(self):
        self.rows = ["| havne2 | m | proj notes on main, wt-aheadx and fix/pushed-later |"]
        self.write_board()
        self.assertIsNone(self.find("havne2")[0].tree)


class StateTest(Case):
    def test_the_test_lock_and_a_build_slot_name_the_worktree_holding_them(self):
        (self.verify / "verify.lock").mkdir(parents=True)
        (self.verify / "verify.lock" / "tree").write_text(f"{msys(self.repo.trees / 'wt-pushed')} (run)\n",
                                                          encoding="utf-8")
        (self.verify / "verify.build" / "1").mkdir(parents=True)
        (self.verify / "verify.build" / "1" / "tree").write_text(f"{msys(self.repo.trees / 'wt-ahead')}\n",
                                                                 encoding="utf-8")
        (self.verify / "verify.queue").mkdir()
        self.assertIn("| verify: test lock ", self.find("havne2")[1])
        self.assertIn("| verify: build slot 1 ", self.find("havne3")[1])
        self.assertIn("| verify: none (test lock: wt-pushed) |", self.find("havne8")[1])

    def test_no_slot_held_no_state_folder_and_no_config(self):
        self.assertIn("| verify: none |", self.find("havne2")[1])
        self.lanes(None)
        self.assertIn("| verify: not configured (lanes.json status.verify_dir) |", self.find("havne2")[1])

    def test_a_running_precheck_its_dead_marker_and_an_unreadable_one(self):
        dead = subprocess.Popen([sys.executable, "-c", ""])
        dead.wait()
        table = [
            (dict(pid=os.getpid()), "| precheck: running for a push 1h01m"),
            (dict(pid=os.getpid(), kind="range"), "| precheck: running on origin/main..HEAD 1h01m"),
            (dict(pid=dead.pid), f"| precheck: none (pid {dead.pid} left its marker)"),
            (dict(pid=1, text="{not json"), "| precheck: marker unreadable (agent_tools-precheck.json)"),
            (None, "| precheck: none"),
        ]
        for spec, expected in table:
            with self.subTest(expected=expected):
                self.clear_markers()
                if spec is not None:
                    self.marker("wt-pushed", **spec)
                line = self.find("havne2")[1]
                self.assertTrue(line.endswith(expected), line)

    def test_a_recorded_lock_path_reads_as_the_windows_path_only_on_windows(self):
        table = [(LOCK_LINE.strip(), True, os.path.normcase(os.path.normpath("E:/src/app/.trees/dump-close-clear"))),
                 ("/e", True, os.path.normcase(os.path.normpath("E:"))),
                 ("/srv/app/wt", False, os.path.normcase(os.path.normpath("/srv/app/wt"))),
                 ("/e/wt", False, os.path.normcase(os.path.normpath("/e/wt")))]
        for path, windows, expected in table:
            with self.subTest(path=path, windows=windows):
                self.assertEqual(lane_status.native(path, windows), expected)

    def test_ages(self):
        for secs, expected in ((-5, "<1m"), (59, "<1m"), (60, "1m"), (3599, "59m"), (3600, "1h00m"),
                               (90000, "1d01h")):
            with self.subTest(secs=secs):
                self.assertEqual(lane_status.age(secs), expected)


class MarkerTest(Case):
    def test_precheck_and_the_pre_push_hook_keep_the_marker_only_while_they_run(self):
        wt = self.repo.trees / "wt-pushed"
        where = lane_status.git_dir(wt) / lane_status.MARKER
        seen = []

        def check(*_, **__):
            seen.append(json.loads(where.read_text(encoding="utf-8")))
            return []

        def hook(*_):
            seen.append(json.loads(where.read_text(encoding="utf-8")))
            return 0, []

        out = io.StringIO()
        with mock.patch.object(cli.precheck, "check", check), \
                mock.patch.object(cli.open_claims, "precheck_results", lambda *a: []), \
                mock.patch.object(precheck_hook, "pre_push", hook), \
                mock.patch.object(precheck_hook, "main_stdin", lambda: []), contextlib.redirect_stdout(out):
            cli.main(["precheck", "origin/main..HEAD", "--repo", str(wt), "--project", "havne"])
            cli.main(["precheck", "--pre-push", "--repo", str(wt), "--project", "havne"])
        self.assertEqual([(s["pid"], s["kind"], s["range"]) for s in seen],
                         [(os.getpid(), "range", "origin/main..HEAD"), (os.getpid(), "push", "")])
        self.assertFalse(where.exists())

    def test_a_marker_another_run_replaced_is_left_and_no_git_directory_writes_nothing(self):
        wt = self.repo.trees / "wt-ahead"
        where = lane_status.git_dir(wt) / lane_status.MARKER
        with lane_status.marked(wt, "range", "a..b"):
            where.write_text(json.dumps({"pid": os.getpid() + 1}), encoding="utf-8")
        self.assertTrue(where.exists())
        with lane_status.marked(self.state, "range", "a..b"):
            pass
        self.assertEqual(list(self.state.glob("**/" + lane_status.MARKER)), [])


class CommandTest(Case):
    def test_one_line_exit_0_and_the_json_form(self):
        status, out, err = self.call("havne2")
        self.assertEqual((status, err, len(out.splitlines())), (0, "", 1))
        self.assertTrue(out.startswith("havne2: fix/pushed in "))
        status, out, _ = self.call("havne3", "--json")
        answer = json.loads(out)
        self.assertEqual((status, answer["branch"], answer["ahead"], answer["behind"], answer["matched_by"]),
                         (0, "fix/ahead", 1, 0, "folder"))

    def test_a_pull_requests_branch_comes_from_gh_and_a_gh_failure_finds_nothing(self):
        pull = mock.Mock(return_value={"headRefName": "feat/no-upstream"})
        status, out, _ = self.call("havne5", pull=pull)
        self.assertEqual(status, 0)
        self.assertIn("(by #77)", out)
        pull.assert_called_once_with("o/p", 77, None)
        status, out, err = self.call("havne5")
        self.assertEqual((status, out.strip(), err), (1, f"havne5: {lane_status.NOT_FOUND}", ""))


if __name__ == "__main__":
    unittest.main()
