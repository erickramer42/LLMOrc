"""agent_tools lane-status and lanes on temp git repos, a temp coordination file and recorded verify-turn and precheck state files: no network."""

import clean_env  # noqa: F401  # isort: skip
import contextlib
import dataclasses
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent_tools import __main__ as cli  # noqa: E402
from agent_tools import bounded, cli_precheck, lane_config, lane_status, lanes, owner, precheck_hook  # noqa: E402

DATE = "2026-12-13T10:00:00+00:00"
STAMP = int(datetime.fromisoformat(DATE).timestamp())
LOCK_LINE = "/e/src/app/.trees/dump-close-clear "
ENV = dict(os.environ, GIT_AUTHOR_DATE=DATE, GIT_COMMITTER_DATE=DATE)
LATER = dict(ENV, GIT_COMMITTER_DATE="2026-12-13T10:30:00+00:00")
NOW = STAMP + 3700
FAILED_PENDING_PASSED = [{"status": "COMPLETED", "conclusion": "FAILURE"}, {"status": "IN_PROGRESS", "conclusion": ""},
                         {"state": "SUCCESS"}]


def git(root, *args: str, env=ENV) -> str:
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "init.defaultBranch=main", *args],
                          capture_output=True, check=True, env=env).stdout.decode().strip()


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
        self.git_dirs = {}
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
        self.add("wt-base", "fix/base", push="-u")
        git(self.root, "worktree", "add", "-q", "-b", "feat/stacked", str(self.trees / "wt-stack"), "fix/base")
        git(self.trees / "wt-stack", "commit", "-q", "--allow-empty", "-m", "stacked", env=LATER)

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

    def git_dir(self, path: Path) -> Path | None:
        """The worktree's git directory, read once: the shared worktrees never move."""
        if self.git_dirs.get(path) is None:
            self.git_dirs[path] = lane_status.git_dir(path)
        return self.git_dirs[path]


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
            "| havne9 | Opus | fix/base review |",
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
        if status is not None and "verify_dir" in status:
            status = status | {"log_dir": str(self.state / "logs" / "{tree}")}
        config = {"template": ["{lane} {task}"],
                  "board": {"file": "state.md", "section": "## Sessions", "max_lines": 40, "max_line_chars": 400}}
        if status is not None:
            config["status"] = status
        (self.state / "profile" / "lanes.json").write_text(json.dumps(config), encoding="utf-8")

    def write_board(self):
        (self.repo.root / "state.md").write_text(board(self.rows), encoding="utf-8")

    def clear_markers(self):
        for path in self.repo.trees.iterdir():
            where = self.repo.git_dir(path)
            for name in (lane_status.MARKER, lane_status.LANE_FILE):
                if where is not None and (where / name).exists():
                    (where / name).unlink()

    def project(self):
        return cli.review.project("havne")

    def find(self, lane: str, branch_of=None, is_alive=lane_status.alive):
        status = lane_status.find(self.project(), lane, branch_of=branch_of or {77: "feat/no-upstream"}.get,
                                  now=NOW, is_alive=is_alive)
        return status, lane_status.describe(status, NOW)

    def slot(self, folder: str):
        (self.verify / "build.lock").mkdir(parents=True, exist_ok=True)
        (self.verify / "build.lock" / "tree").write_text(f"{msys(self.repo.trees / folder)}\n", encoding="utf-8")

    def call(self, *argv: str, pull=None) -> tuple:
        out, err = io.StringIO(), io.StringIO()
        pull = pull or mock.Mock(side_effect=owner.OwnerError("gh pr view 77 failed: HTTP 502"))
        with mock.patch.object(owner, "pull", pull), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            status = cli.main(["lanes", *argv, "--project", "havne"])
        return status, out.getvalue(), err.getvalue()

    def mark(self, folder: str, lane: str):
        (self.repo.git_dir(self.repo.trees / folder) / lane_status.LANE_FILE).write_text(f"{lane}\n", encoding="utf-8")

    def marker(self, folder: str, pid: int, kind: str = "push", started: str = DATE, text: str | None = None):
        where = self.repo.git_dir(self.repo.trees / folder)
        (where / lane_status.MARKER).write_text(text if text is not None else json.dumps(
            {"pid": pid, "kind": kind, "range": "origin/main..HEAD", "started": started}), encoding="utf-8")


class LaneTest(Case):
    def test_a_process_windows_refuses_us_is_denied_and_a_missing_or_opened_one_is_not(self):
        for name, handle, error, want in (("refused", 0, lane_status.ACCESS_DENIED, True), ("missing", 0, 87, False),
                                          ("opened", 9, 0, False)):
            kernel = mock.Mock()
            kernel.OpenProcess.return_value = handle
            with self.subTest(name), mock.patch.object(lane_status.os, "name", "nt"), \
                    mock.patch.object(lane_status.ctypes, "WinDLL", return_value=kernel, create=True), \
                    mock.patch.object(lane_status.ctypes, "get_last_error", return_value=error, create=True):
                self.assertEqual(lane_status.denied(4), want)
        self.assertFalse(lane_status.denied(0))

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
        self.slot("wt-ahead")
        (self.verify / "verify.queue").mkdir()
        self.assertIn("| verify: test lock ", self.find("havne2")[1])
        self.assertIn("| verify: build lock ", self.find("havne3")[1])
        self.assertIn("| verify: none (test lock: wt-pushed) |", self.find("havne8")[1])
        self.slot("wt-pushed")
        self.assertRegex(self.find("havne2")[1], r"\| verify: test lock \S+, build lock \S+ \|")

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

        def hook(*_, **__):
            seen.append(json.loads(where.read_text(encoding="utf-8")))
            return 0, []

        out = io.StringIO()
        with mock.patch.object(cli_precheck.precheck, "check", check), \
                mock.patch.object(cli.open_claims, "precheck_results", lambda *a, **kw: []), \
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


class StackTest(Case):
    def test_a_worktree_stacked_on_the_lanes_own_is_the_lanes_too_newest_commit_first(self):
        self.slot("wt-stack")
        status, text = self.find("havne9")
        first, second = text.splitlines()
        self.assertTrue(first.startswith("havne9: feat/stacked in "), first)
        self.assertIn("(stacked on fix/base) | last commit 31m ago | no upstream | verify: build lock ", first)
        self.assertTrue(second.startswith("havne9: fix/base in "), second)
        self.assertIn("(by branch) | last commit 1h01m ago | pushed (origin/fix/base) | verify: none |", second)
        self.assertEqual(lane_status.as_json(status, NOW)["stacked"][0]["branch"], "feat/stacked")

    def test_no_stack_on_a_head_the_trunk_holds_on_a_lone_branch_or_onto_another_rows_worktree(self):
        for lane in ("havne4", "havne2"):
            with self.subTest(lane=lane):
                self.assertEqual(self.find(lane)[0].stacked, [])
        self.rows.append("| havne10 | Opus | feat/stacked |")
        self.write_board()
        self.assertEqual(self.find("havne9")[0].stacked, [])


class LanesTest(Case):
    def read(self, pulls=()):
        return lanes.read(self.project(), pulls=lambda: list(pulls), now=NOW)

    def line(self, answer, folder: str) -> str:
        return next(lanes.line(r, NOW) for r in answer.rows
                    if r.status.tree and Path(r.status.tree.path).name == folder)

    def test_each_row_then_its_stacked_worktrees_then_the_worktrees_no_row_names(self):
        answer = self.read()
        got = [(r.status.lane, r.status.tree and Path(r.status.tree.path).name) for r in answer.rows]
        self.assertEqual(got, [("havne1", None), ("havne2", "wt-pushed"), ("havne3", "wt-ahead"),
                               ("havne4", "wt-detached"), ("havne5", None), ("havne6", None),
                               ("havne7", "wt-origin-only"), ("havne8", "wt-behind"), ("havne9", "wt-stack"),
                               ("havne9", "wt-base"), ("laptop-claude [5f44d4]", None),
                               ("(no row)", "wt-no-upstream")])
        self.assertTrue(lanes.header(answer).startswith("lanes of havne: 10 rows, 1 worktrees no lane holds, "))
        self.assertEqual(lanes.line(answer.rows[0], NOW), "havne1: no worktree | no pull request | task: Opus | "
                                                          "coordinator; restarted 12-13 18:20")

    def test_uncommitted_changes_are_counted(self):
        added = self.repo.trees / "wt-ahead" / "new.txt"
        added.write_text("x", encoding="utf-8")
        self.addCleanup(added.unlink)
        answer = self.read()
        self.assertIn("| ahead 1 of origin/fix/ahead | 1 uncommitted | verify: none", self.line(answer, "wt-ahead"))
        self.assertIn("| pushed (origin/fix/pushed) | clean | verify: none", self.line(answer, "wt-pushed"))

    def test_a_queued_ticket_names_its_place_and_an_empty_ticket_still_counts(self):
        queue = self.verify / "verify.queue"
        queue.mkdir(parents=True)
        me = os.getpid()
        (queue / f"1000-w{me}-{me}").write_text("", encoding="utf-8")
        (queue / f"2000-w{me}-{me}").write_text(f"{msys(self.repo.trees / 'wt-ahead')}\n", encoding="utf-8")
        answer = self.read()
        self.assertIn("| verify: queued 2 of 2 |", self.line(answer, "wt-ahead"))
        self.assertIn("; verify queue 2 (1 naming no tree); ", lanes.header(answer))
        self.assertEqual(next(r.queued for r in answer.rows if r.status.lane == "havne3"), 2)
        self.assertIn("| verify: queued 2 of 2 |", self.find("havne3")[1])

    def test_a_killed_waiters_ticket_is_gone_on_the_next_read_and_a_live_one_stays(self):
        queue = self.verify / "verify.queue"
        queue.mkdir(parents=True)
        dead = subprocess.Popen([sys.executable, "-c", ""])
        dead.wait()
        me = os.getpid()
        ghost = queue / f"1000-w{dead.pid}-{dead.pid}"
        live = queue / f"2000-w{me}-{me}"
        ghost.write_text(f"{msys(self.repo.trees / 'wt-pushed')}\n", encoding="utf-8")
        live.write_text(f"{msys(self.repo.trees / 'wt-ahead')}\n", encoding="utf-8")
        answer = self.read()
        self.assertEqual(len(answer.waiting), 1)
        self.assertIn("| verify: queued 1 of 1 |", self.line(answer, "wt-ahead"))
        self.assertFalse(ghost.exists())
        self.assertTrue(live.exists())
        self.assertEqual(len(self.read().waiting), 1)

    def test_a_worktree_two_rows_hold_is_listed_once_and_the_second_row_names_the_first(self):
        answer = self.read()
        first = next(r for r in answer.rows if r.status.tree)
        twin = dataclasses.replace(first, status=dataclasses.replace(first.status, lane="havne99", task="same task"))
        got = lanes.once([first, twin], NOW)
        self.assertEqual(got[0], lanes.line(first, NOW))
        self.assertEqual(got[1], f"havne99: same worktree as {first.status.lane} | task: same task")

    def test_an_open_pull_request_by_branch_or_by_the_rows_number_with_its_checks(self):
        self.rows[5] = "| havne6 | Opus medium | waits on #90 |"
        self.rows[8] = "| havne9 | Opus | fix/base review, #90 |"
        self.write_board()
        answer = self.read([{"number": 12, "headRefName": "fix/pushed", "statusCheckRollup": FAILED_PENDING_PASSED},
                            {"number": 77, "headRefName": "feat/no-upstream", "statusCheckRollup": []},
                            {"number": 90, "headRefName": "fix/elsewhere", "statusCheckRollup": [{"state": "SUCCESS"}]}])
        lines = lanes.describe(answer, NOW)
        self.assertTrue(self.line(answer, "wt-pushed").endswith("| #12 CI 1 failing, 1 pending of 3"))
        self.assertTrue(self.line(answer, "wt-no-upstream").startswith("havne5: feat/no-upstream@"))
        self.assertTrue(self.line(answer, "wt-no-upstream").endswith("| #77 CI no checks"))
        self.assertTrue(self.line(answer, "wt-stack").endswith("| no pull request"))
        self.assertIn("havne6: no worktree | #90 CI 1 passed | task: Opus medium | waits on #90", lines)
        self.assertEqual(answer.unnamed, 0)

    def test_checks(self):
        table = [([], "no checks"), (FAILED_PENDING_PASSED, "1 failing, 1 pending of 3"),
                 ([{"status": "COMPLETED", "conclusion": "SKIPPED"}, {"state": "SUCCESS"}], "2 passed"),
                 ([{"status": "COMPLETED", "conclusion": "STALE"}], "1 pending of 1"),
                 ([{"state": "ERROR"}, {"status": "COMPLETED", "conclusion": "CANCELLED"}], "2 failing of 2")]
        for checks, expected in table:
            with self.subTest(expected=expected):
                self.assertEqual(lanes.ci({"statusCheckRollup": checks}), expected)

    def test_logs_written_lately_newest_first_else_the_newest_one(self):
        folder = Path(next(r.log_dir for r in self.read().rows if r.status.lane == "havne2"))
        for name, ago in (("verify/ctest.log", 60), ("scratch/skynet.log", 120), ("verify/old.log", 7200),
                          ("land/build.log", 180), ("land/b2.log", 240)):
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text("x", encoding="utf-8")
            os.utime(folder / name, (NOW - ago, NOW - ago))
        self.assertIn(f"| logs in {folder.as_posix()}: verify/ctest.log 1m ago, scratch/skynet.log 2m ago, "
                      "land/build.log 3m ago +1 more | precheck", self.line(self.read(), "wt-pushed"))
        for name in ("verify/ctest.log", "scratch/skynet.log", "land/build.log", "land/b2.log"):
            (folder / name).unlink()
        self.assertIn(": verify/old.log 2h00m ago | precheck", self.line(self.read(), "wt-pushed"))
        self.assertIn("| no log | precheck", self.line(self.read(), "wt-ahead"))

    def test_the_one_ref_read_gives_each_worktrees_own_push_state(self):
        refs = lane_status.read_refs(self.repo.root)
        trees = owner.parse_trees(git(self.repo.root, "worktree", "list", "--porcelain"))
        for tree in trees[1:]:
            with self.subTest(tree=Path(tree.path).name):
                alone = lane_status.fill(self.project(), lane_status.Status("x", "", tree=tree), now=NOW)
                batch = lane_status.fill(self.project(), lane_status.Status("x", "", tree=tree), now=NOW, refs=refs)
                self.assertEqual((batch.upstream, batch.ahead, batch.behind, batch.committed),
                                 (alone.upstream, alone.ahead, alone.behind, alone.committed))


class LaneFileTest(Case):
    def test_a_lane_file_gives_the_lane_its_worktrees_before_any_row_match(self):
        self.mark("wt-stack", "havne6")
        self.mark("wt-pushed", "havne6")
        status, text = self.find("havne6")
        self.assertEqual([line.split(" in ")[0] for line in text.splitlines()],
                         ["havne6: feat/stacked", "havne6: fix/pushed"])
        self.assertIn("(by lane file) | last commit 31m ago", text)
        self.assertIsNone(self.find("havne2")[0].tree)
        self.assertEqual(self.find("havne9")[0].stacked, [])
        self.assertEqual(self.find("havne3")[0].stacked, [])

    def test_a_lane_file_names_the_lane_by_its_key_before_the_ref_in_lanes_too(self):
        self.mark("wt-no-upstream", "laptop-claude")
        answer = lanes.read(self.project(), pulls=lambda: [], now=NOW)
        row = next(r for r in answer.rows if r.status.lane == "laptop-claude [5f44d4]")
        self.assertEqual((Path(row.status.tree.path).name, row.status.how), ("wt-no-upstream", "lane file"))
        self.assertIn("in " + row.status.shown_path + " (lane file) |", lanes.line(row, NOW))
        self.assertEqual(answer.unnamed, 0)


class QuietTest(Case):
    def setUp(self):
        super().setUp()
        self.rows = [r for r in self.rows if not r.startswith(("| havne3 ", "| havne5 "))]
        self.write_board()

    def unnamed(self, show_all=False, now=STAMP + 5 * 3600):
        answer = lanes.read(self.project(), pulls=lambda: [], now=now, show_all=show_all)
        return [Path(r.status.tree.path).name for r in answer.rows if r.status.lane == lanes.NO_ROW], answer

    def test_a_quiet_worktree_is_hidden_and_counted_unless_all(self):
        shown, answer = self.unnamed()
        self.assertEqual(shown, ["wt-ahead"])
        self.assertEqual(lanes.describe(answer)[-1], "1 quiet worktrees hidden (--all)")
        shown, answer = self.unnamed(show_all=True)
        self.assertEqual(sorted(shown), ["wt-ahead", "wt-no-upstream"])
        self.assertNotIn("hidden", lanes.describe(answer)[-1])
        self.assertEqual(self.unnamed(now=NOW)[0], ["wt-ahead", "wt-no-upstream"])

    def test_commits_ahead_of_the_trunk_alone_do_not_keep_it_shown(self):
        git(self.repo.trees / "wt-no-upstream", "branch", "-q", "--set-upstream-to=origin/main")
        self.addCleanup(git, self.repo.trees / "wt-no-upstream", "branch", "-q", "--unset-upstream")
        shown, answer = self.unnamed(show_all=True)
        self.assertIn("| ahead 1 of origin/main |", next(lanes.line(r) for r in answer.rows if r.status.tree
                                                        and r.status.tree.path.endswith("wt-no-upstream")))
        self.assertEqual(self.unnamed()[0], ["wt-ahead"])

    def test_changes_a_fresh_log_or_a_longer_quiet_window_keep_it_shown(self):
        added = self.repo.trees / "wt-no-upstream" / "new.txt"
        added.write_text("x", encoding="utf-8")
        self.assertIn("wt-no-upstream", self.unnamed()[0])
        added.unlink()
        folder = Path(next(r.log_dir for r in self.unnamed(show_all=True)[1].rows
                           if r.status.tree and r.status.tree.path.endswith("wt-no-upstream")))
        (folder / "verify").mkdir(parents=True)
        (folder / "verify" / "build.log").write_text("x", encoding="utf-8")
        os.utime(folder / "verify" / "build.log", (STAMP + 5 * 3600 - 60,) * 2)
        self.assertIn("wt-no-upstream", self.unnamed()[0])
        (folder / "verify" / "build.log").unlink()
        self.lanes({"verify_dir": str(self.verify), "quiet_hours": 6})
        self.assertIn("wt-no-upstream", self.unnamed()[0])
        self.lanes({"verify_dir": str(self.verify), "quiet_hours": True})
        with self.assertRaises(lane_config.LaneConfigError):
            self.unnamed()


class LockOnceTest(Case):
    def test_the_test_lock_holder_is_named_in_the_header_and_on_its_own_row_only(self):
        (self.verify / "verify.lock").mkdir(parents=True)
        held = self.verify / "verify.lock" / "tree"
        held.write_text(f"{msys(self.repo.trees / 'wt-pushed')}\n", encoding="utf-8")
        os.utime(held, (NOW - 60, NOW - 60))
        lines = lanes.describe(lanes.read(self.project(), pulls=lambda: [], now=NOW), NOW)
        self.assertIn("; test lock: wt-pushed 1m; ", lines[0])
        self.assertEqual([line.split(":")[0] for line in lines[1:] if "test lock" in line], ["havne2"])
        self.assertIn("| verify: test lock 1m |", next(line for line in lines if line.startswith("havne2:")))
        self.assertIn("| verify: none |", next(line for line in lines if line.startswith("havne3:")))
        held.unlink()
        self.assertIn("; test lock free; ", lanes.describe(lanes.read(self.project(), pulls=lambda: [], now=NOW))[0])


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
        pull.assert_called_once_with("o/p", 77, None, "github.com")
        status, out, err = self.call("havne5")
        self.assertEqual((status, out.strip(), err), (1, f"havne5: {lane_status.NOT_FOUND}", ""))


    def test_lanes_makes_one_gh_pr_list_and_no_lookup_per_lane_and_says_a_gh_failure(self):
        listed = mock.Mock(return_value=[{"number": 77, "headRefName": "feat/no-upstream"}])
        status, out, err = self.lanes_call(listed)
        listed.assert_called_once_with("o/p", None, "github.com")
        self.assertEqual((status, err), (0, ""))
        self.assertIn("havne5: feat/no-upstream@", out)
        self.assertEqual(self.lanes_call(listed, "--all")[0], 0)
        status, out, _ = self.lanes_call(listed, "--json")
        self.assertEqual([r["lane"] for r in json.loads(out)["lanes"]][:3], ["havne1", "havne2", "havne3"])
        failing = mock.Mock(side_effect=owner.OwnerError("gh pr list failed: HTTP 502"))
        status, out, _ = self.lanes_call(failing)
        self.assertEqual(status, 0)
        self.assertIn("; pull requests not read (gh pr list failed: HTTP 502); ", out.splitlines()[0])

    @staticmethod
    def hangs_on(word: str):
        def run(args, **kw):
            if word not in args:
                return subprocess.run(args, **{k: v for k, v in kw.items() if k != "timeout"})
            if kw.get("timeout") is None:
                raise AssertionError(f"{' '.join(args[:4])} was started with no timeout and would hang")
            raise subprocess.TimeoutExpired(args, kw["timeout"])
        return run

    def test_a_git_call_that_never_returns_is_stopped_and_the_refusal_names_it_and_the_fix(self):
        with mock.patch.object(bounded, "run", self.hangs_on("status")):
            status, out, err = self.lanes_call(mock.Mock(return_value=[]))
        self.assertEqual((status, out), (2, ""))
        self.assertIn("cannot read the lanes: git status in ", err)
        self.assertIn(f" gave no answer in {bounded.GIT_SECS} s and was stopped: wait for the disk to go idle", err)

    def test_a_gh_pr_list_that_never_returns_is_stopped_and_named(self):
        with mock.patch.object(bounded, "run", self.hangs_on("gh")):
            with self.assertRaises(owner.OwnerError) as caught:
                lanes.open_pulls("o/p")
        self.assertEqual(str(caught.exception), f"gh pr list gave no answer in {bounded.GH_SECS} s and was stopped: "
                         "check the network and `gh auth status`, then rerun")

    def lanes_call(self, listed, *argv: str) -> tuple:
        out, err = io.StringIO(), io.StringIO()
        lookup = mock.Mock(side_effect=AssertionError("lanes looked a pull request up by itself"))
        with mock.patch.object(lanes, "open_pulls", listed), mock.patch.object(owner, "pull", lookup), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = cli.main(["lanes", *argv, "--project", "havne"])
        return status, out.getvalue(), err.getvalue()


if __name__ == "__main__":
    unittest.main()
